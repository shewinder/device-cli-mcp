import argparse
import asyncio
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .config import Columns, Device, Enter, Host, Port, Rows
from .session import Key, Observation, Session, Text

WaitMs = Annotated[int, Field(ge=0, le=30000)]


def create_server() -> FastMCP:
    sessions: dict[str, Session] = {}

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield
        finally:
            await asyncio.gather(*(s.close() for s in sessions.values()))
            sessions.clear()

    server = FastMCP("device-cli-mcp", lifespan=lifespan)

    @server.tool(name="open")
    async def open_device(
        host: Host, port: Port = 23, wait_ms: WaitMs = 1000,
        encoding: str = "utf-8", enter: Enter = "CRLF", term: str = "vt100",
        cols: Columns = 80, rows: Rows = 24,
        protocol: Literal["telnet", "ssh"] = "telnet",
    ) -> Observation:
        """Open an interactive session and observe its first screen. Telnet is available;
        the ssh protocol value is reserved for future support."""
        if protocol == "ssh":
            raise ValueError("SSH is not implemented yet.")
        device = Device(host=host, port=port, encoding=encoding, enter=enter,
                        term=term, cols=cols, rows=rows)
        session = await Session.connect(device)
        try:
            result = await session.interact([], 0, wait_ms)
        except BaseException:
            await session.close()
            raise
        sessions[session.id] = session
        return result

    @server.tool()
    async def interact(
        session_id: str, actions: list[Text | Key], since: int | None = None,
        wait_ms: WaitMs = 1000,
    ) -> Observation:
        """Send actions once, then observe. [] only reads. Pass the last revision as since
        to include asynchronous output between calls. Quiet/timeout does not imply completion.
        Text has no implicit Enter. Read with [] after timeout instead of resending input."""
        if session_id not in sessions:
            raise ValueError("Unknown session_id")
        return await sessions[session_id].interact(actions, since, wait_ms)

    @server.tool()
    async def close(session_id: str) -> dict[str, str]:
        """Disconnect the device and release this session and its buffered output."""
        if session_id not in sessions:
            raise ValueError("Unknown session_id")
        await sessions.pop(session_id).close()
        return {"session_id": session_id, "state": "closed"}

    return server


def main():
    parser = argparse.ArgumentParser(description="Interactive Telnet MCP server (stdio)")
    parser.parse_args()
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
