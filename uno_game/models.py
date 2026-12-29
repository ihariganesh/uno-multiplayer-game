"""Data models, constants, and deck construction for the Uno game engine."""

from __future__ import annotations

from dataclasses import dataclass

VALID_COLORS: tuple[str, ...] = ("red", "yellow", "green", "blue")
WILD_COLOR: str = "wild"
NUMBER_VALUES: tuple[str, ...] = ("0", "1", "2", "3", "4", "5", "6", "7", "8", "9")
COLORED_ACTION_VALUES: tuple[str, ...] = ("skip", "reverse", "draw2")
WILD_VALUES: tuple[str, ...] = ("wild", "wild_draw4")

MIN_PLAYERS: int = 2
MAX_PLAYERS: int = 10
INITIAL_HAND_SIZE: int = 7
MAX_ACTION_LOG: int = 30


class GameRuleError(ValueError):
    """Raised when an action violates Uno game rules or turn state."""


@dataclass(frozen=True, slots=True)
class Card:
    """Immutable representation of a single Uno card."""

    id: str
    color: str
    value: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "color": self.color, "value": self.value}


@dataclass(slots=True)
class PlayerState:
    """Mutable per-player state inside an active UnoGame."""

    id: str
    name: str
    hand: list[Card]
    called_uno: bool = False


def create_standard_deck() -> list[Card]:
    """Create the standard 108-card Uno deck with unique card IDs."""
    deck: list[Card] = []

    for color in VALID_COLORS:
        deck.append(Card(id=f"{color}-0-0", color=color, value="0"))
        for value in NUMBER_VALUES[1:]:
            for copy_idx in range(2):
                deck.append(Card(id=f"{color}-{value}-{copy_idx}", color=color, value=value))
        for value in COLORED_ACTION_VALUES:
            for copy_idx in range(2):
                deck.append(Card(id=f"{color}-{value}-{copy_idx}", color=color, value=value))

    for value in WILD_VALUES:
        for copy_idx in range(4):
            deck.append(Card(id=f"{value}-{copy_idx}", color=WILD_COLOR, value=value))

    return deck
