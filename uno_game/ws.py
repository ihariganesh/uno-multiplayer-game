"""Pure-stdlib RFC 6455 WebSocket handshake and frame codec."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_PAYLOAD_BYTES = 65536
MAX_CONTROL_PAYLOAD = 125

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(Exception):
    """WebSocket protocol or framing error associated with a close code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def compute_accept_key(sec_websocket_key: str) -> str:
    """Compute Sec-WebSocket-Accept per RFC 6455 section 1.3."""
    digest = hashlib.sha1((sec_websocket_key.strip() + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def is_websocket_upgrade(headers: dict[str, str]) -> bool:
    """Check HTTP headers case-insensitively for a valid WebSocket upgrade request."""
    upgrade = headers.get("upgrade", "").strip().lower()
    if upgrade != "websocket":
        return False

    connection = headers.get("connection", "")
    connection_tokens = {tok.strip().lower() for tok in connection.split(",") if tok.strip()}
    if "upgrade" not in connection_tokens:
        return False

    key = headers.get("sec-websocket-key", "").strip()
    if not key:
        return False

    return True


async def perform_handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    headers: dict[str, str],
    max_payload_bytes: int = MAX_PAYLOAD_BYTES,
) -> "WebSocketConnection":
    """Send HTTP 101 Switching Protocols and return a WebSocketConnection."""
    key = headers.get("sec-websocket-key", "").strip()
    accept = compute_accept_key(key)
    response = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    ).encode("ascii")
    writer.write(response)
    await writer.drain()
    return WebSocketConnection(reader=reader, writer=writer, max_payload_bytes=max_payload_bytes)


