"""Command line: mcp-doctor diagnose | fix | explain

Examples
  mcp-doctor diagnose --path ./my-server --cmd "node dist/index.js" --backend sandcovery
  mcp-doctor diagnose --repo https://github.com/you/server --cmd "python -m server" --backend sandcovery
  mcp-doctor fix --path ./my-server --cmd "python server.py" --fixer both --backend sandcovery
  mcp-doctor explain R002
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

from . import html_report
from . import report as reports
from .fixer import make_fixer
from .rules import RULES, explain
from .runner import DoctorError, Target, diagnose, fix_and_verify


def make_sandbox(kind: str, ttl: int):
    if kind == "sandcovery":
        from .sandbox.sandcovery import SandcoverySandbox
        return SandcoverySandbox(ttl_seconds=ttl)
    if kind == "local":
        from .sandbox.local import LocalSandbox
        return LocalSandbox()
    raise DoctorError(f"unknown backend {kind!r}")


def make_wellknown(domain: Optional[str]):
    if not domain:
        return None
    from .wellknown import WellknownClient
    return WellknownClient()


def add_target_args(p: argparse.ArgumentParser) -> None:
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--repo", help="git URL to clone inside the sandbox")
    src.add_argument("--path", help="local folder to upload to the sandbox")
    p.add_argument("--ref", help="branch or tag for --repo")
    p.add_argument("--subdir", help="server lives in this subfolder of the repo")
    p.add_argument("--cmd", required=True, help="command that starts the server on stdio, run from the source folder")
    p.add_argument("--install", help="install/build command (default: autodetect npm/pip; pass '' to skip)")
    p.add_argument("--env", action="append", default=[], metavar="K=V", help="environment variable for the server (test values only)")
    p.add_argument("--domain", help="also ask Wellknown to audit this domain")
    p.add_argument("--backend", choices=["sandcovery", "local"], default="sandcovery",
                   help="sandcovery = isolated cloud sandbox (default); local = NOT isolated, development only")
    p.add_argument("--ttl", type=int, default=1800, help="sandbox lifetime in seconds")
    p.add_argument("--max-tools", type=int, default=30)
    p.add_argument("--json", dest="as_json", action="store_true", help="print JSON instead of markdown")
    p.add_argument("--out", help="write the report to this file")
    p.add_argument("--html", metavar="FILE", help="also write a visual HTML dashboard (one file, works offline)")
    p.add_argument("--open", dest="open_html", action="store_true",
                   help="open the HTML dashboard in your browser when done (writes mcp-doctor-report.html if --html is not given)")


def target_from(a) -> Target:
    env = dict(kv.split("=", 1) for kv in a.env if "=" in kv)
    return Target(command=a.cmd, repo=a.repo, ref=a.ref, path=a.path, subdir=a.subdir, install=a.install, env=env, domain=a.domain)


def emit(text: str, out: Optional[str]) -> None:
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {out}")
    else:
        print(text)


def write_html(a, page: str) -> None:
    """Write the dashboard if asked, and open it in the browser if asked."""
    path = a.html or ("mcp-doctor-report.html" if a.open_html else None)
    if not path:
        return
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"wrote {path}", file=sys.stderr)
    if a.open_html:
        import webbrowser
        from pathlib import Path
        webbrowser.open(Path(path).resolve().as_uri())


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="mcp-doctor", description="Diagnose and repair MCP servers inside a sandbox.")
    sub = ap.add_subparsers(dest="cmd_name", required=True)

    d = sub.add_parser("diagnose", help="probe a server and print a scored report")
    add_target_args(d)

    f = sub.add_parser("fix", help="diagnose, change the source, probe again, print before/after and a patch")
    add_target_args(f)
    f.add_argument("--fixer", choices=["rules", "llm", "both"], default="rules")
    f.add_argument("--provider", choices=["gemini", "anthropic"], default="gemini")
    f.add_argument("--rounds", type=int, default=2)
    f.add_argument("--patch-out", help="write the patch to this file")

    e = sub.add_parser("explain", help="explain one rule")
    e.add_argument("rule_id", nargs="?")

    a = ap.parse_args(argv)
    try:
        if a.cmd_name == "explain":
            if not a.rule_id:
                for r in RULES.values():
                    print(f"{r.id}  {r.severity:8s} {r.title}")
                return 0
            info = explain(a.rule_id)
            if info is None:
                print(f"error: no rule named {a.rule_id!r}. Run 'mcp-doctor explain' to list them.", file=sys.stderr)
                return 2
            print(json.dumps(info, indent=2))
            return 0

        if a.backend == "local":
            print("note: the local backend is NOT isolated. Do not run code you did not write.", file=sys.stderr)
        sandbox = make_sandbox(a.backend, a.ttl)
        target = target_from(a)
        wk = make_wellknown(a.domain)

        if a.cmd_name == "diagnose":
            rep = diagnose(sandbox, target, wellknown=wk, max_tools=a.max_tools)
            emit(json.dumps(rep, indent=2) if a.as_json else reports.to_markdown(rep), a.out)
            if a.html or a.open_html:
                write_html(a, html_report.to_html(rep))
            return 0 if rep["score"] >= 75 else 1

        fixer = make_fixer(a.fixer, a.provider)
        res = fix_and_verify(sandbox, target, fixer, wellknown=wk, rounds=a.rounds, max_tools=a.max_tools)
        if a.patch_out:
            with open(a.patch_out, "w", encoding="utf-8") as fh:
                fh.write(res["patch"])
        if a.as_json:
            emit(json.dumps({k: v for k, v in res.items()}, indent=2), a.out)
        else:
            emit(reports.to_markdown(res["after"], delta=res["delta"]) + "\n\n## Changes made\n" +
                 ("\n".join(f"- {x}" for x in res["actions"]) or "- none") + "\n\n```diff\n" + res["patch"] + "```\n", a.out)
        if a.html or a.open_html:
            write_html(a, html_report.to_html(res["after"], delta=res["delta"], before=res["before"],
                                              actions=res["actions"], patch=res["patch"]))
        return 0 if res["after"]["score"] >= 75 else 1
    except DoctorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
