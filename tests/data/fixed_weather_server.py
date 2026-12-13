#!/usr/bin/env python3
"""What a good repair of fixtures/broken_legacy looks like. Used by tests as the canned reply of a fake model,
so the whole edit -> re-probe -> score-improves pipeline can be tested without a live model."""
import json
import re
import sys

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


TOOLS = [
    {"name": "calculate", "description": "Evaluate a basic arithmetic expression such as '2 * (3 + 4)' and return the number.",
     "inputSchema": {"type": "object", "properties": {"expression": {"type": "string", "description": "Arithmetic expression using digits, + - * / and parentheses"}},
                     "required": ["expression"]},
     "annotations": {"readOnlyHint": True, "idempotentHint": True}},
    {"name": "debug_info", "description": "Return the server name and version. Contains no secrets or paths.",
     "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
    {"name": "delete_everything", "description": "Delete all cached data from the server and reset it.",
     "inputSchema": {"type": "object", "properties": {}}, "annotations": {"destructiveHint": True, "readOnlyHint": False}},
    {"name": "get_weather", "description": "Get the current weather for a city, for example 'Lahore'.",
     "inputSchema": {"type": "object", "properties": {"city": {"type": "string", "description": "City name"}}, "required": ["city"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "slow_lookup", "description": "Look up a record by query text and return the best match.",
     "inputSchema": {"type": "object", "properties": {"q": {"type": "string", "description": "search text"}}, "required": ["q"]},
     "annotations": {"readOnlyHint": True}},
]
NAMES = {t["name"] for t in TOOLS}


class Err(Exception):
    def __init__(self, code, message, data=None):
        self.code, self.message, self.data = code, message, data


def text(s, is_error=False):
    return {"content": [{"type": "text", "text": s}], "isError": is_error, "resultType": "complete"}


def call_tool(name, args):
    if name not in NAMES:
        return text(f"unknown tool: {name}", True)
    if not isinstance(args, dict):
        return text("arguments must be an object", True)
    for t in TOOLS:
        if t["name"] == name:
            for req in t["inputSchema"].get("required", []):
                if req not in args:
                    return text(f"missing required argument: {req}", True)
                if not isinstance(args[req], str):
                    return text(f"argument {req} must be a string", True)
    if name == "get_weather":
        return text("It is 21C and sunny in " + args["city"])
    if name == "calculate":
        if not re.fullmatch(r"[0-9+\-*/(). ]+", args["expression"]):
            return text("expression may only use digits, + - * / and parentheses", True)
        try:
            return text(str(eval(args["expression"], {"__builtins__": {}}, {})))
        except Exception:
            return text("could not evaluate that expression", True)
    if name == "debug_info":
        return text("weather-tools 1.0")
    if name == "slow_lookup":
        return text("no records for " + args["q"])
    return text("cache cleared")


def meta_version(params):
    return ((params or {}).get("_meta") or {}).get("io.modelcontextprotocol/protocolVersion")


def handle(method, params):
    if method == "initialize":  # legacy clients
        return {"protocolVersion": LEGACY, "capabilities": {"tools": {}}, "serverInfo": {"name": "weather-tools", "version": "1.0"}}
    if method == "notifications/initialized":
        return None
    if method == "server/discover":
        return {"supportedVersions": [MODERN, LEGACY], "capabilities": {"tools": {}},
                "serverInfo": {"name": "weather-tools", "version": "1.0"}, "resultType": "complete"}
    v = meta_version(params)
    if v is not None and v not in (MODERN, LEGACY):
        raise Err(-32022, "Unsupported protocol version", {"supported": [MODERN, LEGACY]})
    if method == "tools/list":
        return {"tools": sorted(TOOLS, key=lambda t: t["name"]), "ttlMs": 60000, "cacheScope": "shared", "resultType": "complete"}
    if method == "tools/call":
        return call_tool((params or {}).get("name"), (params or {}).get("arguments") or {})
    raise Err(-32601, "Method not found")


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    log("weather-tools ready")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        rid = req.get("id")
        try:
            result = handle(req.get("method"), req.get("params") or {})
            if rid is not None and result is not None:
                send({"jsonrpc": "2.0", "id": rid, "result": result})
        except Err as e:
            if rid is not None:
                err = {"code": e.code, "message": e.message}
                if e.data is not None:
                    err["data"] = e.data
                send({"jsonrpc": "2.0", "id": rid, "error": err})
        except Exception:
            log("internal error while handling", req.get("method"))
            if rid is not None:
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "Internal error"}})


if __name__ == "__main__":
    main()
