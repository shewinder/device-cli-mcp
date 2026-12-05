import argparse
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .config import Device, load_devices
from .session import Key, Observation, Session, Text

WaitMs = Annotated[int, Field(ge=0, le=30000)]


def create_server(devices: dict[str, Device]) -> FastMCP:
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
    async def open_device(device_id: str, wait_ms: WaitMs = 1000) -> Observation:
        """Connect to a configured device and observe its first screen, including login prompts."""
        if device_id not in devices:
            raise ValueError(f"Unknown device. Configured IDs: {', '.join(devices)}")
        session = await Session.connect(devices[device_id])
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
    parser.add_argument("--config", type=Path, default=Path("devices.toml"))
    args = parser.parse_args()
    try:
        devices = load_devices(args.config)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Device configuration error: {exc}\n")
    create_server(devices).run(transport="stdio")


if __name__ == "__main__":
    main()
