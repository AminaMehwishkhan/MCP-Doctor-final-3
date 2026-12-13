"""Fixers change the source inside the sandbox; the runner then re-probes to prove it helped.

RuleBasedFixer: mechanical, deterministic, no model needed (stdout pollution).
LLMFixer: asks a model for whole-file edits for everything else.
Neither one is trusted: the score is measured again after every change.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from .runner import DoctorError, Session

HANDLED_BY_RULES = {"R002"}


# ---------------------------------------------------------------- rule based
def _comma_before(text: str, line: int, col: int) -> bool:
    """True if the last real token before (line, col) is a comma. Skips whitespace, newlines and comments."""
    import io
    import tokenize
    skip = (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    prev = None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.start >= (line, col):
                break
            if tok.type not in skip:
                prev = tok
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return False
    return prev is not None and prev.string == ","


def _fix_python_prints(text: str, lines: List[int]) -> "tuple[str, int]":
    """Add file=sys.stderr to print(...) calls that start on the given lines. Uses the AST, so comments,
    multi-line calls and nested parentheses are handled. Returns (new_text, number_changed)."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text, 0
    wanted = set(lines)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
             and n.lineno in wanted and not any(k.arg == "file" for k in n.keywords)
             and getattr(n, "end_lineno", None) is not None]
    rows = [r.encode("utf-8") for r in text.split("\n")]
    changed = 0
    for n in sorted(calls, key=lambda c: (c.end_lineno, c.end_col_offset), reverse=True):
        row = rows[n.end_lineno - 1]
        close = n.end_col_offset - 1
        if close < 0 or row[close:close + 1] != b")":
            continue
        char_col = len(row[:close].decode("utf-8", "replace"))
        if not (n.args or n.keywords):
            ins = b"file=sys.stderr"
        elif _comma_before(text, n.end_lineno, char_col):
            ins = b" file=sys.stderr"
        else:
            ins = b", file=sys.stderr"
        rows[n.end_lineno - 1] = row[:close] + ins + row[close:]
        changed += 1
    return b"\n".join(rows).decode("utf-8"), changed


def _ensure_import_sys(text: str) -> str:
    if re.search(r"^\s*(import\s+sys\b|from\s+sys\s+import|import\s+[\w\s,]*\bsys\b)", text, re.M):
        return text
    future = list(re.finditer(r"^from __future__ import [^\n]*\n", text, re.M))
    if future:  # __future__ imports must stay first
        end = future[-1].end()
        return text[:end] + "import sys\n" + text[end:]
    m = re.search(r"^(import |from )", text, re.M)
    if m:
        return text[: m.start()] + "import sys\n" + text[m.start():]
    return "import sys\n" + text


class RuleBasedFixer:
    name = "rules"

    def fix(self, session: Session, report: Dict[str, Any]) -> List[str]:
        if not any(f["rule"] == "R002" for f in report["findings"]):
            return []
        writes = (session.last_obs.get("static") or {}).get("stdout_writes") or []
        by_file: Dict[str, List[int]] = {}
        for w in writes:
            by_file.setdefault(w["file"], []).append(w["line"])
        actions: List[str] = []
        for rel, lines in by_file.items():
            try:
                text = session.read_src(rel)
            except Exception:
                continue
            changed = 0
            if rel.endswith(".py"):
                out, changed = _fix_python_prints(text, lines)
                if changed:
                    out = _ensure_import_sys(out)
            else:
                rows = text.split("\n")
                for ln in lines:
                    if 1 <= ln <= len(rows):
                        new = re.sub(r"\bconsole\.(log|info|debug)\(", "console.error(", rows[ln - 1])
                        if new != rows[ln - 1]:
                            rows[ln - 1] = new
                            changed += 1
                out = "\n".join(rows)
            if changed:
                session.write_src(rel, out)
                actions.append(f"R002: moved {changed} stdout write(s) to stderr in {rel}")
        return actions


# ----------------------------------------------------------------- LLM based
class LLM:
    def complete(self, prompt: str) -> str:  # pragma: no cover - interface
        raise NotImplementedError


