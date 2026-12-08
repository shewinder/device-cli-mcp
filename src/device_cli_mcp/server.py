import argparse
import asyncio
from contextlib import asynccontextmanager
from typing import Annotated

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from .config import Columns, Device, Enter, Host, Port, Protocol, Rows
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


def create_server(*, host: str = "127.0.0.1", port: int = 8000, ssh_known_hosts: str | None = None,
                  ssh_accept_new: bool = False,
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
        ctx: Context, host: Host, port: Port | None = None, wait_ms: WaitMs = 1000,
        encoding: str = "utf-8", enter: Enter | None = None, term: str = "vt100",
        cols: Columns = 80, rows: Rows = 24,
        protocol: Protocol = "telnet", username: str | None = None, password: str | None = None,
    ) -> Observation:
        """Open a persistent interactive device terminal. SSH requires username and password.
        Default port/Enter: Telnet 23/CRLF, SSH 22/CR. wait_ms controls the first observation."""
        device = Device.for_protocol(host, protocol, port, enter, encoding=encoding, term=term,
                                     cols=cols, rows=rows)
        if protocol == "ssh":
            if not username or password is None:
                raise ValueError("SSH requires username and password")
            session = await Session.connect_ssh(device, username, password, ssh_known_hosts, ssh_accept_new)
        else:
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
    parser = argparse.ArgumentParser(description="Interactive Telnet and SSH MCP server")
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
    parser.add_argument("--session-idle-timeout", "--telnet-idle-timeout", type=int,
                        default=DEFAULT_TELNET_IDLE_TIMEOUT, metavar="SECONDS",
                        help="Device session idle timeout (default: 1800; 0 disables).")
    parser.add_argument("--ssh-known-hosts", help="SSH known_hosts file (default: ~/.ssh/known_hosts).")
    parser.add_argument("--ssh-host-key-policy", choices=("strict", "accept-new"), default="strict",
                        help="With accept-new, record the first key and reject changed keys.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.session_idle_timeout < 0:
        parser.error("--session-idle-timeout must be nonnegative")
    # The same tool registration is used for both transports.
    create_server(host=args.host, port=args.port, ssh_known_hosts=args.ssh_known_hosts,
                  ssh_accept_new=args.ssh_host_key_policy == "accept-new",
                  telnet_idle_timeout=args.session_idle_timeout).run(
        transport=args.transport
    )


if __name__ == "__main__":
    main()
