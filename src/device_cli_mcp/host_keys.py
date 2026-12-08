from pathlib import Path

import asyncssh
from filelock import FileLock


class AcceptNewHostKey(asyncssh.SSHClient):
    """Remember a first-use host key after the SSH handshake proves ownership."""

    def __init__(self, path: Path):
        self.path = path
        self.pending: tuple[str, str, int, asyncssh.SSHKey] | None = None
        self.auth_started = False

    def validate_host_public_key(self, host, addr, port, key):
        if self.auth_started:
            return self.pending == (host, addr, port, key)
        if not host or any(ord(c) < 33 or c.isspace() or c in "*?!|,@#/[]\\" for c in host):
            return False
        self.pending = host, addr, port, key
        return True

    def begin_auth(self, username):
        self.auth_started = True
        if self.pending is None:
            return
        host, addr, port, key = self.pending
        # Separate MCP processes can encounter the same new device simultaneously.
        with FileLock(str(self.path) + ".lock", timeout=1):
            with self.path.open("a+b") as store:
                store.seek(0)
                data = store.read()
                matches = asyncssh.import_known_hosts(data.decode()).match(
                    host, addr, None if port == 22 else port
                )
                trusted, _, revoked, *_ = matches
                if key in revoked or (key not in trusted and any(matches)):
                    raise asyncssh.HostKeyNotVerifiable("Host already has a different or revoked key")
                if key not in trusted:
                    label = host if port == 22 else f"[{host}]:{port}"
                    if data and not data.endswith(b"\n"):
                        store.write(b"\n")
                    store.write(label.encode() + b" " + key.export_public_key())
