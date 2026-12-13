"""Orchestration: put the server and the probe in a sandbox, run it, read back what it saw.

A Session keeps one sandbox alive across diagnose -> fix -> verify, so the
"after" score is measured on the same source tree the fixer just changed.
"""
from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import report as reports
from .sandbox.base import Sandbox, q

PROBE_PATH = Path(__file__).with_name("probe.py")

AUTO_INSTALL = r"""set -e
if [ -f package.json ]; then
  (npm ci --no-audit --no-fund 2>&1 || npm install --no-audit --no-fund 2>&1)
  if grep -q '"build"' package.json; then npm run build 2>&1; fi
elif [ -f pyproject.toml ] || [ -f setup.py ]; then
  (pip install -q -e . 2>&1 || pip install -q --break-system-packages -e . 2>&1)
elif [ -f requirements.txt ]; then
  (pip install -q -r requirements.txt 2>&1 || pip install -q --break-system-packages -r requirements.txt 2>&1)
else
  echo "nothing to install"
fi"""


# Runs inside the sandbox with the same python3 as the probe. No git needed (the sandbox image may not have it).
# snapshot: remember every text file now. list: print file names. diff: unified diff against the snapshot.
SNAP_PY = r"""
import difflib, json, os, sys
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache", ".pytest_cache"}
LIMIT = 300000

def walk(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP)
        for f in sorted(files):
            if f.endswith(".pyc"):
                continue
            full = os.path.join(d, f)
            yield os.path.relpath(full, root).replace(os.sep, "/"), full

def text_of(full):
    try:
        if os.path.getsize(full) > LIMIT:
            return None
        with open(full, "rb") as fh:
            return fh.read().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None

cmd, root = sys.argv[1], sys.argv[2]
if cmd == "snapshot":
    snap = {rel: t for rel, full in walk(root) for t in [text_of(full)] if t is not None}
    with open(sys.argv[3], "w", encoding="utf-8") as fh:
        json.dump(snap, fh)
elif cmd == "list":
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    for i, (rel, _) in enumerate(walk(root)):
        if i >= limit:
            break
        print(rel)
elif cmd == "diff":
    with open(sys.argv[3], encoding="utf-8") as fh:
        base = json.load(fh)
    out = []
    for rel, full in walk(root):
        new = text_of(full)
        if new is None:
            continue
        old = base.get(rel)
        if old == new:
            continue
        a = old.splitlines(keepends=True) if old is not None else []
        b = new.splitlines(keepends=True)
        out.extend(difflib.unified_diff(a, b, "a/" + rel if old is not None else "/dev/null", "b/" + rel))
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n\\ No newline at end of file\n"
    sys.stdout.write("".join(out))
"""


class DoctorError(RuntimeError):
    pass


@dataclass
class Target:
    command: str                       # starts the server on stdio, run from the source directory
    repo: Optional[str] = None         # git URL cloned inside the sandbox
    ref: Optional[str] = None
    path: Optional[str] = None         # local directory uploaded to the sandbox
    subdir: Optional[str] = None       # server lives in a subfolder of the repo
    install: Optional[str] = None      # None = autodetect, "" = skip
    env: Dict[str, str] = field(default_factory=dict)
    domain: Optional[str] = None       # if set, also ask Wellknown to audit this domain

    def describe(self) -> Dict[str, Any]:
        return {"command": self.command, "repo": self.repo, "ref": self.ref, "path": self.path, "subdir": self.subdir}


