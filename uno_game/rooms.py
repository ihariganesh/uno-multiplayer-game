"""Multiplayer room management and protocol state assembly."""

from __future__ import annotations

import random
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from uno_game.engine import GameRuleError, UnoGame
from uno_game.models import MAX_PLAYERS, MIN_PLAYERS

ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6
MAX_ACTION_LOG_ENTRIES = 30
MAX_PLAYER_NAME_LENGTH = 24
MAX_CHAT_TEXT_LENGTH = 240
MAX_CHAT_HISTORY = 50

# Canonical error codes
INVALID_JSON = "INVALID_JSON"
INVALID_ACTION = "INVALID_ACTION"
ROOM_NOT_FOUND = "ROOM_NOT_FOUND"
ROOM_FULL = "ROOM_FULL"
GAME_IN_PROGRESS = "GAME_IN_PROGRESS"
UNAUTHORIZED = "UNAUTHORIZED"
GAME_RULE_ERROR = "GAME_RULE_ERROR"

ERROR_CODES: tuple[str, ...] = (
    INVALID_JSON,
    INVALID_ACTION,
    ROOM_NOT_FOUND,
    ROOM_FULL,
    GAME_IN_PROGRESS,
    UNAUTHORIZED,
    GAME_RULE_ERROR,
)


class RoomError(Exception):
    """Domain error carrying a canonical protocol error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_room_code(room_code: str) -> str:
    """Normalize room codes by stripping whitespace and uppercasing."""
    if not isinstance(room_code, str):
        raise RoomError(INVALID_ACTION, "room_code must be a string")
    return room_code.strip().upper()


def validate_player_name(raw_name: str) -> str:
    """Strip and validate a player name (1..24 characters)."""
    if not isinstance(raw_name, str):
        raise RoomError(INVALID_ACTION, "player_name must be a string")
    name = raw_name.strip()
    if not (1 <= len(name) <= MAX_PLAYER_NAME_LENGTH):
        raise RoomError(
            GAME_RULE_ERROR,
            f"Player name must be between 1 and {MAX_PLAYER_NAME_LENGTH} characters",
        )
    return name


@dataclass(slots=True)
class RoomPlayer:
    """A seated player inside a multiplayer room."""

    id: str
    name: str
    player_token: str = field(repr=False)
    is_host: bool = False
    connected: bool = False
    ws: Any = field(default=None, repr=False, compare=False)

    @property
    def token(self) -> str:
        return self.player_token


class Room:
    """Multiplayer room coordinating lobby state, players, and an UnoGame instance."""

    def __init__(
        self,
        code: str,
        rng: random.Random | None = None,
    ) -> None:
        self.code = code
        self._rng = rng
        self.players: list[RoomPlayer] = []
        self.status: str = "lobby"
        self.game: UnoGame | None = None
        self.last_action: str = ""
        self.action_log: list[str] = []
        self.chat_messages: list[dict[str, Any]] = []
        self._next_chat_seq: int = 1

    def _record_action(self, message: str) -> None:
        self.last_action = message
        self.action_log.append(message)
        if len(self.action_log) > MAX_ACTION_LOG_ENTRIES:
            self.action_log = self.action_log[-MAX_ACTION_LOG_ENTRIES:]

    def get_player(self, player_id: str) -> RoomPlayer | None:
        for player in self.players:
            if player.id == player_id:
                return player
        return None

    def get_player_by_token(self, token: str) -> RoomPlayer | None:
        if not isinstance(token, str) or not token:
            return None
        for player in self.players:
            if secrets.compare_digest(player.player_token, token):
                return player
        return None

    def add_player(self, player_name: str, ws: Any = None, is_host: bool = False) -> RoomPlayer:
        if self.status != "lobby":
            raise RoomError(GAME_IN_PROGRESS, "Game is already in progress")
        if len(self.players) >= MAX_PLAYERS:
            raise RoomError(ROOM_FULL, f"Room is full (maximum {MAX_PLAYERS} players)")

        name = validate_player_name(player_name)
        name_lower = name.casefold()
        if any(existing.name.casefold() == name_lower for existing in self.players):
            raise RoomError(GAME_RULE_ERROR, "Player name already taken in this room")

        player = RoomPlayer(
            id=secrets.token_hex(6),
            name=name,
            player_token=secrets.token_hex(16),
            is_host=is_host,
            connected=ws is not None,
            ws=ws,
        )
        self.players.append(player)
        if is_host:
            self._record_action(f"{player.name} created the room")
        else:
            self._record_action(f"{player.name} joined the lobby")
        return player

    def start_game(self, requester_id: str) -> None:
        requester = self.get_player(requester_id)
        if requester is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")
        if not requester.is_host:
            raise RoomError(UNAUTHORIZED, "Only the host can start the game")
        if self.status != "lobby":
            raise RoomError(GAME_RULE_ERROR, "Game has already started")
        if not (MIN_PLAYERS <= len(self.players) <= MAX_PLAYERS):
            raise RoomError(
                GAME_RULE_ERROR,
                f"Need between {MIN_PLAYERS} and {MAX_PLAYERS} players to start",
            )

        player_specs = [(p.id, p.name) for p in self.players]
        try:
            self.game = UnoGame(player_specs, rng=self._rng)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status

    def play_again(self, requester_id: str) -> None:
        requester = self.get_player(requester_id)
        if requester is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")
        if self.status != "finished":
            raise RoomError(GAME_RULE_ERROR, "Game is not finished")
        if not (MIN_PLAYERS <= len(self.players) <= MAX_PLAYERS):
            raise RoomError(GAME_RULE_ERROR, "Need at least 2 players to play again")

        player_specs = [(p.id, p.name) for p in self.players]
        try:
            self.game = UnoGame(player_specs, rng=self._rng)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status

    def leave_room(self, player_id: str) -> bool:
        """Remove a player from the room. Returns True if the room is now empty."""
        idx = -1
        target: RoomPlayer | None = None
        for i, player in enumerate(self.players):
            if player.id == player_id:
                idx = i
                target = player
                break

        if target is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")

        if self.status == "playing" and self.game is not None:
            try:
                self.game.remove_player(player_id)
            except GameRuleError as exc:
                raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
            if self.game.status == "finished":
                self.status = "finished"

        self.players.pop(idx)
        target.connected = False
        target.ws = None

        if not self.players:
            return True

        if target.is_host:
            target.is_host = False
            self.players[0].is_host = True

        if self.status == "lobby":
            self._record_action(f"{target.name} left the lobby")

        return False

    def _require_playing_player(self, player_id: str) -> RoomPlayer:
        player = self.get_player(player_id)
        if player is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")
        if self.status != "playing" or self.game is None:
            raise RoomError(GAME_RULE_ERROR, "Game is not currently in progress")
        return player

    def choose_initial_color(self, player_id: str, color: str) -> str:
        self._require_playing_player(player_id)
        assert self.game is not None
        try:
            desc = self.game.choose_initial_color(player_id, color)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def play_card(
        self,
        player_id: str,
        card_id: str,
        chosen_color: str | None = None,
        call_uno: bool = False,
    ) -> str:
        self._require_playing_player(player_id)
        assert self.game is not None
        try:
            desc = self.game.play_card(
                player_id,
                card_id,
                chosen_color=chosen_color,
                call_uno=call_uno,
            )
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def draw_card(self, player_id: str) -> str:
        self._require_playing_player(player_id)
        assert self.game is not None
        try:
            desc = self.game.draw_card(player_id)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def pass_turn(self, player_id: str) -> str:
        self._require_playing_player(player_id)
        assert self.game is not None
        try:
            desc = self.game.pass_turn(player_id)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def call_uno(self, player_id: str) -> str:
        self._require_playing_player(player_id)
        assert self.game is not None
        try:
            desc = self.game.call_uno(player_id)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def catch_uno(self, catcher_id: str, target_id: str) -> str:
        self._require_playing_player(catcher_id)
        assert self.game is not None
        try:
            desc = self.game.catch_uno(catcher_id, target_id)
        except GameRuleError as exc:
            raise RoomError(GAME_RULE_ERROR, str(exc)) from exc
        self.status = self.game.status
        return desc

    def add_chat_message(self, player_id: str, raw_text: str) -> dict[str, Any]:
        """Validate, store, and return a room chat message without altering game state."""
        player = self.get_player(player_id)
        if player is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")
        if not isinstance(raw_text, str):
            raise RoomError(INVALID_ACTION, "text must be a string")

        normalized = re.sub(r"[\r\n\t]+", " ", raw_text)
        text = "".join(ch for ch in normalized if ord(ch) >= 32 and ord(ch) != 127).strip()
        if not text:
            raise RoomError(GAME_RULE_ERROR, "Chat message cannot be empty")
        if len(text) > MAX_CHAT_TEXT_LENGTH:
            raise RoomError(
                GAME_RULE_ERROR,
                f"Chat message must be {MAX_CHAT_TEXT_LENGTH} characters or fewer",
            )

        chat_msg: dict[str, Any] = {
            "id": uuid4().hex[:12],
            "player_id": player.id,
            "sender_name": player.name,
            "text": text,
            "timestamp": int(time.time() * 1000),
            "seq": self._next_chat_seq,
        }
        self._next_chat_seq += 1
        self.chat_messages.append(chat_msg)
        if len(self.chat_messages) > MAX_CHAT_HISTORY:
            self.chat_messages = self.chat_messages[-MAX_CHAT_HISTORY:]
        return dict(chat_msg)

    def to_player_view(self, viewer_id: str) -> dict[str, Any]:
        """Assemble a sanitized per-player room + game view."""
        viewer = self.get_player(viewer_id)
        if viewer is None:
            raise RoomError(UNAUTHORIZED, "Player is not in this room")

        if self.status == "lobby" or self.game is None:
            return {
                "room_code": self.code,
                "status": "lobby",
                "turn_phase": "lobby",
                "you": {
                    "id": viewer.id,
                    "name": viewer.name,
                    "is_host": viewer.is_host,
                    "hand": [],
                    "playable_card_ids": [],
                    "drawn_card_id": None,
                    "called_uno": False,
                },
                "players": [
                    {
                        "id": p.id,
                        "name": p.name,
                        "card_count": 0,
                        "called_uno": False,
                        "uno_vulnerable": False,
                        "connected": p.connected,
                        "is_host": p.is_host,
                    }
                    for p in self.players
                ],
                "top_card": None,
                "active_color": None,
                "direction": 1,
                "current_turn_player_id": None,
                "draw_pile_count": 0,
                "discard_pile_count": 0,
                "winner_id": None,
                "winner_name": None,
                "last_action": self.last_action,
                "action_log": list(self.action_log[-MAX_ACTION_LOG_ENTRIES:]),
                "chat_messages": [dict(m) for m in self.chat_messages[-MAX_CHAT_HISTORY:]],
            }

        game_view = self.game.to_player_view(viewer_id)
        self.status = game_view["status"]

        you_view = dict(game_view["you"])
        you_view["is_host"] = viewer.is_host

        game_players_by_id = {p["id"]: p for p in game_view["players"]}
        players_view: list[dict[str, Any]] = []
        for room_player in self.players:
            gp = game_players_by_id.get(room_player.id)
            if gp is not None:
                players_view.append(
                    {
                        "id": room_player.id,
                        "name": room_player.name,
                        "card_count": gp["card_count"],
                        "called_uno": gp["called_uno"],
                        "uno_vulnerable": gp["uno_vulnerable"],
                        "connected": room_player.connected,
                        "is_host": room_player.is_host,
                    }
                )
            else:
                players_view.append(
                    {
                        "id": room_player.id,
                        "name": room_player.name,
                        "card_count": 0,
                        "called_uno": False,
                        "uno_vulnerable": False,
                        "connected": room_player.connected,
                        "is_host": room_player.is_host,
                    }
                )

        return {
            "room_code": self.code,
            "status": game_view["status"],
            "turn_phase": game_view["turn_phase"],
            "you": you_view,
            "players": players_view,
            "top_card": game_view["top_card"],
            "active_color": game_view["active_color"],
            "direction": game_view["direction"],
            "current_turn_player_id": game_view["current_turn_player_id"],
            "draw_pile_count": game_view["draw_pile_count"],
            "discard_pile_count": game_view["discard_pile_count"],
            "winner_id": game_view["winner_id"],
            "winner_name": game_view["winner_name"],
            "last_action": game_view["last_action"],
            "action_log": list(game_view["action_log"][-MAX_ACTION_LOG_ENTRIES:]),
            "chat_messages": [dict(m) for m in self.chat_messages[-MAX_CHAT_HISTORY:]],
        }


class RoomManager:
    """In-memory registry of active multiplayer Uno rooms."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng
        self.rooms: dict[str, Room] = {}

    def _generate_room_code(self) -> str:
        for _ in range(100):
            code = "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(ROOM_CODE_LENGTH))
            if code not in self.rooms:
                return code
        raise RuntimeError("Unable to allocate unique room code")

    def get_room(self, room_code: str) -> Room:
        code = normalize_room_code(room_code)
        room = self.rooms.get(code)
        if room is None:
            raise RoomError(ROOM_NOT_FOUND, f"Room '{code}' not found")
        return room

    def create_room(self, player_name: str, ws: Any = None) -> tuple[Room, RoomPlayer]:
        validate_player_name(player_name)
        code = self._generate_room_code()
        room = Room(code=code, rng=self._rng)
        player = room.add_player(player_name, ws=ws, is_host=True)
        self.rooms[code] = room
        return room, player

    def join_room(
        self,
        room_code: str,
        player_name: str,
        ws: Any = None,
    ) -> tuple[Room, RoomPlayer]:
        room = self.get_room(room_code)
        player = room.add_player(player_name, ws=ws, is_host=False)
        return room, player

    def reconnect(
        self,
        room_code: str,
        player_token: str,
        ws: Any = None,
    ) -> tuple[Room, RoomPlayer]:
        room = self.get_room(room_code)
        if not isinstance(player_token, str) or not player_token:
            raise RoomError(UNAUTHORIZED, "Invalid player token")
        player = room.get_player_by_token(player_token)
        if player is None:
            raise RoomError(UNAUTHORIZED, "Invalid player token")
        player.ws = ws
        player.connected = ws is not None
        return room, player

    def authenticate(self, room_code: str, player_token: str) -> tuple[Room, RoomPlayer]:
        room = self.get_room(room_code)
        if not isinstance(player_token, str) or not player_token:
            raise RoomError(UNAUTHORIZED, "Missing or invalid player token")
        player = room.get_player_by_token(player_token)
        if player is None:
            raise RoomError(UNAUTHORIZED, "Invalid player token")
        return room, player

    def handle_disconnect(
        self,
        room_code: str,
        player_id: str,
        closing_ws: Any,
    ) -> Room | None:
        """Mark a player disconnected only if closing_ws is still their active socket."""
        code = normalize_room_code(room_code)
        room = self.rooms.get(code)
        if room is None:
            return None
        player = room.get_player(player_id)
        if player is None:
            return None
        if player.ws is not closing_ws:
            return None
        player.connected = False
        player.ws = None
        return room

    def leave_room(self, room_code: str, player_id: str) -> tuple[Room | None, bool]:
        room = self.get_room(room_code)
        is_empty = room.leave_room(player_id)
        if is_empty:
            self.rooms.pop(room.code, None)
            return None, True
        return room, False