def _unmask_payload(payload: bytes, mask_key: bytes) -> bytes:
    length = len(payload)
    if length == 0:
        return b""
    repeated = (mask_key * ((length // 4) + 1))[:length]
    unmasked_int = int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")
    return unmasked_int.to_bytes(length, "big")


class WebSocketConnection:
    """Async RFC 6455 server-side WebSocket connection."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        max_payload_bytes: int = MAX_PAYLOAD_BYTES,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.max_payload_bytes = max_payload_bytes
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._close_sent = False
        self.close_code: int | None = None
        self.close_reason: str = ""

    @property
    def closed(self) -> bool:
        return self._closed

    async def _read_exactly(self, n: int) -> bytes | None:
        if n == 0:
            return b""
        try:
            return await self.reader.readexactly(n)
        except (asyncio.IncompleteReadError, ConnectionError, EOFError):
            return None

    async def _write_frame(self, opcode: int, payload: bytes) -> None:
        length = len(payload)
        b0 = 0x80 | (opcode & 0x0F)
        if length < 126:
            header = bytes((b0, length))
        elif length <= 0xFFFF:
            header = struct.pack("!BBH", b0, 126, length)
        else:
            header = struct.pack("!BBQ", b0, 127, length)
        self.writer.write(header + payload)
        await self.writer.drain()

    async def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        async with self._write_lock:
            if self._closed:
                return
            try:
                await self._write_frame(OP_TEXT, payload)
            except (ConnectionError, OSError, RuntimeError):
                self._closed = True

    async def send_json(self, data: dict[str, Any]) -> None:
        await self.send_text(json.dumps(data, separators=(",", ":")))

    async def send_pong(self, payload: bytes = b"") -> None:
        async with self._write_lock:
            if self._closed:
                return
            try:
                await self._write_frame(OP_PONG, payload[:MAX_CONTROL_PAYLOAD])
            except (ConnectionError, OSError, RuntimeError):
                self._closed = True

    async def close(self, code: int = 1000, reason: str = "") -> None:
        async with self._write_lock:
            if self.close_code is None:
                self.close_code = code
                self.close_reason = reason
            self._closed = True
            if not self._close_sent:
                self._close_sent = True
                reason_bytes = reason.encode("utf-8")[:123]
                payload = struct.pack("!H", code) + reason_bytes
                try:
                    await self._write_frame(OP_CLOSE, payload)
                except (ConnectionError, OSError, RuntimeError):
                    pass
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=0.5)
            except (ConnectionError, OSError, RuntimeError, asyncio.TimeoutError):
                pass

    async def recv_text(self) -> str | None:
        """Read one complete UTF-8 text message, handling control frames and fragmentation.

        Returns None when the connection closes (cleanly or on protocol error after sending Close).
        """
        fragments: list[bytes] = []
        total_data_bytes = 0
        message_opcode: int | None = None

        while not self._closed:
            header = await self._read_exactly(2)
            if header is None:
                await self.close(1006, "Connection closed")
                return None

            b0, b1 = header[0], header[1]
            fin = bool(b0 & 0x80)
            rsv = b0 & 0x70
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            if rsv != 0:
                await self.close(1002, "Reserved bits must be 0")
                return None

            if not masked:
                await self.close(1002, "Client frames must be masked")
                return None

            is_control = (opcode & 0x08) != 0
            if is_control:
                if not fin:
                    await self.close(1002, "Control frames must not be fragmented")
                    return None
                if length > MAX_CONTROL_PAYLOAD:
                    await self.close(1002, "Control frame payload exceeds 125 bytes")
                    return None
            else:
                if length == 126:
                    ext = await self._read_exactly(2)
                    if ext is None:
                        await self.close(1006, "Connection closed")
                        return None
                    length = struct.unpack("!H", ext)[0]
                elif length == 127:
                    ext = await self._read_exactly(8)
                    if ext is None:
                        await self.close(1006, "Connection closed")
                        return None
                    length = struct.unpack("!Q", ext)[0]
                    if length >= (1 << 63):
                        await self.close(1002, "Invalid 64-bit payload length")
                        return None

                if length > self.max_payload_bytes or (total_data_bytes + length) > self.max_payload_bytes:
                    await self.close(1009, "Message exceeds maximum payload size")
                    return None

            mask_key = await self._read_exactly(4)
            if mask_key is None:
                await self.close(1006, "Connection closed")
                return None

            raw_payload = await self._read_exactly(length)
            if raw_payload is None:
                await self.close(1006, "Connection closed")
                return None

            payload = _unmask_payload(raw_payload, mask_key)

            if is_control:
                if opcode == OP_CLOSE:
                    peer_code = 1000
                    peer_reason = ""
                    if len(payload) == 1:
                        await self.close(1002, "Invalid close payload")
                        return None
                    if len(payload) >= 2:
                        peer_code = struct.unpack("!H", payload[:2])[0]
                        try:
                            peer_reason = payload[2:].decode("utf-8")
                        except UnicodeDecodeError:
                            await self.close(1007, "Invalid UTF-8 in close reason")
                            return None
                    await self.close(peer_code, peer_reason)
                    return None
                if opcode == OP_PING:
                    await self.send_pong(payload)
                    continue
                if opcode == OP_PONG:
                    continue
                await self.close(1002, "Unknown control opcode")
                return None

            if opcode == OP_CONTINUATION:
                if message_opcode is None:
                    await self.close(1002, "Unexpected continuation frame")
                    return None
                fragments.append(payload)
                total_data_bytes += length
                if fin:
                    break
            elif opcode == OP_TEXT:
                if message_opcode is not None:
                    await self.close(1002, "Expected continuation frame")
                    return None
                message_opcode = OP_TEXT
                fragments.append(payload)
                total_data_bytes += length
                if fin:
                    break
            elif opcode == OP_BINARY:
                await self.close(1003, "Binary frames are not supported")
                return None
            else:
                await self.close(1002, "Unknown data opcode")
                return None

        if self._closed:
            return None

        full_payload = b"".join(fragments)
        try:
            return full_payload.decode("utf-8")
        except UnicodeDecodeError:
            await self.close(1007, "Invalid UTF-8 in text message")
            return None
