"""Sandcovery backend: runs the server under test in an isolated, ephemeral sandbox.

Uses the official `sandcovery` Python SDK (pip install sandcovery), which reads
SANDCOVERY_API_KEY. Every sandbox is destroyed when the run ends, and Sandcovery
also destroys it at its TTL if this process dies.

Built from the Sandcovery docs and the installed SDK's own signatures:
  sandboxes.create(slug=..., ttl_seconds=..., egress=...)
  sandboxes.exec(id, command, cwd=..., env=..., timeout_seconds=...) -> exit_code, stdout, stderr
  sandboxes.write_file / read_file / upload_dir / destroy
"""
from __future__ import annotations

import os
import shutil
import tempfile
from typing import Any, Dict, Optional, Union

from .base import ExecResult, Sandbox


def _friendly(exc: Exception) -> RuntimeError:
    """Turn an SDK error into a short message. The CLI prints RuntimeError as 'error: ...' with no traceback."""
    msg = " ".join(str(exc).split())
    low = msg.lower()
    if any(w in low for w in ("authenticate", "api key", "unauthor", "forbidden", " 401", " 403")):
        msg += (" -> Check SANDCOVERY_API_KEY in this window: it must be your real key (it starts with ak_), "
                "not a placeholder, and not revoked. Create a new key on the API Keys page of the Sandcovery dashboard.")
    return RuntimeError(f"Sandcovery error: {msg}")


SKIP = (".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", "*.pyc", ".DS_Store", ".env", ".env.*")


class SandcoverySandbox(Sandbox):
    name = "sandcovery"
    isolated = True

    def __init__(self, slug: str = "sandcovery/2x4:cheapest", ttl_seconds: int = 1800,
                 api_key: Optional[str] = None, client: Any = None, transport: Any = None,
                 egress: Optional[Dict[str, Any]] = None) -> None:
        self.slug = slug
        self.ttl_seconds = ttl_seconds
        self.api_key = api_key or os.environ.get("SANDCOVERY_API_KEY")
        self._client = client
        self._transport = transport
        self.egress = egress
        self.id: Optional[str] = None
        self.provider_slug: Optional[str] = None

    def _sdk(self):
        if self._client is None:
            try:
                from sandcovery import Sandcovery
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError("The Sandcovery backend needs the SDK: pip install sandcovery") from exc
            if not self.api_key:
                raise RuntimeError("Set SANDCOVERY_API_KEY (create a key at https://www.sandcovery.com/app, keys start with ak_).")
            self._client = Sandcovery(self.api_key, transport=self._transport) if self._transport else Sandcovery(self.api_key)
        return self._client

    def start(self) -> None:
        spec: Dict[str, Any] = {"slug": self.slug, "ttl_seconds": self.ttl_seconds}
        if self.egress:
            spec["egress"] = self.egress
        try:
            sb = self._sdk().sandboxes.create(**spec)
        except RuntimeError:
            raise
        except Exception as exc:
            raise _friendly(exc) from exc
        self.id = sb.id
        self.provider_slug = getattr(sb, "slug", None)
        home = self.exec("echo $HOME", timeout=60).stdout.strip() or "/root"
        self.workdir = f"{home}/mcp-doctor"
        self.exec(f"mkdir -p {self.workdir}", timeout=60)

    def exec(self, command: str, timeout: int = 300, cwd: Optional[str] = None,
             env: Optional[Dict[str, str]] = None) -> ExecResult:
        opts: Dict[str, Any] = {"timeout_seconds": max(1, int(timeout))}
        if cwd:
            opts["cwd"] = cwd
        if env:
            opts["env"] = env
        try:
            r = self._sdk().sandboxes.exec(self.id, command, **opts)
        except RuntimeError:
            raise
        except Exception as exc:
            raise _friendly(exc) from exc
        return ExecResult(r.exit_code, r.stdout, getattr(r, "stderr", "") or "", getattr(r, "duration_ms", 0) or 0)

    def write_file(self, path: str, data: Union[bytes, str]) -> None:
        try:
            self._sdk().sandboxes.write_file(self.id, path, data)
        except RuntimeError:
            raise
        except Exception as exc:
            raise _friendly(exc) from exc

    def read_file(self, path: str) -> bytes:
        try:
            return self._sdk().sandboxes.read_file(self.id, path)
        except RuntimeError:
            raise
        except Exception as exc:
            raise _friendly(exc) from exc

    def upload_dir(self, local: str, remote: str) -> None:
        # The SDK tars everything in the folder, node_modules and .git included, and has a size cap.
        # Stage a clean copy first; dependencies are installed inside the sandbox anyway.
        with tempfile.TemporaryDirectory(prefix="mcp-doctor-upload-") as stage:
            clean = os.path.join(stage, "src")
            shutil.copytree(local, clean, symlinks=False, ignore=shutil.ignore_patterns(*SKIP))
            try:
                self._sdk().sandboxes.upload_dir(self.id, clean, remote)
            except RuntimeError:
                raise
            except Exception as exc:
                raise _friendly(exc) from exc

    def destroy(self) -> None:
        if self.id:
            try:
                self._sdk().sandboxes.destroy(self.id)
            except Exception:  # TTL will clean up; never mask the real error
                pass
            self.id = None
        if self._client is not None and hasattr(self._client, "close"):
            try:
                self._client.close()
            except Exception:
                pass
