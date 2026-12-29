from __future__ import annotations

import json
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


def _pick_best_color(hand: list[dict[str, str]]) -> str:
    counts = Counter(c["color"] for c in hand if c["color"] in {"red", "yellow", "green", "blue"})
    if not counts:
        return "red"
    return counts.most_common(1)[0][0]


class TestEndToEnd(unittest.IsolatedAsyncioTestCase):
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

    async def test_http_endpoints_and_rest_join_broadcast(self) -> None:
        # Static pages & health
        st_idx, hdr_idx, body_idx = http_request(self.server.base_url, "GET", "/")
        self.assertEqual(st_idx, 200)
        self.assertIn("text/html", hdr_idx.get("content-type", ""))
        html = body_idx.decode("utf-8")
        self.assertIn("app.js", html)
        self.assertIn("styles.css", html)

        st_q, hdr_q, _ = http_request(self.server.base_url, "GET", "/?room=TEST12")
        self.assertEqual(st_q, 200)
        self.assertIn("text/html", hdr_q.get("content-type", ""))

        st_css, hdr_css, body_css = http_request(
            self.server.base_url, "GET", "/styles.css"
        )
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", hdr_css.get("content-type", ""))
        self.assertGreater(len(body_css), 50)

        st_js, hdr_js, body_js = http_request(
            self.server.base_url, "GET", "/app.js"
        )
        self.assertEqual(st_js, 200)
        self.assertIn("javascript", hdr_js.get("content-type", ""))
        self.assertGreater(len(body_js), 50)

        st_hp, _, body_hp = http_request(self.server.base_url, "GET", "/api/health")
        self.assertEqual(st_hp, 200)
        self.assertEqual(json.loads(body_hp.decode("utf-8")), {"status": "ok"})

        # REST create room
        st_cr, _, raw_cr = http_request(
            self.server.base_url,
            "POST",
            "/api/rooms",
            body={"player_name": "RestAlice"},
        )
        self.assertEqual(st_cr, 201)
        cr = json.loads(raw_cr.decode("utf-8"))
        code = cr["room_code"]
        alice_id = cr["player_id"]
        alice_token = cr["player_token"]
        assert_payload_private(self, cr["state"], alice_id, {}, {alice_token})

        # Connect WS client for Alice in lobby
        ws_alice = await self._new_ws(path=f"/ws?room_code={code}&token={alice_token}")
        await ws_alice.recv_until(lambda m: m.get("type") == "welcome")
        await ws_alice.recv_until(lambda m: m.get("type") == "state")

        # REST join room must broadcast updated state to connected WS clients
        st_jn, _, raw_jn = http_request(
            self.server.base_url,
            "POST",
            f"/api/rooms/{code}/join",
            body={"player_name": "RestBob"},
        )
        self.assertEqual(st_jn, 200)
        jn = json.loads(raw_jn.decode("utf-8"))
        bob_id = jn["player_id"]
        bob_token = jn["player_token"]
        secret_tokens = {alice_token, bob_token}
        assert_payload_private(self, jn["state"], bob_id, {}, secret_tokens)

        bcast = await ws_alice.recv_until(
            lambda m: m.get("type") == "state"
            and len(m["state"]["players"]) == 2
        )
        self.assertEqual(
            [p["name"] for p in bcast["state"]["players"]],
            ["RestAlice", "RestBob"],
        )

        # GET /api/rooms/{code}/state via Bearer header and query token
        st_s1, _, raw_s1 = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code}/state",
            headers={"Authorization": f"Bearer {bob_token}"},
        )
        self.assertEqual(st_s1, 200)
        s1 = json.loads(raw_s1.decode("utf-8"))["state"]
        assert_payload_private(self, s1, bob_id, {}, secret_tokens)

        st_s2, _, raw_s2 = http_request(
            self.server.base_url,
            "GET",
            f"/api/rooms/{code.lower()}/state?token={alice_token}",
        )
        self.assertEqual(st_s2, 200)
        s2 = json.loads(raw_s2.decode("utf-8"))["state"]
        assert_payload_private(self, s2, alice_id, {}, secret_tokens)

    async def test_full_e2e_match_until_win_and_play_again_rematch(self) -> None:
        ws_a = await self._new_ws()
        await ws_a.send_json({"type": "create_room", "player_name": "Alice"})
        w_a = await ws_a.recv_until(lambda m: m.get("type") == "welcome")
        await ws_a.recv_until(lambda m: m.get("type") == "state")
        code = w_a["room_code"]

        ws_b = await self._new_ws()
        await ws_b.send_json(
            {"type": "join_room", "room_code": code, "player_name": "Bob"}
        )
        w_b = await ws_b.recv_until(lambda m: m.get("type") == "welcome")
        await ws_b.recv_until(lambda m: m.get("type") == "state")

        ws_c = await self._new_ws()
        await ws_c.send_json(
            {"type": "join_room", "room_code": code, "player_name": "Charlie"}
        )
        w_c = await ws_c.recv_until(lambda m: m.get("type") == "welcome")
        await ws_c.recv_until(lambda m: m.get("type") == "state")

        # Drain lobby join broadcasts on ws_a / ws_b before starting
        await ws_a.recv_until(
            lambda m: m.get("type") == "state" and len(m["state"]["players"]) == 3
        )
        await ws_b.recv_until(
            lambda m: m.get("type") == "state" and len(m["state"]["players"]) == 3
        )

        clients = {
            w_a["player_id"]: ws_a,
            w_b["player_id"]: ws_b,
            w_c["player_id"]: ws_c,
        }
        secret_tokens = {
            w_a["player_token"],
            w_b["player_token"],
            w_c["player_token"],
        }

        states: dict[str, dict[str, Any]] = {}
        known_hands: dict[str, set[str]] = {}

        async def collect_all_states() -> None:
            for pid, ws in clients.items():
                msg = await ws.recv_until(lambda m: m.get("type") == "state")
                states[pid] = msg["state"]
                known_hands[pid] = {c["id"] for c in msg["state"]["you"]["hand"]}

            ref = next(iter(states.values()))
            for pid, st in states.items():
                assert_payload_private(self, st, pid, known_hands, secret_tokens)
                for key in (
                    "status",
                    "turn_phase",
                    "top_card",
                    "active_color",
                    "current_turn_player_id",
                    "winner_id",
                    "discard_pile_count",
                    "draw_pile_count",
                ):
                    self.assertEqual(st[key], ref[key])

        await ws_a.send_json({"type": "start_game"})
        await collect_all_states()

        did_test_pass = False
        did_test_catch = False
        did_test_explicit_uno = False

        for _ in range(1000):
            ref = next(iter(states.values()))
            if ref["status"] == "finished":
                break

            # Exercise catch_uno once when a player is uno_vulnerable
            if not did_test_catch:
                vulnerable = [
                    p["id"] for p in ref["players"] if p.get("uno_vulnerable")
                ]
                if vulnerable:
                    target_id = vulnerable[0]
                    catcher_id = next(pid for pid in clients if pid != target_id)
                    await clients[catcher_id].send_json(
                        {"type": "catch_uno", "target_id": target_id}
                    )
                    await collect_all_states()
                    self.assertEqual(len(states[target_id]["you"]["hand"]), 3)
                    did_test_catch = True
                    continue

            cur_pid = ref["current_turn_player_id"]
            cur_ws = clients[cur_pid]
            cur_state = states[cur_pid]
            phase = cur_state["turn_phase"]
            hand = cur_state["you"]["hand"]

            if phase == "choose_initial_color":
                await cur_ws.send_json(
                    {
                        "type": "choose_initial_color",
                        "color": _pick_best_color(hand),
                    }
                )
                await collect_all_states()
                continue

            if phase == "drawn_card_decision":
                if not did_test_pass:
                    await cur_ws.send_json({"type": "pass_turn"})
                    await collect_all_states()
                    did_test_pass = True
                    continue
                drawn_id = cur_state["you"]["drawn_card_id"]
                drawn_card = next(c for c in hand if c["id"] == drawn_id)
                chosen = (
                    _pick_best_color(hand) if drawn_card["color"] == "wild" else None
                )
                await cur_ws.send_json(
                    {
                        "type": "play_card",
                        "card_id": drawn_id,
                        "chosen_color": chosen,
                    }
                )
                await collect_all_states()
                continue

            # Normal "play" phase
            playable_ids = cur_state["you"]["playable_card_ids"]
            if playable_ids:
                playable_cards = [c for c in hand if c["id"] in playable_ids]
                # Prefer colored cards over wilds when available to preserve flexibility
                non_wild = [c for c in playable_cards if c["color"] != "wild"]
                card = non_wild[0] if non_wild else playable_cards[0]
                chosen = _pick_best_color(hand) if card["color"] == "wild" else None

                if len(hand) == 2 and not cur_state["you"]["called_uno"]:
                    if not did_test_catch:
                        # Intentionally leave UNO uncalled once so an opponent catches it
                        await cur_ws.send_json(
                            {
                                "type": "play_card",
                                "card_id": card["id"],
                                "chosen_color": chosen,
                            }
                        )
                        await collect_all_states()
                        continue
                    elif not did_test_explicit_uno:
                        await cur_ws.send_json({"type": "call_uno"})
                        await collect_all_states()
                        self.assertTrue(states[cur_pid]["you"]["called_uno"])
                        did_test_explicit_uno = True
                        await cur_ws.send_json(
                            {
                                "type": "play_card",
                                "card_id": card["id"],
                                "chosen_color": chosen,
                            }
                        )
                        await collect_all_states()
                        continue
                    else:
                        await cur_ws.send_json(
                            {
                                "type": "play_card",
                                "card_id": card["id"],
                                "chosen_color": chosen,
                                "call_uno": True,
                            }
                        )
                        await collect_all_states()
                        continue

                await cur_ws.send_json(
                    {
                        "type": "play_card",
                        "card_id": card["id"],
                        "chosen_color": chosen,
                    }
                )
                await collect_all_states()
            else:
                await cur_ws.send_json({"type": "draw_card"})
                await collect_all_states()

        final = next(iter(states.values()))
        self.assertEqual(final["status"], "finished")
        self.assertEqual(final["turn_phase"], "game_over")
        winner_id = final["winner_id"]
        self.assertIsNotNone(winner_id)
        self.assertEqual(len(states[winner_id]["you"]["hand"]), 0)

        # Rematch via play_again (triggered by non-host Bob)
        await ws_b.send_json({"type": "play_again"})
        await collect_all_states()

        rematch_ref = next(iter(states.values()))
        self.assertEqual(rematch_ref["status"], "playing")
        self.assertIsNone(rematch_ref["winner_id"])
        seat0_id = rematch_ref["players"][0]["id"]
        expected_seat0 = 9 if rematch_ref["top_card"]["value"] == "draw2" else 7
        for pid, st in states.items():
            expected_len = expected_seat0 if pid == seat0_id else 7
            self.assertEqual(len(st["you"]["hand"]), expected_len)
            self.assertFalse(st["you"]["called_uno"])

        # Play 3 turns in the rematch to confirm full reset works
        for _ in range(3):
            ref = next(iter(states.values()))
            cur_pid = ref["current_turn_player_id"]
            cur_ws = clients[cur_pid]
            cur_state = states[cur_pid]
            if cur_state["turn_phase"] == "choose_initial_color":
                await cur_ws.send_json(
                    {
                        "type": "choose_initial_color",
                        "color": _pick_best_color(cur_state["you"]["hand"]),
                    }
                )
            elif cur_state["turn_phase"] == "drawn_card_decision":
                await cur_ws.send_json({"type": "pass_turn"})
            elif cur_state["you"]["playable_card_ids"]:
                cid = cur_state["you"]["playable_card_ids"][0]
                card = next(c for c in cur_state["you"]["hand"] if c["id"] == cid)
                chosen = (
                    _pick_best_color(cur_state["you"]["hand"])
                    if card["color"] == "wild"
                    else None
                )
                await cur_ws.send_json(
                    {"type": "play_card", "card_id": cid, "chosen_color": chosen}
                )
            else:
                await cur_ws.send_json({"type": "draw_card"})
            await collect_all_states()

        # Leave down to 1 player -> awards win to remaining player -> play_again fails
        await ws_c.send_json({"type": "leave_room"})
        await ws_c.recv_until(lambda m: m.get("type") == "left")
        del clients[w_c["player_id"]]
        del known_hands[w_c["player_id"]]
        states.pop(w_c["player_id"], None)
        await collect_all_states()

        await ws_b.send_json({"type": "leave_room"})
        await ws_b.recv_until(lambda m: m.get("type") == "left")
        del clients[w_b["player_id"]]
        del known_hands[w_b["player_id"]]
        states.pop(w_b["player_id"], None)
        await collect_all_states()

        self.assertEqual(states[w_a["player_id"]]["status"], "finished")
        self.assertEqual(states[w_a["player_id"]]["winner_id"], w_a["player_id"])

        await ws_a.send_json({"type": "play_again"})
        err_rematch = await ws_a.recv_until(lambda m: m.get("type") == "error")
        self.assertEqual(err_rematch["code"], "GAME_RULE_ERROR")


if __name__ == "__main__":
    unittest.main()
