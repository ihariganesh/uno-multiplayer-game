"""Single-port HTTP/1.1 + WebSocket server for Uno multiplayer."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import Any

from uno_game.rooms import (
    GAME_IN_PROGRESS,
    GAME_RULE_ERROR,
    INVALID_ACTION,
    INVALID_JSON,
    ROOM_FULL,
    ROOM_NOT_FOUND,
    UNAUTHORIZED,
    Room,
    RoomError,
    RoomManager,
    RoomPlayer,
)
from uno_game.ws import (
    MAX_PAYLOAD_BYTES,
    WebSocketConnection,
    is_websocket_upgrade,
    perform_handshake,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_HEADER_BYTES = 8192
MAX_HEADER_COUNT = 100

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

_ERROR_HTTP_STATUS: dict[str, int] = {
    INVALID_JSON: 400,
    INVALID_ACTION: 400,
    GAME_RULE_ERROR: 400,
    UNAUTHORIZED: 401,
    ROOM_NOT_FOUND: 404,
    ROOM_FULL: 409,
    GAME_IN_PROGRESS: 409,
}


class _LineTooLongError(Exception):
    """Raised when an HTTP request or header line exceeds MAX_HEADER_BYTES."""


class UnoServer:
    """Async single-port HTTP/1.1 + RFC 6455 WebSocket server."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 8000,
        room_manager: RoomManager | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.room_manager = room_manager if room_manager is not None else RoomManager()
        self._server: asyncio.Server | None = None
        self._active_ws: set[WebSocketConnection] = set()
        self._client_tasks: set[asyncio.Task[None]] = set()

    @property
    def bound_port(self) -> int:
        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def start(self) -> tuple[str, int]:
        self._server = await asyncio.start_server(self._on_connect, self.host, self.port)
        sockname = self._server.sockets[0].getsockname()
        return str(sockname[0]), int(sockname[1])

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        await self._server.serve_forever()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()

        for ws in list(self._active_ws):
            await ws.close(1001, "Server shutting down")

        for task in list(self._client_tasks):
            task.cancel()
        if self._client_tasks:
            await asyncio.gather(*self._client_tasks, return_exceptions=True)

        if self._server is not None:
            if hasattr(self._server, "close_clients"):
                self._server.close_clients()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except Exception:
                pass
            self._server = None

    def _on_connect(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        # In asyncio.start_server, callback can be a coroutine; wrap via create_task if needed,
        # or track via a coroutine handler directly. Using synchronous callback + create_task
        # guarantees we track every client task cleanly.
        client_task = asyncio.create_task(self._handle_connection(reader, writer))
        self._client_tasks.add(client_task)
        client_task.add_done_callback(self._client_tasks.discard)
        _ = task

    async def _send_http_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        content_type: str,
        body: bytes,
    ) -> None:
        reason = HTTPStatus(status).phrase
        header = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-cache\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        try:
            writer.write(header + body)
            await writer.drain()
        except (ConnectionError, OSError, RuntimeError):
            pass

    async def _send_json_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        payload: dict[str, Any],
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await self._send_http_response(writer, status, "application/json; charset=utf-8", body)

    async def _send_error_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        code: str,
        message: str,
    ) -> None:
        await self._send_json_response(
            writer,
            status,
            {"code": code, "message": message, "error": message},
        )

    async def _read_http_line(self, reader: asyncio.StreamReader) -> bytes:
        try:
            line = await reader.readline()
        except (asyncio.LimitOverrunError, ValueError) as exc:
            raise _LineTooLongError() from exc
        if len(line) > MAX_HEADER_BYTES:
            raise _LineTooLongError()
        return line

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        upgraded = False
        try:
            try:
                request_line_raw = await self._read_http_line(reader)
            except _LineTooLongError:
                await self._send_error_response(writer, 414, INVALID_ACTION, "Request line too long")
                return
            if not request_line_raw:
                return

            try:
                request_line = request_line_raw.decode("latin-1").rstrip("\r\n")
                parts = request_line.split(" ")
                if len(parts) != 3:
                    await self._send_error_response(writer, 400, INVALID_ACTION, "Malformed request line")
                    return
                method, raw_target, version = parts
            except Exception:
                await self._send_error_response(writer, 400, INVALID_ACTION, "Malformed request line")
                return

            if not version.startswith("HTTP/"):
                await self._send_error_response(writer, 400, INVALID_ACTION, "Unsupported protocol")
                return

            headers: dict[str, str] = {}
            for _ in range(MAX_HEADER_COUNT):
                try:
                    line_raw = await self._read_http_line(reader)
                except _LineTooLongError:
                    await self._send_error_response(writer, 431, INVALID_ACTION, "Header line too long")
                    return
                if not line_raw:
                    return
                line = line_raw.decode("latin-1").rstrip("\r\n")
                if line == "":
                    break
                if ":" not in line:
                    await self._send_error_response(writer, 400, INVALID_ACTION, "Malformed header")
                    return
                name, val = line.split(":", 1)
                key = name.strip().lower()
                val_stripped = val.strip()
                if key in headers:
                    headers[key] = f"{headers[key]}, {val_stripped}"
                else:
                    headers[key] = val_stripped
            else:
                await self._send_error_response(writer, 400, INVALID_ACTION, "Too many headers")
                return

            parsed = urllib.parse.urlsplit(raw_target)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            method_upper = method.upper()

            if path == "/ws":
                if method_upper != "GET" or not is_websocket_upgrade(headers):
                    await self._send_error_response(
                        writer,
                        400,
                        INVALID_ACTION,
                        "WebSocket upgrade required",
                    )
                    return
                ws = await perform_handshake(
                    reader,
                    writer,
                    headers,
                    max_payload_bytes=MAX_PAYLOAD_BYTES,
                )
                upgraded = True
                await self._handle_ws(ws, query)
                return

            content_length = 0
            if "content-length" in headers:
                try:
                    content_length = int(headers["content-length"])
                except ValueError:
                    await self._send_error_response(
                        writer,
                        400,
                        INVALID_ACTION,
                        "Invalid Content-Length",
                    )
                    return
                if content_length < 0:
                    await self._send_error_response(
                        writer,
                        400,
                        INVALID_ACTION,
                        "Invalid Content-Length",
                    )
                    return
                if content_length > MAX_PAYLOAD_BYTES:
                    await self._send_error_response(
                        writer,
                        413,
                        INVALID_JSON,
                        "Request body exceeds maximum payload size",
                    )
                    return

            body = b""
            if content_length > 0:
                try:
                    body = await reader.readexactly(content_length)
                except (asyncio.IncompleteReadError, ConnectionError, EOFError):
                    return

            await self._handle_http_request(writer, method_upper, path, query, headers, body)
        except (ConnectionError, EOFError, asyncio.CancelledError):
            pass
        finally:
            if not upgraded:
                try:
                    writer.close()
                    await writer.wait_closed()
                except (ConnectionError, OSError, RuntimeError):
                    pass

    async def _handle_http_request(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: bytes,
    ) -> None:
        if method == "GET" and path in STATIC_ROUTES:
            filename, content_type = STATIC_ROUTES[path]
            file_path = STATIC_DIR / filename
            if not file_path.is_file():
                await self._send_error_response(writer, 404, "NOT_FOUND", "Static asset not found")
                return
            await self._send_http_response(writer, 200, content_type, file_path.read_bytes())
            return

        if method == "GET" and path == "/api/health":
            await self._send_json_response(writer, 200, {"status": "ok"})
            return

        if method == "POST" and path == "/api/rooms":
            data = self._parse_json_body(body)
            if isinstance(data, tuple):
                status, code, msg = data
                await self._send_error_response(writer, status, code, msg)
                return

            player_name = data.get("player_name")
            if not isinstance(player_name, str):
                await self._send_error_response(
                    writer,
                    400,
                    INVALID_ACTION,
                    "player_name is required",
                )
                return

            try:
                room, player = self.room_manager.create_room(player_name)
            except RoomError as exc:
                await self._send_error_response(
                    writer,
                    _ERROR_HTTP_STATUS.get(exc.code, 400),
                    exc.code,
                    exc.message,
                )
                return

            await self._send_json_response(
                writer,
                201,
                {
                    "room_code": room.code,
                    "player_id": player.id,
                    "player_token": player.player_token,
                    "state": room.to_player_view(player.id),
                },
            )
            return

        # Match /api/rooms/{code}/join and /api/rooms/{code}/state
        segments = [seg for seg in path.split("/") if seg]
        if len(segments) == 4 and segments[0] == "api" and segments[1] == "rooms":
            raw_code = urllib.parse.unquote(segments[2])
            action = segments[3]

            if action == "join" and method == "POST":
                data = self._parse_json_body(body)
                if isinstance(data, tuple):
                    status, code, msg = data
                    await self._send_error_response(writer, status, code, msg)
                    return

                player_name = data.get("player_name")
                if not isinstance(player_name, str):
                    await self._send_error_response(
                        writer,
                        400,
                        INVALID_ACTION,
                        "player_name is required",
                    )
                    return

                try:
                    room, player = self.room_manager.join_room(raw_code, player_name)
                except RoomError as exc:
                    await self._send_error_response(
                        writer,
                        _ERROR_HTTP_STATUS.get(exc.code, 400),
                        exc.code,
                        exc.message,
                    )
                    return

                await self.broadcast_room_state(room)
                await self._send_json_response(
                    writer,
                    200,
                    {
                        "room_code": room.code,
                        "player_id": player.id,
                        "player_token": player.player_token,
                        "state": room.to_player_view(player.id),
                    },
                )
                return

            if action == "state" and method == "GET":
                token = self._extract_http_token(headers, query)
                if not token:
                    await self._send_error_response(
                        writer,
                        401,
                        UNAUTHORIZED,
                        "Missing authentication token",
                    )
                    return
                try:
                    room, player = self.room_manager.authenticate(raw_code, token)
                except RoomError as exc:
                    await self._send_error_response(
                        writer,
                        _ERROR_HTTP_STATUS.get(exc.code, 400),
                        exc.code,
                        exc.message,
                    )
                    return

                await self._send_json_response(
                    writer,
                    200,
                    {"state": room.to_player_view(player.id)},
                )
                return

        await self._send_error_response(writer, 404, "NOT_FOUND", "Endpoint not found")

    def _parse_json_body(self, body: bytes) -> dict[str, Any] | tuple[int, str, str]:
        try:
            decoded = body.decode("utf-8")
            parsed = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return (400, INVALID_JSON, "Malformed JSON request body")
        if not isinstance(parsed, dict):
            return (400, INVALID_JSON, "JSON body must be an object")
        return parsed

    def _extract_http_token(
        self,
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> str:
        auth_header = headers.get("authorization", "").strip()
        if auth_header:
            parts = auth_header.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                bearer_token = parts[1].strip()
                if bearer_token:
                    return bearer_token
        token_values = query.get("token")
        if token_values:
            return token_values[0].strip()
        return ""

    async def broadcast_room_state(self, room: Room) -> None:
        targets = [
            (player.id, player.ws)
            for player in room.players
            if player.connected and player.ws is not None
        ]
        for player_id, ws in targets:
            try:
                view = room.to_player_view(player_id)
                await ws.send_json({"type": "state", "state": view})
            except Exception:
                pass

    async def broadcast_room_chat(self, room: Room, chat_msg: dict[str, Any]) -> None:
        targets = [
            player.ws
            for player in room.players
            if player.connected and player.ws is not None
        ]
        payload = {"type": "chat", "message": dict(chat_msg)}
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                pass

    async def _handle_ws(
        self,
        ws: WebSocketConnection,
        query: dict[str, list[str]],
    ) -> None:
        self._active_ws.add(ws)
        attached_room_code: str | None = None
        attached_player_id: str | None = None

        async def detach_current() -> None:
            nonlocal attached_room_code, attached_player_id
            if attached_room_code is not None and attached_player_id is not None:
                prior_room_code = attached_room_code
                prior_player_id = attached_player_id
                attached_room_code = None
                attached_player_id = None
                room = self.room_manager.handle_disconnect(
                    prior_room_code,
                    prior_player_id,
                    ws,
                )
                if room is not None:
                    await self.broadcast_room_state(room)

        def require_attached() -> tuple[Room, RoomPlayer]:
            if attached_room_code is None or attached_player_id is None:
                raise RoomError(UNAUTHORIZED, "Not attached to any room")
            room = self.room_manager.get_room(attached_room_code)
            player = room.get_player(attached_player_id)
            if player is None or player.ws is not ws:
                raise RoomError(UNAUTHORIZED, "Session is no longer active on this connection")
            return room, player

        async def send_error(code: str, message: str) -> None:
            await ws.send_json({"type": "error", "code": code, "message": message})

        try:
            # Optional query-param attach: /ws?room_code=CODE&token=TOKEN
            q_room = query.get("room_code", [""])[0]
            q_token = query.get("token", [""])[0]
            if q_room or q_token:
                try:
                    if not q_room or not q_token:
                        raise RoomError(
                            UNAUTHORIZED,
                            "Both room_code and token query parameters are required",
                        )
                    room, player = self.room_manager.reconnect(q_room, q_token, ws=ws)
                    attached_room_code = room.code
                    attached_player_id = player.id
                    await ws.send_json(
                        {
                            "type": "welcome",
                            "room_code": room.code,
                            "player_id": player.id,
                            "player_token": player.player_token,
                        }
                    )
                    await self.broadcast_room_state(room)
                except RoomError as exc:
                    await send_error(exc.code, exc.message)

            while True:
                text = await ws.recv_text()
                if text is None:
                    break

                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    await send_error(INVALID_JSON, "Invalid JSON payload")
                    continue

                if not isinstance(msg, dict):
                    await send_error(INVALID_JSON, "Message payload must be a JSON object")
                    continue

                msg_type = msg.get("type")
                if not isinstance(msg_type, str) or not msg_type:
                    await send_error(INVALID_ACTION, "Message 'type' must be a non-empty string")
                    continue

                try:
                    if msg_type == "ping":
                        await ws.send_json({"type": "pong"})

                    elif msg_type == "create_room":
                        player_name = msg.get("player_name")
                        if not isinstance(player_name, str):
                            raise RoomError(INVALID_ACTION, "player_name must be a string")
                        await detach_current()
                        room, player = self.room_manager.create_room(player_name, ws=ws)
                        attached_room_code = room.code
                        attached_player_id = player.id
                        await ws.send_json(
                            {
                                "type": "welcome",
                                "room_code": room.code,
                                "player_id": player.id,
                                "player_token": player.player_token,
                            }
                        )
                        await self.broadcast_room_state(room)

                    elif msg_type == "join_room":
                        room_code = msg.get("room_code")
                        player_name = msg.get("player_name")
                        if not isinstance(room_code, str) or not isinstance(player_name, str):
                            raise RoomError(
                                INVALID_ACTION,
                                "room_code and player_name must be strings",
                            )
                        await detach_current()
                        room, player = self.room_manager.join_room(room_code, player_name, ws=ws)
                        attached_room_code = room.code
                        attached_player_id = player.id
                        await ws.send_json(
                            {
                                "type": "welcome",
                                "room_code": room.code,
                                "player_id": player.id,
                                "player_token": player.player_token,
                            }
                        )
                        await self.broadcast_room_state(room)

                    elif msg_type == "reconnect":
                        room_code = msg.get("room_code")
                        player_token = msg.get("player_token")
                        if not isinstance(room_code, str) or not isinstance(player_token, str):
                            raise RoomError(
                                INVALID_ACTION,
                                "room_code and player_token must be strings",
                            )
                        await detach_current()
                        room, player = self.room_manager.reconnect(room_code, player_token, ws=ws)
                        attached_room_code = room.code
                        attached_player_id = player.id
                        await ws.send_json(
                            {
                                "type": "welcome",
                                "room_code": room.code,
                                "player_id": player.id,
                                "player_token": player.player_token,
                            }
                        )
                        await self.broadcast_room_state(room)

                    elif msg_type == "leave_room":
                        room, player = require_attached()
                        room_after, _ = self.room_manager.leave_room(room.code, player.id)
                        attached_room_code = None
                        attached_player_id = None
                        await ws.send_json({"type": "left"})
                        if room_after is not None:
                            await self.broadcast_room_state(room_after)

                    elif msg_type == "start_game":
                        room, player = require_attached()
                        room.start_game(player.id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "choose_initial_color":
                        room, player = require_attached()
                        color = msg.get("color")
                        if not isinstance(color, str):
                            raise RoomError(INVALID_ACTION, "color must be a string")
                        room.choose_initial_color(player.id, color)
                        await self.broadcast_room_state(room)

                    elif msg_type == "play_card":
                        room, player = require_attached()
                        card_id = msg.get("card_id")
                        if not isinstance(card_id, str):
                            raise RoomError(INVALID_ACTION, "card_id must be a string")
                        chosen_color = msg.get("chosen_color")
                        if chosen_color is not None and not isinstance(chosen_color, str):
                            raise RoomError(INVALID_ACTION, "chosen_color must be a string or null")
                        call_uno = msg.get("call_uno", False)
                        if not isinstance(call_uno, bool):
                            raise RoomError(INVALID_ACTION, "call_uno must be a boolean")
                        room.play_card(
                            player.id,
                            card_id,
                            chosen_color=chosen_color,
                            call_uno=call_uno,
                        )
                        await self.broadcast_room_state(room)

                    elif msg_type == "draw_card":
                        room, player = require_attached()
                        room.draw_card(player.id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "pass_turn":
                        room, player = require_attached()
                        room.pass_turn(player.id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "call_uno":
                        room, player = require_attached()
                        room.call_uno(player.id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "catch_uno":
                        room, player = require_attached()
                        target_id = msg.get("target_id")
                        if not isinstance(target_id, str):
                            raise RoomError(INVALID_ACTION, "target_id must be a string")
                        room.catch_uno(player.id, target_id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "play_again":
                        room, player = require_attached()
                        room.play_again(player.id)
                        await self.broadcast_room_state(room)

                    elif msg_type == "chat":
                        room, player = require_attached()
                        chat_text = msg.get("text")
                        if not isinstance(chat_text, str):
                            raise RoomError(INVALID_ACTION, "text must be a string")
                        chat_msg = room.add_chat_message(player.id, chat_text)
                        await self.broadcast_room_chat(room, chat_msg)

                    else:
                        raise RoomError(INVALID_ACTION, f"Unknown message type: {msg_type}")

                except RoomError as exc:
                    await send_error(exc.code, exc.message)

        finally:
            self._active_ws.discard(ws)
            await detach_current()
            await ws.close()
