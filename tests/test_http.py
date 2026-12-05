import asyncio
import socket
import sys
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class HttpTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_tools_and_telnet_idle_timeout(self):
        port = unused_port()
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "device_cli_mcp.server",
            "--transport", "streamable-http", "--host", "127.0.0.1",
            "--port", str(port), "--telnet-idle-timeout", "1", stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(15):
                for _ in range(100):
                    try:
                        reader, writer = await asyncio.open_connection("127.0.0.1", port)
                        writer.close()
                        await writer.wait_closed()
                        break
                    except OSError:
                        await asyncio.sleep(0.05)
                else:
                    self.fail("HTTP server did not become ready")
                async with httpx.AsyncClient(trust_env=False) as http_client:
                    async with streamable_http_client(
                        f"http://127.0.0.1:{port}/mcp", http_client=http_client
                    ) as streams:
                        async with ClientSession(streams[0], streams[1]) as client:
                            await client.initialize()
                            tools = await client.list_tools()
                            self.assertEqual(
                                {tool.name for tool in tools.tools},
                                {"open", "interact", "close"},
                            )
                            await self.check_idle_disconnect(client, port, http_client)
        finally:
            process.terminate()
            await process.wait()

    async def check_idle_disconnect(self, client, http_port, http_client):
        disconnected = asyncio.Event()

        async def device(reader, writer):
            try:
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                disconnected.set()

        listener = await asyncio.start_server(device, "127.0.0.1", 0)
        async with listener:
            result = await client.call_tool("open", {
                "host": "127.0.0.1", "port": listener.sockets[0].getsockname()[1], "wait_ms": 0,
            })
            self.assertFalse(result.isError, result.content)
            session_id = result.structuredContent["session_id"]
            args = {"session_id": session_id, "actions": [], "wait_ms": 2200}
            async with streamable_http_client(
                f"http://127.0.0.1:{http_port}/mcp", http_client=http_client,
            ) as streams:
                async with ClientSession(*streams[:2]) as other:
                    await other.initialize()
                    self.assertTrue((await other.call_tool("close", {"session_id": session_id})).isError)
            # This read lasts longer than the idle timeout and spans at least two cleanup ticks.
            result = await client.call_tool("interact", args)
            self.assertFalse(result.isError, result.content)
            self.assertEqual(result.structuredContent["state"], "open")
            self.assertFalse(disconnected.is_set())
            await asyncio.wait_for(disconnected.wait(), timeout=4)
            result = await client.call_tool("interact", args)
            self.assertTrue(result.isError)
            self.assertIn("expired", result.content[0].text)
