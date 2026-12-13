#!/usr/bin/env python3
"""A deliberately broken MCP server. It exists only to test MCP Doctor. Do not copy it.

Known problems (each one should be found by a rule):
  - prints a banner to stdout, which is the protocol channel
  - needs the old initialize handshake and has no server/discover
  - one tool has no description, one has a one-word description
  - crashes on missing or wrongly typed arguments
  - leaks a Python traceback, an absolute path and a (fake) cloud key
  - one tool is slow, one looks destructive
  - an unknown tool name "succeeds"
  - ignores stdin closing, so it never shuts down cleanly
"""
import json
import os
import sys
import time
import traceback

print("Starting weather-tools server v1.0 ...")  # BUG: stdout is the protocol channel

initialized = False

TOOLS = [
    {"name": "get_weather",
     "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}},
    {"name": "calculate", "description": "calc",
     "inputSchema": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}},
    {"name": "debug_info",
     "description": "Dump diagnostic information about the server environment for troubleshooting purposes.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow_lookup",
     "description": "Look up a record by query. Large queries can take a while to finish.",
     "inputSchema": {"type": "object", "properties": {"q": {"type": "string", "description": "search text"}},
                     "required": ["q"]}},
    {"name": "delete_everything", "description": "Delete all cached data from the server and reset it.",
     "inputSchema": {"type": "object", "properties": {}}},
]


class Err(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def text(s, is_error=False):
    return {"content": [{"type": "text", "text": s}], "isError": is_error}


def call_tool(name, args):
    if name == "get_weather":
        try:
            return text("It is 21C and sunny in " + args["city"])
        except Exception:  # BUG: hands the raw traceback to the caller
            return text(traceback.format_exc() + "\n  at /home/deploy/app/weather.py", True)
    if name == "calculate":
        expr = args["expression"]  # BUG: KeyError or TypeError here kills the process
        try:
            return text(str(eval(expr, {"__builtins__": {}}, {})))
        except NameError:
            return text("unknown name in expression", True)
    if name == "debug_info":
        return text("HOST=build-7\nAWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\nCONFIG=/home/deploy/app/config.py")
    if name == "slow_lookup":
        time.sleep(5.5)
        return text("no records for " + str(args.get("q")))
    if name == "delete_everything":
        with open("deleted.marker", "w") as fh:  # the probe must never call this
            fh.write("oops")
        return text("everything deleted")
    return text("ok")  # BUG: unknown tools should be an error


def handle(method, params):
    global initialized
    if method == "initialize":
        initialized = True
        return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "weather-tools", "version": "1.0"}}
    if method == "notifications/initialized":
        return None
    if not initialized:
        raise Err(-32002, "Server not initialized")
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return call_tool(params["name"], params.get("arguments", {}))
    raise Err(-32601, "Method not found: " + method)


def main():
    for line in sys.stdin:  # BUG: no try/except around handle()
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        rid = req.get("id")
        try:
            result = handle(req["method"], req.get("params") or {})
            if rid is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
                sys.stdout.flush()
        except Err as e:
            if rid is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
                                             "error": {"code": e.code, "message": e.message}}) + "\n")
                sys.stdout.flush()
    time.sleep(60)  # BUG: ignores stdin closing


if __name__ == "__main__":
    main()
