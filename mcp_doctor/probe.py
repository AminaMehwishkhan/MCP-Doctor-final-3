#!/usr/bin/env python3
"""MCP Doctor probe.

Runs INSIDE the sandbox, next to the MCP server under test. Standard library
only, so it works in any image that has python3. It starts the server command
over stdio, talks JSON-RPC to it in both protocol eras (the stateless
2026-07-28 revision and the older initialize handshake), exercises every tool
and writes what it saw to a JSON file. It makes no judgements: rules.py does
that on the host, so rules can change without re-running anything.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import queue
import re
import signal
import subprocess
import sys
import threading
import time

PROBE_VERSION = 1
MODERN = "2026-07-28"
LEGACY = "2025-11-25"
K_VERSION = "io.modelcontextprotocol/protocolVersion"
K_CLIENT = "io.modelcontextprotocol/clientInfo"
K_CAPS = "io.modelcontextprotocol/clientCapabilities"
CLIENT_INFO = {"name": "mcp-doctor", "version": "0.1.0"}

TRACE_PATTERNS = [
    r"Traceback \(most recent call last\)",
    r"\n\s+at\s+[\w$.<>\[\] ]+\s+\(.*:\d+:\d+\)",
    r"\bat\s+\S+\.(?:js|ts|mjs):\d+:\d+",
    r"node_modules[/\\]",
    r'File "[^"]+", line \d+',
    r"\bgoroutine \d+ \[",
]
SECRET_PATTERNS = {
    "aws_access_key": r"\bAKIA[0-9A-Z]{16}\b",
    "github_token": r"\bgh[pousr]_[A-Za-z0-9]{30,}\b",
    "openai_style_key": r"\bsk-[A-Za-z0-9_-]{20,}\b",
    "google_api_key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "private_key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "slack_token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
}
ABS_PATH = re.compile(r"(?:/home/|/Users/|/root/|[A-Za-z]:\\Users\\)[^\s\"'<>]+")
DESTRUCTIVE = re.compile(
    r"(delete|remove|drop|destroy|erase|wipe|truncate|kill|shutdown|reboot|format|send|post_|publish|deploy|pay|transfer|exec|shell|rm_)",
    re.I,
)


# --------------------------------------------------------------------------
# a stdio MCP server process
# --------------------------------------------------------------------------
class Server:
    def __init__(self, cmd, cwd, env):
        kw = {}
        if os.name == "posix":
            kw["start_new_session"] = True
        else:  # pragma: no cover - windows dev machines
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        self.p = subprocess.Popen(
            cmd, shell=True, cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw
        )
        self.q = queue.Queue()
        self.noise = []
        self.noise_count = 0
        self.stderr = bytearray()
        self.notifications = []
        self.server_requests = []
        self._id = 0
        self.t_start = time.time()
        self.first_msg_at = None
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    # -- readers
    def _read_out(self):
        for raw in iter(self.p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                msg = None
            items = msg if isinstance(msg, list) else [msg]
            good = [m for m in items if isinstance(m, dict) and m.get("jsonrpc") == "2.0"]
            if good and len(good) == len(items):
                if self.first_msg_at is None:
                    self.first_msg_at = time.time()
                for m in good:
                    self.q.put(m)
            else:
                self.noise_count += 1
                if len(self.noise) < 20:
                    self.noise.append(line[:300])

    def _read_err(self):
        for raw in iter(self.p.stderr.readline, b""):
            if len(self.stderr) < 65536:
                self.stderr.extend(raw)

    # -- io
    def _write(self, obj):
        self.p.stdin.write((json.dumps(obj) + "\n").encode())
        self.p.stdin.flush()

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._write(msg)
        except (BrokenPipeError, OSError):
            pass

    def request(self, method, params=None, timeout=10.0):
        self._id += 1
        rid = self._id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        t0 = time.time()
        rec = {"ok": False, "timed_out": False, "exited": False, "result": None, "error": None, "elapsed_ms": 0}
        try:
            self._write(msg)
        except (BrokenPipeError, OSError):
            rec["exited"] = True
            return rec
        deadline = t0 + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                rec["timed_out"] = True
                rec["exited"] = self.p.poll() is not None
                rec["elapsed_ms"] = int((time.time() - t0) * 1000)
                return rec
            try:
                m = self.q.get(timeout=min(0.2, remaining))
            except queue.Empty:
                if self.p.poll() is not None:
                    time.sleep(0.1)
                    if self.q.empty():
                        rec["exited"] = True
                        rec["elapsed_ms"] = int((time.time() - t0) * 1000)
                        return rec
                continue
            if "method" in m:
                if "id" in m:  # server -> client request: we support none of them
                    self.server_requests.append(m.get("method"))
                    try:
                        self._write({"jsonrpc": "2.0", "id": m["id"],
                                     "error": {"code": -32601, "message": "mcp-doctor does not implement client requests"}})
                    except (BrokenPipeError, OSError):
                        pass
                elif len(self.notifications) < 50:
                    self.notifications.append(m.get("method"))
                continue
            if m.get("id") == rid:
                rec["elapsed_ms"] = int((time.time() - t0) * 1000)
                rec["result"] = m.get("result")
                rec["error"] = m.get("error")
                rec["ok"] = "result" in m
                return rec

    # -- lifecycle
    def alive(self):
        return self.p.poll() is None

    def kill(self):
        if self.p.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(self.p.pid), signal.SIGKILL)
            else:  # pragma: no cover
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                self.p.kill()
            except OSError:
                pass

    def close(self, wait=3.0):
        info = {"exited_after_stdin_close": True, "exit_code": None, "wait_ms": 0}
        t0 = time.time()
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=wait)
            info["exit_code"] = self.p.returncode
        except subprocess.TimeoutExpired:
            info["exited_after_stdin_close"] = False
            self.kill()
        info["wait_ms"] = int((time.time() - t0) * 1000)
        return info

    def stderr_text(self):
        return bytes(self.stderr).decode("utf-8", "replace")


def meta(version=MODERN):
    return {K_VERSION: version, K_CLIENT: CLIENT_INFO, K_CAPS: {}}


# --------------------------------------------------------------------------
# argument generation from JSON Schema
# --------------------------------------------------------------------------
def _resolve(schema, root):
    seen = 0
    while isinstance(schema, dict) and "$ref" in schema and seen < 8:
        ref = schema["$ref"]
        node = root
        if isinstance(ref, str) and ref.startswith("#/"):
            for part in ref[2:].split("/"):
                node = node.get(part, {}) if isinstance(node, dict) else {}
        else:
            node = {}
        schema = node
        seen += 1
    return schema


def gen(schema, root=None, depth=0):
    root = root if root is not None else schema
    schema = _resolve(schema, root)
    if not isinstance(schema, dict) or depth > 4:
        return "test"
    for key in ("const", "default"):
        if key in schema:
            return schema[key]
    if schema.get("examples"):
        return schema["examples"][0]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf", "allOf"):
        opts = schema.get(key)
        if opts:
            non_null = [o for o in opts if not (isinstance(o, dict) and o.get("type") == "null")]
            return gen((non_null or opts)[0], root, depth + 1)
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t == "string":
        fmt = schema.get("format")
        table = {"date-time": "2026-01-01T00:00:00Z", "date": "2026-01-01", "uri": "https://example.com",
                 "url": "https://example.com", "email": "test@example.com",
                 "uuid": "123e4567-e89b-12d3-a456-426614174000"}
        val = table.get(fmt, "test")
        while len(val) < int(schema.get("minLength", 0)):
            val += "x"
        return val
    if t in ("integer", "number"):
        lo, hi = schema.get("minimum"), schema.get("maximum")
        v = lo if lo is not None else 1
        if hi is not None and v > hi:
            v = hi
        return int(v) if t == "integer" else float(v)
    if t == "boolean":
        return True
    if t == "null":
        return None
    if t == "array":
        return [gen(schema.get("items", {}), root, depth + 1)] if schema.get("minItems", 1) != 0 else []
    if t == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: gen(props.get(k, {}), root, depth + 1) for k in schema.get("required", [])}
    return "test"


def wrong_type_args(schema):
    props = (schema or {}).get("properties") or {}
    for name, sub in props.items():
        t = sub.get("type") if isinstance(sub, dict) else None
        if isinstance(t, list):
            t = t[0]
        bad = {"string": 12345, "integer": "not-a-number", "number": "not-a-number",
               "boolean": "maybe", "array": "not-a-list", "object": "not-an-object"}.get(t)
        if bad is not None:
            args = gen(schema)
            args = dict(args) if isinstance(args, dict) else {}
            args[name] = bad
            return args
    return None


# --------------------------------------------------------------------------
# static scan of the source tree
# --------------------------------------------------------------------------
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache", ".pytest_cache"}
DEPRECATED = {  # mcp-doctor: ignore
    "sampling": re.compile(r"sampling/createMessage|createMessage\(|create_message\("),  # mcp-doctor: ignore
    "roots": re.compile(r"roots/list|list_roots\(|listRoots\("),  # mcp-doctor: ignore
    # Only MCP's own logging feature. A bare setLevel( would also match Python's standard logging module.
    "logging_setlevel": re.compile(r"logging/setLevel|set_logging_level|setLoggingLevel"),  # mcp-doctor: ignore
    "session_id": re.compile(r"Mcp-Session-Id|mcp-session-id", re.I),  # mcp-doctor: ignore
    "http_sse_transport": re.compile(r"SSEServerTransport|SseServerTransport|sse_app\(|transport\s*=\s*[\"']sse[\"']"),  # mcp-doctor: ignore
}


def static_scan(root):
    out = {"files": 0, "languages": {}, "manifests": {}, "stdout_writes": [], "deprecated_usage": [],
           "catalog_files": [], "has_readme": False, "has_license": False, "sdk": None}
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        in_tests = any(p in ("test", "tests", "__tests__", "fixtures", "examples") for p in rel_dir.split(os.sep))
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            rel = os.path.normpath(os.path.join(rel_dir, fn))
            low = fn.lower()
            if low.startswith("readme"):
                out["has_readme"] = True
            if low.startswith("license"):
                out["has_license"] = True
            if low == "ai-catalog.json" or ".well-known" in rel.split(os.sep):
                out["catalog_files"].append(rel)
            ext = os.path.splitext(fn)[1].lower()
            if ext in (".py", ".js", ".mjs", ".cjs", ".ts"):
                out["files"] += 1
                out["languages"][ext] = out["languages"].get(ext, 0) + 1
                try:
                    if os.path.getsize(path) > 1_000_000:
                        continue
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        lines = fh.read().splitlines()
                except OSError:
                    continue
                for i, line in enumerate(lines, 1):
                    stripped = line.strip()
                    if stripped.startswith(("#", "//", "*")) or "mcp-doctor: ignore" in line:
                        continue
                    if not in_tests and len(out["stdout_writes"]) < 60:
                        if ext == ".py" and re.search(r"\bprint\(", line) and "file=" not in line:
                            out["stdout_writes"].append({"file": rel, "line": i, "code": stripped[:160]})
                        elif ext != ".py" and re.search(r"\bconsole\.(log|info|debug)\(", line):
                            out["stdout_writes"].append({"file": rel, "line": i, "code": stripped[:160]})
                    if not in_tests and len(out["deprecated_usage"]) < 40:
                        for feat, rx in DEPRECATED.items():
                            if rx.search(line):
                                out["deprecated_usage"].append({"feature": feat, "file": rel, "line": i})
            elif fn == "package.json" and rel_dir == ".":
                try:
                    with open(path, encoding="utf-8") as fh:
                        pj = json.load(fh)
                    deps = dict(pj.get("dependencies", {}))
                    deps.update(pj.get("devDependencies", {}))
                    out["manifests"]["package.json"] = {
                        "name": pj.get("name"), "version": pj.get("version"), "bin": pj.get("bin"),
                        "main": pj.get("main"), "scripts": sorted((pj.get("scripts") or {}).keys())}
                    if "@modelcontextprotocol/sdk" in deps:
                        out["sdk"] = {"name": "@modelcontextprotocol/sdk", "range": deps["@modelcontextprotocol/sdk"]}
                except (OSError, ValueError):
                    pass
            elif fn in ("pyproject.toml", "requirements.txt", "setup.py") and rel_dir == ".":
                try:
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                    out["manifests"][fn] = {"bytes": len(text)}
                    m = re.search(r"""["']?(mcp(?:\[[^\]]*\])?)\s*([<>=~!][^"',\s]*)?""", text)
                    if m and out["sdk"] is None:
                        out["sdk"] = {"name": "mcp", "range": (m.group(2) or "").strip()}
                except OSError:
                    pass
    return out


# --------------------------------------------------------------------------
# observation helpers
# --------------------------------------------------------------------------
def result_text(result):
    parts = []
    if isinstance(result, dict):
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        if "structuredContent" in result:
            parts.append(json.dumps(result["structuredContent"])[:2000])
    return "\n".join(parts)


def summarize_call(tool, kind, args, r, server):
    if r["timed_out"]:
        outcome = "timeout"
    elif r["exited"]:
        outcome = "crash"
    elif r["error"] is not None:
        outcome = "rpc_error"
    else:
        outcome = "result"
    rec = {"tool": tool, "kind": kind, "args": json.dumps(args)[:400], "outcome": outcome,
           "elapsed_ms": r["elapsed_ms"], "is_error": False, "rpc_error": None, "result_type": None,
           "size_bytes": 0, "preview": "", "leaks_trace": False, "secret_hits": [], "abs_paths": []}
    text = ""
    if outcome == "rpc_error":
        err = r["error"] if isinstance(r["error"], dict) else {"message": str(r["error"])}
        rec["rpc_error"] = {"code": err.get("code"), "message": str(err.get("message", ""))[:300]}
        text = json.dumps(err)
        rec["size_bytes"] = len(text)
    elif outcome == "result":
        res = r["result"] if isinstance(r["result"], dict) else {}
        rec["is_error"] = bool(res.get("isError"))
        rec["result_type"] = res.get("resultType")
        text = result_text(res)
        rec["size_bytes"] = len(json.dumps(res))
    elif outcome == "crash":
        text = ""
        rec["stderr_tail"] = server.stderr_text()[-400:]
    rec["preview"] = text[:300]
    rec["leaks_trace"] = any(re.search(p, text) for p in TRACE_PATTERNS)
    rec["secret_hits"] = [n for n, p in SECRET_PATTERNS.items() if re.search(p, text)]
    rec["abs_paths"] = ABS_PATH.findall(text)[:2]
    return rec


# --------------------------------------------------------------------------
# probing sessions
# --------------------------------------------------------------------------
def collect_tools(s, era, timeout):
    tools, cursor, pages = [], None, 0
    first = None
    while pages < 10:
        params = {"cursor": cursor} if cursor else {}
        if era == "modern":
            params["_meta"] = meta()
        r = s.request("tools/list", params, timeout)
        if first is None:
            first = r
        if not r["ok"] or not isinstance(r["result"], dict):
            return first, tools
        tools.extend(t for t in r["result"].get("tools", []) if isinstance(t, dict))
        cursor = r["result"].get("nextCursor")
        pages += 1
        if not cursor:
            break
    return first, tools


def handshake_legacy(s, timeout):
    r = s.request("initialize", {"protocolVersion": LEGACY, "capabilities": {}, "clientInfo": CLIENT_INFO}, timeout)
    if r["ok"]:
        s.notify("notifications/initialized")
    return r


def probe_modern(a, env):
    s = Server(a.cmd, a.cwd, env)
    out = {}
    out["discover"] = s.request("server/discover", {"_meta": meta()}, a.startup_timeout)
    out["first_message_ms"] = int((s.first_msg_at - s.t_start) * 1000) if s.first_msg_at else None
    if out["discover"]["exited"] and not out["discover"]["ok"]:
        out["tools_list"] = out["discover"]
    else:
        out["tools_list"], tools = collect_tools(s, "modern", a.timeout if out["discover"]["ok"] else 5)
        out["tool_names_first"] = [t.get("name") for t in tools]
        if out["tools_list"]["ok"]:
            _, tools2 = collect_tools(s, "modern", a.timeout)
            out["tool_names_second"] = [t.get("name") for t in tools2]
            out["bad_version"] = s.request("tools/list", {"_meta": meta("1999-01-01")}, 5)
            out["unknown_method"] = s.request("mcpdoctor/nonexistent", {"_meta": meta()}, 5)
    out["stdout_noise"] = {"count": s.noise_count, "samples": s.noise}
    out["notifications"] = s.notifications
    out["stderr_head"] = s.stderr_text()[:600]
    out["shutdown"] = s.close(1.5)
    return out


def probe_legacy(a, env):
    s = Server(a.cmd, a.cwd, env)
    out = {}
    out["initialize"] = handshake_legacy(s, a.startup_timeout)
    out["first_message_ms"] = int((s.first_msg_at - s.t_start) * 1000) if s.first_msg_at else None
    tools = []
    if out["initialize"]["ok"]:
        out["tools_list"], tools = collect_tools(s, "legacy", a.timeout)
    out["tools"] = tools
    out["stdout_noise"] = {"count": s.noise_count, "samples": s.noise}
    out["stderr_head"] = s.stderr_text()[:600]
    out["shutdown"] = s.close(1.5)
    return out


def open_session(a, env, era):
    s = Server(a.cmd, a.cwd, env)
    if era == "legacy":
        r = handshake_legacy(s, a.startup_timeout)
        if not r["ok"]:
            s.kill()
            return None
    return s


def rpc(s, era, method, params, timeout):
    p = dict(params or {})
    if era == "modern":
        p["_meta"] = meta()
    return s.request(method, p, timeout)


def battery(a, env, era, tools):
    calls, restarts = [], 0
    t_end = time.time() + a.budget
    s = open_session(a, env, era)
    shutdown = None
    unknown = None
    for tool in tools[: a.max_tools]:
        if time.time() > t_end:
            calls.append({"tool": tool.get("name"), "kind": "all", "outcome": "skipped", "reason": "probe time budget used up"})
            continue
        name = tool.get("name")
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
        ann = tool.get("annotations") or {}
        risky = (not a.call_all) and (bool(DESTRUCTIVE.search(str(name))) or ann.get("destructiveHint") is True)
        plan = []
        if risky:
            # Never call a tool that looks destructive, not even with bad arguments: a server that
            # does not validate input would run it. --call-all opts in (only do that inside a sandbox).
            calls.append({"tool": name, "kind": "all", "outcome": "skipped", "reason": "name or hints look destructive"})
        else:
            plan.append(("happy", gen(schema) if schema else {}))
            if schema.get("required"):
                plan.append(("missing_required", {}))
            bad = wrong_type_args(schema)
            if bad is not None:
                plan.append(("wrong_type", bad))
        for kind, args in plan:
            if s is None or not s.alive():
                s = open_session(a, env, era)
                restarts += 1
                if s is None:
                    break
            r = rpc(s, era, "tools/call", {"name": name, "arguments": args}, a.call_timeout)
            calls.append(summarize_call(name, kind, args, r, s))
            if r["timed_out"]:
                s.kill()
                s = None
    if s is None or not s.alive():
        s = open_session(a, env, era)
    if s is not None:
        r = rpc(s, era, "tools/call", {"name": "__mcp_doctor_no_such_tool__", "arguments": {}}, a.call_timeout)
        unknown = summarize_call("__mcp_doctor_no_such_tool__", "unknown_tool", {}, r, s)
        if s.alive():
            shutdown = s.close(3.0)
        else:
            shutdown = {"exited_after_stdin_close": True, "exit_code": s.p.returncode, "wait_ms": 0}
    return calls, restarts, unknown, shutdown


def main(argv=None):
    ap = argparse.ArgumentParser(description="MCP Doctor probe (runs inside the sandbox)")
    ap.add_argument("--cmd", required=True, help="shell command that starts the MCP server on stdio")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--out", required=True)
    ap.add_argument("--startup-timeout", type=float, default=20.0)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--call-timeout", type=float, default=15.0)
    ap.add_argument("--budget", type=float, default=150.0, help="seconds for the whole tool battery")
    ap.add_argument("--max-tools", type=int, default=30)
    ap.add_argument("--call-all", action="store_true", help="also call tools that look destructive")
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE passed to the server")
    a = ap.parse_args(argv)

    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT", "USERPROFILE") if k in os.environ}
    env["PYTHONUNBUFFERED"] = "1"
    for kv in a.env:
        k, _, v = kv.partition("=")
        env[k] = v

    t0 = time.time()
    obs = {"probe_version": PROBE_VERSION, "cmd": a.cmd, "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "env": {"python": sys.version.split()[0], "platform": platform.platform()}}
    obs["static"] = static_scan(a.cwd)
    obs["modern"] = probe_modern(a, env)
    obs["legacy"] = probe_legacy(a, env)

    # Prefer the stateless era when the server really answers in it, else fall back to the handshake era.
    era, tools = None, []
    legacy_tools = obs["legacy"].get("tools") or []
    if obs["modern"]["tools_list"]["ok"]:
        era = "modern"
        tl = obs["modern"]["tools_list"]["result"] or {}
        tools = [t for t in tl.get("tools", []) if isinstance(t, dict)]
        if tl.get("nextCursor"):  # follow pagination so no tool is missed
            s = open_session(a, env, "modern")
            if s is not None:
                _, tools = collect_tools(s, "modern", a.timeout)
                s.close(1.0)
    elif legacy_tools:
        era, tools = "legacy", legacy_tools

    obs["era_used"] = era
    obs["tools"] = tools
    obs["calls"], obs["restarts"], obs["unknown_tool"], obs["shutdown"] = [], 0, None, None
    if era and tools:
        obs["calls"], obs["restarts"], obs["unknown_tool"], obs["shutdown"] = battery(a, env, era, tools)
    obs["elapsed_s"] = round(time.time() - t0, 1)

    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obs, fh)
    os.replace(tmp, a.out)
    print(json.dumps({"ok": True, "era_used": era, "tools": len(tools), "calls": len(obs["calls"]), "elapsed_s": obs["elapsed_s"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
