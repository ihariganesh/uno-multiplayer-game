"""Browser regression tests for showcase defects discovered during Gate 2 probing."""

from __future__ import annotations

import asyncio
import json
import random
import sys
import threading
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.test_browser_showcase import (  # noqa: E402
    CHROME_BINARY,
    HeadlessChrome,
    _rects_overlap,
)
from uno_game.models import Card  # noqa: E402
from uno_game.rooms import RoomManager  # noqa: E402
from uno_game.server import UnoServer  # noqa: E402


class _InProcessUnoServer:
    """In-process UnoServer on an asyncio thread for deterministic game-state setup."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self.room_manager = RoomManager(rng=rng)
        self.uno_server = UnoServer(
            host="127.0.0.1", port=0, room_manager=self.room_manager
        )
        self.loop = asyncio.new_event_loop()
        self.thread: threading.Thread | None = None
        self.host = "127.0.0.1"
        self.port = 0

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        ready = threading.Event()
        err: list[BaseException] = []

        def _run() -> None:
            asyncio.set_event_loop(self.loop)
            try:
                self.host, self.port = self.loop.run_until_complete(
                    self.uno_server.start()
                )
                ready.set()
                self.loop.run_forever()
            except BaseException as exc:
                err.append(exc)
                ready.set()

        self.thread = threading.Thread(target=_run, daemon=True)
        self.thread.start()
        ready.wait(timeout=5.0)
        if err:
            raise RuntimeError(f"Failed to start in-process server: {err[0]}")

    def stop(self) -> None:
        if self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(
                    self.uno_server.stop(), self.loop
                ).result(timeout=5.0)
            except Exception:
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread is not None:
            self.thread.join(timeout=3.0)
        self.loop.close()


@unittest.skipUnless(CHROME_BINARY, "Headless Chrome binary not found on system")
class TestShowcaseRegressionDefects(unittest.IsolatedAsyncioTestCase):
    server: _InProcessUnoServer
    chrome: HeadlessChrome

    async def asyncSetUp(self) -> None:
        assert CHROME_BINARY is not None
        self.server = _InProcessUnoServer(rng=random.Random(42))
        self.server.start()
        self.chrome = HeadlessChrome(CHROME_BINARY)
        await self.chrome.start()

    async def asyncTearDown(self) -> None:
        try:
            await self.chrome.close()
        except OSError:
            pass
        self.server.stop()

    async def _setup_two_player_room(
        self,
    ) -> tuple[Any, Any, str]:
        p1 = await self.chrome.new_isolated_page()
        p2 = await self.chrome.new_isolated_page()
        for p in (p1, p2):
            await p.set_viewport(1280, 800)
            await p.navigate(self.server.base_url + "/")
            await p.wait_for(
                "document.getElementById('landing-ws-status')?.classList.contains('ws-connected')"
            )

        await p1.exec_fn(
            "document.getElementById('player-name-input').value = 'Alice';"
            "document.getElementById('btn-create-room').click();"
        )
        await p1.wait_for(
            "!document.getElementById('view-lobby').classList.contains('hidden')"
        )
        room_code = await p1.eval(
            "document.getElementById('lobby-room-code').textContent.trim()"
        )

        await p2.exec_fn(
            f"document.getElementById('player-name-input').value = 'Bob';"
            f"document.getElementById('room-code-input').value = {json.dumps(room_code)};"
            f"document.getElementById('btn-join-room').click();"
        )
        await p2.wait_for(
            "!document.getElementById('view-lobby').classList.contains('hidden')"
        )
        await p1.wait_for(
            "document.querySelectorAll('#lobby-players-list .player-row').length === 2"
        )
        return p1, p2, room_code

    async def test_game_chat_auto_scrolls_to_latest_on_lobby_to_game_transition(
        self,
    ) -> None:
        """Overflowed lobby chat must keep #game-chat-log scrolled to the bottom when match starts."""
        p1, p2, _ = await self._setup_two_player_room()

        for i in range(1, 22):
            await p1.set_input_and_submit(
                "#lobby-chat-input",
                "#lobby-chat-form button[type='submit']",
                f"Lobby message #{i}",
            )
        await p2.wait_for(
            "document.getElementById('lobby-chat-log').textContent.includes('Lobby message #21')"
        )

        await p1.exec_fn("document.getElementById('btn-start-game').click();")
        await p1.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )

        scroll_info = await p1.eval(
            """
            (() => {
              const el = document.getElementById('game-chat-log');
              return {
                scrollTop: el.scrollTop,
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight
              };
            })()
            """
        )
        self.assertGreater(
            scroll_info["scrollHeight"],
            scroll_info["clientHeight"],
            "Expected enough lobby messages to overflow #game-chat-log",
        )
        self.assertGreaterEqual(
            scroll_info["scrollTop"] + scroll_info["clientHeight"],
            scroll_info["scrollHeight"] - 8,
            f"#game-chat-log should be scrolled to bottom on lobby->game transition, got {scroll_info}",
        )
        p1.assert_no_errors(self, "Alice")
        p2.assert_no_errors(self, "Bob")

    async def test_table_callout_does_not_overlap_meta_pills_on_desktop_or_mobile(
        self,
    ) -> None:
        """Action callout (#table-callout) must not overlap #direction-pill or #active-color-pill."""
        p1, p2, room_code = await self._setup_two_player_room()
        await p1.exec_fn("document.getElementById('btn-start-game').click();")
        await p1.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )

        room = self.server.room_manager.get_room(room_code)
        assert room.game is not None
        game = room.game

        for label, width, height in (
            ("desktop-10cards", 1280, 800),
            ("mobile-375", 375, 812),
        ):
            await p1.set_viewport(width, height)
            card_id = f"a_skip_{label}"
            game.players[0].hand = [Card(id=card_id, color="red", value="skip")] + [
                Card(id=f"a_r_{label}_{i}", color="red", value=str(i))
                for i in range(1, 10)
            ]
            game.discard_pile = [Card(id=f"d_r5_{label}", color="red", value="5")]
            game.active_color = "red"
            game.current_turn_index = 0
            game.turn_phase = "play"
            game.drawn_card_id = None
            asyncio.run_coroutine_threadsafe(
                self.server.uno_server.broadcast_room_state(room), self.server.loop
            ).result(timeout=5)

            await p1.wait_for(
                f"Boolean(document.querySelector('[data-card-id=\"{card_id}\"].is-playable'))"
            )
            await p1.exec_fn(
                f"document.querySelector('[data-card-id=\"{card_id}\"]').click();"
            )
            await p1.wait_for(
                "document.getElementById('table-callout').classList.contains('is-visible')"
            )

            boxes = await p1.eval(
                """
                (() => {
                  const rect = (sel) => {
                    const r = document.querySelector(sel).getBoundingClientRect();
                    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
                  };
                  return {
                    callout: rect('#table-callout'),
                    direction: rect('#direction-pill'),
                    activeColor: rect('#active-color-pill')
                  };
                })()
                """
            )
            self.assertFalse(
                _rects_overlap(boxes["callout"], boxes["direction"]),
                f"[{label}] #table-callout overlaps #direction-pill: {boxes}",
            )
            self.assertFalse(
                _rects_overlap(boxes["callout"], boxes["activeColor"]),
                f"[{label}] #table-callout overlaps #active-color-pill: {boxes}",
            )

        p1.assert_no_errors(self, "Alice")
        p2.assert_no_errors(self, "Bob")

    async def test_reshuffle_rapid_play_wild4_disconnected_chat_and_rematch(
        self,
    ) -> None:
        """Guard mid-game reshuffle, rapid Skip plays, Wild+4, disconnected chat draft, and rematch."""
        p1, p2, room_code = await self._setup_two_player_room()
        await p1.exec_fn("document.getElementById('btn-start-game').click();")
        await p1.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )
        await p2.wait_for(
            "!document.getElementById('view-game').classList.contains('hidden')"
        )
        for p in (p1, p2):
            if await p.eval(
                "!document.getElementById('modal-wild').classList.contains('hidden')"
            ):
                await p.exec_fn(
                    "document.querySelector('#modal-wild .wild-choice-btn[data-color=\"green\"]').click();"
                )
                await p.wait_for(
                    "document.getElementById('modal-wild').classList.contains('hidden')"
                )

        room = self.server.room_manager.get_room(room_code)
        assert room.game is not None
        game = room.game
        alice_id = game.players[0].id

        # 1. Mid-game reshuffle must trigger draw, NOT deal
        game.players[0].hand = [
            Card(id="a_r_skip1", color="red", value="skip"),
            Card(id="a_r_skip2", color="red", value="skip"),
            Card(id="a_wild4", color="wild", value="wild_draw4"),
            Card(id="a_y_9", color="yellow", value="9"),
        ]
        game.players[1].hand = [
            Card(id="b_b_3", color="blue", value="3"),
            Card(id="b_g_4", color="green", value="4"),
        ]
        game.discard_pile = [
            Card(id="d1", color="blue", value="1"),
            Card(id="d2", color="green", value="2"),
            Card(id="d3", color="yellow", value="3"),
            Card(id="d_top", color="red", value="5"),
        ]
        game.draw_pile = []
        game.active_color = "red"
        game.current_turn_index = 1
        game.turn_phase = "play"
        game.drawn_card_id = None
        asyncio.run_coroutine_threadsafe(
            self.server.uno_server.broadcast_room_state(room), self.server.loop
        ).result(timeout=5)

        await p2.wait_for(
            "document.getElementById('discard-pile-count').textContent.trim() === '4'"
        )
        deal_before = await p2.eval(
            "Number(document.getElementById('view-game').dataset.animDealCount)"
        )
        draw_before = await p2.eval(
            "Number(document.getElementById('view-game').dataset.animDrawCount)"
        )
        await p2.exec_fn("document.getElementById('btn-draw-pile').click();")
        await p2.wait_for(
            "document.getElementById('discard-pile-count').textContent.trim() === '1'"
        )
        self.assertEqual(
            await p2.eval(
                "Number(document.getElementById('view-game').dataset.animDealCount)"
            ),
            deal_before,
        )
        self.assertEqual(
            await p2.eval(
                "Number(document.getElementById('view-game').dataset.animDrawCount)"
            ),
            draw_before + 1,
        )
        if await p2.eval(
            "!document.getElementById('drawn-decision-controls').classList.contains('hidden')"
        ):
            await p2.exec_fn("document.getElementById('btn-pass-turn').click();")
        await p1.wait_for(
            "document.getElementById('turn-status-banner').classList.contains('is-your-turn')"
        )

        # 2. Rapid back-to-back Skip plays + Wild +4
        play_before = await p1.eval(
            "Number(document.getElementById('view-game').dataset.animPlayCount)"
        )
        await p1.exec_fn(
            "document.querySelector('[data-card-id=\"a_r_skip1\"]').click();"
        )
        await p1.wait_for(
            "Boolean(document.querySelector('[data-card-id=\"a_r_skip2\"].is-playable'))"
        )
        await p1.exec_fn(
            "document.querySelector('[data-card-id=\"a_r_skip2\"]').click();"
        )
        await p1.wait_for(
            f"Number(document.getElementById('view-game').dataset.animPlayCount) >= {play_before + 2}"
        )

        await p1.wait_for(
            "Boolean(document.querySelector('[data-card-id=\"a_wild4\"].is-playable'))"
        )
        bob_draw_before = await p2.eval(
            "Number(document.getElementById('view-game').dataset.animDrawCount)"
        )
        await p1.exec_fn(
            "document.querySelector('[data-card-id=\"a_wild4\"]').click();"
        )
        await p1.wait_for(
            "!document.getElementById('modal-wild').classList.contains('hidden')"
        )
        await p1.exec_fn(
            "document.querySelector('#modal-wild .wild-choice-btn[data-color=\"blue\"]').click();"
        )
        await p2.wait_for(
            f"Number(document.getElementById('view-game').dataset.animDrawCount) > {bob_draw_before}"
        )
        self.assertEqual(
            await p1.eval(
                "document.getElementById('view-game').getAttribute('data-active-color')"
            ),
            "blue",
        )

        # 3. Disconnected WS chat submit preserves draft input
        room_p1 = room.get_player(alice_id)
        assert room_p1 is not None and room_p1.ws is not None
        asyncio.run_coroutine_threadsafe(
            room_p1.ws.close(1001, "Simulated drop"), self.server.loop
        ).result(timeout=5)
        await p1.wait_for(
            "!document.getElementById('game-ws-status').classList.contains('ws-connected')"
        )
        await p1.set_input_and_submit(
            "#game-chat-input", "#game-chat-form button[type='submit']", "Draft msg"
        )
        self.assertEqual(
            await p1.eval("document.getElementById('game-chat-input').value"),
            "Draft msg",
        )
        await p1.wait_for(
            "document.getElementById('game-ws-status').classList.contains('ws-connected')",
            timeout=15.0,
        )

        # 4. Play again rematch increments deal count & preserves chat
        await p1.set_input_and_submit(
            "#game-chat-input", "#game-chat-form button[type='submit']", "Rematch chat!"
        )
        await p2.wait_for(
            "document.getElementById('game-chat-log').textContent.includes('Rematch chat!')"
        )
        game.players[0].hand = [Card(id="a_win", color="blue", value="9")]
        game.discard_pile = [Card(id="d_win", color="blue", value="3")]
        game.active_color = "blue"
        game.current_turn_index = 0
        game.turn_phase = "play"
        asyncio.run_coroutine_threadsafe(
            self.server.uno_server.broadcast_room_state(room), self.server.loop
        ).result(timeout=5)

        await p1.wait_for(
            "Boolean(document.querySelector('[data-card-id=\"a_win\"].is-playable'))"
        )
        await p1.exec_fn("document.querySelector('[data-card-id=\"a_win\"]').click();")
        await p1.wait_for(
            "!document.getElementById('modal-gameover').classList.contains('hidden')"
        )
        deal_pre_rematch = await p1.eval(
            "Number(document.getElementById('view-game').dataset.animDealCount)"
        )
        await p1.exec_fn("document.getElementById('btn-play-again').click();")
        await p1.wait_for(
            "document.getElementById('modal-gameover').classList.contains('hidden')"
        )
        self.assertEqual(
            await p1.eval(
                "Number(document.getElementById('view-game').dataset.animDealCount)"
            ),
            deal_pre_rematch + 1,
        )
        self.assertIn(
            "Rematch chat!",
            await p1.eval("document.getElementById('game-chat-log').textContent"),
        )

        p1.assert_no_errors(self, "Alice")
        p2.assert_no_errors(self, "Bob")


if __name__ == "__main__":
    unittest.main()
