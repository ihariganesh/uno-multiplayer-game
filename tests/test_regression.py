"""Regression tests for defects discovered during Gate 2 empirical probing."""

from __future__ import annotations

import asyncio
import random
import unittest

from uno_game.engine import UnoGame
from uno_game.models import Card, GameRuleError
from uno_game.server import UnoServer


class TestRegressionDefects(unittest.TestCase):
    def test_pass_turn_resets_proactive_uno_call(self) -> None:
        """Calling UNO at 2 cards during drawn_card_decision and then passing must reset called_uno."""
        game = UnoGame([("p1", "Alice"), ("p2", "Bob")], rng=random.Random(2))
        game.active_color = "red"
        game.discard_pile = [Card("red-5-0", "red", "5")]
        game.turn_phase = "play"
        game.current_turn_index = 0
        game.players[0].hand = [Card("blue-2-0", "blue", "2")]
        game.players[0].called_uno = False
        game.draw_pile.append(Card("red-9-0", "red", "9"))

        # Alice draws a playable card (now 2 cards, drawn_card_decision), calls UNO, then passes.
        game.draw_card("p1")
        self.assertEqual(game.turn_phase, "drawn_card_decision")
        self.assertEqual(len(game.players[0].hand), 2)
        game.call_uno("p1")
        self.assertTrue(game.players[0].called_uno)

        game.pass_turn("p1")
        self.assertFalse(
            game.players[0].called_uno,
            "pass_turn should clear called_uno so player does not keep UNO status across turns with 2 cards",
        )

        # Bob draws an unplayable card to return turn to Alice.
        game.draw_pile.append(Card("green-8-0", "green", "8"))
        game.draw_card("p2")
        self.assertEqual(game.current_turn_player_id, "p1")

        # Alice plays down to 1 card without calling UNO; Bob must be able to catch her.
        game.play_card("p1", "red-9-0", call_uno=False)
        self.assertEqual(len(game.players[0].hand), 1)
        self.assertFalse(game.players[0].called_uno)
        game.catch_uno("p2", "p1")
        self.assertEqual(len(game.players[0].hand), 3)

    def test_oversized_http_line_handled_cleanly_without_unhandled_task_exception(self) -> None:
        """An HTTP request/header line > 64 KiB must return 400/414/431 cleanly without crashing the task."""

        async def run() -> tuple[bytes, list[dict]]:
            loop = asyncio.get_running_loop()
            exceptions: list[dict] = []
            orig_handler = loop.get_exception_handler()
            loop.set_exception_handler(lambda _lp, ctx: exceptions.append(ctx))

            server = UnoServer(host="127.0.0.1", port=0)
            _, port = await server.start()
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: localhost\r\n\r\n")
                await writer.drain()
                resp = await asyncio.wait_for(reader.read(), timeout=3.0)
                writer.close()
                await writer.wait_closed()
                await asyncio.sleep(0.05)
                return resp, exceptions
            finally:
                await server.stop()
                loop.set_exception_handler(orig_handler)

        resp, exceptions = asyncio.run(run())
        self.assertEqual(exceptions, [], f"Unhandled asyncio task exception(s): {exceptions}")
        self.assertTrue(
            resp.startswith(b"HTTP/1.1 400")
            or resp.startswith(b"HTTP/1.1 414")
            or resp.startswith(b"HTTP/1.1 431"),
            f"Expected HTTP 4xx error response for oversized request line, got: {resp[:120]!r}",
        )


if __name__ == "__main__":
    unittest.main()
