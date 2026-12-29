from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _reserve_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_request(
    base_url: str,
    method: str,
    path: str,
    body: bytes | dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    url = f"{base_url}{path}"
    req_headers = dict(headers or {})
    data: bytes | None = None
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()
        finally:
            exc.close()


class LiveUnoServer:
    """Manages a live `python3 -m uno_game` server on 127.0.0.1:<ephemeral>."""

    def __init__(self) -> None:
        self.host = "127.0.0.1"
        self.port = 0
        self.proc: subprocess.Popen[str] | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        last_err = ""
        for _ in range(3):
            port = _reserve_ephemeral_port()
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    "-m",
                    "uno_game",
                    "--host",
                    self.host,
                    "--port",
                    str(port),
                ],
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            deadline = time.monotonic() + 5.0
            healthy = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    status, _, raw = http_request(
                        f"http://{self.host}:{port}", "GET", "/api/health"
                    )
                    if status == 200 and json.loads(raw.decode("utf-8")).get("status") == "ok":
                        healthy = True
                        break
                except Exception:
                    pass
                time.sleep(0.05)

            if healthy:
                self.port = port
                self.proc = proc
                return

            output = ""
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            if proc.stdout is not None:
                output = proc.stdout.read()
                proc.stdout.close()
            last_err = f"exit={proc.returncode}, output={output!r}"

        raise RuntimeError(f"Failed to start uno_game server: {last_err}")

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        self.proc = None


