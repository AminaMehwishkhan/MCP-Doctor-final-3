"""A one-file HTML dashboard for a report.

No scripts, fonts or images from the internet: the page works offline and sends nothing anywhere.
Every piece of text that comes from the probed server (tool names, evidence, diffs) is HTML-escaped.
"""
from __future__ import annotations

import html
import math
from typing import Any, Dict, List, Optional

from . import rules

GRADE_COLOR = {"A": "#3ddc97", "B": "#5ad1e6", "C": "#f4c95d", "D": "#f59f58", "F": "#ff6b6b"}
SEV_COLOR = {"critical": "#ff6b6b", "high": "#f59f58", "medium": "#f4c95d", "low": "#7aa7ff", "info": "#8b97a8"}
RADIUS = 54
CIRC = 2 * math.pi * RADIUS


def esc(x: Any) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _gauge(label: str, score: int, grade: str, big: bool = False) -> str:
    color = GRADE_COLOR.get(grade, "#8b97a8")
    offset = CIRC * (1 - max(0, min(100, score)) / 100)
    size = 200 if big else 150
    return (
        f'<div class="gauge{" big" if big else ""}" style="--c:{color}">'
        f'<svg viewBox="0 0 140 140" width="{size}" height="{size}" role="img" aria-label="{esc(label)} score {score} out of 100, grade {esc(grade)}">'
        f'<circle class="track" cx="70" cy="70" r="{RADIUS}"/>'
        f'<circle class="ring" cx="70" cy="70" r="{RADIUS}" style="--full:{CIRC:.2f};--off:{offset:.2f}"/>'
        f'</svg>'
        f'<div class="gnum"><span class="count" data-to="{score}">{score}</span><small>/100</small></div>'
        f'<div class="glabel">{esc(label)} <b class="grade">{esc(grade)}</b></div>'
        f'</div>'
    )


def _area_rows(after: Dict[str, int], before: Optional[Dict[str, int]]) -> str:
    rows = []
    for name, val in after.items():
        color = "#3ddc97" if val >= 90 else "#f4c95d" if val >= 60 else "#ff6b6b"
        ghost = ""
        if before is not None and before.get(name, val) != val:
            ghost = f'<span class="ghost" style="--w:{before[name]}%"></span>'
        rows.append(
            f'<div class="arow"><span class="aname">{esc(name)}</span>'
            f'<span class="bar">{ghost}<span class="fill" style="--w:{val}%;--bc:{color}"></span></span>'
            f'<span class="aval">{val}</span></div>')
    return "\n".join(rows)


def _finding(f: Dict[str, Any], state: str = "") -> str:
    sev = f.get("severity", "info")
    subj = f'<code class="subj">{esc(f["subject"])}</code>' if f.get("subject") else ""
    tag = {"fixed": '<span class="tag ok">fixed</span>', "new": '<span class="tag warn">new</span>'}.get(state, "")
    return (
        f'<article class="finding {esc(state)}" style="--sev:{SEV_COLOR.get(sev, "#8b97a8")}">'
        f'<header><span class="sev">{esc(sev)}</span><code>{esc(f.get("rule"))}</code>{subj}{tag}</header>'
        f'<h4>{esc(f.get("title"))}</h4>'
        f'<p><b>Seen:</b> {esc(f.get("evidence"))}</p>'
        f'<p><b>Fix:</b> {esc(f.get("fix"))}</p>'
        f'</article>')


def _diff(patch: str) -> str:
    out = []
    for line in patch.splitlines():
        cls = ("file" if line.startswith(("+++", "---", "diff ", "Index:")) else "hunk" if line.startswith("@@")
               else "add" if line.startswith("+") else "del" if line.startswith("-") else "ctx")
        out.append(f'<span class="dl {cls}">{esc(line) or " "}</span>')
    return "".join(out)   # each line is a block, so no newline between them (a newline would double the spacing)


