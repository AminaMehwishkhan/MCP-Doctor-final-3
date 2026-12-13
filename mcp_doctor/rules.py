"""Rule engine: turns probe observations into findings and a score.

Every rule is a small function over the observation JSON written by probe.py.
Rules never talk to a server, so they can be changed and re-run on saved
observations. A rule returns "hits"; the engine attaches the rule's metadata
(severity, category, title, how to fix it) to build a finding.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]
WEIGHT = {"critical": 25, "high": 10, "medium": 4, "low": 1, "info": 0}
MAX_REPEATS = 3  # a rule can cost at most this many findings' worth of points
CATEGORIES = ["build", "conformance", "robustness", "security", "ai-usability", "spec-2026", "discoverability"]

TOOL_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")

Hit = Tuple[str, str]  # (subject, evidence) or (subject, evidence, severity)


@dataclass
class Rule:
    id: str
    severity: str
    category: str
    title: str
    why: str
    fix: str
    check: Callable[[Dict[str, Any]], Iterable[Tuple]]
    spec: Optional[str] = None


RULES: Dict[str, Rule] = {}


def rule(rid, severity, category, title, why, fix, spec=None):
    def deco(fn):
        RULES[rid] = Rule(rid, severity, category, title, why, fix, fn, spec)
        return fn
    return deco


# ---- small helpers --------------------------------------------------------
def g(obj, *path, default=None):
    for key in path:
        if isinstance(obj, dict) and key in obj:
            obj = obj[key]
        else:
            return default
    return obj


def err_str(rec) -> str:
    if not isinstance(rec, dict):
        return "no response"
    if rec.get("timed_out"):
        return "timed out"
    if rec.get("exited") and not rec.get("ok"):
        return "process exited"
    e = rec.get("error")
    if isinstance(e, dict):
        return f"error {e.get('code')}: {str(e.get('message'))[:120]}"
    return "no result"


def tools_of(obs) -> List[dict]:
    return [t for t in (obs.get("tools") or []) if isinstance(t, dict)]


def calls_of(obs, kind=None):
    return [c for c in (obs.get("calls") or []) if kind is None or c.get("kind") == kind]


def modern_ok(obs) -> bool:
    return bool(g(obs, "modern", "tools_list", "ok"))


def legacy_ok(obs) -> bool:
    return bool(g(obs, "legacy", "initialize", "ok"))


def alive(obs) -> bool:
    return modern_ok(obs) or legacy_ok(obs) or bool(g(obs, "modern", "discover", "ok"))


# ---- build ----------------------------------------------------------------
@rule("B001", "critical", "build", "Server does not install or build in a clean sandbox",
      "If install fails on a fresh machine, nobody else can run your server, and neither can an agent that tries it.",
      "Fix the install command so it works from a clean checkout. Commit lockfiles and declare every dependency.")
def b001(obs):
    inst = g(obs, "build", "install")
    if isinstance(inst, dict) and inst.get("exit_code") not in (0, None):
        yield ("install", f"exit code {inst.get('exit_code')}: ...{str(inst.get('tail', ''))[-240:]}")


# ---- conformance ----------------------------------------------------------
@rule("R001", "critical", "conformance", "Server never answered in either protocol era",
      "Neither the stateless 2026-07-28 request nor the older initialize handshake got a reply, so no client can use it.",
      "Make sure the start command launches a stdio MCP server and that it answers requests on stdout.")
def r001(obs):
    if not alive(obs):
        evidence = (f"modern: {err_str(g(obs, 'modern', 'discover'))}; legacy: {err_str(g(obs, 'legacy', 'initialize'))}")
        tail = g(obs, "legacy", "stderr_head") or g(obs, "modern", "stderr_head") or ""
        yield ("", evidence + (f"; stderr: {tail[:160]!r}" if tail else ""))


@rule("R002", "critical", "conformance", "Non-protocol text written to stdout",
      "On stdio, stdout carries only JSON-RPC. A banner or debug print corrupts the stream, and many clients drop the connection.",
      "Send logs to stderr. In Python use print(..., file=sys.stderr) or logging; in Node use console.error.",
      spec="basic/transports/stdio")
def r002(obs):
    count = max(g(obs, "modern", "stdout_noise", "count", default=0) or 0, g(obs, "legacy", "stdout_noise", "count", default=0) or 0)
    if count:
        samples = (g(obs, "modern", "stdout_noise", "samples") or g(obs, "legacy", "stdout_noise", "samples") or [])
        where = g(obs, "static", "stdout_writes") or []
        loc = f" Likely source: {where[0]['file']}:{where[0]['line']} `{where[0]['code']}`" if where else ""
        yield ("", f"{count} non-JSON-RPC line(s) on stdout, e.g. {samples[0] if samples else ''!r}.{loc}")


@rule("R003", "high", "conformance", "Legacy initialize result is incomplete or failed",
      "Clients on the older protocol rely on initialize to learn the server's version, capabilities and name.",
      "Return protocolVersion, capabilities and serverInfo from initialize (the SDKs do this for you).")
def r003(obs):
    if modern_ok(obs) and not legacy_ok(obs):
        return  # a modern-only server is allowed to refuse initialize
    init = g(obs, "legacy", "initialize")
    if not isinstance(init, dict) or not alive(obs):
        return
    if not init.get("ok"):
        yield ("", f"initialize failed: {err_str(init)}")
        return
    res = init.get("result") or {}
    missing = [k for k in ("protocolVersion", "capabilities", "serverInfo") if k not in res]
    if missing:
        yield ("", f"initialize result is missing: {', '.join(missing)}")


@rule("R004", "critical", "conformance", "tools/list failed",
      "A client cannot discover any tool if the list call fails.",
      "Make tools/list return {\"tools\": [...]} in every protocol era the server accepts.")
def r004(obs):
    if alive(obs) and not obs.get("era_used"):
        yield ("", f"modern: {err_str(g(obs, 'modern', 'tools_list'))}; legacy: {err_str(g(obs, 'legacy', 'tools_list'))}")


@rule("R005", "info", "conformance", "Server lists no tools",
      "That is fine for servers that only offer resources or prompts, but this report cannot test anything else.",
      "No action needed if this is intentional.")
def r005(obs):
    if obs.get("era_used") and not tools_of(obs):
        yield ("", "tools/list returned an empty list")


@rule("R006", "medium", "conformance", "Invalid or duplicate tool name",
      "Names should be 1-128 characters from A-Z a-z 0-9 _ - . and unique, or clients may reject or mix up tools.",
      "Rename the tool to use only letters, digits, underscore, dash or dot, and keep names unique.")
def r006(obs):
    seen = {}
    for t in tools_of(obs):
        n = str(t.get("name", ""))
        if not TOOL_NAME.match(n):
            yield (n, f"name {n!r} does not match [A-Za-z0-9_.-]{{1,128}}")
        seen[n] = seen.get(n, 0) + 1
    for n, c in seen.items():
        if c > 1:
            yield (n, f"{c} tools share the name {n!r}", "high")


@rule("R007", "high", "ai-usability", "Tool has no useful description",
      "The description is what an agent reads to decide whether and how to call the tool. Without it the agent guesses.",
      "Write one or two sentences: what the tool does, when to use it, and what it returns.")
def r007(obs):
    for t in tools_of(obs):
        d = (t.get("description") or "").strip()
        if not d:
            yield (t.get("name", "?"), "no description")
        elif len(d) < 20:
            yield (t.get("name", "?"), f"description is only {len(d)} characters: {d!r}", "medium")


@rule("R008", "high", "conformance", "Tool input schema is missing or not an object",
      "inputSchema must be a JSON Schema of type object so clients can build valid calls.",
      "Add inputSchema {\"type\": \"object\", \"properties\": {...}, \"required\": [...]}.")
def r008(obs):
    for t in tools_of(obs):
        s = t.get("inputSchema")
        if not isinstance(s, dict):
            yield (t.get("name", "?"), "inputSchema missing")
        elif s.get("type") != "object" and "properties" not in s and "$ref" not in s and "anyOf" not in s:
            yield (t.get("name", "?"), f"inputSchema type is {s.get('type')!r}, expected 'object'")


@rule("R009", "low", "ai-usability", "Parameters are not described",
      "Agents fill in arguments from their descriptions. Undescribed parameters lead to wrong or empty values.",
      "Add a description for every parameter (a Field(description=...) or schema 'description').")
def r009(obs):
    for t in tools_of(obs):
        props = (t.get("inputSchema") or {}).get("properties") or {}
        desc = (t.get("description") or "").lower()
        bare = [p for p, sub in props.items()
                if not (isinstance(sub, dict) and sub.get("description")) and p.lower() not in desc]
        if props and len(bare) * 2 >= len(props):
            yield (t.get("name", "?"), f"undescribed parameter(s): {', '.join(bare[:6])}")


@rule("R010", "high", "robustness", "Tool crashes or hangs on ordinary input",
      "If a normal call kills the server, one request can take the whole connection down.",
      "Catch exceptions in the tool body and return an error result instead of letting the process exit.")
def r010(obs):
    for c in calls_of(obs, "happy"):
        if c.get("outcome") == "crash":
            yield (c["tool"], f"process exited on args {c.get('args')}; stderr: {str(c.get('stderr_tail', ''))[-160:]!r}")
        elif c.get("outcome") == "timeout":
            yield (c["tool"], f"no reply on args {c.get('args')}", "medium")


@rule("R011", "high", "robustness", "Tool crashes on missing or wrongly typed arguments",
      "Any client mistake can kill the server. Bad input should produce a clean error, never an exit.",
      "Validate arguments (the SDKs do this from the schema) and wrap the handler so errors become isError results.")
def r011(obs):
    bad = {}
    for c in calls_of(obs):
        if c.get("kind") in ("missing_required", "wrong_type") and c.get("outcome") in ("crash", "timeout"):
            bad.setdefault(c["tool"], []).append(f"{c['kind']} -> {c['outcome']}")
    for tool, what in bad.items():
        yield (tool, "; ".join(what))


@rule("R012", "medium", "robustness", "Missing required arguments are accepted",
      "If a call without required arguments 'succeeds', the server is not validating input against its own schema.",
      "Validate against inputSchema and return an error when a required argument is missing.")
def r012(obs):
    for c in calls_of(obs, "missing_required"):
        if c.get("outcome") == "result" and not c.get("is_error"):
            yield (c["tool"], f"call with no arguments succeeded: {c.get('preview', '')[:100]!r}")


@rule("R013", "high", "security", "Errors leak internals (stack traces or file paths)",
      "Stack traces and absolute paths reveal how the server is built and can expose secrets to whoever calls it.",
      "Log the details to stderr and return a short, safe message to the caller.")
def r013(obs):
    allcalls = calls_of(obs) + ([obs["unknown_tool"]] if obs.get("unknown_tool") else [])
    seen = set()
    for c in allcalls:
        key = c.get("tool")
        if key in seen:
            continue
        if c.get("leaks_trace"):
            seen.add(key)
            yield (key, f"a {c.get('kind')} call returned a stack trace: {c.get('preview', '')[:120]!r}")
        elif c.get("abs_paths"):
            seen.add(key)
            yield (key, f"output contains a server file path: {c['abs_paths'][0]}", "medium")


@rule("R014", "medium", "robustness", "Unknown tool name is not rejected",
      "Calling a tool that does not exist should be an error. A fake success hides typos and hallucinated tool names.",
      "Return a JSON-RPC error (invalid params) or an isError result for unknown tool names.")
def r014(obs):
    u = obs.get("unknown_tool")
    if not u:
        return
    if u.get("outcome") == "result" and not u.get("is_error"):
        yield ("", f"call to a non-existent tool succeeded: {u.get('preview', '')[:80]!r}")
    elif u.get("outcome") in ("crash", "timeout"):
        yield ("", f"call to a non-existent tool caused: {u['outcome']}", "high")


@rule("R015", "low", "robustness", "Tool is slow",
      "Agents wait on tool calls. Slow tools stall whole conversations and often hit client timeouts.",
      "Make the tool faster, or return early and let the caller poll for the result.")
def r015(obs):
    for c in calls_of(obs, "happy"):
        ms = c.get("elapsed_ms") or 0
        if c.get("outcome") == "result" and ms > 5000:
            yield (c["tool"], f"took {ms / 1000:.1f}s on args {c.get('args')}", "medium" if ms > 10000 else "low")


@rule("R016", "low", "robustness", "Very large tool output",
      "Large outputs fill an agent's context and cost money. Page or summarise them.",
      "Return less data, add a limit parameter, or paginate.")
def r016(obs):
    for c in calls_of(obs):
        if (c.get("size_bytes") or 0) > 200_000:
            yield (c["tool"], f"response was {c['size_bytes'] // 1024} KiB")


@rule("R017", "critical", "security", "Secrets exposed in tool output",
      "Credentials in output end up in model context, logs and transcripts.",
      "Remove the secret from the output, rotate it, and never dump environment variables or config files.")
def r017(obs):
    seen = set()
    for c in calls_of(obs):
        if c.get("secret_hits") and c["tool"] not in seen:
            seen.add(c["tool"])
            yield (c["tool"], f"output matches secret pattern(s): {', '.join(c['secret_hits'])} (value not shown)")


@rule("R018", "low", "robustness", "Server does not exit when stdin closes",
      "Clients end a stdio session by closing stdin. A server that keeps running leaves zombie processes behind.",
      "Exit the read loop on end-of-input and let the process finish.")
def r018(obs):
    sd = obs.get("shutdown")
    if isinstance(sd, dict) and sd.get("exited_after_stdin_close") is False:
        yield ("", "still running 3s after stdin was closed; had to be killed")


@rule("R019", "low", "ai-usability", "No tool annotations",
      "Hints such as readOnlyHint and destructiveHint let clients ask for approval only when needed.",
      "Add annotations (readOnlyHint, destructiveHint, idempotentHint, openWorldHint) to each tool.")
def r019(obs):
    names = [t.get("name", "?") for t in tools_of(obs) if not t.get("annotations")]
    if names and len(names) == len(tools_of(obs)):
        yield ("", f"none of the {len(names)} tool(s) declare annotations")


@rule("R020", "info", "ai-usability", "No output schema",
      "An outputSchema lets agents rely on the shape of results. Optional, but helpful.",
      "Declare outputSchema and return structuredContent where results are structured.")
def r020(obs):
    names = [t.get("name", "?") for t in tools_of(obs) if not t.get("outputSchema")]
    if names and len(names) == len(tools_of(obs)):
        yield ("", f"no tool declares outputSchema ({len(names)} tools)")


@rule("R021", "low", "robustness", "Slow start",
      "Clients wait for the first reply before timing out.",
      "Move heavy start-up work (downloads, model loads) out of the start path or do it lazily.")
def r021(obs):
    # Each era is probed in its own server process, so judge the slower start.
    ms = max(g(obs, "legacy", "first_message_ms") or 0, g(obs, "modern", "first_message_ms") or 0)
    if ms > 5000:
        yield ("", f"first reply after {ms / 1000:.1f}s")


# ---- spec 2026-07-28 readiness -------------------------------------------
@rule("S001", "high", "spec-2026", "No server/discover (required by MCP 2026-07-28)",
      "Servers must implement server/discover to advertise their versions, capabilities and identity.",
      "Upgrade the SDK to a release that supports 2026-07-28, or implement server/discover.",
      spec="2026-07-28 SEP-2575")
def s001(obs):
    if not alive(obs):
        return
    d = g(obs, "modern", "discover")
    if not (isinstance(d, dict) and d.get("ok")):
        yield ("", f"server/discover: {err_str(d)}")
        return
    versions = g(d, "result", "supportedVersions") or []
    if not any(str(v) >= "2026-07-28" for v in versions):
        yield ("", f"discover works but advertises only {versions}", "medium")


@rule("S002", "high", "spec-2026", "Server needs the old initialize handshake",
      "2026-07-28 removed initialize. Stateless clients send each request on its own, so a server that refuses "
      "requests before a handshake will not work with them.",
      "Handle each request without session state. Read the protocol version and client capabilities from each request's _meta.",
      spec="2026-07-28 SEP-2575, SEP-2567")
def s002(obs):
    if alive(obs) and not modern_ok(obs) and legacy_ok(obs):
        yield ("", f"tools/list without a handshake: {err_str(g(obs, 'modern', 'tools_list'))}")


@rule("S003", "medium", "spec-2026", "Results lack resultType",
      "Every result must carry resultType ('complete' or 'input_required'). Old clients treat a missing one as complete.",
      "Add resultType: 'complete' to results, or upgrade the SDK so it does this.",
      spec="2026-07-28 SEP-2322")
def s003(obs):
    if obs.get("era_used") == "modern" and g(obs, "modern", "tools_list", "result", "resultType") is None:
        yield ("", "tools/list result has no resultType")


@rule("S004", "medium", "spec-2026", "tools/list has no cache hints (ttlMs, cacheScope)",
      "2026-07-28 requires ttlMs and cacheScope on list results so clients can cache instead of polling.",
      "Return ttlMs (milliseconds) and cacheScope ('public' or 'private') from tools/list.",
      spec="2026-07-28 SEP-2549")
def s004(obs):
    if obs.get("era_used") == "modern":
        res = g(obs, "modern", "tools_list", "result") or {}
        missing = [k for k in ("ttlMs", "cacheScope") if k not in res]
        if missing:
            yield ("", f"tools/list result is missing: {', '.join(missing)}")


@rule("S005", "low", "spec-2026", "tools/list order changes between calls",
      "Servers SHOULD list tools in a stable order so clients and prompt caches can rely on it.",
      "Sort tools deterministically (for example by name).",
      spec="2026-07-28 minor change 3")
def s005(obs):
    a, b = g(obs, "modern", "tool_names_first"), g(obs, "modern", "tool_names_second")
    if a and b and a != b:
        yield ("", f"first call {a[:4]}..., second call {b[:4]}...")


@rule("S006", "low", "spec-2026", "Unsupported protocol version is not reported correctly",
      "A request for a version the server does not speak should fail with error -32022 and list supported versions.",
      "Return UnsupportedProtocolVersion (-32022) with data.supported.",
      spec="2026-07-28 error codes")
def s006(obs):
    bv = g(obs, "modern", "bad_version")
    if modern_ok(obs) and isinstance(bv, dict):
        code = (bv.get("error") or {}).get("code") if isinstance(bv.get("error"), dict) else None
        if bv.get("ok"):
            yield ("", "a request claiming protocol version 1999-01-01 was accepted")
        elif code != -32022:
            yield ("", f"unknown version gave {err_str(bv)}, expected -32022")


@rule("S007", "low", "spec-2026", "Uses features removed or deprecated in 2026-07-28",
      "Sampling, roots and logging are deprecated, HTTP+SSE is deprecated and protocol sessions are gone.",
      "Plan to replace them: use tool parameters instead of roots, call your LLM provider directly instead of sampling, "
      "log to stderr instead of the logging feature, and use Streamable HTTP.",
      spec="2026-07-28 deprecations")
def s007(obs):
    uses = g(obs, "static", "deprecated_usage") or []
    if uses:
        feats = sorted({u["feature"] for u in uses})
        first = uses[0]
        yield ("", f"{', '.join(feats)} (first at {first['file']}:{first['line']})")


@rule("S008", "low", "spec-2026", "Sends log notifications nobody asked for",
      "In 2026-07-28 servers must not emit notifications/message unless the request opted in with a log level.",
      "Only send notifications/message when _meta includes io.modelcontextprotocol/logLevel.",
      spec="2026-07-28 SEP-2575")
def s008(obs):
    if "notifications/message" in (g(obs, "modern", "notifications") or []):
        yield ("", "notifications/message arrived on requests that did not set a log level")


# ---- discoverability ------------------------------------------------------
@rule("W001", "low", "discoverability", "No agent catalog (ai-catalog.json) in the repository",
      "Agents find tools through directories such as Wellknown. A published catalog makes the server discoverable.",
      "Generate a catalog with Wellknown's generate_catalog tool, validate it, and publish it at the well-known path "
      "or let Wellknown host the listing.")
def w001(obs):
    if alive(obs) and not (g(obs, "static", "catalog_files") or []):
        yield ("", "no ai-catalog.json or .well-known/ file found in the source tree")


@rule("W002", "info", "discoverability", "Wellknown domain audit result",
      "Shows what Wellknown observed about the domain next to what it declares.",
      "Follow the fixes listed by the audit.")
def w002(obs):
    audit = g(obs, "wellknown", "audit")
    if isinstance(audit, dict) and audit.get("summary"):
        yield (str(g(obs, "wellknown", "domain") or ""), str(audit["summary"])[:300])


# ---- engine ---------------------------------------------------------------
def evaluate(obs: Dict[str, Any]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for r in RULES.values():
        try:
            hits = list(r.check(obs))
        except Exception as exc:  # a broken rule must never hide the others
            findings.append({"rule": r.id, "severity": "info", "category": r.category, "title": f"Rule {r.id} could not run",
                             "subject": "", "evidence": f"{type(exc).__name__}: {exc}", "fix": "", "spec": r.spec})
            continue
        for hit in hits:
            subject, evidence = hit[0], hit[1]
            severity = hit[2] if len(hit) > 2 else r.severity
            findings.append({"rule": r.id, "severity": severity, "category": r.category, "title": r.title,
                             "subject": subject, "evidence": evidence, "fix": r.fix, "spec": r.spec})
    findings.sort(key=lambda f: (SEVERITY_ORDER.index(f["severity"]), f["rule"], f["subject"]))
    return findings


def _penalty(findings: List[Dict[str, Any]]) -> float:
    by_rule: Dict[str, int] = {}
    total = 0.0
    for f in findings:
        n = by_rule.get(f["rule"], 0)
        by_rule[f["rule"]] = n + 1
        if n < MAX_REPEATS:
            total += WEIGHT[f["severity"]]
    return total


UNUSABLE_RULES = ("B001", "R001", "R004")
UNUSABLE_CAP = 10


def score(findings: List[Dict[str, Any]]) -> int:
    # A soft curve instead of "100 minus points": a badly broken server still moves when you fix one thing,
    # which is what makes a before/after comparison readable. 0 points -> 100, 25 (one critical) -> 70, 100 -> 24.
    value = int(round(100 * math.exp(-_penalty(findings) / 70.0)))
    # Most rules only run when the server answers at all, so a dead server would collect fewer findings than a
    # working-but-buggy one and score HIGHER. Found when a bad model fix turned a server into one that never replied.
    # A server that cannot be installed, started or listed is unusable, so it is capped well below any working one.
    if any(f.get("rule") in UNUSABLE_RULES for f in findings):
        value = min(value, UNUSABLE_CAP)
    return value


def grade(s: int) -> str:
    return "A" if s >= 90 else "B" if s >= 75 else "C" if s >= 60 else "D" if s >= 40 else "F"


def category_scores(findings: List[Dict[str, Any]]) -> Dict[str, int]:
    return {c: score([f for f in findings if f["category"] == c]) for c in CATEGORIES}


def spec_2026_ready(obs: Dict[str, Any], findings: List[Dict[str, Any]]) -> bool:
    blockers = [f for f in findings if f["category"] == "spec-2026" and f["severity"] in ("critical", "high")]
    return modern_ok(obs) and not blockers


def explain(rule_id: str) -> Optional[Dict[str, Any]]:
    r = RULES.get(rule_id.upper())
    if not r:
        return None
    return {"rule": r.id, "title": r.title, "severity": r.severity, "category": r.category,
            "why": r.why, "fix": r.fix, "spec": r.spec}