class AsyncWSClient:
    """Pure-stdlib RFC 6455 async WebSocket client for black-box testing."""

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.history: list[dict[str, Any]] = []
        self.received_pings: list[bytes] = []
        self.received_pongs: list[bytes] = []
        self.close_code: int | None = None

    async def connect(
        self, path: str = "/ws", extra_headers: dict[str, str] | None = None
    ) -> None:
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {self.host}:{self.port}",
            "Upgrade: websocket",
            "Connection: keep-alive, Upgrade",
            f"Sec-WebSocket-Key: {ws_key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in (extra_headers or {}).items():
            lines.append(f"{k}: {v}")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        self.writer.write(req)
        await self.writer.drain()

        raw_header = await asyncio.wait_for(
            self.reader.readuntil(b"\r\n\r\n"), timeout=5.0
        )
        header_lines = raw_header.decode("iso-8859-1").split("\r\n")
        status_line = header_lines[0]
        if "101" not in status_line:
            raise AssertionError(f"Expected 101 Switching Protocols, got {status_line!r}")

        resp_headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip().lower()] = v.strip()

        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if resp_headers.get("sec-websocket-accept") != expected_accept:
            raise AssertionError(
                f"Invalid Sec-WebSocket-Accept: {resp_headers.get('sec-websocket-accept')!r}"
            )

    async def send_frame(
        self,
        opcode: int,
        payload: bytes,
        *,
        fin: bool = True,
        masked: bool = True,
    ) -> None:
        assert self.writer is not None
        b1 = (0x80 if fin else 0x00) | (opcode & 0x0F)
        mask_bit = 0x80 if masked else 0x00
        length = len(payload)
        if length < 126:
            header = bytes([b1, mask_bit | length])
        elif length <= 65535:
            header = struct.pack("!BBH", b1, mask_bit | 126, length)
        else:
            header = struct.pack("!BBQ", b1, mask_bit | 127, length)

        if masked:
            mask_key = os.urandom(4)
            masked_payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            self.writer.write(header + mask_key + masked_payload)
        else:
            self.writer.write(header + payload)
        await self.writer.drain()

    async def send_bytes(self, data: bytes) -> None:
        await self.send_frame(0x1, data, fin=True, masked=True)

    async def send_text(self, text: str) -> None:
        await self.send_bytes(text.encode("utf-8"))

    async def send_json(self, obj: Any) -> None:
        await self.send_text(json.dumps(obj))

    async def _recv_raw_frame(self, timeout: float = 5.0) -> tuple[bool, int, bytes]:
        assert self.reader is not None
        hdr = await asyncio.wait_for(self.reader.readexactly(2), timeout=timeout)
        b1, b2 = hdr[0], hdr[1]
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack(
                "!H", await asyncio.wait_for(self.reader.readexactly(2), timeout=timeout)
            )
        elif length == 127:
            (length,) = struct.unpack(
                "!Q", await asyncio.wait_for(self.reader.readexactly(8), timeout=timeout)
            )
        mask_key = b""
        if masked:
            mask_key = await asyncio.wait_for(self.reader.readexactly(4), timeout=timeout)
        payload = await asyncio.wait_for(self.reader.readexactly(length), timeout=timeout)
        if masked:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    async def recv_message(self, timeout: float = 5.0) -> tuple[str, Any]:
        fragments: list[bytes] = []
        assembling_opcode: int | None = None
        deadline = time.monotonic() + timeout

        while True:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                fin, opcode, payload = await self._recv_raw_frame(timeout=remaining)
            except asyncio.IncompleteReadError:
                return ("close", self.close_code)

            if opcode == 0x8:  # Close
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else None
                self.close_code = code
                return ("close", code)
            if opcode == 0x9:  # Ping
                self.received_pings.append(payload)
                await self.send_frame(0xA, payload, fin=True, masked=True)
                continue
            if opcode == 0xA:  # Pong
                self.received_pongs.append(payload)
                continue

            if opcode in (0x1, 0x2):
                assembling_opcode = opcode
                fragments = [payload]
                if fin:
                    break
            elif opcode == 0x0:
                if assembling_opcode is None:
                    raise AssertionError("Unexpected continuation frame")
                fragments.append(payload)
                if fin:
                    break
            else:
                raise AssertionError(f"Unsupported opcode {opcode:#x}")

        data = b"".join(fragments)
        if assembling_opcode == 0x1:
            text = data.decode("utf-8")
            parsed = json.loads(text)
            self.history.append(parsed)
            return ("json", parsed)
        return ("binary", data)

    async def recv_json(self, timeout: float = 5.0) -> dict[str, Any]:
        kind, payload = await self.recv_message(timeout=timeout)
        if kind == "close":
            raise AssertionError(f"WebSocket closed unexpectedly with code {payload}")
        if kind != "json" or not isinstance(payload, dict):
            raise AssertionError(f"Expected JSON dict message, got {kind}: {payload!r}")
        return payload

    async def recv_until(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for matching message; history={self.history[-5:]}"
                )
            msg = await self.recv_json(timeout=remaining)
            if predicate(msg):
                return msg

    async def recv_close(self, timeout: float = 5.0) -> int | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            kind, payload = await self.recv_message(timeout=remaining)
            if kind == "close":
                return payload
        raise TimeoutError("Timed out waiting for WebSocket close frame")

    async def close(self) -> None:
        if self.writer is not None:
            try:
                await self.send_frame(0x8, struct.pack("!H", 1000), fin=True, masked=True)
            except Exception:
                pass
            try:
                self.writer.close()
                await self.writer.wait_closed()
            except Exception:
                pass
            self.writer = None
            self.reader = None


