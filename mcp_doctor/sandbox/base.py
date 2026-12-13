"""The small surface MCP Doctor needs from a sandbox.

Anything that can run a shell command and move a file can host the probe, so
adding another provider (BoxLite, E2B, ...) is one short class.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Dict, Optional, Union


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def tail(self, n: int = 600) -> str:
        text = (self.stdout + ("\n" + self.stderr if self.stderr else "")).strip()
        return text[-n:]


class Sandbox:
    """Base class. Subclasses set `name` and `workdir` in start()."""

    name = "base"
    isolated = True  # False for the local backend, which is for development and tests only
    workdir = "/tmp/mcp-doctor"

    def __enter__(self) -> "Sandbox":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.destroy()

    # --- to implement
    def start(self) -> None:
        raise NotImplementedError

    def exec(self, command: str, timeout: int = 300, cwd: Optional[str] = None,
             env: Optional[Dict[str, str]] = None) -> ExecResult:
        raise NotImplementedError

    def write_file(self, path: str, data: Union[bytes, str]) -> None:
        raise NotImplementedError

    def read_file(self, path: str) -> bytes:
        raise NotImplementedError

    def upload_dir(self, local: str, remote: str) -> None:
        raise NotImplementedError

    def destroy(self) -> None:
        raise NotImplementedError

    # --- shared helpers
    def path(self, *parts: str) -> str:
        return "/".join([self.workdir.rstrip("/"), *parts])

    def sh(self, command: str, **kw) -> ExecResult:
        return self.exec(command, **kw)


def q(s: str) -> str:
    return shlex.quote(s)