CSS = """
:root{--bg:#0b1220;--card:#121c30;--card2:#16233b;--line:#22314d;--text:#e8eefc;--mute:#9db0cf;--ok:#3ddc97;--bad:#ff6b6b;--warn:#f4c95d;--acc:#5ad1e6}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#15264a 0,var(--bg) 60%);color:var(--text);
 font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:1040px;margin:0 auto;padding:28px 20px 64px}
.top{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin-bottom:22px}
.brand{font-weight:700;font-size:22px;letter-spacing:.2px}.brand span{color:var(--acc)}
.target{font-family:ui-monospace,Consolas,monospace;color:var(--mute);font-size:14px;overflow-wrap:anywhere}
.chips{display:flex;gap:8px;flex-wrap:wrap}
.chip{padding:4px 10px;border-radius:999px;border:1px solid var(--line);background:var(--card);font-size:13px;color:var(--mute)}
.chip.good{color:var(--ok);border-color:#1f5b45}.chip.bad{color:var(--bad);border-color:#6b2b2b}
.hero{background:linear-gradient(180deg,var(--card2),var(--card));border:1px solid var(--line);border-radius:20px;padding:26px;
 display:flex;flex-wrap:wrap;gap:28px;align-items:center;justify-content:center}
.arrow{font-size:38px;color:var(--mute)}
.delta{padding:6px 14px;border-radius:999px;font-weight:700;font-size:20px;background:#12392e;color:var(--ok);border:1px solid #1f5b45}
.delta.down{background:#3b1a1a;color:var(--bad);border-color:#6b2b2b}
.gauge{position:relative;text-align:center}.gauge svg{transform:rotate(-90deg)}
.track{fill:none;stroke:#1b2a45;stroke-width:12}
.ring{fill:none;stroke:var(--c);stroke-width:12;stroke-linecap:round;stroke-dasharray:var(--full);stroke-dashoffset:var(--off);
 animation:draw 1.4s cubic-bezier(.2,.8,.2,1) both}
@keyframes draw{from{stroke-dashoffset:var(--full)}}
.gnum{position:absolute;left:0;right:0;top:34%;font-size:40px;font-weight:800;line-height:1}
.gauge.big .gnum{font-size:52px;top:35%}.gnum small{font-size:14px;color:var(--mute);font-weight:500}
.glabel{margin-top:6px;color:var(--mute);font-size:15px}.grade{color:var(--c);font-size:18px;margin-left:4px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:18px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px}
.stat b{display:block;font-size:24px}.stat span{color:var(--mute);font-size:13px}
h2{margin:30px 0 12px;font-size:19px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px}
.arow{display:grid;grid-template-columns:150px 1fr 42px;gap:12px;align-items:center;margin:9px 0}
.aname{color:var(--mute);font-size:14px}.aval{text-align:right;font-weight:700}
.bar{position:relative;height:12px;border-radius:99px;background:#1b2a45;overflow:hidden}
.fill,.ghost{position:absolute;left:0;top:0;bottom:0;border-radius:99px}
.fill{width:var(--w);background:var(--bc);animation:grow 1.2s cubic-bezier(.2,.8,.2,1) both}
.ghost{left:var(--w);width:4px;margin-left:-2px;border-radius:2px;background:#ff6b6b;z-index:2;box-shadow:0 0 0 2px #0b1220}
@keyframes grow{from{width:0}}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}
.finding{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--sev);border-radius:12px;padding:12px 14px}
.finding header{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.finding h4{margin:6px 0 4px;font-size:16px}.finding p{margin:3px 0;color:var(--mute);font-size:14px;overflow-wrap:anywhere}
.finding.fixed{opacity:.8;border-left-color:var(--ok)}.finding code{font-size:13px;color:var(--text)}
.sev{text-transform:uppercase;font-size:11px;font-weight:700;letter-spacing:.6px;color:var(--sev)}
.subj{background:#1b2a45;padding:1px 7px;border-radius:6px}
.tag{font-size:11px;padding:1px 8px;border-radius:99px;margin-left:auto}.tag.ok{background:#12392e;color:var(--ok)}.tag.warn{background:#3a3115;color:var(--warn)}
details{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:10px 14px;margin-top:12px}
summary{cursor:pointer;font-weight:600}
pre{margin:10px 0 0;overflow:auto;font:13px/1.45 ui-monospace,Consolas,monospace;background:#0a1018;border-radius:10px;padding:12px;max-height:520px}
.dl{display:block;white-space:pre}.dl.add{background:#10301f;color:#8df0be}.dl.del{background:#341818;color:#ffb0b0}
.dl.hunk{color:#7aa7ff}.dl.file{color:var(--mute);font-weight:700}.dl.ctx{color:#b8c4da}
ul.actions{margin:6px 0 0;padding-left:20px;color:var(--mute)}
footer{margin-top:34px;color:var(--mute);font-size:13px;text-align:center}
@media (prefers-reduced-motion:reduce){.ring,.fill{animation:none}}
@media print{body{background:#fff;color:#000}}
"""

JS = """
(function(){
  var els=document.querySelectorAll('.count');
  if(window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  els.forEach(function(el){
    var to=parseInt(el.getAttribute('data-to'),10)||0,start=null;
    function step(t){if(start===null)start=t;var p=Math.min(1,(t-start)/1400);
      el.textContent=Math.round(to*(1-Math.pow(1-p,3)));if(p<1)requestAnimationFrame(step);}
    el.textContent='0';requestAnimationFrame(step);
  });
})();
"""


