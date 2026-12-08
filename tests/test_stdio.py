import asyncio
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class TelnetStdioTest(unittest.IsolatedAsyncioTestCase):
    async def test_login_paging_and_disconnect(self):
        received = []
        finished = asyncio.get_running_loop().create_future()

        async def device(reader, writer):
            try:
                # WILL ECHO. The client should reply DO ECHO, not render these bytes.
                writer.write(b"\xff\xfb\x01Username: ")
                received.append(await reader.readexactly(3))
                received.append(await reader.readuntil(b"\r\n"))
                writer.write(b"\r\nPassword: ")
                received.append(await reader.readuntil(b"\r\n"))
                writer.write(b"\r\nlab> ")
                received.append(await reader.readuntil(b"\r\n"))
                writer.write(b"".join(f"row {n}\r\n".encode() for n in range(50)))
                writer.write(b"--More--")
                received.append(await reader.readexactly(1))
                writer.write(b"\r\x1b[Klast row\r\nlab> ")
                received.append(await reader.readuntil(b"\r\n"))
                writer.write(b"goodbye\r\n")
                await writer.drain()
                finished.set_result(None)
            except Exception as exc:
                finished.set_exception(exc)
            finally:
                writer.close()
                await writer.wait_closed()

        listener = await asyncio.start_server(device, "127.0.0.1", 0)
        async with listener, asyncio.timeout(25):
            with tempfile.TemporaryDirectory() as directory:
                port = listener.sockets[0].getsockname()[1]
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "device_cli_mcp.server"],
                    cwd=directory,
                )
                async with stdio_client(params) as streams, ClientSession(*streams) as client:
                    await client.initialize()
                    tools = await client.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {"open", "interact", "close"})
                    schema = next(tool.inputSchema for tool in tools.tools if tool.name == "open")
                    self.assertEqual(schema["required"], ["host"])
                    self.assertEqual(schema["properties"]["port"]["default"], 23)
                    self.assertEqual(schema["properties"]["protocol"]["default"], "telnet")
                    ssh = await client.call_tool("open", {
                        "host": "127.0.0.1", "port": port, "protocol": "ssh",
                    })
                    self.assertTrue(ssh.isError)
                    self.assertIn("SSH is not implemented", ssh.content[0].text)

                    async def call(name, **args):
                        result = await client.call_tool(name, args)
                        self.assertFalse(result.isError, result.content)
                        return result.structuredContent

                    view = await call("open", host="127.0.0.1", port=port)
                    sid = view["session_id"]
                    self.assertEqual(view["screen"], "Username: ")

                    async def interact(actions, wait_ms=1500):
                        return await call("interact", session_id=sid, actions=actions,
                                          since=view["revision"], wait_ms=wait_ms)

                    def line(text):
                        return [{"text": text}, {"key": "Enter"}]

                    view = await interact(line("operator"))
                    self.assertIn("Password: ", view["screen"])
                    view = await interact(line("sample"))
                    self.assertNotIn("sample", view["screen"])
                    # Already-buffered output would normally allow an early quiet return.
                    observed = await call("interact", session_id=sid, actions=[], since=0,
                                          wait_ms=20, quiet_ms=0)
                    self.assertEqual(observed["stop_reason"], "timeout")
                    self.assertIn("Password:", observed["new_output"])
                    view = await interact([], wait_ms=20)
                    self.assertEqual(view["stop_reason"], "timeout")
                    view = await interact(line("list"))
                    self.assertIn("row 0\r\n", view["new_output"])
                    self.assertNotIn("row 0\n", view["screen"])
                    self.assertIn("--More--", view["screen"])
                    view = await interact([{"key": "Space"}])
                    self.assertNotIn("--More--", view["screen"])
                    self.assertIn("last row", view["screen"])
                    view = await interact(line("exit"))
                    self.assertEqual(view["stop_reason"], "closed")
                    self.assertIn("goodbye", view["new_output"])
                    await call("close", session_id=sid)
                    self.assertTrue((await client.call_tool("interact", {
                        "session_id": sid, "actions": [],
                    })).isError)
            await finished
        self.assertEqual(received, [
            b"\xff\xfd\x01", b"operator\r\n", b"sample\r\n", b"list\r\n", b" ", b"exit\r\n",
        ])
