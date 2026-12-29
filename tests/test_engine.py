from __future__ import annotations

import random
import unittest
from collections import Counter

from uno_game.engine import GameRuleError, UnoGame, is_card_playable
from uno_game.models import (
    COLORED_ACTION_VALUES,
    INITIAL_HAND_SIZE,
    MAX_PLAYERS,
    MIN_PLAYERS,
    NUMBER_VALUES,
    VALID_COLORS,
    WILD_COLOR,
    WILD_VALUES,
    Card,
    create_standard_deck,
)


def _find_initial_discard_game(
    target_value: str, num_players: int = 3, max_seed: int = 500
) -> tuple[UnoGame, list[str], int]:
    """Deterministically find a seed whose initial discard card has target_value."""
    player_ids = [f"p{i}" for i in range(num_players)]
    players = [(pid, f"Player {i}") for i, pid in enumerate(player_ids)]
    for seed in range(max_seed):
        game = UnoGame(players, rng=random.Random(seed))
        view = game.to_player_view(player_ids[0])
        if view["top_card"]["value"] == target_value:
            return game, player_ids, seed
    raise AssertionError(
        f"Could not find initial discard {target_value!r} within {max_seed} seeds"
    )


def _all_game_card_ids(game: UnoGame) -> list[str]:
    ids: list[str] = []
    for player in game.players:
        ids.extend(c.id for c in player.hand)
    ids.extend(c.id for c in game.draw_pile)
    ids.extend(c.id for c in game.discard_pile)
    return ids


