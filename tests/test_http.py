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
    async def test_streamable_http_lists_tools(self):
        port = unused_port()
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "device_cli_mcp.server",
            "--transport", "streamable-http", "--host", "127.0.0.1",
            "--port", str(port), stdout=asyncio.subprocess.PIPE,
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
        finally:
            process.terminate()
            await process.wait()
