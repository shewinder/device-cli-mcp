import asyncio
import unittest

from device_cli_mcp.config import Device
from device_cli_mcp.session import HISTORY_LIMIT, Key, Session, Text


class SessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_command_echo_before_delayed_result(self):
        async def device(reader, writer):
            try:
                command = await reader.readuntil(b"\r\n")
                writer.write(command[:2])
                await writer.drain()
                await asyncio.sleep(0.25)
                writer.write(command[2:])
                await writer.drain()
                await asyncio.sleep(0.25)
                writer.write(b"42\r\nbox> ")
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        listener = await asyncio.start_server(device, "127.0.0.1", 0)
        async with listener, asyncio.timeout(5):
            port = listener.sockets[0].getsockname()[1]
            session = await Session.connect(Device(host="127.0.0.1", port=port))
            try:
                result = await session.interact([Text(text="show"), Key(key="Enter")], 0, 2000)
                self.assertEqual(result.new_output, "show\r\n42\r\nbox> ")
                self.assertEqual(result.stop_reason, "quiet")
            finally:
                await session.close()

    async def test_silent_open_and_unsolicited_output_between_calls(self):
        send_output = asyncio.Event()
        peer_closed = asyncio.Event()

        async def device(reader, writer):
            try:
                await send_output.wait()
                writer.write(b"STATUS\r\n" * (HISTORY_LIMIT // 8 + 100))
                writer.write(b"ready> ")
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                peer_closed.set()

        listener = await asyncio.start_server(device, "127.0.0.1", 0)
        async with listener, asyncio.timeout(10):
            port = listener.sockets[0].getsockname()[1]
            session = await Session.connect(Device(host="127.0.0.1", port=port))
            try:
                first = await session.interact([], 0, 10)
                self.assertEqual(first.state, "open")
                self.assertEqual(first.stop_reason, "timeout")
                send_output.set()
                await session.changed.wait()
                view = await session.interact([], first.revision, 3000)
                self.assertTrue(view.truncated)
                self.assertLessEqual(len(view.new_output), HISTORY_LIMIT)
                self.assertTrue(view.new_output.endswith("ready> "))
                self.assertTrue(view.screen.endswith("ready> "))
                replay = await session.interact([], view.revision - 7, 0)
                self.assertFalse(replay.truncated)
                self.assertEqual(replay.new_output, "ready> ")
            finally:
                await session.close()
            await peer_closed.wait()