def _recursive_collect_strings(obj: object) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            found.append(str(k))
            found.extend(_recursive_collect_strings(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            found.extend(_recursive_collect_strings(item))
    return found


class TestDeckAndSetup(unittest.TestCase):
    def test_standard_deck_composition_and_ids(self) -> None:
        deck = create_standard_deck()
        self.assertEqual(len(deck), 108)
        self.assertEqual(len({c.id for c in deck}), 108)
        for card in deck:
            self.assertIsInstance(card, Card)
            d = card.to_dict()
            self.assertEqual(d, {"id": card.id, "color": card.color, "value": card.value})

        counts = Counter((c.color, c.value) for c in deck)
        for color in VALID_COLORS:
            self.assertEqual(counts[(color, "0")], 1)
            self.assertIn(Card(id=f"{color}-0-0", color=color, value="0"), deck)
            for num in NUMBER_VALUES[1:]:
                self.assertEqual(counts[(color, num)], 2)
                self.assertIn(Card(id=f"{color}-{num}-0", color=color, value=num), deck)
                self.assertIn(Card(id=f"{color}-{num}-1", color=color, value=num), deck)
            for action in COLORED_ACTION_VALUES:
                self.assertEqual(counts[(color, action)], 2)
                self.assertIn(
                    Card(id=f"{color}-{action}-0", color=color, value=action), deck
                )
                self.assertIn(
                    Card(id=f"{color}-{action}-1", color=color, value=action), deck
                )

        self.assertEqual(counts[(WILD_COLOR, "wild")], 4)
        self.assertEqual(counts[(WILD_COLOR, "wild_draw4")], 4)
        for i in range(4):
            self.assertIn(Card(id=f"wild-{i}", color=WILD_COLOR, value="wild"), deck)
            self.assertIn(
                Card(id=f"wild_draw4-{i}", color=WILD_COLOR, value="wild_draw4"), deck
            )

        # Card is immutable
        with self.assertRaises(Exception):
            deck[0].color = "red"  # type: ignore[misc]

    def test_dealing_2_to_10_players_and_conservation(self) -> None:
        self.assertEqual(MIN_PLAYERS, 2)
        self.assertEqual(MAX_PLAYERS, 10)
        self.assertEqual(INITIAL_HAND_SIZE, 7)

        for n in range(MIN_PLAYERS, MAX_PLAYERS + 1):
            with self.subTest(num_players=n):
                players = [(f"p{i}", f"Player {i}") for i in range(n)]
                game = UnoGame(players, rng=random.Random(100 + n))
                self.assertEqual(game.status, "playing")
                self.assertIsNone(game.winner_id)
                expected_p0 = (
                    9 if game.discard_pile[0].value == "draw2" else INITIAL_HAND_SIZE
                )
                for idx, p in enumerate(game.players):
                    self.assertEqual(
                        len(p.hand),
                        expected_p0 if idx == 0 else INITIAL_HAND_SIZE,
                    )
                    self.assertFalse(p.called_uno)
                all_ids = _all_game_card_ids(game)
                self.assertEqual(len(all_ids), 108)
                self.assertEqual(len(set(all_ids)), 108)

    def test_invalid_player_counts_and_duplicate_ids_raise_game_rule_error(self) -> None:
        self.assertTrue(issubclass(GameRuleError, ValueError))

        for bad_players in [
            [],
            [("p0", "Solo")],
            [(f"p{i}", f"P{i}") for i in range(11)],
            [("dup", "Alice"), ("dup", "Bob")],
        ]:
            with self.subTest(bad_players=len(bad_players)):
                with self.assertRaises(GameRuleError):
                    UnoGame(bad_players, rng=random.Random(1))


class TestInitialDiscardRules(unittest.TestCase):
    def test_wild_draw4_never_initial_discard(self) -> None:
        players = [("p0", "Alice"), ("p1", "Bob")]
        for seed in range(250):
            game = UnoGame(players, rng=random.Random(seed))
            view = game.to_player_view("p0")
            self.assertNotEqual(view["top_card"]["value"], "wild_draw4")
            all_ids = _all_game_card_ids(game)
            self.assertEqual(len(all_ids), 108)
            self.assertEqual(len(set(all_ids)), 108)

    def test_initial_number_card(self) -> None:
        game, pids, _ = _find_initial_discard_game("5", num_players=3)
        view = game.to_player_view(pids[0])
        self.assertEqual(view["active_color"], view["top_card"]["color"])
        self.assertEqual(view["current_turn_player_id"], pids[0])
        self.assertEqual(view["turn_phase"], "play")
        self.assertEqual(view["direction"], 1)

    def test_initial_skip(self) -> None:
        game, pids, _ = _find_initial_discard_game("skip", num_players=3)
        view = game.to_player_view(pids[0])
        self.assertEqual(view["active_color"], view["top_card"]["color"])
        self.assertEqual(view["current_turn_player_id"], pids[1])
        self.assertEqual(view["turn_phase"], "play")

    def test_initial_reverse_3plus_players(self) -> None:
        game, pids, _ = _find_initial_discard_game("reverse", num_players=4)
        view = game.to_player_view(pids[0])
        self.assertEqual(view["active_color"], view["top_card"]["color"])
        self.assertEqual(view["direction"], -1)
        self.assertEqual(view["current_turn_player_id"], pids[3])
        self.assertEqual(view["turn_phase"], "play")

    def test_initial_reverse_2_players_acts_as_skip(self) -> None:
        game, pids, _ = _find_initial_discard_game("reverse", num_players=2)
        view = game.to_player_view(pids[0])
        self.assertEqual(view["direction"], -1)
        self.assertEqual(view["current_turn_player_id"], pids[1])
        self.assertEqual(view["turn_phase"], "play")

    def test_initial_draw2(self) -> None:
        game, pids, _ = _find_initial_discard_game("draw2", num_players=3)
        view = game.to_player_view(pids[0])
        self.assertEqual(view["active_color"], view["top_card"]["color"])
        self.assertEqual(len(view["you"]["hand"]), 9)
        self.assertEqual(view["current_turn_player_id"], pids[1])
        self.assertEqual(view["turn_phase"], "play")

    def test_initial_wild_blocks_play_and_draw_until_color_chosen(self) -> None:
        game, pids, _ = _find_initial_discard_game("wild", num_players=3)
        view = game.to_player_view(pids[0])
        self.assertIsNone(view["active_color"])
        self.assertEqual(view["current_turn_player_id"], pids[0])
        self.assertEqual(view["turn_phase"], "choose_initial_color")
        self.assertEqual(view["you"]["playable_card_ids"], [])

        # Playing or drawing before choosing color fails atomically
        first_card_id = view["you"]["hand"][0]["id"]
        with self.assertRaises(GameRuleError):
            game.play_card(pids[0], first_card_id)
        with self.assertRaises(GameRuleError):
            game.draw_card(pids[0])
        # Wrong player cannot choose initial color
        with self.assertRaises(GameRuleError):
            game.choose_initial_color(pids[1], "red")
        # Invalid color rejected
        with self.assertRaises(GameRuleError):
            game.choose_initial_color(pids[0], "wild")
        with self.assertRaises(GameRuleError):
            game.choose_initial_color(pids[0], "purple")

        self.assertEqual(game.turn_phase, "choose_initial_color")
        self.assertIsNone(game.active_color)

        game.choose_initial_color(pids[0], "green")
        after = game.to_player_view(pids[0])
        self.assertEqual(after["active_color"], "green")
        self.assertEqual(after["turn_phase"], "play")
        self.assertEqual(after["current_turn_player_id"], pids[0])


class TestMoveValidationAndActions(unittest.TestCase):
    def _make_clean_game(self, num_players: int = 3) -> UnoGame:
        players = [(f"p{i}", f"P{i}") for i in range(num_players)]
        game = UnoGame(players, rng=random.Random(7))
        game.status = "playing"
        game.turn_phase = "play"
        game.direction = 1
        game.current_turn_index = 0
        game.drawn_card_id = None
        game.discard_pile = [Card(id="red-3-0", color="red", value="3")]
        game.active_color = "red"
        return game

    def test_is_card_playable_rules(self) -> None:
        top = Card(id="red-5-0", color="red", value="5")
        red_2 = Card(id="red-2-0", color="red", value="2")
        blue_5 = Card(id="blue-5-0", color="blue", value="5")
        blue_7 = Card(id="blue-7-0", color="blue", value="7")
        wild = Card(id="wild-0", color="wild", value="wild")
        wd4 = Card(id="wild_draw4-0", color="wild", value="wild_draw4")

        # Active color None blocks everything
        self.assertFalse(is_card_playable(wild, [wild], top, None))
        self.assertFalse(is_card_playable(red_2, [red_2], top, None))

        # Standard color/value/wild
        self.assertTrue(is_card_playable(red_2, [red_2, blue_7], top, "red"))
        self.assertTrue(is_card_playable(blue_5, [blue_5, blue_7], top, "red"))
        self.assertFalse(is_card_playable(blue_7, [blue_7], top, "red"))
        self.assertTrue(is_card_playable(wild, [red_2, wild], top, "red"))

        # Strict Wild Draw Four legality
        self.assertFalse(is_card_playable(wd4, [red_2, wd4], top, "red"))
        # Matching value in another color or another wild does NOT block wild_draw4
        self.assertTrue(is_card_playable(wd4, [blue_5, wild, wd4], top, "red"))

    def test_illegal_play_card_atomic_rejection(self) -> None:
        game = self._make_clean_game(3)
        p0_hand = [
            Card(id="red-4-0", color="red", value="4"),
            Card(id="blue-7-0", color="blue", value="7"),
            Card(id="wild-0", color="wild", value="wild"),
            Card(id="wild_draw4-0", color="wild", value="wild_draw4"),
        ]
        game.players[0].hand = list(p0_hand)
        game.players[1].hand = [Card(id="green-3-0", color="green", value="3")]

        # Wrong turn
        with self.assertRaises(GameRuleError):
            game.play_card("p1", "green-3-0")
        # Card not in hand
        with self.assertRaises(GameRuleError):
            game.play_card("p0", "green-3-0")
        # Unplayable card
        with self.assertRaises(GameRuleError):
            game.play_card("p0", "blue-7-0")
        # Illegal wild_draw4 because p0 holds red-4-0
        with self.assertRaises(GameRuleError):
            game.play_card("p0", "wild_draw4-0", chosen_color="blue")
        # Wild without valid chosen_color
        with self.assertRaises(GameRuleError):
            game.play_card("p0", "wild-0", chosen_color=None)
        with self.assertRaises(GameRuleError):
            game.play_card("p0", "wild-0", chosen_color="wild")

        # State unchanged
        self.assertEqual(game.players[0].hand, p0_hand)
        self.assertEqual(game.current_turn_index, 0)
        self.assertEqual(game.active_color, "red")

    def test_action_card_skip(self) -> None:
        game = self._make_clean_game(3)
        skip = Card(id="red-skip-0", color="red", value="skip")
        game.players[0].hand = [skip, Card(id="blue-1-0", color="blue", value="1")]
        game.play_card("p0", skip.id)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p2")
        self.assertEqual(game.active_color, "red")

    def test_action_card_reverse_3_players_and_2_players(self) -> None:
        # 3+ players reverses direction and moves 1 step in new direction
        game = self._make_clean_game(4)
        rev = Card(id="red-reverse-0", color="red", value="reverse")
        game.players[0].hand = [rev, Card(id="blue-1-0", color="blue", value="1")]
        game.play_card("p0", rev.id)
        self.assertEqual(game.direction, -1)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p3")

        # 2 players: Reverse acts as Skip (current player plays again)
        game2 = self._make_clean_game(2)
        rev2 = Card(id="red-reverse-1", color="red", value="reverse")
        game2.players[0].hand = [rev2, Card(id="blue-2-0", color="blue", value="2")]
        game2.play_card("p0", rev2.id)
        self.assertEqual(game2.direction, -1)
        self.assertEqual(game2.to_player_view("p0")["current_turn_player_id"], "p0")

    def test_action_card_draw2_resets_target_uno_and_skips(self) -> None:
        game = self._make_clean_game(3)
        d2 = Card(id="red-draw2-0", color="red", value="draw2")
        game.players[0].hand = [d2, Card(id="blue-1-0", color="blue", value="1")]
        game.players[1].hand = [Card(id="yellow-9-0", color="yellow", value="9")]
        game.players[1].called_uno = True
        before_draw_pile = len(game.draw_pile)

        game.play_card("p0", d2.id)
        self.assertEqual(len(game.players[1].hand), 3)
        self.assertFalse(game.players[1].called_uno)
        self.assertEqual(len(game.draw_pile), before_draw_pile - 2)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p2")

    def test_action_card_wild_and_wild_draw4(self) -> None:
        game = self._make_clean_game(3)
        wild = Card(id="wild-0", color="wild", value="wild")
        wd4 = Card(id="wild_draw4-0", color="wild", value="wild_draw4")
        game.players[0].hand = [wild, Card(id="green-1-0", color="green", value="1")]
        game.players[1].hand = [wd4, Card(id="yellow-2-0", color="yellow", value="2")]
        game.players[2].hand = [Card(id="red-8-0", color="red", value="8")]
        game.players[2].called_uno = True

        game.play_card("p0", wild.id, chosen_color="blue")
        self.assertEqual(game.active_color, "blue")
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p1")

        # p1 has no blue card -> wild_draw4 is legal
        game.play_card("p1", wd4.id, chosen_color="yellow")
        self.assertEqual(game.active_color, "yellow")
        self.assertEqual(len(game.players[2].hand), 5)
        self.assertFalse(game.players[2].called_uno)
        # p2 skipped -> back to p0
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p0")


class TestDrawReshuffleUnoAndWin(unittest.TestCase):
    def _make_clean_game(self, num_players: int = 3) -> UnoGame:
        players = [(f"p{i}", f"P{i}") for i in range(num_players)]
        game = UnoGame(players, rng=random.Random(19))
        game.status = "playing"
        game.turn_phase = "play"
        game.direction = 1
        game.current_turn_index = 0
        game.drawn_card_id = None
        game.discard_pile = [Card(id="red-3-0", color="red", value="3")]
        game.active_color = "red"
        return game

    def test_draw_unplayable_advances_turn(self) -> None:
        game = self._make_clean_game(3)
        game.players[0].hand = [Card(id="blue-8-0", color="blue", value="8")]
        unplayable = Card(id="green-9-0", color="green", value="9")
        game.draw_pile = [unplayable]

        game.draw_card("p0")
        self.assertEqual(len(game.players[0].hand), 2)
        self.assertIn(unplayable, game.players[0].hand)
        self.assertEqual(game.turn_phase, "play")
        self.assertIsNone(game.drawn_card_id)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p1")

    def test_draw_playable_enters_decision_and_enforces_drawn_card_only_or_pass(self) -> None:
        game = self._make_clean_game(3)
        other_playable = Card(id="red-1-0", color="red", value="1")
        drawn = Card(id="red-7-0", color="red", value="7")
        game.players[0].hand = [other_playable, Card(id="blue-2-0", color="blue", value="2")]
        game.draw_pile = [drawn]

        game.draw_card("p0")
        view = game.to_player_view("p0")
        self.assertEqual(view["turn_phase"], "drawn_card_decision")
        self.assertEqual(view["you"]["drawn_card_id"], drawn.id)
        self.assertEqual(view["you"]["playable_card_ids"], [drawn.id])
        self.assertEqual(view["current_turn_player_id"], "p0")

        # Cannot draw again or play a different card during drawn_card_decision
        with self.assertRaises(GameRuleError):
            game.draw_card("p0")
        with self.assertRaises(GameRuleError):
            game.play_card("p0", other_playable.id)

        # Play drawn card succeeds
        game.play_card("p0", drawn.id)
        self.assertEqual(game.turn_phase, "play")
        self.assertIsNone(game.drawn_card_id)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p1")

    def test_draw_playable_then_pass_turn(self) -> None:
        game = self._make_clean_game(3)
        drawn = Card(id="wild-0", color="wild", value="wild")
        game.players[0].hand = [Card(id="blue-2-0", color="blue", value="2")]
        game.draw_pile = [drawn]

        # pass_turn invalid in play phase
        with self.assertRaises(GameRuleError):
            game.pass_turn("p0")

        game.draw_card("p0")
        self.assertEqual(game.turn_phase, "drawn_card_decision")

        # Wrong player cannot pass
        with self.assertRaises(GameRuleError):
            game.pass_turn("p1")

        game.pass_turn("p0")
        self.assertEqual(game.turn_phase, "play")
        self.assertIsNone(game.drawn_card_id)
        self.assertIn(drawn, game.players[0].hand)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p1")

    def test_discard_pile_reshuffle_when_draw_pile_empties(self) -> None:
        game = self._make_clean_game(3)
        recycled_a = Card(id="blue-4-0", color="blue", value="4")
        recycled_b = Card(id="green-6-0", color="green", value="6")
        top = Card(id="red-9-0", color="red", value="9")
        game.draw_pile = []
        game.discard_pile = [recycled_a, recycled_b, top]
        game.active_color = "red"
        game.players[0].hand = [Card(id="yellow-2-0", color="yellow", value="2")]

        game.draw_card("p0")
        self.assertEqual(game.discard_pile, [top])
        self.assertEqual(len(game.draw_pile), 1)
        self.assertEqual(len(game.players[0].hand), 2)
        drawn = game.players[0].hand[-1]
        self.assertIn(drawn.id, {recycled_a.id, recycled_b.id})

    def test_exhausted_deck_and_discard_resets_uno_and_advances_turn(self) -> None:
        game = self._make_clean_game(2)
        top = Card(id="red-9-0", color="red", value="9")
        game.draw_pile = []
        game.discard_pile = [top]
        game.players[0].hand = [
            Card(id="blue-2-0", color="blue", value="2"),
            Card(id="green-4-0", color="green", value="4"),
        ]
        game.call_uno("p0")
        self.assertTrue(game.players[0].called_uno)

        game.draw_card("p0")
        self.assertFalse(game.players[0].called_uno)
        self.assertEqual(len(game.players[0].hand), 2)
        self.assertEqual(game.turn_phase, "play")
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p1")

    def test_uno_proactive_reactive_catch_and_validation(self) -> None:
        game = self._make_clean_game(3)
        c1 = Card(id="red-4-0", color="red", value="4")
        c2 = Card(id="blue-5-0", color="blue", value="5")
        c3 = Card(id="green-6-0", color="green", value="6")

        # Cannot call UNO with 3 cards
        game.players[0].hand = [c1, c2, c3]
        with self.assertRaises(GameRuleError):
            game.call_uno("p0")

        # Cannot proactively call UNO at 2 cards when not your turn
        game.players[1].hand = [c1, c2]
        with self.assertRaises(GameRuleError):
            game.call_uno("p1")

        # Proactive UNO at 2 cards on own turn persists at 1 card
        game.players[0].hand = [c1, c2]
        game.call_uno("p0")
        self.assertTrue(game.players[0].called_uno)
        # Double call fails
        with self.assertRaises(GameRuleError):
            game.call_uno("p0")

        game.play_card("p0", c1.id)
        self.assertEqual(len(game.players[0].hand), 1)
        self.assertTrue(game.players[0].called_uno)
        self.assertFalse(
            game.to_player_view("p1")["players"][0]["uno_vulnerable"]
        )
        # Catching a called UNO player fails
        with self.assertRaises(GameRuleError):
            game.catch_uno("p1", "p0")

        # Reactive UNO and Catch UNO penalty (+2 cards without disrupting turn)
        p1_play = Card(id="red-7-0", color="red", value="7")
        p1_rem = Card(id="yellow-8-0", color="yellow", value="8")
        game.players[1].hand = [p1_play, p1_rem]
        game.play_card("p1", p1_play.id)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p2")
        self.assertFalse(game.players[1].called_uno)
        p1_entry = [p for p in game.to_player_view("p2")["players"] if p["id"] == "p1"][0]
        self.assertTrue(p1_entry["uno_vulnerable"])

        # Catching self fails
        with self.assertRaises(GameRuleError):
            game.catch_uno("p1", "p1")

        # p2 catches p1 before p1 reacts
        game.catch_uno("p2", "p1")
        self.assertEqual(len(game.players[1].hand), 3)
        self.assertFalse(game.players[1].called_uno)
        # Turn order not disrupted
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p2")

        # Catching >1 card player fails
        with self.assertRaises(GameRuleError):
            game.catch_uno("p0", "p1")

        # Reactive call_uno at 1 card succeeds before being caught
        p2_play = Card(id="red-8-0", color="red", value="8")
        p2_rem = Card(id="green-1-0", color="green", value="1")
        game.players[2].hand = [p2_play, p2_rem]
        game.play_card("p2", p2_play.id)
        self.assertFalse(game.players[2].called_uno)
        game.call_uno("p2")
        self.assertTrue(game.players[2].called_uno)
        with self.assertRaises(GameRuleError):
            game.catch_uno("p0", "p2")

    def test_play_card_call_uno_flag_and_win_detection(self) -> None:
        game = self._make_clean_game(2)
        c1 = Card(id="red-1-0", color="red", value="1")
        c2 = Card(id="wild-0", color="wild", value="wild")
        game.players[0].hand = [c1, c2]
        game.players[1].hand = [Card(id="blue-9-0", color="blue", value="9")]

        # Play down to 1 card with call_uno=True
        game.play_card("p0", c1.id, call_uno=True)
        self.assertTrue(game.players[0].called_uno)

        # In 2-player game, p1 plays unrelated turn or passes via draw
        game.draw_pile = [Card(id="green-5-0", color="green", value="5")]
        game.draw_card("p1")

        # p0 plays final wild card to win
        game.play_card("p0", c2.id, chosen_color="yellow")
        self.assertEqual(game.status, "finished")
        self.assertEqual(game.turn_phase, "game_over")
        self.assertEqual(game.winner_id, "p0")

        view = game.to_player_view("p1")
        self.assertEqual(view["status"], "finished")
        self.assertEqual(view["turn_phase"], "game_over")
        self.assertEqual(view["winner_id"], "p0")
        self.assertEqual(view["winner_name"], "P0")
        self.assertEqual(view["active_color"], "yellow")
        self.assertEqual(view["you"]["playable_card_ids"], [])

        # Actions blocked after game over
        with self.assertRaises(GameRuleError):
            game.draw_card("p1")
        with self.assertRaises(GameRuleError):
            game.play_card("p1", "blue-9-0")
        with self.assertRaises(GameRuleError):
            game.call_uno("p1")


class TestRemovePlayerAndPrivacy(unittest.TestCase):
    def test_remove_player_2_players_grants_win(self) -> None:
        game = UnoGame([("p0", "Alice"), ("p1", "Bob")], rng=random.Random(3))
        removed_cards = list(game.players[0].hand)
        orig_top = game.draw_pile[-1]

        game.remove_player("p0")
        self.assertEqual(game.status, "finished")
        self.assertEqual(game.turn_phase, "game_over")
        self.assertEqual(game.winner_id, "p1")
        self.assertIsNone(game.drawn_card_id)
        for card in removed_cards:
            self.assertIn(card, game.draw_pile)
        self.assertEqual(game.draw_pile[-1], orig_top)

    def test_remove_player_direction_forward_and_backward(self) -> None:
        # Forward direction: removing current player p1 -> p2 becomes current
        game = UnoGame(
            [("p0", "A"), ("p1", "B"), ("p2", "C"), ("p3", "D")],
            rng=random.Random(5),
        )
        game.turn_phase = "drawn_card_decision"
        game.drawn_card_id = game.players[1].hand[0].id
        game.direction = 1
        game.current_turn_index = 1
        game.remove_player("p1")
        self.assertEqual(game.turn_phase, "play")
        self.assertIsNone(game.drawn_card_id)
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p2")

        # Reverse direction: removing current player p2 -> p1 becomes current
        game.direction = -1
        game.current_turn_index = 1  # p2 is at index 1 after p1 removed
        game.remove_player("p2")
        self.assertEqual(game.to_player_view("p0")["current_turn_player_id"], "p0")

        # Removing player before current_turn_index keeps active player
        game2 = UnoGame(
            [("p0", "A"), ("p1", "B"), ("p2", "C")], rng=random.Random(6)
        )
        game2.turn_phase = "play"
        game2.current_turn_index = 2
        game2.remove_player("p0")
        self.assertEqual(game2.to_player_view("p2")["current_turn_player_id"], "p2")

    def test_remove_player_preserves_choose_initial_color(self) -> None:
        game, pids, _ = _find_initial_discard_game("wild", num_players=3)
        self.assertEqual(game.turn_phase, "choose_initial_color")
        self.assertEqual(game.to_player_view(pids[0])["current_turn_player_id"], pids[0])

        game.remove_player(pids[0])
        view = game.to_player_view(pids[1])
        self.assertEqual(view["turn_phase"], "choose_initial_color")
        self.assertIsNone(view["active_color"])
        self.assertEqual(view["current_turn_player_id"], pids[1])

        game.choose_initial_color(pids[1], "blue")
        self.assertEqual(game.active_color, "blue")
        self.assertEqual(game.turn_phase, "play")

    def test_remove_player_invalid_raises(self) -> None:
        game = UnoGame([("p0", "A"), ("p1", "B")], rng=random.Random(1))
        with self.assertRaises(GameRuleError):
            game.remove_player("unknown")
        game.remove_player("p0")
        with self.assertRaises(GameRuleError):
            game.remove_player("p1")

    def test_to_player_view_never_leaks_opponent_cards(self) -> None:
        game = UnoGame(
            [("p0", "Alice"), ("p1", "Bob"), ("p2", "Charlie")],
            rng=random.Random(11),
        )
        # Ensure we test in play phase
        if game.turn_phase == "choose_initial_color":
            game.choose_initial_color("p0", "red")

        hands_by_id = {p.id: {c.id for c in p.hand} for p in game.players}
        for viewer in game.players:
            view = game.to_player_view(viewer.id)
            self.assertEqual(view["you"]["id"], viewer.id)
            self.assertEqual({c["id"] for c in view["you"]["hand"]}, hands_by_id[viewer.id])

            if viewer.id != view["current_turn_player_id"]:
                self.assertEqual(view["you"]["playable_card_ids"], [])
                self.assertIsNone(view["you"]["drawn_card_id"])

            for entry in view["players"]:
                self.assertNotIn("hand", entry)
                self.assertNotIn("playable_card_ids", entry)
                self.assertNotIn("drawn_card_id", entry)

            all_strings = set(_recursive_collect_strings(view))
            for other in game.players:
                if other.id != viewer.id:
                    leaked = all_strings & hands_by_id[other.id]
                    self.assertEqual(
                        leaked,
                        set(),
                        f"Viewer {viewer.id} view leaked cards of {other.id}: {leaked}",
                    )


if __name__ == "__main__":
    unittest.main()