RETRY_CODES = (429, 500, 502, 503, 504)
RETRY_DELAYS = (3, 8, 15, 30)   # seconds; a 503 "high demand" from a model API is usually gone within a minute


def _post_with_retry(req, timeout: int, label: str):
    """POST and parse JSON. Retries temporary failures (429/5xx, dropped connections) with a growing pause."""
    last = ""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            detail = e.read()[:300]
            if e.code not in RETRY_CODES:
                raise DoctorError(f"{label} error {e.code}: {detail!r}") from e
            last = f"{label} error {e.code}: {detail!r}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = f"{label} connection problem: {e}"
        if attempt < len(RETRY_DELAYS):
            print(f"  {label} is busy or unreachable, trying again in {RETRY_DELAYS[attempt]}s ...", file=sys.stderr)
            time.sleep(RETRY_DELAYS[attempt])
    raise DoctorError(f"{last} (gave up after {len(RETRY_DELAYS) + 1} tries; try again in a minute or set MCP_DOCTOR_MODEL to another model)")


class GeminiClient(LLM):
    """Google AI Studio. Set GEMINI_API_KEY; override the model with MCP_DOCTOR_MODEL if this default is retired.
    (gemini-2.5-flash stopped being available to new users; the API itself recommended gemini-3.5-flash-lite.)"""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None) -> None:
        self.key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.model = model or os.environ.get("MCP_DOCTOR_MODEL") or "gemini-3.5-flash-lite"
        if not self.key:
            raise DoctorError("Set GEMINI_API_KEY (a free key from Google AI Studio) to use the model-based fixer.")

    def complete(self, prompt: str) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                           "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": self.key})
        data = _post_with_retry(req, 180, f"Gemini API (model {self.model!r})")
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if not text:
            raise DoctorError(f"Gemini returned no text (model {self.model!r}): {json.dumps(data)[:300]}")
        return text


class AnthropicClient(LLM):
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None) -> None:
        self.key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.model = model or os.environ.get("MCP_DOCTOR_MODEL") or "claude-sonnet-5-5"
        if not self.key:
            raise DoctorError("Set ANTHROPIC_API_KEY to use the Claude-based fixer.")

    def complete(self, prompt: str) -> str:
        body = json.dumps({"model": self.model, "max_tokens": 16000,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
            "Content-Type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"})
        data = _post_with_retry(req, 300, f"Anthropic API (model {self.model!r})")
        return "".join(b.get("text", "") for b in data.get("content", []))


PROMPT = """You are fixing a Model Context Protocol (MCP) server so it passes a set of automated checks.
You are given the findings from the checks and the server's source files. Return the smallest set of edits that resolves the findings.

Rules:
- Return ONLY JSON: {{"edits": [{{"path": "<relative path>", "content": "<the complete new file content>"}}], "notes": "<one sentence>"}}
- Give the complete new content of each file you change. Do not use diffs. Change as little as possible.
- Keep behaviour the same. Do not rename tools, remove tools or change what they do.
- stdout is the protocol channel: never print to stdout. Log to stderr.
- Tool errors should be clean isError results with short messages, never stack traces or file paths.
- Do not include secrets in output. Add short, clear descriptions for tools and parameters.
- Start command used to run the server: {command}

FINDINGS (JSON):
{findings}

SOURCE FILES:
{files}
"""


