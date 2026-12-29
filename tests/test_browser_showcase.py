from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.test_multiplayer import AsyncWSClient, LiveUnoServer  # noqa: E402


def _find_chrome_binary() -> str | None:
    for candidate in (
        "/usr/bin/google-chrome-stable",
        shutil.which("google-chrome-stable"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _parse_ws_url(ws_url: str) -> tuple[str, int, str]:
    assert ws_url.startswith("ws://"), f"Unsupported WS URL: {ws_url!r}"
    rest = ws_url[len("ws://") :]
    host_port, _, path = rest.partition("/")
    host, _, port_str = host_port.partition(":")
    return host, int(port_str), "/" + path


class CDPSession:
    """Minimal pure-stdlib Chrome DevTools Protocol client over AsyncWSClient."""

    def __init__(self, ws_url: str) -> None:
        self.ws_url = ws_url
        self.host, self.port, self.path = _parse_ws_url(ws_url)
        self.ws = AsyncWSClient(self.host, self.port)
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self.exceptions: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.log_errors: list[dict[str, Any]] = []
        self.dialogs: list[dict[str, Any]] = []

    async def connect(self) -> None:
        await self.ws.connect(path=self.path)
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            while True:
                kind, msg = await self.ws.recv_message(timeout=30.0)
                if kind == "close":
                    break
                if kind != "json" or not isinstance(msg, dict):
                    continue
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif "method" in msg:
                    await self._handle_event(msg["method"], msg.get("params") or {})
        except asyncio.CancelledError:
            raise
        except Exception:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_result({"error": {"message": "CDP connection closed"}})
            self._pending.clear()

    async def _handle_event(self, method: str, params: dict[str, Any]) -> None:
        if method == "Runtime.exceptionThrown":
            self.exceptions.append(params)
        elif method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                self.console_errors.append(params)
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") == "error":
                self.log_errors.append(entry)
        elif method == "Page.javascriptDialogOpening":
            self.dialogs.append(params)
            # Dismiss immediately so the page cannot hang waiting on an alert/confirm
            asyncio.create_task(
                self.call("Page.handleJavaScriptDialog", {"accept": False})
            )

    async def call(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
    ) -> dict[str, Any]:
        cmd_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[cmd_id] = fut
        await self.ws.send_json(
            {"id": cmd_id, "method": method, "params": params or {}}
        )
        resp = await asyncio.wait_for(fut, timeout=timeout)
        if "error" in resp:
            raise RuntimeError(f"CDP {method} failed: {resp['error']}")
        return resp.get("result") or {}

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except BaseException:
                pass
            self._reader_task = None
        await self.ws.close()


class CDPPage:
    """High-level helper wrapping a single isolated Chrome target/page."""

    def __init__(
        self,
        cdp_port: int,
        target_id: str,
        ws_url: str,
    ) -> None:
        self.cdp_port = cdp_port
        self.target_id = target_id
        self.cdp = CDPSession(ws_url)

    async def init(self) -> None:
        await self.cdp.connect()
        await self.cdp.call("Page.enable")
        await self.cdp.call("Runtime.enable")
        await self.cdp.call("Log.enable")
        await self.cdp.call("DOM.enable")

    async def close(self) -> None:
        await self.cdp.close()

    async def set_viewport(self, width: int, height: int) -> None:
        await self.cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": width < 600,
            },
        )

    async def navigate(self, url: str) -> None:
        await self.cdp.call("Page.navigate", {"url": url})
        await self.wait_for("document.readyState === 'complete'", timeout=10.0)

    async def eval(self, expression: str, *, await_promise: bool = True) -> Any:
        res = await self.cdp.call(
            "Runtime.evaluate",
            {
                "expression": f"(() => {{ return ({expression}); }})()",
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if "exceptionDetails" in res:
            raise AssertionError(
                f"JS eval exception for {expression!r}: {res['exceptionDetails']}"
            )
        return (res.get("result") or {}).get("value")

    async def exec_fn(self, body: str, *, await_promise: bool = True) -> Any:
        res = await self.cdp.call(
            "Runtime.evaluate",
            {
                "expression": f"(() => {{ {body} }})()",
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if "exceptionDetails" in res:
            raise AssertionError(
                f"JS exec exception: {res['exceptionDetails']}"
            )
        return (res.get("result") or {}).get("value")

    async def wait_for(
        self, predicate_expr: str, timeout: float = 10.0, poll_s: float = 0.05
    ) -> Any:
        deadline = time.monotonic() + timeout
        last_val: Any = None
        while time.monotonic() < deadline:
            last_val = await self.eval(predicate_expr)
            if last_val:
                return last_val
            await asyncio.sleep(poll_s)
        raise TimeoutError(
            f"Timed out waiting for JS condition {predicate_expr!r}; last={last_val!r}"
        )

    async def set_input_and_submit(
        self, input_selector: str, submit_selector: str, value: str
    ) -> None:
        ok = await self.exec_fn(
            f"""
            const inp = document.querySelector({json.dumps(input_selector)});
            const btn = document.querySelector({json.dumps(submit_selector)});
            if (!inp || !btn) return false;
            inp.focus();
            inp.value = {json.dumps(value)};
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
            inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
            btn.click();
            return true;
            """
        )
        if not ok:
            raise AssertionError(
                f"Missing elements for input={input_selector!r}, submit={submit_selector!r}"
            )

    async def screenshot(self, path: Path) -> None:
        res = await self.cdp.call(
            "Page.captureScreenshot",
            {"format": "png", "fromSurface": True},
        )
        data = base64.b64decode(res["data"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def assert_no_errors(self, testcase: unittest.TestCase, label: str) -> None:
        testcase.assertEqual(
            self.cdp.exceptions,
            [],
            f"[{label}] Unexpected Runtime.exceptionThrown: {self.cdp.exceptions}",
        )
        testcase.assertEqual(
            self.cdp.console_errors,
            [],
            f"[{label}] Unexpected console.error: {self.cdp.console_errors}",
        )
        testcase.assertEqual(
            self.cdp.log_errors,
            [],
            f"[{label}] Unexpected error log entries: {self.cdp.log_errors}",
        )
        testcase.assertEqual(
            self.cdp.dialogs,
            [],
            f"[{label}] Unexpected JS dialog(s) opened: {self.cdp.dialogs}",
        )


class HeadlessChrome:
    """Manages an isolated headless Chrome instance for browser verification."""

    def __init__(self, binary_path: str) -> None:
        self.binary_path = binary_path
        self.user_data_dir = tempfile.TemporaryDirectory(
            prefix="uno_chrome_", ignore_cleanup_errors=True
        )
        self.proc: subprocess.Popen[str] | None = None
        self.port: int = 0
        self.browser_ws_url: str = ""
        self.browser_cdp: CDPSession | None = None
        self.context_ids: list[str] = []
        self.pages: list[CDPPage] = []

    async def start(self) -> None:
        cmd = [
            self.binary_path,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--remote-debugging-port=0",
            f"--user-data-dir={self.user_data_dir.name}",
            "--window-size=1280,800",
            "about:blank",
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        active_port_file = Path(self.user_data_dir.name) / "DevToolsActivePort"
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read() if self.proc.stdout else ""
                raise RuntimeError(f"Chrome exited early ({self.proc.returncode}): {out}")
            if active_port_file.exists():
                lines = active_port_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2 and lines[0].strip().isdigit():
                    self.port = int(lines[0].strip())
                    break
            await asyncio.sleep(0.05)

        if not self.port:
            raise TimeoutError("Timed out waiting for Chrome DevToolsActivePort")

        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/json/version", timeout=5.0
        ) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        self.browser_ws_url = info["webSocketDebuggerUrl"]
        self.browser_cdp = CDPSession(self.browser_ws_url)
        await self.browser_cdp.connect()

    async def new_isolated_page(self) -> CDPPage:
        assert self.browser_cdp is not None
        ctx = await self.browser_cdp.call("Target.createBrowserContext", {})
        ctx_id = ctx["browserContextId"]
        self.context_ids.append(ctx_id)

        tgt = await self.browser_cdp.call(
            "Target.createTarget",
            {"url": "about:blank", "browserContextId": ctx_id},
        )
        target_id = tgt["targetId"]

        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/json/list", timeout=5.0
        ) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        match = next(t for t in targets if t["id"] == target_id)
        page = CDPPage(self.port, target_id, match["webSocketDebuggerUrl"])
        await page.init()
        self.pages.append(page)
        return page

    async def close(self) -> None:
        for page in self.pages:
            await page.close()
        self.pages.clear()

        if self.browser_cdp is not None:
            for ctx_id in self.context_ids:
                try:
                    await self.browser_cdp.call(
                        "Target.disposeBrowserContext",
                        {"browserContextId": ctx_id},
                    )
                except Exception:
                    pass
            try:
                await self.browser_cdp.call("Browser.close", {}, timeout=1.0)
            except Exception:
                pass
            await self.browser_cdp.close()
            self.browser_cdp = None

        if self.proc is not None:
            pgid: int | None = None
            try:
                pgid = os.getpgid(self.proc.pid)
            except OSError:
                pgid = None

            if self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    try:
                        if pgid is not None:
                            os.killpg(pgid, signal.SIGTERM)
                        else:
                            self.proc.terminate()
                    except OSError:
                        pass
                    try:
                        self.proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        try:
                            if pgid is not None:
                                os.killpg(pgid, signal.SIGKILL)
                            else:
                                self.proc.kill()
                        except OSError:
                            pass
                        self.proc.wait(timeout=2.0)

            if pgid is not None:
                # Reap any lingering Chrome helper processes in the session group
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass

            if self.proc.stdout is not None:
                self.proc.stdout.close()
            self.proc = None

        for _ in range(10):
            shutil.rmtree(self.user_data_dir.name, ignore_errors=True)
            if not os.path.exists(self.user_data_dir.name):
                break
            await asyncio.sleep(0.05)
        self.user_data_dir.cleanup()


def _rects_overlap(a: dict[str, float], b: dict[str, float], tol: float = 1.0) -> bool:
    return not (
        a["right"] <= b["left"] + tol
        or b["right"] <= a["left"] + tol
        or a["bottom"] <= b["top"] + tol
        or b["bottom"] <= a["top"] + tol
    )


CHROME_BINARY = _find_chrome_binary()


@unittest.skipUnless(CHROME_BINARY, "Headless Chrome binary not found on system")
class TestBrowserShowcase(unittest.IsolatedAsyncioTestCase):
    server: LiveUnoServer
    chrome: HeadlessChrome
    _temp_shot_dir: tempfile.TemporaryDirectory[str] | None
    shot_dir: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = LiveUnoServer()
        cls.server.start()
        env_dir = os.environ.get("UNO_SHOWCASE_SCREENSHOT_DIR")
        if env_dir:
            cls._temp_shot_dir = None
            cls.shot_dir = Path(env_dir)
            cls.shot_dir.mkdir(parents=True, exist_ok=True)
        else:
            cls._temp_shot_dir = tempfile.TemporaryDirectory(prefix="uno_shots_")
            cls.shot_dir = Path(cls._temp_shot_dir.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        if cls._temp_shot_dir is not None:
            cls._temp_shot_dir.cleanup()

    async def asyncSetUp(self) -> None:
        assert CHROME_BINARY is not None
        self.chrome = HeadlessChrome(CHROME_BINARY)
        await self.chrome.start()

    async def asyncTearDown(self) -> None:
        await self.chrome.close()

    async def _install_anim_observer(self, page: CDPPage) -> None:
        await page.exec_fn(
            """
            if (window.__unoAnimObserver) {
              window.__unoAnimObserver.disconnect();
            }
            window.__unoObservedAnimClasses = [];
            const recordClasses = (el) => {
              if (!el || !el.classList) return;
              for (const cls of el.classList) {
                if (cls.startsWith('anim-') && !window.__unoObservedAnimClasses.includes(cls)) {
                  window.__unoObservedAnimClasses.push(cls);
                }
              }
            };
            const target = document.getElementById('view-game') || document.body;
            target.querySelectorAll('[class*="anim-"]').forEach(recordClasses);
            const obs = new MutationObserver((mutations) => {
              for (const m of mutations) {
                if (m.type === 'attributes' && m.attributeName === 'class') {
                  recordClasses(m.target);
                } else if (m.type === 'childList') {
                  m.addedNodes.forEach((n) => {
                    if (n.nodeType === 1) {
                      recordClasses(n);
                      n.querySelectorAll && n.querySelectorAll('[class*="anim-"]').forEach(recordClasses);
                    }
                  });
                }
              }
            });
            obs.observe(target, { attributes: true, attributeFilter: ['class'], subtree: true, childList: true });
            window.__unoAnimObserver = obs;
            """
        )

    async def _inspect_layout(
        self, page: CDPPage, selectors: list[str]
    ) -> dict[str, Any]:
        return await page.exec_fn(
            f"""
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            const scrollWidth = document.documentElement.scrollWidth;
            const items = {{}};
            for (const sel of {json.dumps(selectors)}) {{
              const el = document.querySelector(sel);
              if (!el) {{
                items[sel] = null;
                continue;
              }}
              const style = window.getComputedStyle(el);
              const r = el.getBoundingClientRect();
              items[sel] = {{
                left: r.left,
                top: r.top,
                right: r.right,
                bottom: r.bottom,
                width: r.width,
                height: r.height,
                display: style.display,
                visibility: style.visibility,
                opacity: style.opacity
              }};
            }}
            return {{ vw, vh, scrollWidth, items }};
            """
        )

    def _assert_visible_in_viewport(
        self, layout: dict[str, Any], selector: str, label: str
    ) -> dict[str, float]:
        item = layout["items"].get(selector)
        self.assertIsNotNone(item, f"[{label}] Missing element {selector}")
        assert item is not None
        self.assertNotEqual(item["display"], "none", f"[{label}] {selector} display:none")
        self.assertNotEqual(item["visibility"], "hidden", f"[{label}] {selector} hidden")
        self.assertGreater(float(item["opacity"]), 0.0, f"[{label}] {selector} opacity 0")
        self.assertGreater(item["width"], 0.0, f"[{label}] {selector} width<=0")
        self.assertGreater(item["height"], 0.0, f"[{label}] {selector} height<=0")
        self.assertGreaterEqual(
            item["left"], -0.5, f"[{label}] {selector} clipped left: {item}"
        )
        self.assertLessEqual(
            item["right"],
            layout["vw"] + 0.5,
            f"[{label}] {selector} clipped right (vw={layout['vw']}): {item}",
        )
        return item

    async def _assert_lobby_layout(self, page: CDPPage, width: int, height: int, label: str) -> None:
        await page.set_viewport(width, height)
        await asyncio.sleep(0.1)
        selectors = [
            "#lobby-room-code",
            "#lobby-players-list",
            "#btn-lobby-leave",
            "#lobby-chat-panel",
            "#lobby-chat-panel input[type='text']",
            "#lobby-chat-panel button[type='submit']",
        ]
        layout = await self._inspect_layout(page, selectors)
        self.assertLessEqual(
            layout["scrollWidth"],
            layout["vw"],
            f"[{label}] Horizontal overflow: scrollWidth={layout['scrollWidth']} > vw={layout['vw']}",
        )
        rects = {sel: self._assert_visible_in_viewport(layout, sel, label) for sel in selectors}
        self.assertFalse(
            _rects_overlap(rects["#lobby-chat-panel"], rects["#btn-lobby-leave"]),
            f"[{label}] Lobby chat panel overlaps Leave button",
        )
        self.assertFalse(
            _rects_overlap(
                rects["#lobby-chat-panel input[type='text']"],
                rects["#lobby-chat-panel button[type='submit']"],
            ),
            f"[{label}] Lobby chat input overlaps Send button",
        )

    async def _assert_game_layout(self, page: CDPPage, width: int, height: int, label: str) -> None:
        await page.set_viewport(width, height)
        await asyncio.sleep(0.1)
        selectors = [
            "#btn-game-leave",
            "#opponents-strip",
            "#btn-draw-pile",
            "#discard-pile-card",
            "#turn-status-banner",
            "#btn-call-uno",
            "#hand-cards",
            "#hand-cards .uno-card",
            "#game-chat-panel",
            "#game-chat-panel input[type='text']",
            "#game-chat-panel button[type='submit']",
        ]
        layout = await self._inspect_layout(page, selectors)
        self.assertLessEqual(
            layout["scrollWidth"],
            layout["vw"],
            f"[{label}] Horizontal overflow: scrollWidth={layout['scrollWidth']} > vw={layout['vw']}",
        )
        rects = {sel: self._assert_visible_in_viewport(layout, sel, label) for sel in selectors}
        non_overlap_pairs = [
            ("#btn-draw-pile", "#discard-pile-card"),
            ("#btn-draw-pile", "#turn-status-banner"),
            ("#discard-pile-card", "#turn-status-banner"),
            ("#hand-cards", "#game-chat-panel"),
            ("#btn-call-uno", "#hand-cards"),
            ("#btn-game-leave", "#game-chat-panel"),
            (
                "#game-chat-panel input[type='text']",
                "#game-chat-panel button[type='submit']",
            ),
        ]
        for a_sel, b_sel in non_overlap_pairs:
            self.assertFalse(
                _rects_overlap(rects[a_sel], rects[b_sel]),
                f"[{label}] Overlap between {a_sel} {rects[a_sel]} and {b_sel} {rects[b_sel]}",
            )

    async def test_showcase_animations_chat_and_responsive_layouts(self) -> None:
        page_a = await self.chrome.new_isolated_page()
        page_b = await self.chrome.new_isolated_page()
        page_c = await self.chrome.new_isolated_page()

        for page in (page_a, page_b, page_c):
            await page.set_viewport(1280, 800)
            await page.navigate(self.server.base_url + "/")
            await page.wait_for(
                "document.getElementById('landing-ws-status')?.classList.contains('ws-connected')"
            )

        # 1. Create Room A on Page A, join Room A on Page B, create Room B on Page C
        await page_a.exec_fn(
            """
            document.getElementById('player-name-input').value = 'Alice';
            document.getElementById('btn-create-room').click();
            """
        )
        await page_a.wait_for(
            "!document.getElementById('view-lobby').classList.contains('hidden')"
        )
        room_a = await page_a.eval(
            "document.getElementById('lobby-room-code').textContent.trim()"
        )
        self.assertEqual(len(room_a), 6)

        await page_b.exec_fn(
            f"""
            document.getElementById('player-name-input').value = 'Bob';
            document.getElementById('room-code-input').value = {json.dumps(room_a)};
            document.getElementById('btn-join-room').click();
            """
        )
        await page_b.wait_for(
            "!document.getElementById('view-lobby').classList.contains('hidden')"
        )
        await page_a.wait_for(
            "document.querySelectorAll('#lobby-players-list .player-row').length === 2"
        )

        await page_c.exec_fn(
            """
            document.getElementById('player-name-input').value = 'Carol';
            document.getElementById('btn-create-room').click();
            """
        )
        await page_c.wait_for(
            "!document.getElementById('view-lobby').classList.contains('hidden')"
        )

        # 2. Lobby layout checks (1280x800 & 375x812) + lobby screenshot
        await self._assert_lobby_layout(page_a, 1280, 800, "lobby-desktop")
        await page_a.screenshot(self.shot_dir / "01_lobby_desktop_1280x800.png")
        await self._assert_lobby_layout(page_a, 375, 812, "lobby-mobile")
        await page_a.screenshot(self.shot_dir / "04_lobby_mobile_375x812.png")
        await page_a.set_viewport(1280, 800)

        # 3. Lobby multi-client chat, XSS plain text, blank/oversized bounds, room isolation
        xss_lobby = "<script>alert(1)</script> <img src=x onerror=alert(1)>"
        await page_a.set_input_and_submit(
            "#lobby-chat-panel input[type='text']",
            "#lobby-chat-panel button[type='submit']",
            xss_lobby,
        )
        await page_b.wait_for(
            f"document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent.includes({json.dumps(xss_lobby)})"
        )
        alice_lobby_log = await page_a.eval(
            "document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent"
        )
        bob_lobby_log = await page_b.eval(
            "document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent"
        )
        self.assertIn("Alice", alice_lobby_log)
        self.assertIn("Alice", bob_lobby_log)
        self.assertIn(xss_lobby, bob_lobby_log)
        # Verify literal text, no injected <script> or <img> elements inside chat log
        injected_count = await page_b.eval(
            "document.querySelectorAll('#lobby-chat-panel [role=\"log\"] script, #lobby-chat-panel [role=\"log\"] img').length"
        )
        self.assertEqual(injected_count, 0)

        # Room B must NOT receive Room A's chat
        carol_lobby_log = await page_c.eval(
            "document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent"
        )
        self.assertNotIn(xss_lobby, carol_lobby_log)

        # Blank & oversized input handling on UI
        await page_a.set_input_and_submit(
            "#lobby-chat-panel input[type='text']",
            "#lobby-chat-panel button[type='submit']",
            "   \t  ",
        )
        await page_a.set_input_and_submit(
            "#lobby-chat-panel input[type='text']",
            "#lobby-chat-panel button[type='submit']",
            "X" * 260,
        )
        await asyncio.sleep(0.15)
        self.assertNotIn("X" * 260, await page_b.eval(
            "document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent"
        ))

        # 4. Install animation observers, start game, and verify DEAL animation
        await self._install_anim_observer(page_a)
        await self._install_anim_observer(page_b)

        await page_a.exec_fn("document.getElementById('btn-start-game').click();")
        await page_a.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )
        await page_b.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )

        # If initial card was Wild, pick starting color on whichever player is prompted
        for p in (page_a, page_b):
            wild_open = await p.eval(
                "!document.getElementById('modal-wild').classList.contains('hidden')"
            )
            if wild_open:
                await p.exec_fn(
                    "document.querySelector('#modal-wild .wild-choice-btn[data-color=\"red\"]').click();"
                )
                await p.wait_for(
                    "document.getElementById('modal-wild').classList.contains('hidden')"
                )

        for label, p in (("Alice", page_a), ("Bob", page_b)):
            deal_count = await p.eval(
                "Number(document.getElementById('view-game').dataset.animDealCount || 0)"
            )
            self.assertGreaterEqual(
                deal_count, 1, f"[{label}] Expected data-anim-deal-count >= 1"
            )
            observed = await p.eval("window.__unoObservedAnimClasses || []")
            self.assertTrue(
                any(c in observed for c in ("anim-deal", "anim-card-deal")),
                f"[{label}] Expected deal animation class, observed={observed}",
            )

        # 5. Active-game layout checks (1280x800 & 375x812) + screenshots
        await self._assert_game_layout(page_a, 1280, 800, "game-desktop")
        await page_a.screenshot(self.shot_dir / "02_game_desktop_1280x800.png")
        await self._assert_game_layout(page_a, 375, 812, "game-mobile")
        await page_a.screenshot(self.shot_dir / "03_game_mobile_375x812.png")
        await page_a.set_viewport(1280, 800)

        # 6. Active-game DRAW animation verification
        a_can_draw = await page_a.eval(
            "!document.getElementById('btn-draw-pile').disabled"
        )
        active_p, other_p = (page_a, page_b) if a_can_draw else (page_b, page_a)
        active_draw_before = await active_p.eval(
            "Number(document.getElementById('view-game').dataset.animDrawCount || 0)"
        )
        other_draw_before = await other_p.eval(
            "Number(document.getElementById('view-game').dataset.animDrawCount || 0)"
        )
        await self._install_anim_observer(active_p)
        await self._install_anim_observer(other_p)

        await active_p.exec_fn("document.getElementById('btn-draw-pile').click();")
        await active_p.wait_for(
            f"Number(document.getElementById('view-game').dataset.animDrawCount || 0) > {active_draw_before}"
        )
        await other_p.wait_for(
            f"Number(document.getElementById('view-game').dataset.animDrawCount || 0) > {other_draw_before}"
        )
        active_obs = await active_p.eval("window.__unoObservedAnimClasses || []")
        other_obs = await other_p.eval("window.__unoObservedAnimClasses || []")
        self.assertTrue(
            any(c in active_obs for c in ("anim-draw-pile", "anim-card-draw")),
            f"Active drawer missing draw anim class, observed={active_obs}",
        )
        self.assertTrue(
            any(c in other_obs for c in ("anim-draw-pile", "anim-opp-draw")),
            f"Opponent missing draw anim class, observed={other_obs}",
        )

        # 7. Active-game PLAY animation verification
        play_count_a = await page_a.eval(
            "Number(document.getElementById('view-game').dataset.animPlayCount || 0)"
        )
        play_count_b = await page_b.eval(
            "Number(document.getElementById('view-game').dataset.animPlayCount || 0)"
        )
        await self._install_anim_observer(page_a)
        await self._install_anim_observer(page_b)

        # If active_p just drew a playable card, play it via #btn-play-drawn or from hand
        played = False
        for _ in range(12):
            for p in (page_a, page_b):
                can_play_drawn = await p.eval(
                    "!document.getElementById('drawn-decision-controls').classList.contains('hidden')"
                )
                if can_play_drawn:
                    await p.exec_fn("document.getElementById('btn-play-drawn').click();")
                    await asyncio.sleep(0.05)
                    if await p.eval("!document.getElementById('modal-wild').classList.contains('hidden')"):
                        await p.exec_fn(
                            "document.querySelector('#modal-wild .wild-choice-btn[data-color=\"blue\"]').click();"
                        )
                    played = True
                    break
                has_playable = await p.eval(
                    "Boolean(document.querySelector('#hand-cards .uno-card.is-playable'))"
                )
                if has_playable:
                    await p.exec_fn(
                        "document.querySelector('#hand-cards .uno-card.is-playable').click();"
                    )
                    await asyncio.sleep(0.05)
                    if await p.eval("!document.getElementById('modal-wild').classList.contains('hidden')"):
                        await p.exec_fn(
                            "document.querySelector('#modal-wild .wild-choice-btn[data-color=\"blue\"]').click();"
                        )
                    played = True
                    break
                can_draw = await p.eval("!document.getElementById('btn-draw-pile').disabled")
                if can_draw:
                    await p.exec_fn("document.getElementById('btn-draw-pile').click();")
                    await asyncio.sleep(0.15)
            if played:
                break

        self.assertTrue(played, "Unable to execute a card play during showcase test")
        await page_a.wait_for(
            f"Number(document.getElementById('view-game').dataset.animPlayCount || 0) > {play_count_a}"
        )
        await page_b.wait_for(
            f"Number(document.getElementById('view-game').dataset.animPlayCount || 0) > {play_count_b}"
        )
        for label, p in (("Alice", page_a), ("Bob", page_b)):
            obs_play = await p.eval("window.__unoObservedAnimClasses || []")
            self.assertTrue(
                any(c in obs_play for c in ("anim-discard-land", "anim-card-land")),
                f"[{label}] Expected play animation class, observed={obs_play}",
            )

        # 8. Active-game room chat (off-turn + XSS + room isolation + no spurious anim retrigger)
        deal_before_chat = await page_a.eval(
            "Number(document.getElementById('view-game').dataset.animDealCount || 0)"
        )
        draw_before_chat = await page_a.eval(
            "Number(document.getElementById('view-game').dataset.animDrawCount || 0)"
        )
        play_before_chat = await page_a.eval(
            "Number(document.getElementById('view-game').dataset.animPlayCount || 0)"
        )

        game_msg = "Mid-game chat <script>alert(2)</script>"
        await page_b.set_input_and_submit(
            "#game-chat-panel input[type='text']",
            "#game-chat-panel button[type='submit']",
            game_msg,
        )
        await page_a.wait_for(
            f"document.querySelector('#game-chat-panel [role=\"log\"]').textContent.includes({json.dumps(game_msg)})"
        )
        alice_game_log = await page_a.eval(
            "document.querySelector('#game-chat-panel [role=\"log\"]').textContent"
        )
        self.assertIn("Bob", alice_game_log)
        self.assertIn(game_msg, alice_game_log)

        # Verify chat broadcast did NOT re-trigger animations
        self.assertEqual(
            await page_a.eval("Number(document.getElementById('view-game').dataset.animDealCount || 0)"),
            deal_before_chat,
        )
        self.assertEqual(
            await page_a.eval("Number(document.getElementById('view-game').dataset.animDrawCount || 0)"),
            draw_before_chat,
        )
        self.assertEqual(
            await page_a.eval("Number(document.getElementById('view-game').dataset.animPlayCount || 0)"),
            play_before_chat,
        )

        # Room B (Carol) still has zero Room A messages
        carol_lobby_log_after = await page_c.eval(
            "document.querySelector('#lobby-chat-panel [role=\"log\"]').textContent"
        )
        self.assertNotIn(game_msg, carol_lobby_log_after)

        # 9. Zero JS/console/dialog errors across all 3 pages
        page_a.assert_no_errors(self, "Alice")
        page_b.assert_no_errors(self, "Bob")
        page_c.assert_no_errors(self, "Carol")


if __name__ == "__main__":
    unittest.main()
