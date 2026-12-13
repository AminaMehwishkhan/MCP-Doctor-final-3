"""Build, render and compare reports."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from . import rules

ICON = {"critical": "CRITICAL", "high": "HIGH", "medium": "MEDIUM", "low": "LOW", "info": "INFO"}


def build_report(obs: Dict[str, Any], target: Optional[Dict[str, Any]] = None, backend: str = "") -> Dict[str, Any]:
    findings = rules.evaluate(obs)
    s = rules.score(findings)
    counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in rules.SEVERITY_ORDER}
    return {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target": target or {},
        "backend": backend,
        "score": s,
        "grade": rules.grade(s),
        "spec_2026_ready": rules.spec_2026_ready(obs, findings),
        "counts": counts,
        "categories": rules.category_scores(findings),
        "findings": findings,
        "summary": {
            "era_used": obs.get("era_used"),
            "tools": len(obs.get("tools") or []),
            "tool_names": [t.get("name") for t in (obs.get("tools") or [])][:30],
            "calls": len(obs.get("calls") or []),
            "probe_seconds": obs.get("elapsed_s"),
            "build": obs.get("build"),
        },
    }


def key(f: Dict[str, Any]) -> str:
    return f"{f['rule']}:{f['subject']}"


def diff(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    b = {key(f): f for f in before["findings"]}
    a = {key(f): f for f in after["findings"]}
    resolved = [b[k] for k in b if k not in a]
    new = [a[k] for k in a if k not in b]
    remaining = [a[k] for k in a if k in b]
    return {
        "score_before": before["score"], "score_after": after["score"], "delta": after["score"] - before["score"],
        "grade_before": before["grade"], "grade_after": after["grade"],
        "resolved": resolved, "new": new, "remaining": remaining,
        "spec_2026_ready_before": before["spec_2026_ready"], "spec_2026_ready_after": after["spec_2026_ready"],
    }


def _line(f: Dict[str, Any]) -> str:
    subj = f" `{f['subject']}`" if f["subject"] else ""
    return f"- **{ICON[f['severity']]}** `{f['rule']}`{subj} {f['title']}\n  - Seen: {f['evidence']}\n  - Fix: {f['fix']}"


def to_markdown(rep: Dict[str, Any], delta: Optional[Dict[str, Any]] = None) -> str:
    t = rep["target"]
    name = t.get("command") or t.get("repo") or t.get("path") or "MCP server"
    out: List[str] = [f"# MCP Doctor report: {name}", ""]
    out.append(f"**Score {rep['score']}/100 (grade {rep['grade']})**. "
               f"Ready for MCP 2026-07-28: **{'yes' if rep['spec_2026_ready'] else 'no'}**. "
               f"{rep['summary']['tools']} tool(s) tested with {rep['summary']['calls']} calls "
               f"in {rep['summary']['probe_seconds']}s on `{rep['backend'] or 'unknown'}`.")
    out.append("")
    if delta:
        arrow = "up" if delta["delta"] > 0 else "down" if delta["delta"] < 0 else "unchanged"
        out.append(f"## Before and after\n\nScore {delta['score_before']} -> {delta['score_after']} ({arrow} {abs(delta['delta'])}). "
                   f"{len(delta['resolved'])} finding(s) fixed, {len(delta['new'])} new, {len(delta['remaining'])} still open.\n")
        for f in delta["resolved"][:12]:
            out.append(f"- fixed: `{f['rule']}` {f['subject']} {f['title']}".replace("  ", " "))
        out.append("")
    out.append("| Area | Score |\n|---|---|")
    for c, s in rep["categories"].items():
        out.append(f"| {c} | {s} |")
    out.append("")
    if not rep["findings"]:
        out.append("No findings.")
    for sev in rules.SEVERITY_ORDER:
        group = [f for f in rep["findings"] if f["severity"] == sev]
        if group:
            out.append(f"## {sev.capitalize()} ({len(group)})\n")
            out.extend(_line(f) for f in group)
            out.append("")
    return "\n".join(out)


def summary_line(rep: Dict[str, Any]) -> str:
    c = rep["counts"]
    return (f"score {rep['score']}/100 ({rep['grade']}), spec-2026 ready: {'yes' if rep['spec_2026_ready'] else 'no'}, "
            f"{c['critical']} critical / {c['high']} high / {c['medium']} medium / {c['low']} low")
