"""Pure standard-library Uno rules engine."""

from __future__ import annotations

import random
from typing import Any

from .models import (
    INITIAL_HAND_SIZE,
    MAX_ACTION_LOG,
    MAX_PLAYERS,
    MIN_PLAYERS,
    NUMBER_VALUES,
    VALID_COLORS,
    WILD_COLOR,
    Card,
    GameRuleError,
    PlayerState,
    create_standard_deck,
)


def is_card_playable(
    card: Card,
    hand: list[Card],
    top_card: Card,
    active_color: str | None,
) -> bool:
    """Return whether `card` can legally be played given `hand`, `top_card`, and `active_color`."""
    if active_color is None:
        return False
    if card.value == "wild":
        return True
    if card.value == "wild_draw4":
        return not any(c.color == active_color for c in hand)
    return card.color == active_color or card.value == top_card.value


def _format_card_label(card: Card) -> str:
    labels = {
        "skip": "Skip",
        "reverse": "Reverse",
        "draw2": "Draw Two",
        "wild": "Wild",
        "wild_draw4": "Wild Draw Four",
    }
    name = labels.get(card.value, card.value)
    if card.color == WILD_COLOR:
        return name
    return f"{card.color.capitalize()} {name}"


class UnoGame:
    """Stateful Uno match enforcing official rules and hidden-hand view sanitization."""

    def __init__(
        self,
        players: list[tuple[str, str]],
        rng: random.Random | None = None,
    ) -> None:
        if len(players) < MIN_PLAYERS or len(players) > MAX_PLAYERS:
            raise GameRuleError(
                f"Uno requires between {MIN_PLAYERS} and {MAX_PLAYERS} players (got {len(players)})"
            )

        seen_ids: set[str] = set()
        self.players: list[PlayerState] = []
        for player_id, player_name in players:
            if not player_id or not isinstance(player_id, str):
                raise GameRuleError("Player ID must be a non-empty string")
            if player_id in seen_ids:
                raise GameRuleError(f"Duplicate player ID: {player_id}")
            seen_ids.add(player_id)
            self.players.append(PlayerState(id=player_id, name=player_name, hand=[]))

        self._rng: random.Random = rng if rng is not None else random.Random()
        self.draw_pile: list[Card] = create_standard_deck()
        self._rng.shuffle(self.draw_pile)
        self.discard_pile: list[Card] = []

        # Deal 7 cards to each player round-robin.
        for _ in range(INITIAL_HAND_SIZE):
            for player in self.players:
                player.hand.append(self.draw_pile.pop())

        self.status: str = "playing"
        self.direction: int = 1
        self.current_turn_index: int = 0
        self.active_color: str | None = None
        self.turn_phase: str = "play"
        self.drawn_card_id: str | None = None
        self.winner_id: str | None = None
        self.last_action: str = ""
        self.action_log: list[str] = []

        self._setup_initial_discard()

    def _setup_initial_discard(self) -> None:
        card = self.draw_pile.pop()
        while card.value == "wild_draw4":
            self.draw_pile.append(card)
            self._rng.shuffle(self.draw_pile)
            card = self.draw_pile.pop()

        self.discard_pile.append(card)
        n = len(self.players)
        first_player = self.players[0]

        if card.value in NUMBER_VALUES:
            self.active_color = card.color
            self.current_turn_index = 0
            self.turn_phase = "play"
            self._record_action(
                f"Game started! Top card is {_format_card_label(card)}. {first_player.name}'s turn."
            )
        elif card.value == "skip":
            self.active_color = card.color
            self.current_turn_index = 1 % n
            self.turn_phase = "play"
            next_player = self.players[self.current_turn_index]
            self._record_action(
                f"Game started with {_format_card_label(card)}! "
                f"{first_player.name} is skipped. {next_player.name}'s turn."
            )
        elif card.value == "reverse":
            self.active_color = card.color
            self.direction = -1
            self.current_turn_index = (0 + self.direction) % n
            self.turn_phase = "play"
            next_player = self.players[self.current_turn_index]
            self._record_action(
                f"Game started with {_format_card_label(card)}! "
                f"Direction reversed. {next_player.name}'s turn."
            )
        elif card.value == "draw2":
            self.active_color = card.color
            drawn = self._draw_cards(2)
            first_player.hand.extend(drawn)
            self.current_turn_index = 1 % n
            self.turn_phase = "play"
            next_player = self.players[self.current_turn_index]
            self._record_action(
                f"Game started with {_format_card_label(card)}! "
                f"{first_player.name} draws {len(drawn)} and is skipped. {next_player.name}'s turn."
            )
        elif card.value == "wild":
            self.active_color = None
            self.current_turn_index = 0
            self.turn_phase = "choose_initial_color"
            self._record_action(
                f"Game started with Wild! {first_player.name} must choose the starting color."
            )
        else:  # pragma: no cover - defensive fallback
            raise GameRuleError(f"Unexpected initial discard card: {card.value}")

    @property
    def current_turn_player_id(self) -> str | None:
        if self.status != "playing" or not self.players:
            return None
        return self.players[self.current_turn_index].id

    def _get_player(self, player_id: str) -> PlayerState:
        for player in self.players:
            if player.id == player_id:
                return player
        raise GameRuleError(f"Unknown player: {player_id}")

    def _record_action(self, description: str) -> str:
        self.last_action = description
        self.action_log.append(description)
        if len(self.action_log) > MAX_ACTION_LOG:
            self.action_log = self.action_log[-MAX_ACTION_LOG:]
        return description

    def _advance_turn(self, steps: int = 1) -> None:
        n = len(self.players)
        self.current_turn_index = (self.current_turn_index + steps * self.direction) % n

    def _draw_cards(self, count: int) -> list[Card]:
        drawn: list[Card] = []
        for _ in range(count):
            if not self.draw_pile:
                if len(self.discard_pile) > 1:
                    top = self.discard_pile[-1]
                    recycled = self.discard_pile[:-1]
                    self._rng.shuffle(recycled)
                    self.draw_pile = recycled
                    self.discard_pile = [top]
                else:
                    break
            drawn.append(self.draw_pile.pop())
        return drawn

    def _require_active_turn(self, player_id: str, allowed_phases: tuple[str, ...]) -> PlayerState:
        if self.status != "playing":
            raise GameRuleError("Game is not currently active")
        player = self._get_player(player_id)
        if player_id != self.current_turn_player_id:
            raise GameRuleError("It is not your turn")
        if self.turn_phase not in allowed_phases:
            raise GameRuleError(f"Action not allowed during turn phase '{self.turn_phase}'")
        return player

    def choose_initial_color(self, player_id: str, color: str) -> str:
        player = self._require_active_turn(player_id, ("choose_initial_color",))
        if color not in VALID_COLORS:
            raise GameRuleError(f"Invalid color '{color}'; must be one of {VALID_COLORS}")

        self.active_color = color
        self.turn_phase = "play"
        return self._record_action(
            f"{player.name} chose {color} as the starting color."
        )

    def play_card(
        self,
        player_id: str,
        card_id: str,
        chosen_color: str | None = None,
        call_uno: bool = False,
    ) -> str:
        player = self._require_active_turn(player_id, ("play", "drawn_card_decision"))

        if self.turn_phase == "drawn_card_decision" and card_id != self.drawn_card_id:
            raise GameRuleError("During drawn card decision, you may only play the drawn card")

        card_index: int | None = None
        card: Card | None = None
        for idx, candidate in enumerate(player.hand):
            if candidate.id == card_id:
                card_index = idx
                card = candidate
                break
        if card is None or card_index is None:
            raise GameRuleError("Card is not in your hand")

        top_card = self.discard_pile[-1]
        if not is_card_playable(card, player.hand, top_card, self.active_color):
            raise GameRuleError(f"Card {_format_card_label(card)} cannot be played right now")

        if card.color == WILD_COLOR:
            if chosen_color not in VALID_COLORS:
                raise GameRuleError(
                    f"Must choose a valid color ({', '.join(VALID_COLORS)}) for a Wild card"
                )
            next_active_color = chosen_color
        else:
            next_active_color = card.color

        # All validation succeeded; apply atomic state updates.
        player.hand.pop(card_index)
        self.drawn_card_id = None
        self.discard_pile.append(card)
        self.active_color = next_active_color

        if len(player.hand) == 1:
            if call_uno:
                player.called_uno = True
        else:
            player.called_uno = False

        uno_suffix = " and called UNO!" if (len(player.hand) == 1 and player.called_uno) else ""
        color_suffix = f" (chosen color: {next_active_color})" if card.color == WILD_COLOR else ""

        if len(player.hand) == 0:
            player.called_uno = False
            self.status = "finished"
            self.turn_phase = "game_over"
            self.winner_id = player.id
            return self._record_action(
                f"{player.name} played {_format_card_label(card)}{color_suffix} and won the game!"
            )

        n = len(self.players)
        effect_note = ""
        if card.value in NUMBER_VALUES:
            self._advance_turn(1)
        elif card.value == "skip":
            skipped = self.players[(self.current_turn_index + self.direction) % n]
            effect_note = f" {skipped.name} is skipped."
            self._advance_turn(2)
        elif card.value == "reverse":
            self.direction *= -1
            if n == 2:
                effect_note = f" {player.name} plays again."
                self._advance_turn(2)
            else:
                effect_note = " Direction reversed."
                self._advance_turn(1)
        elif card.value == "draw2":
            victim = self.players[(self.current_turn_index + self.direction) % n]
            drawn = self._draw_cards(2)
            victim.hand.extend(drawn)
            victim.called_uno = False
            effect_note = f" {victim.name} draws {len(drawn)} and is skipped."
            self._advance_turn(2)
        elif card.value == "wild":
            self._advance_turn(1)
        elif card.value == "wild_draw4":
            victim = self.players[(self.current_turn_index + self.direction) % n]
            drawn = self._draw_cards(4)
            victim.hand.extend(drawn)
            victim.called_uno = False
            effect_note = f" {victim.name} draws {len(drawn)} and is skipped."
            self._advance_turn(2)
        else:  # pragma: no cover - defensive fallback
            raise GameRuleError(f"Unsupported card value: {card.value}")

        self.turn_phase = "play"
        return self._record_action(
            f"{player.name} played {_format_card_label(card)}{color_suffix}{uno_suffix}.{effect_note}"
        )

    def draw_card(self, player_id: str) -> str:
        player = self._require_active_turn(player_id, ("play",))

        # Reset UNO status immediately before checking deck exhaustion so a proactive
        # UNO call at 2 cards cannot survive an empty-deck draw.
        player.called_uno = False

        drawn = self._draw_cards(1)
        if not drawn:
            self._advance_turn(1)
            self.turn_phase = "play"
            return self._record_action(
                f"{player.name} tried to draw, but the deck is empty. Turn passed."
            )

        card = drawn[0]
        player.hand.append(card)
        top_card = self.discard_pile[-1]

        if is_card_playable(card, player.hand, top_card, self.active_color):
            self.turn_phase = "drawn_card_decision"
            self.drawn_card_id = card.id
            return self._record_action(
                f"{player.name} drew a playable card and may play it or pass."
            )

        self._advance_turn(1)
        self.turn_phase = "play"
        return self._record_action(f"{player.name} drew 1 card.")

    def pass_turn(self, player_id: str) -> str:
        player = self._require_active_turn(player_id, ("drawn_card_decision",))
        player.called_uno = False
        self.drawn_card_id = None
        self.turn_phase = "play"
        self._advance_turn(1)
        return self._record_action(f"{player.name} kept the drawn card and passed.")

    def call_uno(self, player_id: str) -> str:
        if self.status != "playing":
            raise GameRuleError("Game is not currently active")
        player = self._get_player(player_id)
        if player.called_uno:
            raise GameRuleError("UNO has already been called")

        can_reactive = len(player.hand) == 1
        can_proactive = len(player.hand) == 2 and player_id == self.current_turn_player_id
        if not (can_reactive or can_proactive):
            raise GameRuleError(
                "You can only call UNO with 1 card, or with 2 cards on your turn"
            )

        player.called_uno = True
        return self._record_action(f"{player.name} called UNO!")

    def catch_uno(self, catcher_id: str, target_id: str) -> str:
        if self.status != "playing":
            raise GameRuleError("Game is not currently active")
        catcher = self._get_player(catcher_id)
        target = self._get_player(target_id)
        if catcher_id == target_id:
            raise GameRuleError("You cannot catch yourself")
        if not (len(target.hand) == 1 and not target.called_uno):
            raise GameRuleError("Target player is not vulnerable to UNO catch")

        drawn = self._draw_cards(2)
        target.hand.extend(drawn)
        target.called_uno = False
        return self._record_action(
            f"{catcher.name} caught {target.name} not calling UNO! "
            f"{target.name} draws {len(drawn)} penalty cards."
        )

    def remove_player(self, player_id: str) -> str:
        if self.status != "playing":
            raise GameRuleError("Game is not currently active")

        idx: int | None = None
        for i, p in enumerate(self.players):
            if p.id == player_id:
                idx = i
                break
        if idx is None:
            raise GameRuleError(f"Unknown player: {player_id}")

        removed = self.players.pop(idx)
        self.draw_pile = list(removed.hand) + self.draw_pile

        if len(self.players) == 1:
            winner = self.players[0]
            self.status = "finished"
            self.turn_phase = "game_over"
            self.winner_id = winner.id
            self.drawn_card_id = None
            self.current_turn_index = 0
            return self._record_action(
                f"{removed.name} left the game. {winner.name} wins!"
            )

        if idx < self.current_turn_index:
            self.current_turn_index -= 1
        elif idx == self.current_turn_index:
            self.drawn_card_id = None
            if self.turn_phase == "drawn_card_decision":
                self.turn_phase = "play"
            if self.direction == 1:
                self.current_turn_index = idx % len(self.players)
            else:
                self.current_turn_index = (idx - 1) % len(self.players)

        return self._record_action(f"{removed.name} left the game.")

    def to_player_view(self, viewer_id: str) -> dict[str, Any]:
        viewer = self._get_player(viewer_id)
        top_card = self.discard_pile[-1]
        current_player_id = self.current_turn_player_id
        is_viewer_turn = self.status == "playing" and viewer.id == current_player_id

        if not is_viewer_turn:
            playable_card_ids: list[str] = []
        elif self.turn_phase == "play":
            playable_card_ids = [
                c.id
                for c in viewer.hand
                if is_card_playable(c, viewer.hand, top_card, self.active_color)
            ]
        elif self.turn_phase == "drawn_card_decision":
            playable_card_ids = [self.drawn_card_id] if self.drawn_card_id is not None else []
        else:
            playable_card_ids = []

        winner_name: str | None = None
        if self.winner_id is not None:
            for p in self.players:
                if p.id == self.winner_id:
                    winner_name = p.name
                    break

        return {
            "status": self.status,
            "turn_phase": self.turn_phase,
            "you": {
                "id": viewer.id,
                "name": viewer.name,
                "hand": [card.to_dict() for card in viewer.hand],
                "playable_card_ids": playable_card_ids,
                "drawn_card_id": self.drawn_card_id if is_viewer_turn else None,
                "called_uno": viewer.called_uno,
            },
            "players": [
                {
                    "id": p.id,
                    "name": p.name,
                    "card_count": len(p.hand),
                    "called_uno": p.called_uno,
                    "uno_vulnerable": (
                        self.status == "playing" and len(p.hand) == 1 and not p.called_uno
                    ),
                }
                for p in self.players
            ],
            "top_card": top_card.to_dict(),
            "active_color": self.active_color,
            "direction": self.direction,
            "current_turn_player_id": current_player_id,
            "draw_pile_count": len(self.draw_pile),
            "discard_pile_count": len(self.discard_pile),
            "winner_id": self.winner_id,
            "winner_name": winner_name,
            "last_action": self.last_action,
            "action_log": list(self.action_log),
        }
