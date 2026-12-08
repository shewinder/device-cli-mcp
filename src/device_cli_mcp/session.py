import asyncio
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

import asyncssh
import pyte
import telnetlib3
from pydantic import BaseModel, ConfigDict

from .config import Device
from .host_keys import AcceptNewHostKey


class Text(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal[
        "Enter", "Space", "Tab", "Backspace", "Escape", "Up", "Down", "Right", "Left", "Ctrl+C"
    ]


KEYS = {
    "Space": " ", "Tab": "\t", "Backspace": "\x08", "Escape": "\x1b",
    "Up": "\x1b[A", "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D", "Ctrl+C": "\x03",
}
ENTER = {"CRLF": "\r\n", "CR": "\r", "LF": "\n"}
HISTORY_LIMIT = 65536
DEFAULT_QUIET_MS = 120


class Observation(BaseModel):
    session_id: str
    state: Literal["open", "closed"]
    screen: str
    new_output: str
    revision: int
    truncated: bool
    stop_reason: Literal["quiet", "timeout", "closed"]
    error: str | None = None


class Session:
    @classmethod
    async def connect(cls, device: Device):
        reader, writer = await telnetlib3.open_connection(
            host=device.host, port=device.port, client_factory=telnetlib3.TelnetClient,
            encoding=device.encoding, force_binary=True, term=device.term,
            cols=device.cols, rows=device.rows, connect_timeout=8, connect_maxwait=1,
        )
        return cls(device, reader, writer)

    @classmethod
    async def connect_ssh(cls, device: Device, username: str, password: str, known_hosts: str | None,
                          accept_new: bool = False):
        trust = {"known_hosts": known_hosts} if known_hosts else {}
        if accept_new:
            path = Path(known_hosts or "~/.ssh/known_hosts").expanduser()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=True)
            trust = {"known_hosts": str(path), "client_factory": lambda: AcceptNewHostKey(path)}
        try:
            connection = await asyncssh.connect(
                device.host, device.port, username=username, password=password, config=None,
                preferred_auth=("keyboard-interactive", "password"), connect_timeout=8,
                **trust,
            )
        except asyncssh.HostKeyNotVerifiable as exc:
            raise ValueError("SSH host key verification failed; verify the device key in known_hosts") from exc
        except asyncssh.PermissionDenied as exc:
            raise ValueError("SSH authentication failed for this user") from exc
        except TimeoutError as exc:
            raise ValueError("SSH connection or authentication timed out") from exc
        try:
            async with asyncio.timeout(8):
                process = await connection.create_process(
                    request_pty=True, term_type=device.term, term_size=(device.cols, device.rows),
                    encoding=device.encoding, errors="replace", stderr=asyncssh.STDOUT,
                )
            return cls(device, process.stdout, process.stdin, connection)
        except BaseException as exc:
            connection.close()
            await connection.wait_closed()
            if isinstance(exc, (asyncssh.ChannelOpenError, TimeoutError)):
                raise ValueError(f"SSH interactive PTY/shell request failed: {exc or 'timed out'}") from exc
            raise

    def __init__(self, device, reader, writer, connection=None):
        self.id = uuid4().hex
        self.writer = writer
        self.connection = connection if connection is not None else writer
        self.enter = ENTER[device.enter]
        self.screen = pyte.Screen(device.cols, device.rows)
        self.stream = pyte.Stream(self.screen)
        self.history: deque[str] = deque()
        self.start = self.revision = 0
        self.changed = asyncio.Event()
        self.lock = asyncio.Lock()
        self.last_interaction = asyncio.get_running_loop().time()
        self.last_output = 0.0
        self.closed = False
        self.error = None
        self.reader_task = asyncio.create_task(self._read(reader))

    async def _read(self, reader):
        try:
            while chunk := await reader.read(4096):
                self.stream.feed(chunk)
                self.history.append(chunk)
                self.revision += len(chunk)
                while self.revision - self.start > HISTORY_LIMIT:
                    self.start += len(self.history.popleft())
                self.last_output = asyncio.get_running_loop().time()
                self.changed.set()
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.closed = True
            self.changed.set()
            self.connection.close()

    async def close(self):
        self.closed = True
        self.changed.set()
        self.connection.close()
        self.reader_task.cancel()
        await asyncio.gather(self.reader_task, return_exceptions=True)
        await self.connection.wait_closed()

    @asynccontextmanager
    async def _interaction(self):
        async with self.lock:
            try:
                yield
            finally:
                self.last_interaction = asyncio.get_running_loop().time()

    def _output_since(self, revision: int) -> str:
        remaining = self.revision - revision
        chunks = []
        for chunk in reversed(self.history):
            if remaining <= 0:
                break
            chunks.append(chunk[-remaining:])
            remaining -= len(chunk)
        return "".join(reversed(chunks))

    async def interact(self, actions, since: int | None, wait_ms: int,
                       quiet_ms: int = DEFAULT_QUIET_MS) -> Observation:
        async with self._interaction():
            if since is None:
                since = self.revision
            if not 0 <= since <= self.revision:
                raise ValueError(f"since must be between 0 and {self.revision}")
            baseline = since
            expected_echo = None
            if actions:
                if self.closed:
                    raise ValueError("Session closed; use actions=[] to read its final output")
                keys = KEYS | {"Enter": self.enter}
                payload = "".join(
                    a.text if isinstance(a, Text) else keys[a.key] for a in actions
                )
                if payload.endswith(("\r", "\n")):
                    line = payload.rstrip("\r\n")
                    if "\n" not in line and "\r" not in line:
                        expected_echo = line
                baseline = self.revision
                self.writer.write(payload)
                await self.writer.drain()
            reason = await self._wait(baseline, wait_ms, quiet_ms, expected_echo)
            # Trim blank rows but preserve spaces on the prompt/cursor row.
            rows = [row.rstrip() for row in self.screen.display]
            cursor = self.screen.cursor
            rows[cursor.y] = rows[cursor.y].ljust(cursor.x)
            return Observation(
                session_id=self.id, state="closed" if self.closed else "open",
                screen="\n".join(rows).rstrip("\n"),
                new_output=self._output_since(since),
                revision=self.revision, truncated=since < self.start,
                stop_reason=reason, error=self.error,
            )

    async def _wait(self, baseline: int, wait_ms: int, quiet_ms: int, expected_echo: str | None):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_ms / 1000
        while not self.closed:
            now = loop.time()
            remaining = deadline - now
            if quiet_ms and self.revision > baseline and expected_echo is not None:
                # A device may echo a submitted line in several reads before executing it.
                received = self._output_since(baseline).strip("\r\n")
                if baseline < self.start or not expected_echo.startswith(received):
                    expected_echo = None
            if quiet_ms and self.revision > baseline and expected_echo is None:
                quiet_in = self.last_output + quiet_ms / 1000 - now
                if quiet_in <= 0:
                    return "quiet"
                remaining = min(remaining, quiet_in)
            if remaining <= 0:
                return "timeout"
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                pass
        return "closed"