def to_html(rep: Dict[str, Any], delta: Optional[Dict[str, Any]] = None, before: Optional[Dict[str, Any]] = None,
            actions: Optional[List[str]] = None, patch: Optional[str] = None) -> str:
    t = rep.get("target") or {}
    name = t.get("command") or t.get("repo") or t.get("path") or "MCP server"
    backend = rep.get("backend") or "unknown"
    isolated = backend == "sandcovery"
    s = rep["summary"]

    if delta and before:
        d = delta["delta"]
        pill_cls = "delta" + (" down" if d < 0 else "")
        pill = f'<div class="{pill_cls}">{"+" if d > 0 else ""}{d}</div>'
        hero = (_gauge("Before", before["score"], before["grade"], big=True) + '<div class="arrow" aria-hidden="true">&rarr;</div>' +
                _gauge("After", rep["score"], rep["grade"], big=True) + pill)
    else:
        hero = _gauge("Score", rep["score"], rep["grade"], big=True)

    c = rep["counts"]
    stats = "".join(f'<div class="stat"><b>{esc(v)}</b><span>{esc(k)}</span></div>' for k, v in [
        ("tools tested", s.get("tools")), ("tool calls", s.get("calls")),
        ("seconds", s.get("probe_seconds")), ("critical", c.get("critical", 0)), ("high", c.get("high", 0)),
        ("medium", c.get("medium", 0)), ("low", c.get("low", 0))])

    body: List[str] = []
    body.append(f'<h2>Scores by area</h2><div class="panel">{_area_rows(rep["categories"], before["categories"] if before else None)}'
                + ('<p class="target" style="margin:10px 0 0">The red tick shows where each area was before the fix.</p>' if before else "")
                + '</div>')

    if delta:
        if delta["resolved"]:
            body.append(f'<h2>Fixed ({len(delta["resolved"])})</h2><div class="cols">' +
                        "".join(_finding(f, "fixed") for f in delta["resolved"]) + "</div>")
        if delta["new"]:
            body.append(f'<h2>New after the change ({len(delta["new"])})</h2><div class="cols">' +
                        "".join(_finding(f, "new") for f in delta["new"]) + "</div>")
        if delta["remaining"]:
            body.append(f'<h2>Still open ({len(delta["remaining"])})</h2><div class="cols">' +
                        "".join(_finding(f) for f in delta["remaining"]) + "</div>")
        if not (delta["new"] or delta["remaining"]):
            body.append('<h2>Still open</h2><div class="panel">Nothing. Every finding was resolved.</div>')
    else:
        if not rep["findings"]:
            body.append('<h2>Findings</h2><div class="panel">No findings.</div>')
        for sev in rules.SEVERITY_ORDER:
            group = [f for f in rep["findings"] if f["severity"] == sev]
            if group:
                body.append(f'<h2>{esc(sev.capitalize())} ({len(group)})</h2><div class="cols">' +
                            "".join(_finding(f) for f in group) + "</div>")

    if actions:
        body.append('<h2>What the fixer did</h2><div class="panel"><ul class="actions">' +
                    "".join(f"<li>{esc(a)}</li>" for a in actions) + "</ul></div>")
    if patch:
        body.append(f'<details open><summary>Code changes (patch)</summary><pre>{_diff(patch)}</pre></details>')

    ready = rep.get("spec_2026_ready")
    chips = (f'<span class="chip {"good" if isolated else "bad"}">{"isolated sandbox: " + esc(backend) if isolated else esc(backend) if "NOT isolated" in backend else "NOT isolated: " + esc(backend)}</span>'
             f'<span class="chip {"good" if ready else "bad"}">MCP 2026-07-28 ready: {"yes" if ready else "no"}</span>')
    after_note = ("The after score was measured again in the same sandbox, on the files the fixer just changed."
                  if delta else "Measured by calling every tool of the server in a sandbox.")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MCP Doctor report: {esc(name)}</title><style>{CSS}</style></head>
<body><main>
<div class="top"><div><div class="brand">MCP <span>Doctor</span></div><div class="target">{esc(name)}</div></div><div class="chips">{chips}</div></div>
<section class="hero" aria-label="Score">{hero}</section>
<section class="stats" aria-label="Numbers">{stats}</section>
{"".join(body)}
<footer>{esc(after_note)} Generated {esc(rep.get("generated_at"))}. This page is one file and loads nothing from the internet.</footer>
</main><script>{JS}</script></body></html>
"""
