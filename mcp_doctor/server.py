"""MCP Doctor as an MCP server, so an agent can check and repair MCP servers itself.

Run:  python -m mcp_doctor.server        (stdio)

Safety: the server under test always runs in a Sandcovery sandbox. The unisolated
local backend is only available if you start this server with MCP_DOCTOR_ALLOW_LOCAL=1.
Fixes are returned as a patch. Nothing is written to your disk.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any, Dict, Optional

from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from . import __version__
from . import report as reports
from .cli import make_sandbox, make_wellknown
from .fixer import make_fixer
from .rules import RULES, explain
from .runner import DoctorError, Target, diagnose, fix_and_verify

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

mcp = MCPServer(
    "mcp-doctor",
    instructions=("Checks MCP servers by running them in an isolated sandbox, scores them, checks readiness for the "
                  "MCP 2026-07-28 spec, and can propose a fix and prove it with a second run."),
    version=__version__,
    cache_hints={"tools/list": CacheHint(ttl_ms=300_000, scope="public")},
)

READ_ONLY_OPEN = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=True)
LOOKUP = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _backend(name: str) -> str:
    if name == "local" and os.environ.get("MCP_DOCTOR_ALLOW_LOCAL") != "1":
        raise ValueError("The local backend is not isolated and is disabled. Use backend 'sandcovery'.")
    if name not in ("sandcovery", "local"):
        raise ValueError("backend must be 'sandcovery' or 'local'")
    return name


def _target(command: str, repo: Optional[str], path: Optional[str], subdir: Optional[str], install: Optional[str],
            domain: Optional[str]) -> Target:
    if bool(repo) == bool(path):
        raise ValueError("Give exactly one of repo (a git URL) or path (a local folder).")
    if not command.strip():
        raise ValueError("command is required: the command that starts the server on stdio, for example 'node dist/index.js'.")
    return Target(command=command, repo=repo or None, path=path or None, subdir=subdir or None, install=install, domain=domain or None)


def _brief(rep: Dict[str, Any]) -> Dict[str, Any]:
    return {"score": rep["score"], "grade": rep["grade"], "spec_2026_ready": rep["spec_2026_ready"],
            "summary": rep["summary"], "findings": [
                {k: f[k] for k in ("rule", "severity", "subject", "title", "evidence", "fix")} for f in rep["findings"]]}


@mcp.tool(annotations=READ_ONLY_OPEN)
def diagnose_mcp_server(command: str, repo: str = "", path: str = "", subdir: str = "", install: Optional[str] = None,
                        domain: str = "", backend: str = "sandcovery") -> Dict[str, Any]:
    """Run an MCP server in an isolated sandbox, probe every tool, and return a scored report.

    Args:
        command: Command that starts the server on stdio, run from the source folder, for example "node dist/index.js".
        repo: Git URL to clone inside the sandbox. Give either repo or path.
        path: Local folder to upload to the sandbox. Give either repo or path.
        subdir: Subfolder of the repo that holds the server, if it is not the root.
        install: Install or build command. Leave unset to autodetect npm or pip. Use an empty string to skip.
        domain: Optional domain to also audit with Wellknown, for example "example.com".
        backend: "sandcovery" (isolated, default).
    """
    rep = diagnose(make_sandbox(_backend(backend), 1800), _target(command, repo, path, subdir, install, domain),
                   wellknown=make_wellknown(domain or None))
    return _brief(rep)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=True))
def fix_and_verify_mcp_server(command: str, repo: str = "", path: str = "", subdir: str = "", install: Optional[str] = None,
                              fixer: str = "rules", backend: str = "sandcovery") -> Dict[str, Any]:
    """Diagnose an MCP server, change its source inside the sandbox, probe it again, and return before/after scores and a patch.

    The patch is returned as text. Nothing is written to the local disk.

    Args:
        command: Command that starts the server on stdio, for example "python server.py".
        repo: Git URL to clone inside the sandbox. Give either repo or path.
        path: Local folder to upload to the sandbox. Give either repo or path.
        subdir: Subfolder of the repo that holds the server, if it is not the root.
        install: Install or build command. Leave unset to autodetect. Use an empty string to skip.
        fixer: "rules" (mechanical fixes only), "llm" (needs GEMINI_API_KEY) or "both".
        backend: "sandcovery" (isolated, default).
    """
    if fixer not in ("rules", "llm", "both"):
        raise ValueError("fixer must be rules, llm or both")
    res = fix_and_verify(make_sandbox(_backend(backend), 3600), _target(command, repo, path, subdir, install, None),
                         make_fixer(fixer))
    return {"before": _brief(res["before"]), "after": _brief(res["after"]), "delta": res["delta"],
            "actions": res["actions"], "patch": res["patch"]}


@mcp.tool(annotations=LOOKUP)
def explain_rule(rule_id: str) -> Dict[str, Any]:
    """Explain one MCP Doctor rule: why it matters, how to fix it, and which spec change it comes from.

    Args:
        rule_id: A rule id such as "R002" or "S001".
    """
    info = explain(rule_id)
    if info is None:
        raise ValueError(f"No rule named {rule_id!r}. Known rules: {', '.join(RULES)}")
    return info


@mcp.tool(annotations=LOOKUP)
def list_rules() -> Dict[str, Any]:
    """List every rule MCP Doctor checks, with its severity and category."""
    return {"rules": [{"id": r.id, "severity": r.severity, "category": r.category, "title": r.title, "spec": r.spec}
                      for r in RULES.values()]}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
