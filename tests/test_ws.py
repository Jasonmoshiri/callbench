import asyncio
import json
import socket
import struct
import sys
import threading
import time
import unittest

from callbench import ws
from callbench.protocol import CallerStream, agent_clear, agent_mark, agent_media


class Handshake(unittest.TestCase):
    def test_accept_value_from_the_rfc(self):
        self.assertEqual(ws._accept("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_mask_is_its_own_inverse(self):
        data, key = bytes(range(256)) * 3 + b"xyz", b"\x01\x80\xfe\x33"
        self.assertNotEqual(ws._mask(data, key), data)
        self.assertEqual(ws._mask(ws._mask(data, key), key), data)


class RoundTrip(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
    async def test_echo_small_medium_and_large_messages(self):
        paths = []

        async def echo(sock):
            paths.append(sock.path)
            while (text := await sock.recv()) is not None:
                await sock.send(text)

        server = await ws.serve(echo)
        port = server.sockets[0].getsockname()[1]
        sock = await ws.connect(f"ws://127.0.0.1:{port}/media?x=1")
        for size in (5, 300, 70_000):
            msg = "é" * size
            await sock.send(msg)
            self.assertEqual(await sock.recv(), msg)
        await sock._send(0x9, b"ping")  # a ping is answered with a pong, which recv skips
        await sock.send("after ping")
        self.assertEqual(await sock.recv(), "after ping")
        await sock.close()
        server.close()
        await server.wait_closed()
        self.assertEqual(paths, ["/media?x=1"])

    async def test_server_close_ends_recv(self):
        async def hang_up(sock):
            await sock.send("bye")

        server = await ws.serve(hang_up)
        port = server.sockets[0].getsockname()[1]
        sock = await ws.connect(f"ws://127.0.0.1:{port}/")
        self.assertEqual(await sock.recv(), "bye")
        self.assertIsNone(await sock.recv())
        self.assertTrue(sock.closed)
        await sock.close()
        server.close()
        await server.wait_closed()

    async def _reset_after(self, frames):
        """A server that sends `frames` (raw), then resets the connection: what a peer does when it
        closes with our data unread on Linux, done on purpose (SO_LINGER 0) so every system shows it.
        A plain socket in a thread, since asyncio on Windows closes gently first."""
        srv = socket.create_server(("127.0.0.1", 0))
        port = srv.getsockname()[1]

        def run():
            conn, _ = srv.accept()
            head = b""
            while b"\r\n\r\n" not in head:
                head += conn.recv(4096)
            key = next(line.split(b":", 1)[1].strip().decode() for line in head.split(b"\r\n")
                       if line.lower().startswith(b"sec-websocket-key:"))
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {ws._accept(key)}\r\n\r\n").encode())
            for opcode, payload in frames:
                conn.sendall(bytes([0x80 | opcode, len(payload)]) + payload)
            time.sleep(0.05)
            linger = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            conn.close()
            srv.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        sock = await ws.connect(f"ws://127.0.0.1:{port}/")
        await asyncio.sleep(0.3)  # the frames and the reset both arrive before anyone reads
        got = []
        while (text := await sock.recv()) is not None:
            got.append(text)
        await sock.close()
        thread.join(2)
        return got, sock

    async def test_frames_that_arrived_before_a_reset_are_kept(self):
        got, sock = await self._reset_after([(0x1, b"bye"), (0x8, struct.pack("!H", 1000))])
        self.assertEqual(got, ["bye"])
        self.assertTrue(sock.reader.reset)
        self.assertTrue(sock.close_received)
        self.assertFalse(sock.dropped)

    async def test_a_reset_without_a_close_frame_counts_as_dropped(self):
        got, sock = await self._reset_after([(0x1, b"bye")])
        self.assertEqual(got, ["bye"])
        self.assertTrue(sock.dropped)

    async def test_the_server_waits_for_the_close_frame_before_closing(self):
        async def leave(sock):
            await sock.send("bye")

        server = await ws.serve(leave)
        port = server.sockets[0].getsockname()[1]
        sock = await ws.connect(f"ws://127.0.0.1:{port}/")
        for i in range(50):  # the caller keeps talking; the server never reads it
            await sock.send(f"audio {i}")
        self.assertEqual(await sock.recv(), "bye")
        self.assertIsNone(await sock.recv())
        self.assertTrue(sock.close_received)
        self.assertFalse(sock.reader.reset)
        await sock.close()
        server.close()
        await server.wait_closed()

    async def test_refused_upgrade(self):
        async def plain_http(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(plain_http, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        with self.assertRaisesRegex(ws.WebSocketError, "refused"):
            await ws.connect(f"ws://127.0.0.1:{port}/")
        server.close()
        await server.wait_closed()

    async def test_nothing_listening(self):
        server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()
        with self.assertRaises(ws.WebSocketError):
            await ws.connect(f"ws://127.0.0.1:{port}/", timeout=2)

    async def test_not_a_websocket_address(self):
        with self.assertRaises(ws.WebSocketError):
            await ws.connect("http://example.invalid/")


class Messages(unittest.TestCase):
    def test_caller_side(self):
        s = CallerStream(params={"from": "+15550100"})
        start = json.loads(s.start())
        self.assertEqual(start["event"], "start")
        self.assertEqual(start["start"]["callSid"], s.call_sid)
        self.assertEqual(start["start"]["customParameters"], {"from": "+15550100"})
        self.assertEqual(start["start"]["mediaFormat"], {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1})
        media = json.loads(s.media(b"\xff" * 160, 40))
        self.assertEqual((media["media"]["timestamp"], media["media"]["chunk"]), ("40", "1"))
        self.assertEqual(int(media["sequenceNumber"]), 2)
        self.assertEqual(json.loads(s.dtmf("5"))["dtmf"]["digit"], "5")
        self.assertTrue(s.call_sid.startswith("CA") and len(s.call_sid) == 34)

    def test_agent_side(self):
        self.assertEqual(json.loads(agent_clear("MZ1")), {"event": "clear", "streamSid": "MZ1"})
        self.assertEqual(json.loads(agent_mark("MZ1", "s1:end"))["mark"]["name"], "s1:end")
        self.assertEqual(json.loads(agent_media("MZ1", b"\xff\x7f"))["media"]["payload"], "/38=")


if __name__ == "__main__":
    unittest.main()
