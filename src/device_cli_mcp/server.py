import argparse
import asyncio
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from .config import Columns, Device, Enter, Host, Port, Rows
from .session import DEFAULT_QUIET_MS, Key, Observation, Session, Text

WaitMs = Annotated[int, Field(ge=0, le=30000)]
DEFAULT_TELNET_IDLE_TIMEOUT = 1800


async def expire_idle_sessions(sessions: dict[str, Session], timeout: int):
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(min(1, timeout))
        cutoff = loop.time() - timeout
        expired = [s for s in sessions.values()
                   if not s.lock.locked() and s.last_interaction <= cutoff]
        for session in expired:
            del sessions[session.id]
        await asyncio.gather(*(s.close() for s in expired))


def create_server(*, host: str = "127.0.0.1", port: int = 8000,
                  telnet_idle_timeout: int = DEFAULT_TELNET_IDLE_TIMEOUT) -> FastMCP:
    if telnet_idle_timeout < 0:
        raise ValueError("telnet_idle_timeout must be nonnegative")

    @asynccontextmanager
    async def lifespan(_server):
        sessions: dict[str, Session] = {}
        cleanup = (asyncio.create_task(expire_idle_sessions(sessions, telnet_idle_timeout))
                   if telnet_idle_timeout else None)
        try:
            yield sessions
        finally:
            if cleanup is not None:
                cleanup.cancel()
                await asyncio.gather(cleanup, return_exceptions=True)
            await asyncio.gather(*(s.close() for s in sessions.values()))
            sessions.clear()

    server = FastMCP("device-cli-mcp", host=host, port=port, lifespan=lifespan)

    @server.tool(name="open")
    async def open_device(
        ctx: Context, host: Host, port: Port = 23, wait_ms: WaitMs = 1000,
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
        ctx.request_context.lifespan_context[session.id] = session
        return result

    @server.tool()
    async def interact(
        ctx: Context, session_id: str, actions: list[Text | Key], since: int | None = None,
        wait_ms: WaitMs = 1000, quiet_ms: WaitMs = DEFAULT_QUIET_MS,
    ) -> Observation:
        """Send actions once, then observe. [] only reads. Pass the last revision as since
        to include asynchronous output between calls. wait_ms caps the observation; quiet_ms
        controls early return after output (0 waits the full window unless disconnected).
        A plain single-line command echo alone does not trigger quiet. Quiet/timeout does not imply completion.
        Text has no implicit Enter. Read with [] after timeout instead of resending input."""
        sessions = ctx.request_context.lifespan_context
        if session_id not in sessions:
            raise ValueError("Unknown or expired session_id; call open to reconnect")
        return await sessions[session_id].interact(actions, since, wait_ms, quiet_ms)

    @server.tool()
    async def close(ctx: Context, session_id: str) -> dict[str, str]:
        """Disconnect the device and release this session and its buffered output."""
        sessions = ctx.request_context.lifespan_context
        if session_id not in sessions:
            raise ValueError("Unknown or expired session_id")
        await sessions.pop(session_id).close()
        return {"session_id": session_id, "state": "closed"}

    return server


def main():
    parser = argparse.ArgumentParser(description="Interactive Telnet MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport. stdio is the default.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP listen address when using streamable-http.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="HTTP listen port when using streamable-http.",
    )
    parser.add_argument("--telnet-idle-timeout", type=int, default=DEFAULT_TELNET_IDLE_TIMEOUT,
                        metavar="SECONDS", help="Telnet idle timeout (default: 1800; 0 disables).")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.telnet_idle_timeout < 0:
        parser.error("--telnet-idle-timeout must be nonnegative")
    # The same tool registration is used for both transports.
    create_server(host=args.host, port=args.port, telnet_idle_timeout=args.telnet_idle_timeout).run(
        transport=args.transport
    )


if __name__ == "__main__":
    main()
