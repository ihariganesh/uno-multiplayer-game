from __future__ import annotations

import asyncio
import json
import random
import sys
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.test_multiplayer import (  # noqa: E402
    AsyncWSClient,
    LiveUnoServer,
    assert_payload_private,
    http_request,
)
from uno_game.rooms import (  # noqa: E402
    GAME_RULE_ERROR,
    INVALID_ACTION,
    MAX_CHAT_HISTORY,
    MAX_CHAT_TEXT_LENGTH,
    UNAUTHORIZED,
    Room,
    RoomError,
)


def _pick_best_color(hand: list[dict[str, str]]) -> str:
    counts = Counter(
        c["color"] for c in hand if c["color"] in {"red", "yellow", "green", "blue"}
    )
    if not counts:
        return "red"
    return counts.most_common(1)[0][0]


class TestRoomChatUnit(unittest.TestCase):
    def _make_playing_room(self, seed: int = 42) -> tuple[Room, str, str]:
        room = Room(code="CHAT01", rng=random.Random(seed))
        p1 = room.add_player("Alice", is_host=True)
        p2 = room.add_player("Bob", is_host=False)
        room.start_game(p1.id)
        return room, p1.id, p2.id

    def test_constants_and_sender_identity_across_statuses(self) -> None:
        self.assertEqual(MAX_CHAT_TEXT_LENGTH, 240)
        self.assertEqual(MAX_CHAT_HISTORY, 50)

        room = Room(code="CHAT02", rng=random.Random(7))
        alice = room.add_player("Alice", is_host=True)
        bob = room.add_player("Bob", is_host=False)

        # Lobby chat
        m1 = room.add_chat_message(alice.id, "Hello lobby!")
        self.assertEqual(set(m1.keys()), {"id", "player_id", "sender_name", "text", "timestamp", "seq"})
        self.assertEqual(m1["player_id"], alice.id)
        self.assertEqual(m1["sender_name"], "Alice")
        self.assertEqual(m1["text"], "Hello lobby!")
        self.assertIsInstance(m1["timestamp"], int)
        self.assertEqual(m1["seq"], 1)

        # Lobby state snapshot includes chat_messages
        lobby_view = room.to_player_view(bob.id)
        self.assertEqual(lobby_view["chat_messages"], [m1])

        # Active game chat (works off-turn without modifying game state)
        room.start_game(alice.id)
        assert room.game is not None
        turn_before = room.game.current_turn_index
        phase_before = room.game.turn_phase
        log_before = list(room.game.action_log)
        last_action_before = room.game.last_action

        current_pid = room.game.players[room.game.current_turn_index].id
        off_turn_pid = bob.id if current_pid == alice.id else alice.id
        off_turn_name = "Bob" if off_turn_pid == bob.id else "Alice"

        m2 = room.add_chat_message(off_turn_pid, "Off-turn message")
        self.assertEqual(m2["player_id"], off_turn_pid)
        self.assertEqual(m2["sender_name"], off_turn_name)
        self.assertEqual(m2["seq"], 2)

        self.assertEqual(room.game.current_turn_index, turn_before)
        self.assertEqual(room.game.turn_phase, phase_before)
        self.assertEqual(room.game.action_log, log_before)
        self.assertEqual(room.game.last_action, last_action_before)

        playing_view = room.to_player_view(alice.id)
        self.assertEqual(playing_view["chat_messages"], [m1, m2])

        # Finished state chat (add 3rd player? no, simulate finished via leave in another room)
        room2, r2_a, r2_b = self._make_playing_room(seed=9)
        room2.leave_room(r2_b)
        self.assertEqual(room2.status, "finished")
        m_fin = room2.add_chat_message(r2_a, "GG!")
        self.assertEqual(m_fin["sender_name"], "Alice")
        self.assertEqual(room2.to_player_view(r2_a)["chat_messages"], [m_fin])

    def test_whitespace_control_chars_verbatim_xss_and_validation(self) -> None:
        room = Room(code="CHAT03", rng=random.Random(11))
        alice = room.add_player("Alice", is_host=True)
        room.add_player("Bob", is_host=False)

        # Normalizes \r, \n, \t runs to single space, strips control chars, trims outer spaces
        raw = "  hello\r\n\tworld\x00\x07\x1f\x7f!  "
        msg = room.add_chat_message(alice.id, raw)
        self.assertEqual(msg["text"], "hello world!")

        # Preserves HTML/script strings verbatim
        xss = "<script>alert(1)</script> & <img src=x onerror=alert(1)> \"quote\" 'single'"
        msg_xss = room.add_chat_message(alice.id, xss)
        self.assertEqual(msg_xss["text"], xss)

        # Exact max length succeeds
        exact_max = "x" * MAX_CHAT_TEXT_LENGTH
        msg_max = room.add_chat_message(alice.id, exact_max)
        self.assertEqual(len(msg_max["text"]), MAX_CHAT_TEXT_LENGTH)

        # Blank / whitespace / control-only rejected with GAME_RULE_ERROR
        for bad in ("", "   ", "\r\n\t", "\x00\x01\x7f   "):
            with self.subTest(bad=bad):
                with self.assertRaises(RoomError) as ctx:
                    room.add_chat_message(alice.id, bad)
                self.assertEqual(ctx.exception.code, GAME_RULE_ERROR)

        # Over-limit rejected with GAME_RULE_ERROR
        with self.assertRaises(RoomError) as ctx_len:
            room.add_chat_message(alice.id, "y" * (MAX_CHAT_TEXT_LENGTH + 1))
        self.assertEqual(ctx_len.exception.code, GAME_RULE_ERROR)

        # Non-string rejected with INVALID_ACTION
        for non_str in (None, 123, ["hi"], {"text": "hi"}):
            with self.subTest(non_str=non_str):
                with self.assertRaises(RoomError) as ctx_type:
                    room.add_chat_message(alice.id, non_str)  # type: ignore[arg-type]
                self.assertEqual(ctx_type.exception.code, INVALID_ACTION)

        # Non-member rejected with UNAUTHORIZED
        with self.assertRaises(RoomError) as ctx_auth:
            room.add_chat_message("unknown-id", "hi")
        self.assertEqual(ctx_auth.exception.code, UNAUTHORIZED)

    def test_chat_history_capped_at_50(self) -> None:
        room = Room(code="CHAT04", rng=random.Random(3))
        alice = room.add_player("Alice", is_host=True)

        total = MAX_CHAT_HISTORY + 15
        for i in range(1, total + 1):
            msg = room.add_chat_message(alice.id, f"msg-{i}")
            self.assertEqual(msg["seq"], i)

        view = room.to_player_view(alice.id)
        history = view["chat_messages"]
        self.assertEqual(len(history), MAX_CHAT_HISTORY)
        self.assertEqual(history[0]["seq"], 16)
        self.assertEqual(history[0]["text"], "msg-16")
        self.assertEqual(history[-1]["seq"], total)
        self.assertEqual(history[-1]["text"], f"msg-{total}")