class Session:
    def __init__(self, sandbox: Sandbox, target: Target, wellknown: Any = None) -> None:
        self.sb = sandbox
        self.target = target
        self.wellknown = wellknown
        self.py = "python3"
        self.build: Dict[str, Any] = {}
        self.last_obs: Dict[str, Any] = {}
        self.src = ""
        self.cwd = ""
        self.prepared = False
        self.round_originals: Dict[str, Optional[str]] = {}  # file -> its content before this round (None = did not exist)

    # ------------------------------------------------------------------ setup
    def prepare(self) -> None:
        sb, t = self.sb, self.target
        w = sb.workdir
        self.src = f"{w}/src"
        self.cwd = f"{self.src}/{t.subdir}" if t.subdir else self.src

        r = sb.exec("command -v python3 || command -v python", timeout=60)
        if not r.ok or not r.stdout.strip():
            raise DoctorError("The sandbox has no python3, which the probe needs. Pick an image that includes Python.")
        self.py = r.stdout.strip().splitlines()[0]
        sb.write_file(f"{w}/probe.py", PROBE_PATH.read_text(encoding="utf-8"))

        if t.repo:
            clone = f"git clone --depth 1 {('--branch ' + q(t.ref)) if t.ref else ''} {q(t.repo)} {q(self.src)}"
            r = sb.exec(clone, timeout=600)
            if not r.ok:
                raise DoctorError(f"git clone failed: {r.tail()}")
        elif t.path:
            sb.upload_dir(t.path, self.src)
        else:
            sb.exec(f"mkdir -p {q(self.src)}", timeout=60)

        install = AUTO_INSTALL if t.install is None else t.install
        if install:
            r = sb.exec(install, cwd=self.cwd, timeout=1200)
            self.build = {"install": {"command": "(auto)" if t.install is None else t.install,
                                      "exit_code": r.exit_code, "tail": r.tail(800), "duration_ms": r.duration_ms}}
        else:
            self.build = {"install": {"command": "(skipped)", "exit_code": 0, "tail": "", "duration_ms": 0}}
        # Baseline for the patch we hand back. Taken after install so installs do not show up as changes.
        sb.write_file(f"{w}/snap.py", SNAP_PY)
        r = sb.exec(f"{self.py} {w}/snap.py snapshot {q(self.src)} {w}/baseline.json", timeout=120)
        if not r.ok:
            raise DoctorError(f"could not record the baseline for the patch: {r.tail()}")
        self.prepared = True

    # ------------------------------------------------------------------ probe
    def probe(self, max_tools: int = 30, budget: int = 150, call_all: bool = False) -> Dict[str, Any]:
        if not self.prepared:
            self.prepare()
        sb, t, w = self.sb, self.target, self.sb.workdir
        parts = [self.py, f"{w}/probe.py", "--cmd", q(t.command), "--cwd", q(self.cwd), "--out", f"{w}/obs.json",
                 "--max-tools", str(max_tools), "--budget", str(budget)]
        if call_all:
            parts.append("--call-all")
        for k, v in t.env.items():
            parts += ["--env", q(f"{k}={v}")]
        r = sb.exec(" ".join(parts), timeout=budget + 400)
        if not r.ok:
            raise DoctorError(f"probe failed (exit {r.exit_code}): {r.tail()}")
        obs = json.loads(sb.read_file(f"{w}/obs.json").decode("utf-8"))
        obs["build"] = self.build
        if t.domain and self.wellknown is not None:
            obs["wellknown"] = self.wellknown.audit_summary(t.domain)
        self.last_obs = obs
        return obs

    def report(self, **kw) -> Dict[str, Any]:
        obs = self.probe(**kw)
        return reports.build_report(obs, self.target.describe(), self.sb.name + ("" if self.sb.isolated else " (NOT isolated)"))

    # ------------------------------------------------------------- source edit
    def read_src(self, rel: str) -> str:
        return self.sb.read_file(self._safe(rel)).decode("utf-8", "replace")

    def write_src(self, rel: str, text: str) -> None:
        path = self._safe(rel)  # raises for paths outside the source tree, before anything is touched
        if rel not in self.round_originals:
            try:
                self.round_originals[rel] = self.read_src(rel)
            except Exception:
                self.round_originals[rel] = None
        self.sb.write_file(path, text)

    def begin_round(self) -> None:
        self.round_originals = {}

    def revert_round(self) -> List[str]:
        """Put every file changed since begin_round() back exactly as it was."""
        restored = []
        for rel, original in self.round_originals.items():
            path = self._safe(rel)
            if original is None:
                self.sb.exec(f"rm -f {q(path)}", timeout=60)
            else:
                self.sb.write_file(path, original)
            restored.append(rel)
        self.round_originals = {}
        return restored

    def _safe(self, rel: str) -> str:
        norm = posixpath.normpath(rel.replace("\\", "/"))
        if norm.startswith("/") or norm.startswith("..") or norm == ".git" or norm.startswith(".git/"):
            raise DoctorError(f"refusing to touch path outside the source tree: {rel}")
        return f"{self.cwd}/{norm}"

    def list_src(self, limit: int = 400) -> List[str]:
        w = self.sb.workdir
        r = self.sb.exec(f"{self.py} {w}/snap.py list {q(self.src)} {int(limit)}", timeout=60)
        files = [ln for ln in r.stdout.splitlines() if ln.strip()]
        sub = (self.target.subdir or "").strip("/")
        if sub:
            files = [f[len(sub) + 1:] for f in files if f.startswith(sub + "/")]
        return files

    def patch(self) -> str:
        w = self.sb.workdir
        r = self.sb.exec(f"{self.py} {w}/snap.py diff {q(self.src)} {w}/baseline.json", timeout=120)
        if not r.ok:
            raise DoctorError(f"could not build the patch: {r.tail()}")
        return r.stdout

    def close(self) -> None:
        self.sb.destroy()


# ---------------------------------------------------------------- one-shot API
def diagnose(sandbox: Sandbox, target: Target, wellknown: Any = None, keep_open: bool = False, **probe_kw):
    """Run one diagnosis. Returns the report (and the open Session when keep_open=True)."""
    sandbox.start()
    session = Session(sandbox, target, wellknown)
    try:
        rep = session.report(**probe_kw)
    except Exception:
        session.close()
        raise
    if keep_open:
        return rep, session
    session.close()
    return rep


def fix_and_verify(sandbox: Sandbox, target: Target, fixer: Any, wellknown: Any = None, rounds: int = 2, **probe_kw):
    """Diagnose, let the fixer change the source, re-probe, repeat. Returns a dict with before, after, delta, patch."""
    sandbox.start()
    session = Session(sandbox, target, wellknown)
    try:
        before = session.report(**probe_kw)
        current, actions = before, []
        for _ in range(max(1, rounds)):
            session.begin_round()
            done = fixer.fix(session, current)
            if not done:
                break
            actions.extend(done)
            try:
                candidate = session.report(**probe_kw)
            except DoctorError as exc:
                touched = session.revert_round()
                actions.append(f"reverted {', '.join(touched)}: the probe could not run after the change ({exc})")
                break
            if candidate["score"] < current["score"]:
                touched = session.revert_round()
                actions.append(f"reverted {', '.join(touched) or 'the change'}: it lowered the score from "
                               f"{current['score']} to {candidate['score']}")
                break
            current = candidate
            if not current["findings"] or current["score"] >= 99:
                break
        patch = session.patch()
        delta = reports.diff(before, current)
        return {"before": before, "after": current, "delta": delta, "patch": patch, "actions": actions}
    finally:
        session.close()