def _collect_all_strings_and_keys(obj: Any) -> tuple[set[str], set[str]]:
    keys: set[str] = set()
    values: set[str] = set()
    if isinstance(obj, str):
        values.add(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            ck, cv = _collect_all_strings_and_keys(v)
            keys.update(ck)
            values.update(cv)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            ck, cv = _collect_all_strings_and_keys(item)
            keys.update(ck)
            values.update(cv)
    return keys, values


def assert_payload_private(
    testcase: unittest.TestCase,
    state: dict[str, Any],
    viewer_id: str,
    known_hands_by_id: dict[str, set[str]],
    secret_tokens: set[str],
) -> None:
    testcase.assertEqual(state["you"]["id"], viewer_id)
    keys, values = _collect_all_strings_and_keys(state)
    testcase.assertNotIn("player_token", keys)
    leaked_tokens = values & secret_tokens
    testcase.assertEqual(leaked_tokens, set(), f"Secret token leaked: {leaked_tokens}")

    for p in state["players"]:
        testcase.assertNotIn("hand", p)
        testcase.assertNotIn("playable_card_ids", p)
        testcase.assertNotIn("drawn_card_id", p)
        if p["id"] in known_hands_by_id:
            testcase.assertEqual(p["card_count"], len(known_hands_by_id[p["id"]]))

    if state.get("status") == "playing" and viewer_id != state.get("current_turn_player_id"):
        testcase.assertEqual(state["you"]["playable_card_ids"], [])
        testcase.assertIsNone(state["you"]["drawn_card_id"])

    for other_id, other_cards in known_hands_by_id.items():
        if other_id != viewer_id:
            leaked_cards = values & other_cards
            testcase.assertEqual(
                leaked_cards,
                set(),
                f"Viewer {viewer_id} received opponent {other_id} card IDs: {leaked_cards}",
            )


class TestMultiplayerProtocol(unittest.IsolatedAsyncioTestCase):
    server: LiveUnoServer

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = LiveUnoServer()
        cls.server.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()

    async def asyncSetUp(self) -> None:
        self._clients: list[AsyncWSClient] = []

    async def asyncTearDown(self) -> None:
        for client in self._clients:
            await client.close()

    async def _new_ws(self, path: str = "/ws") -> AsyncWSClient:
        client = AsyncWSClient(self.server.host, self.server.port)
        await client.connect(path=path)
        self._clients.append(client)
        return client

    async def _create_room_ws(
        self, name: str
    ) -> tuple[AsyncWSClient, dict[str, Any], dict[str, Any]]:
        ws = await self._new_ws()
        await ws.send_json({"type": "create_room", "player_name": name})
        welcome = await ws.recv_until(lambda m: m.get("type") == "welcome")
        state_msg = await ws.recv_until(lambda m: m.get("type") == "state")
        return ws, welcome, state_msg["state"]

    async def _join_room_ws(
        self, room_code: str, name: str
    ) -> tuple[AsyncWSClient, dict[str, Any], dict[str, Any]]:
        ws = await self._new_ws()
        await ws.send_json(
            {"type": "join_room", "room_code": room_code, "player_name": name}
        )
        welcome = await ws.recv_until(lambda m: m.get("type") == "welcome")
        state_msg = await ws.recv_until(lambda m: m.get("type") == "state")
        return ws, welcome, state_msg["state"]

    async def test_lobby_validations_room_full_and_game_in_progress(self) -> None:
        ws_host, w_host, st_host = await self._create_room_ws("Alice")
        code = w_host["room_code"]
        self.assertEqual(len(code), 6)
        self.assertTrue(st_host["you"]["is_host"])
        self.assertEqual(st_host["status"], "lobby")

        # Host cannot start with < 2 players
        await ws_host.send_json({"type": "start_game"})
        err = await ws_host.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err["code"], "GAME_RULE_ERROR")

        # Duplicate name (case-insensitive) & invalid names
        ws_dup = await self._new_ws()
        await ws_dup.send_json(
            {"type": "join_room", "room_code": f"  {code.lower()}  ", "player_name": "alice"}
        )
        err_dup = await ws_dup.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_dup["code"], "GAME_RULE_ERROR")

        await ws_dup.send_json(
            {"type": "join_room", "room_code": code, "player_name": "   "}
        )
        err_empty = await ws_dup.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_empty["code"], "GAME_RULE_ERROR")

        await ws_dup.send_json(
            {"type": "join_room", "room_code": code, "player_name": "X" * 25}
        )
        err_long = await ws_dup.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_long["code"], "GAME_RULE_ERROR")

        # Unknown room
        await ws_dup.send_json(
            {"type": "join_room", "room_code": "ZZZZZZ", "player_name": "Bob"}
        )
        err_room = await ws_dup.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_room["code"], "ROOM_NOT_FOUND")

        # Fill room to 10 players (using normalized lowercase room code on join)
        guests: list[AsyncWSClient] = []
        for idx in range(2, 11):
            ws_g, _, st_g = await self._join_room_ws(code.lower(), f"Player{idx}")
            self.assertFalse(st_g["you"]["is_host"])
            guests.append(ws_g)

        # 11th player rejected with ROOM_FULL
        ws_extra = await self._new_ws()
        await ws_extra.send_json(
            {"type": "join_room", "room_code": code, "player_name": "Player11"}
        )
        err_full = await ws_extra.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_full["code"], "ROOM_FULL")

        # Non-host cannot start game
        await guests[0].send_json({"type": "start_game"})
        err_unauth = await guests[0].recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_unauth["code"], "UNAUTHORIZED")

        # Host starts game
        await ws_host.send_json({"type": "start_game"})
        st_playing = await ws_host.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
        )
        self.assertEqual(len(st_playing["state"]["players"]), 10)

        # Joining while playing fails (test on a smaller room too so ROOM_FULL doesn't mask it)
        ws_h2, w_h2, _ = await self._create_room_ws("Host2")
        ws_g2, _, _ = await self._join_room_ws(w_h2["room_code"], "Guest2")
        await ws_h2.send_json({"type": "start_game"})
        await ws_g2.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
        )
        ws_late = await self._new_ws()
        await ws_late.send_json(
            {"type": "join_room", "room_code": w_h2["room_code"], "player_name": "Late"}
        )
        err_prog = await ws_late.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_prog["code"], "GAME_IN_PROGRESS")

    async def test_turn_sync_and_strict_payload_privacy(self) -> None:
        ws_a, w_a, _ = await self._create_room_ws("Alice")
        code = w_a["room_code"]
        ws_b, w_b, _ = await self._join_room_ws(code, "Bob")
        ws_c, w_c, _ = await self._join_room_ws(code, "Charlie")

        clients = {
            w_a["player_id"]: (ws_a, w_a["player_token"]),
            w_b["player_id"]: (ws_b, w_b["player_token"]),
            w_c["player_id"]: (ws_c, w_c["player_token"]),
        }
        secret_tokens = {w_a["player_token"], w_b["player_token"], w_c["player_token"]}

        await ws_a.send_json({"type": "start_game"})

        latest_states: dict[str, dict[str, Any]] = {}
        known_hands: dict[str, set[str]] = {}
        for pid, (ws, _) in clients.items():
            msg = await ws.recv_until(
                lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
            )
            latest_states[pid] = msg["state"]
            known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}

        def verify_all_views_and_rest() -> None:
            shared_keys = (
                "top_card",
                "active_color",
                "current_turn_player_id",
                "turn_phase",
                "direction",
                "draw_pile_count",
                "discard_pile_count",
            )
            ref = next(iter(latest_states.values()))
            for pid, st in latest_states.items():
                assert_payload_private(self, st, pid, known_hands, secret_tokens)
                for sk in shared_keys:
                    self.assertEqual(st[sk], ref[sk])
                _, token = clients[pid]
                status_code, _, raw = http_request(
                    self.server.base_url,
                    "GET",
                    f"/api/rooms/{code}/state",
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(status_code, 200)
                rest_state = json.loads(raw.decode("utf-8"))["state"]
                assert_payload_private(self, rest_state, pid, known_hands, secret_tokens)

        verify_all_views_and_rest()

        # Handle choose_initial_color if initial top card is wild
        ref_state = next(iter(latest_states.values()))
        if ref_state["turn_phase"] == "choose_initial_color":
            cur_pid = ref_state["current_turn_player_id"]
            cur_ws, _ = clients[cur_pid]
            await cur_ws.send_json({"type": "choose_initial_color", "color": "red"})
            for pid, (ws, _) in clients.items():
                msg = await ws.recv_until(
                    lambda m: m.get("type") == "state"
                    and m["state"]["turn_phase"] == "play"
                )
                latest_states[pid] = msg["state"]
                known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}
            verify_all_views_and_rest()

        # Out-of-turn player rejected cleanly
        cur_pid = next(iter(latest_states.values()))["current_turn_player_id"]
        other_pid = next(pid for pid in clients if pid != cur_pid)
        other_ws, _ = clients[other_pid]
        await other_ws.send_json({"type": "draw_card"})
        err_turn = await other_ws.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_turn["code"], "GAME_RULE_ERROR")

        # Execute 4 synchronized turns across clients
        for _ in range(4):
            cur_pid = next(iter(latest_states.values()))["current_turn_player_id"]
            cur_ws, _ = clients[cur_pid]
            cur_state = latest_states[cur_pid]
            prev_discard = cur_state["discard_pile_count"]
            prev_draw = cur_state["draw_pile_count"]
            prev_phase = cur_state["turn_phase"]
            prev_hand_len = len(cur_state["you"]["hand"])

            playable_ids = cur_state["you"]["playable_card_ids"]
            if playable_ids:
                card_id = playable_ids[0]
                card = next(c for c in cur_state["you"]["hand"] if c["id"] == card_id)
                chosen = "blue" if card["color"] == "wild" else None
                await cur_ws.send_json(
                    {"type": "play_card", "card_id": card_id, "chosen_color": chosen}
                )
            else:
                await cur_ws.send_json({"type": "draw_card"})

            for pid, (ws, _) in clients.items():
                msg = await ws.recv_until(
                    lambda m: m.get("type") == "state"
                    and (
                        m["state"]["discard_pile_count"],
                        m["state"]["draw_pile_count"],
                        m["state"]["current_turn_player_id"],
                        m["state"]["turn_phase"],
                    )
                    != (prev_discard, prev_draw, cur_pid, prev_phase)
                )
                latest_states[pid] = msg["state"]
                known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}

            verify_all_views_and_rest()
            if latest_states[cur_pid]["turn_phase"] == "drawn_card_decision":
                self.assertEqual(len(latest_states[cur_pid]["you"]["hand"]), prev_hand_len + 1)
                await cur_ws.send_json({"type": "pass_turn"})
                for pid, (ws, _) in clients.items():
                    msg = await ws.recv_until(
                        lambda m: m.get("type") == "state"
                        and m["state"]["turn_phase"] == "play"
                    )
                    latest_states[pid] = msg["state"]
                    known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}
                verify_all_views_and_rest()

    async def test_reconnect_and_stale_socket_close_race(self) -> None:
        ws_a, w_a, _ = await self._create_room_ws("Alice")
        code = w_a["room_code"]
        ws_b_old, w_b, _ = await self._join_room_ws(code, "Bob")
        await ws_a.send_json({"type": "start_game"})
        await ws_a.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
        )
        st_b_before = await ws_b_old.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
        )
        b_hand_before = [c["id"] for c in st_b_before["state"]["you"]["hand"]]

        # Unexpected disconnect marks Bob offline
        await ws_b_old.close()
        st_offline = await ws_a.recv_until(
            lambda m: m.get("type") == "state"
            and any(p["id"] == w_b["player_id"] and not p["connected"] for p in m["state"]["players"])
        )
        self.assertTrue(
            any(p["id"] == w_b["player_id"] and not p["connected"] for p in st_offline["state"]["players"])
        )

        # Reconnect restores Bob's hand and marks connected
        ws_b_mid = await self._new_ws()
        await ws_b_mid.send_json(
            {
                "type": "reconnect",
                "room_code": code,
                "player_token": w_b["player_token"],
            }
        )
        w_b_re = await ws_b_mid.recv_until(lambda m: m.get("type") == "welcome")
        self.assertEqual(w_b_re["player_id"], w_b["player_id"])
        st_b_re = await ws_b_mid.recv_until(lambda m: m.get("type") == "state")
        self.assertEqual(
            [c["id"] for c in st_b_re["state"]["you"]["hand"]], b_hand_before
        )
        await ws_a.recv_until(
            lambda m: m.get("type") == "state"
            and any(p["id"] == w_b["player_id"] and p["connected"] for p in m["state"]["players"])
        )

        # Stale socket close race: open new socket and reconnect BEFORE closing ws_b_mid
        ws_b_new = await self._new_ws()
        await ws_b_new.send_json(
            {
                "type": "reconnect",
                "room_code": code,
                "player_token": w_b["player_token"],
            }
        )
        await ws_b_new.recv_until(lambda m: m.get("type") == "welcome")
        await ws_b_new.recv_until(lambda m: m.get("type") == "state")

        # Now close stale ws_b_mid; Bob MUST remain connected=True!
        await ws_b_mid.close()
        await asyncio.sleep(0.15)

        # Verify via REST state and ping/action that Bob is still connected
        status_code, _, raw = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code}/state?token={w_a['player_token']}",
        )
        self.assertEqual(status_code, 200)
        rest_players = json.loads(raw.decode("utf-8"))["state"]["players"]
        bob_entry = next(p for p in rest_players if p["id"] == w_b["player_id"])
        self.assertTrue(bob_entry["connected"])

        await ws_b_new.send_json({"type": "ping"})
        pong = await ws_b_new.recv_until(lambda m: m.get("type") == "pong")
        self.assertEqual(pong["type"], "pong")

    async def test_ws_query_param_attach_and_invalid_attach(self) -> None:
        ws_a, w_a, _ = await self._create_room_ws("Alice")
        code = w_a["room_code"]

        # Valid query-param attach
        ws_re = await self._new_ws(
            path=f"/ws?room_code={code}&token={w_a['player_token']}"
        )
        welcome = await ws_re.recv_until(lambda m: m.get("type") == "welcome")
        self.assertEqual(welcome["player_id"], w_a["player_id"])
        st = await ws_re.recv_until(lambda m: m.get("type") == "state")
        self.assertEqual(st["state"]["room_code"], code)

        # Invalid query-param attach sends error and stays unattached for subsequent create_room
        ws_bad = await self._new_ws(path="/ws?room_code=NOPE99&token=badtoken")
        err = await ws_bad.recv_until(lambda m: m.get("type") == "error")
        self.assertIn(err["code"], {"ROOM_NOT_FOUND", "UNAUTHORIZED"})

        await ws_bad.send_json({"type": "create_room", "player_name": "Recovery"})
        w_rec = await ws_bad.recv_until(lambda m: m.get("type") == "welcome")
        self.assertEqual(len(w_rec["room_code"]), 6)

    async def test_leave_room_lobby_promotion_and_midgame_removal(self) -> None:
        # Lobby host leave promotes next player
        ws_a, w_a, _ = await self._create_room_ws("Alice")
        code = w_a["room_code"]
        ws_b, w_b, _ = await self._join_room_ws(code, "Bob")

        await ws_a.send_json({"type": "leave_room"})
        left = await ws_a.recv_until(lambda m: m.get("type") == "left")
        self.assertEqual(left["type"], "left")
        st_b = await ws_b.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["you"]["is_host"]
        )
        self.assertTrue(st_b["state"]["you"]["is_host"])
        self.assertEqual(len(st_b["state"]["players"]), 1)

        # Mid-game leave in 3-player game keeps match alive, then 2-player leave awards win
        ws_h, w_h, _ = await self._create_room_ws("H")
        c2 = w_h["room_code"]
        ws_p2, _, _ = await self._join_room_ws(c2, "P2")
        ws_p3, _, _ = await self._join_room_ws(c2, "P3")
        await ws_h.send_json({"type": "start_game"})
        st_h_start = await ws_h.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
        )
        draw_before = st_h_start["state"]["draw_pile_count"]

        await ws_p2.send_json({"type": "leave_room"})
        await ws_p2.recv_until(lambda m: m.get("type") == "left")
        st_after_p2 = await ws_h.recv_until(
            lambda m: m.get("type") == "state" and len(m["state"]["players"]) == 2
        )
        self.assertEqual(st_after_p2["state"]["status"], "playing")
        self.assertGreaterEqual(st_after_p2["state"]["draw_pile_count"], draw_before)

        await ws_h.send_json({"type": "leave_room"})
        await ws_h.recv_until(lambda m: m.get("type") == "left")
        st_win = await ws_p3.recv_until(
            lambda m: m.get("type") == "state" and m["state"]["status"] == "finished"
        )
        self.assertEqual(st_win["state"]["turn_phase"], "game_over")
        self.assertEqual(st_win["state"]["winner_id"], st_win["state"]["you"]["id"])

    async def test_ws_protocol_negative_and_rfc6455_edge_cases(self) -> None:
        ws = await self._new_ws()

        # Invalid JSON and non-object JSON
        await ws.send_text("{not valid json")
        err1 = await ws.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err1["code"], "INVALID_JSON")

        await ws.send_text("[1, 2, 3]")
        err2 = await ws.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err2["code"], "INVALID_JSON")

        # Unknown action
        await ws.send_json({"type": "nonexistent_action"})
        err3 = await ws.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err3["code"], "INVALID_ACTION")

        # Unattached socket performing room action
        await ws.send_json({"type": "start_game"})
        err4 = await ws.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err4["code"], "UNAUTHORIZED")

        # Fragmented text frame with interleaved control ping
        part1 = b'{"type": '
        part2 = b'"ping"}'
        await ws.send_frame(0x1, part1, fin=False, masked=True)
        await ws.send_frame(0x9, b"hb-ping", fin=True, masked=True)
        await ws.send_frame(0x0, part2, fin=True, masked=True)
        pong_msg = await ws.recv_until(lambda m: m.get("type") == "pong")
        self.assertEqual(pong_msg["type"], "pong")
        self.assertIn(b"hb-ping", ws.received_pongs)

        # Unmasked client frame rejected with Close 1002
        ws_unmasked = await self._new_ws()
        await ws_unmasked.send_frame(0x1, b'{"type":"ping"}', fin=True, masked=False)
        code_1002 = await ws_unmasked.recv_close()
        self.assertEqual(code_1002, 1002)

        # Oversized WS frame (> 65536 bytes) rejected with Close 1009
        ws_big = await self._new_ws()
        await ws_big.send_frame(0x1, b"a" * 70000, fin=True, masked=True)
        code_1009 = await ws_big.recv_close()
        self.assertEqual(code_1009, 1009)

    async def test_http_negative_edge_cases(self) -> None:
        # Malformed JSON -> 400
        status, _, _ = http_request(
            self.server.base_url,
            "POST",
            "/api/rooms",
            body=b"{bad",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

        # Oversized HTTP body (> 65536) -> 400 or 413
        status_big, _, _ = http_request(
            self.server.base_url,
            "POST",
            "/api/rooms",
            body=b'{"player_name":"' + (b"a" * 70000) + b'"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertIn(status_big, {400, 413})

        # Unknown room state -> 404
        status_404, _, _ = http_request(
            self.server.base_url,
            "GET",
            "/api/rooms/NOPE99/state",
            headers={"Authorization": "Bearer deadbeef"},
        )
        self.assertEqual(status_404, 404)

        # Missing/wrong token on existing room -> 401 or 403
        st_create, _, raw = http_request(
            self.server.base_url,
            "POST",
            "/api/rooms",
            body={"player_name": "RestHost"},
        )
        self.assertEqual(st_create, 201)
        code = json.loads(raw.decode("utf-8"))["room_code"]

        st_no_tok, _, _ = http_request(
            self.server.base_url, "GET", f"/api/rooms/{code}/state"
        )
        self.assertIn(st_no_tok, {401, 403})

        st_bad_tok, _, _ = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code}/state",
            headers={"Authorization": "Bearer wrongtoken"},
        )
        self.assertIn(st_bad_tok, {401, 403})


if __name__ == "__main__":
    unittest.main()
