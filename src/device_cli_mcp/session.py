import asyncio
from collections import deque
from contextlib import asynccontextmanager
from typing import Literal
from uuid import uuid4

import pyte
import telnetlib3
from pydantic import BaseModel, ConfigDict

from .config import Device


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
QUIET_SECONDS = 0.12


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

    def __init__(self, device, reader, writer):
        self.id = uuid4().hex
        self.writer = writer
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
            self.writer.close()

    async def close(self):
        self.closed = True
        self.changed.set()
        self.writer.close()
        self.reader_task.cancel()
        await asyncio.gather(self.reader_task, return_exceptions=True)
        await self.writer.wait_closed()

    @asynccontextmanager
    async def _interaction(self):
        async with self.lock:
            try:
                yield
            finally:
                self.last_interaction = asyncio.get_running_loop().time()

    async def interact(self, actions, since: int | None, wait_ms: int) -> Observation:
        async with self._interaction():
            if since is None:
                since = self.revision
            if not 0 <= since <= self.revision:
                raise ValueError(f"since must be between 0 and {self.revision}")
            baseline = since
            if actions:
                if self.closed:
                    raise ValueError("Session closed; use actions=[] to read its final output")
                keys = KEYS | {"Enter": self.enter}
                payload = "".join(
                    a.text if isinstance(a, Text) else keys[a.key] for a in actions
                )
                baseline = self.revision
                self.writer.write(payload)
                await self.writer.drain()
            reason = await self._wait(baseline, wait_ms)
            # Trim blank rows but preserve spaces on the prompt/cursor row.
            rows = [row.rstrip() for row in self.screen.display]
            cursor = self.screen.cursor
            rows[cursor.y] = rows[cursor.y].ljust(cursor.x)
            return Observation(
                session_id=self.id, state="closed" if self.closed else "open",
                screen="\n".join(rows).rstrip("\n"),
                new_output="".join(self.history)[max(0, since - self.start):],
                revision=self.revision, truncated=since < self.start,
                stop_reason=reason, error=self.error,
            )

    async def _wait(self, baseline: int, wait_ms: int):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_ms / 1000
        while not self.closed:
            now = loop.time()
            remaining = deadline - now
            if self.revision > baseline:
                quiet_in = self.last_output + QUIET_SECONDS - now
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