class TestRoomChatIntegration(unittest.IsolatedAsyncioTestCase):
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

    async def _create_room(self, name: str) -> tuple[AsyncWSClient, dict[str, Any], dict[str, Any]]:
        ws = await self._new_ws()
        await ws.send_json({"type": "create_room", "player_name": name})
        welcome = await ws.recv_until(lambda m: m.get("type") == "welcome")
        state_msg = await ws.recv_until(lambda m: m.get("type") == "state")
        return ws, welcome, state_msg["state"]

    async def _join_room(
        self, code: str, name: str
    ) -> tuple[AsyncWSClient, dict[str, Any], dict[str, Any]]:
        ws = await self._new_ws()
        await ws.send_json({"type": "join_room", "room_code": code, "player_name": name})
        welcome = await ws.recv_until(lambda m: m.get("type") == "welcome")
        state_msg = await ws.recv_until(lambda m: m.get("type") == "state")
        return ws, welcome, state_msg["state"]

    async def test_lobby_broadcast_room_isolation_and_error_handling(self) -> None:
        ws_a1, w_a1, _ = await self._create_room("Alice")
        code_a = w_a1["room_code"]
        ws_a2, w_a2, _ = await self._join_room(code_a, "Bob")
        await ws_a1.recv_until(
            lambda m: m.get("type") == "state" and len(m["state"]["players"]) == 2
        )

        # Second independent room
        ws_b1, w_b1, _ = await self._create_room("Carol")

        # Unauthenticated socket cannot send chat
        ws_unauth = await self._new_ws()
        await ws_unauth.send_json({"type": "chat", "text": "intruder"})
        err_unauth = await ws_unauth.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_unauth["code"], UNAUTHORIZED)

        # Valid lobby chat in Room A
        payload_text = "<script>alert(1)</script> hello room A"
        await ws_a1.send_json({"type": "chat", "text": payload_text})
        chat_a1 = await ws_a1.recv_until(lambda m: m.get("type") == "chat")
        chat_a2 = await ws_a2.recv_until(lambda m: m.get("type") == "chat")

        self.assertEqual(chat_a1["message"]["sender_name"], "Alice")
        self.assertEqual(chat_a1["message"]["player_id"], w_a1["player_id"])
        self.assertEqual(chat_a1["message"]["text"], payload_text)
        self.assertEqual(chat_a1["message"], chat_a2["message"])

        # Room B must NOT receive Room A's chat
        await ws_b1.send_json({"type": "ping"})
        pong_b = await ws_b1.recv_until(lambda m: m.get("type") == "pong")
        self.assertEqual(pong_b["type"], "pong")
        self.assertFalse(any(m.get("type") == "chat" for m in ws_b1.history))

        # Blank, oversized, and non-string errors go ONLY to sender and keep socket alive
        for bad_payload, expected_code in (
            ({"type": "chat", "text": "   \t\n  "}, GAME_RULE_ERROR),
            ({"type": "chat", "text": "z" * (MAX_CHAT_TEXT_LENGTH + 1)}, GAME_RULE_ERROR),
            ({"type": "chat", "text": 42}, INVALID_ACTION),
            ({"type": "chat"}, INVALID_ACTION),
        ):
            await ws_a2.send_json(bad_payload)
            err = await ws_a2.recv_until(lambda m: m.get("type") == "error")
            self.assertEqual(err["code"], expected_code)

        # Verify Alice received no errors and Bob's socket is still healthy
        await ws_a1.send_json({"type": "ping"})
        await ws_a1.recv_until(lambda m: m.get("type") == "pong")
        self.assertFalse(any(m.get("type") == "error" for m in ws_a1.history))

        await ws_a2.send_json({"type": "chat", "text": "Still connected!"})
        chat_after_err_1 = await ws_a1.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "Still connected!"
        )
        chat_after_err_2 = await ws_a2.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "Still connected!"
        )
        self.assertEqual(chat_after_err_1["message"]["player_id"], w_a2["player_id"])
        self.assertEqual(chat_after_err_2["message"]["sender_name"], "Bob")

        # Privacy check on REST state snapshot containing chat_messages
        secret_tokens = {w_a1["player_token"], w_a2["player_token"], w_b1["player_token"]}
        st_http, _, raw_http = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code_a}/state",
            headers={"Authorization": f"Bearer {w_a2['player_token']}"},
        )
        self.assertEqual(st_http, 200)
        rest_state = json.loads(raw_http.decode("utf-8"))["state"]
        assert_payload_private(self, rest_state, w_a2["player_id"], {}, secret_tokens)
        self.assertEqual(
            [m["text"] for m in rest_state["chat_messages"]],
            [payload_text, "Still connected!"],
        )

    async def test_active_game_off_turn_chat_rematch_and_reconnect_persistence(self) -> None:
        ws_a, w_a, _ = await self._create_room("Alice")
        code = w_a["room_code"]
        ws_b, w_b, _ = await self._join_room(code, "Bob")
        await ws_a.recv_until(
            lambda m: m.get("type") == "state" and len(m["state"]["players"]) == 2
        )

        # Lobby chat message #1
        await ws_a.send_json({"type": "chat", "text": "Lobby glhf"})
        await ws_a.recv_until(lambda m: m.get("type") == "chat")
        await ws_b.recv_until(lambda m: m.get("type") == "chat")

        # Start game
        await ws_a.send_json({"type": "start_game"})
        st_a = (
            await ws_a.recv_until(
                lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
            )
        )["state"]
        st_b = (
            await ws_b.recv_until(
                lambda m: m.get("type") == "state" and m["state"]["status"] == "playing"
            )
        )["state"]

        clients = {w_a["player_id"]: ws_a, w_b["player_id"]: ws_b}
        tokens = {w_a["player_token"], w_b["player_token"]}
        states = {w_a["player_id"]: st_a, w_b["player_id"]: st_b}
        known_hands = {
            pid: {c["id"] for c in st["you"]["hand"]} for pid, st in states.items()
        }

        # Off-turn player sends chat during active game
        cur_pid = st_a["current_turn_player_id"]
        off_pid = w_b["player_id"] if cur_pid == w_a["player_id"] else w_a["player_id"]
        await clients[off_pid].send_json({"type": "chat", "text": "Nice top card!"})
        c_a = await ws_a.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "Nice top card!"
        )
        c_b = await ws_b.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "Nice top card!"
        )
        self.assertEqual(c_a["message"], c_b["message"])

        # Confirm game turn/phase did not change on chat (check via REST state)
        _, _, raw_mid = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code}/state",
            headers={"Authorization": f"Bearer {w_a['player_token']}"},
        )
        mid_state = json.loads(raw_mid.decode("utf-8"))["state"]
        self.assertEqual(mid_state["current_turn_player_id"], cur_pid)
        self.assertEqual(mid_state["turn_phase"], st_a["turn_phase"])
        self.assertEqual(mid_state["action_log"], st_a["action_log"])
        assert_payload_private(self, mid_state, w_a["player_id"], known_hands, tokens)
        self.assertEqual(
            [m["text"] for m in mid_state["chat_messages"]],
            ["Lobby glhf", "Nice top card!"],
        )

        # Play match to completion
        async def sync_states() -> None:
            for pid, sock in clients.items():
                msg = await sock.recv_until(lambda m: m.get("type") == "state")
                states[pid] = msg["state"]
                known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}
            for pid, st in states.items():
                assert_payload_private(self, st, pid, known_hands, tokens)

        for _ in range(800):
            ref = states[w_a["player_id"]]
            if ref["status"] == "finished":
                break
            turn_pid = ref["current_turn_player_id"]
            turn_ws = clients[turn_pid]
            turn_st = states[turn_pid]
            hand = turn_st["you"]["hand"]
            phase = turn_st["turn_phase"]

            if phase == "choose_initial_color":
                await turn_ws.send_json(
                    {"type": "choose_initial_color", "color": _pick_best_color(hand)}
                )
            elif phase == "drawn_card_decision":
                drawn_id = turn_st["you"]["drawn_card_id"]
                drawn_card = next(c for c in hand if c["id"] == drawn_id)
                chosen = (
                    _pick_best_color(hand) if drawn_card["color"] == "wild" else None
                )
                await turn_ws.send_json(
                    {"type": "play_card", "card_id": drawn_id, "chosen_color": chosen}
                )
            elif turn_st["you"]["playable_card_ids"]:
                playable = [
                    c for c in hand if c["id"] in turn_st["you"]["playable_card_ids"]
                ]
                non_wild = [c for c in playable if c["color"] != "wild"]
                card = non_wild[0] if non_wild else playable[0]
                chosen = _pick_best_color(hand) if card["color"] == "wild" else None
                await turn_ws.send_json(
                    {
                        "type": "play_card",
                        "card_id": card["id"],
                        "chosen_color": chosen,
                        "call_uno": len(hand) == 2,
                    }
                )
            else:
                await turn_ws.send_json({"type": "draw_card"})
            await sync_states()

        self.assertEqual(states[w_a["player_id"]]["status"], "finished")

        # Chat in finished state
        await ws_b.send_json({"type": "chat", "text": "GG rematch?"})
        await ws_a.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "GG rematch?"
        )
        await ws_b.recv_until(
            lambda m: m.get("type") == "chat" and m["message"]["text"] == "GG rematch?"
        )

        # Rematch via play_again preserves chat history
        await ws_b.send_json({"type": "play_again"})
        await sync_states()
        rematch_state = states[w_a["player_id"]]
        self.assertEqual(rematch_state["status"], "playing")
        self.assertEqual(
            [m["text"] for m in rematch_state["chat_messages"]],
            ["Lobby glhf", "Nice top card!", "GG rematch?"],
        )

        # Reconnect over fresh WebSocket receives full persisted chat_messages
        await ws_b.close()
        ws_b_re = await self._new_ws()
        await ws_b_re.send_json(
            {
                "type": "reconnect",
                "room_code": code,
                "player_token": w_b["player_token"],
            }
        )
        await ws_b_re.recv_until(lambda m: m.get("type") == "welcome")
        re_state_msg = await ws_b_re.recv_until(lambda m: m.get("type") == "state")
        re_state = re_state_msg["state"]
        assert_payload_private(self, re_state, w_b["player_id"], known_hands, tokens)
        self.assertEqual(
            [m["text"] for m in re_state["chat_messages"]],
            ["Lobby glhf", "Nice top card!", "GG rematch?"],
        )


if __name__ == "__main__":
    unittest.main()
