"""A small WebSocket client and server (RFC 6455) on asyncio: text frames, ping/pong and close.

Enough for the Media Streams protocol, which is one JSON text message per frame. No extensions, no
compression. wss:// uses the standard ssl module.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import ssl
import struct
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 16 * 1024 * 1024


class WebSocketError(Exception):
    pass


class _Reader(asyncio.StreamReader):
    """Keeps what arrived before a reset readable.

    A peer that closes without reading everything we sent resets the connection (Linux does this),
    and asyncio's own reader then raises at once, dropping frames that had already arrived: often
    the peer's last words and its close frame. Here a reset ends the stream like a normal close, and
    is remembered.
    """

    reset = False

    def set_exception(self, exc: BaseException) -> None:
        if isinstance(exc, ConnectionResetError):
            self.reset = True
            self.feed_eof()
        else:
            super().set_exception(exc)


def _accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def _mask(data: bytes, key: bytes) -> bytes:
    n = len(data)
    if not n:
        return data
    stream = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(n, "big")


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: bool, path: str = "/"):
        self.reader = reader
        self.writer = writer
        self.client = client
        self.path = path
        self.closed = False
        self.close_received = False
        self._lock = asyncio.Lock()

    @property
    def dropped(self) -> bool:
        """The connection was reset without a close frame from the other side."""
        return getattr(self.reader, "reset", False) and not self.close_received

    async def _send(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WebSocketError("connection closed")
        n = len(payload)
        bit = 0x80 if self.client else 0
        if n < 126:
            header = struct.pack("!BB", 0x80 | opcode, bit | n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, bit | 126, n)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, bit | 127, n)
        if self.client:
            key = os.urandom(4)
            header += key
            payload = _mask(payload, key)
        async with self._lock:
            self.writer.write(header + payload)
            await self.writer.drain()

    async def send(self, text: str) -> None:
        await self._send(0x1, text.encode())

    async def recv(self) -> str | None:
        """The next text message, or None once the connection is closed."""
        parts = bytearray()
        try:
            while True:
                b1, b2 = await self.reader.readexactly(2)
                opcode, n = b1 & 0x0F, b2 & 0x7F
                if n == 126:
                    (n,) = struct.unpack("!H", await self.reader.readexactly(2))
                elif n == 127:
                    (n,) = struct.unpack("!Q", await self.reader.readexactly(8))
                if n > MAX_MESSAGE:
                    raise WebSocketError("message too large")
                key = await self.reader.readexactly(4) if b2 & 0x80 else None
                data = await self.reader.readexactly(n)
                if key:
                    data = _mask(data, key)
                if opcode == 0x8:  # close: answer it, then report the end
                    self.close_received = True
                    if not self.closed:
                        try:
                            await self._send(0x8, data[:2])
                        except (WebSocketError, ConnectionError):
                            pass
                    self.closed = True
                    return None
                if opcode == 0x9:
                    await self._send(0xA, data)
                    continue
                if opcode == 0xA:
                    continue
                parts += data
                if len(parts) > MAX_MESSAGE:
                    raise WebSocketError("message too large")
                if b1 & 0x80:
                    return parts.decode("utf-8")
        except (asyncio.IncompleteReadError, ConnectionError):
            self.closed = True
            return None

    async def close(self, code: int = 1000, wait: float = 0.0) -> None:
        """Sends a close frame. With `wait`, first reads (and drops) what the other side still sends
        until its close frame arrives, for up to `wait` seconds, as RFC 6455 asks of servers. Only
        for when nothing else is reading this socket."""
        if not self.closed:
            try:
                await self._send(0x8, struct.pack("!H", code))
            except (WebSocketError, ConnectionError):
                pass
            self.closed = True
            if wait:
                try:
                    await asyncio.wait_for(self._until_close_frame(), wait)
                except (asyncio.TimeoutError, WebSocketError):
                    pass
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except (ConnectionError, ssl.SSLError):
            pass


    async def _until_close_frame(self) -> None:
        while not self.close_received:
            if await self.recv() is None:
                return


async def connect(url: str, headers: dict[str, str] | None = None, timeout: float = 10.0) -> WebSocket:
    u = urlsplit(url)
    if u.scheme not in ("ws", "wss"):
        raise WebSocketError(f"not a WebSocket address: {url}")
    secure = u.scheme == "wss"
    host = u.hostname or "localhost"
    port = u.port or (443 if secure else 80)
    context = ssl.create_default_context() if secure else None
    loop = asyncio.get_running_loop()
    reader = _Reader(limit=2**16, loop=loop)
    protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
    try:
        transport, _ = await asyncio.wait_for(
            loop.create_connection(lambda: protocol, host, port, ssl=context, server_hostname=host if secure else None),
            timeout)
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    except (OSError, asyncio.TimeoutError) as err:
        raise WebSocketError(f"could not connect to {url}: {err or 'timed out'}") from None
    key = base64.b64encode(os.urandom(16)).decode()
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    lines = [f"GET {path} HTTP/1.1", f"Host: {u.netloc}", "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        writer.close()
        raise WebSocketError(f"{url} did not answer the WebSocket handshake") from None
    status, *rest = head.decode("latin-1").split("\r\n")
    fields = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in rest if ":" in line)}
    if status.split()[1:2] != ["101"]:
        writer.close()
        raise WebSocketError(f"{url} refused the WebSocket upgrade: {status}")
    if fields.get("sec-websocket-accept") != _accept(key):
        writer.close()
        raise WebSocketError(f"{url} sent a wrong Sec-WebSocket-Accept")
    return WebSocket(reader, writer, client=True, path=path)


Handler = Callable[[WebSocket], Awaitable[None]]


async def serve(handler: Handler, host: str = "127.0.0.1", port: int = 0) -> asyncio.Server:
    async def on_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            request, *rest = head.decode("latin-1").split("\r\n")
            fields = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in rest if ":" in line)}
            key = fields.get("sec-websocket-key")
            if not key or "websocket" not in fields.get("upgrade", "").lower():
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {_accept(key)}\r\n\r\n").encode())
            await writer.drain()
            path = request.split()[1] if len(request.split()) > 1 else "/"
            ws = WebSocket(reader, writer, client=False, path=path)
            try:
                await handler(ws)
            finally:
                # Waiting for the caller's close frame means the socket is not closed with its audio
                # unread, which would reset the connection on Linux.
                await ws.close(wait=1.0)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(on_connection, host, port)