class LLMFixer:
    name = "llm"

    def __init__(self, llm: LLM, max_files: int = 6, max_chars: int = 30000) -> None:
        self.llm = llm
        self.max_files = max_files
        self.max_chars = max_chars

    def _pick_files(self, session: Session, report: Dict[str, Any]) -> List[str]:
        files = session.list_src()
        code = [f for f in files if re.search(r"\.(py|ts|js|mjs|cjs)$", f) and not re.search(r"(^|/)(tests?|__tests__|node_modules|dist)/", f)]
        hinted = []
        static = session.last_obs.get("static") or {}
        for w in (static.get("stdout_writes") or []) + (static.get("deprecated_usage") or []):
            if w["file"] not in hinted:
                hinted.append(w["file"])
        for tok in re.findall(r"[\w./-]+\.(?:py|js|mjs|ts)", session.target.command):
            tok = tok.lstrip("./")
            if tok in files and tok not in hinted:
                hinted.insert(0, tok)
        rest = [f for f in code if f not in hinted]
        return (hinted + rest)[: self.max_files]

    def fix(self, session: Session, report: Dict[str, Any], skip_rules=()) -> List[str]:
        todo = [f for f in report["findings"] if f["severity"] != "info" and f["rule"] not in skip_rules
                and f["category"] not in ("discoverability", "build")]
        if not todo:
            return []
        picked = self._pick_files(session, report)
        blobs, used = [], 0
        for rel in picked:
            try:
                text = session.read_src(rel)
            except Exception:
                continue
            if used + len(text) > self.max_chars:
                continue
            used += len(text)
            blobs.append(f"=== {rel} ===\n{text}")
        slim = [{k: f[k] for k in ("rule", "severity", "subject", "title", "evidence", "fix")} for f in todo]
        base_prompt = PROMPT.format(command=session.target.command, findings=json.dumps(slim, indent=1), files="\n\n".join(blobs))
        actions: List[str] = []
        feedback, only = "", None
        for attempt in range(2):
            edits = _parse_edits(self.llm.complete(base_prompt + feedback))
            rejected: List[tuple] = []
            for e in edits:
                rel, content = e.get("path"), e.get("content")
                if not isinstance(rel, str) or not isinstance(content, str) or len(content) > 400_000:
                    continue
                if only is not None and rel not in only:
                    continue
                problem = _syntax_problem(rel, content)
                if problem:
                    rejected.append((rel, problem))
                    continue
                session.write_src(rel, content)  # raises on paths outside the tree
                actions.append(f"model rewrote {rel}" + (" (after one correction)" if attempt else ""))
            if not rejected:
                break
            for rel, problem in rejected:
                actions.append(f"rejected the model's edit to {rel}: {problem}" + ("; asked again" if attempt == 0 else ""))
            only = {rel for rel, _ in rejected}
            feedback = ("\n\nYOUR PREVIOUS ANSWER WAS REJECTED. Nothing was written for these files:\n"
                        + "\n".join(f"- {rel}: {problem}" for rel, problem in rejected)
                        + "\nReturn the same JSON again with the complete, corrected content for these files only.")
        return actions


def _syntax_problem(rel: str, content: str) -> Optional[str]:
    """Reject edits that cannot even be parsed. Python only; other languages are caught by the re-probe."""
    if not rel.endswith(".py"):
        return None
    import ast
    try:
        ast.parse(content)
    except (SyntaxError, ValueError) as e:
        line = getattr(e, "lineno", None)
        lines = content.splitlines()
        near = lines[line - 1].strip()[:80] if line and 1 <= line <= len(lines) else ""
        return f"{type(e).__name__}: {getattr(e, 'msg', e)} (line {line}) near {near!r}"
    return None


def _parse_edits(raw: str) -> List[Dict[str, Any]]:
    raw = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        data = json.loads(raw)
    except ValueError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return []
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            return []
    edits = data.get("edits") if isinstance(data, dict) else None
    if not isinstance(edits, list):
        return []
    return [e for e in edits if isinstance(e, dict)]


class CompositeFixer:
    """Mechanical fixes first (cheap and certain), then the model for whatever is left."""
    name = "rules+llm"

    def __init__(self, rules_fixer: RuleBasedFixer, llm_fixer: LLMFixer) -> None:
        self.rules_fixer, self.llm_fixer = rules_fixer, llm_fixer

    def fix(self, session: Session, report: Dict[str, Any]) -> List[str]:
        actions = self.rules_fixer.fix(session, report)
        actions += self.llm_fixer.fix(session, report, skip_rules=HANDLED_BY_RULES if actions else ())
        return actions


def make_fixer(kind: str, provider: str = "gemini", llm: Optional[LLM] = None):
    if kind == "rules":
        return RuleBasedFixer()
    client = llm or (AnthropicClient() if provider == "anthropic" else GeminiClient())
    if kind == "llm":
        return LLMFixer(client)
    if kind == "both":
        return CompositeFixer(RuleBasedFixer(), LLMFixer(client))
    raise DoctorError(f"unknown fixer {kind!r}; choose rules, llm or both")
