"""Local backend. NOT ISOLATED: it runs the server on this machine.

It exists so the probe, rules and fixer can be developed and tested without a
cloud account. Use the Sandcovery backend for anything you did not write.
Needs a POSIX shell (Linux, macOS, WSL or Git Bash).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from typing import Dict, Optional, Union

from .base import ExecResult, Sandbox


class LocalSandbox(Sandbox):
    name = "local"
    isolated = False

    def __init__(self) -> None:
        self.root: Optional[str] = None

    def start(self) -> None:
        self.root = tempfile.mkdtemp(prefix="mcp-doctor-")
        self.workdir = self.root.replace("\\", "/")

    def exec(self, command: str, timeout: int = 300, cwd: Optional[str] = None,
             env: Optional[Dict[str, str]] = None) -> ExecResult:
        merged = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT", "USERPROFILE")}
        merged.update(env or {})
        t0 = time.time()
        try:
            p = subprocess.run(command, shell=True, cwd=cwd or self.workdir, env=merged,
                               capture_output=True, text=True, timeout=timeout, errors="replace")
            return ExecResult(p.returncode, p.stdout, p.stderr, int((time.time() - t0) * 1000))
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return ExecResult(137, out, "killed: timeout", int((time.time() - t0) * 1000))

    def write_file(self, path: str, data: Union[bytes, str]) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data.encode() if isinstance(data, str) else data)

    def read_file(self, path: str) -> bytes:
        with open(path, "rb") as fh:
            return fh.read()

    def upload_dir(self, local: str, remote: str) -> None:
        if os.path.exists(remote):
            shutil.rmtree(remote)
        shutil.copytree(local, remote, ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv"))

    def destroy(self) -> None:
        if self.root and os.path.isdir(self.root):
            shutil.rmtree(self.root, ignore_errors=True)
