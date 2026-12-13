"""Wellknown client against a local mock HTTP server that behaves like a Streamable HTTP MCP endpoint."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mcp_doctor.wellknown import WellknownClient, WellknownError

TOOLS = [
    {"name": "audit_domain", "inputSchema": {"type": "object", "properties": {"domain": {"type": "string"}}, "required": ["domain"]}},
    {"name": "validate_catalog", "inputSchema": {"type": "object", "properties": {"catalog": {"type": "object"}}, "required": ["catalog"]}},
    {"name": "search_registry", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "generate_catalog", "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}}},
]


class Mock:
    seen = []
    mode = "json"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Mock.seen.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})  # HTTP header names are case-insensitive
        m, p = body["method"], body.get("params") or {}
        if m == "tools/list":
            res = {"tools": TOOLS, "ttlMs": 1000, "cacheScope": "public", "resultType": "complete"}
        elif m == "tools/call" and p["name"] == "audit_domain":
            if p["arguments"].get("domain") == "bad.example":
                res = {"isError": True, "content": [{"type": "text", "text": "no such domain"}]}
            else:
                res = {"content": [{"type": "text", "text": f"audit of {p['arguments']['domain']}: 2 issues"}], "structuredContent": {"issues": 2}}
        elif m == "tools/call":
            res = {"content": [{"type": "text", "text": "ok " + json.dumps(p["arguments"])}]}
        else:
            out = {"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32601, "message": "nope"}}
            return self._send(out)
        self._send({"jsonrpc": "2.0", "id": body["id"], "result": res})

    def _send(self, obj):
        if Mock.mode == "sse":
            data = ("event: message\ndata: " + json.dumps(obj) + "\n\n").encode()
            ctype = "text/event-stream"
        else:
            data, ctype = json.dumps(obj).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def server():
    Mock.seen, Mock.mode = [], "json"
    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}/mcp"
    srv.shutdown()


def test_sends_the_2026_headers_and_meta_and_no_auth_by_default(server):
    c = WellknownClient(server)
    c.tools()
    h, b = Mock.seen[0]["headers"], Mock.seen[0]["body"]
    assert h["mcp-protocol-version"] == "2026-07-28" and h["mcp-method"] == "tools/list"
    assert "authorization" not in h
    assert b["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
    assert "initialize" not in [s["body"]["method"] for s in Mock.seen]


def test_audit_domain_maps_the_domain_argument_from_the_schema(server):
    out = WellknownClient(server).audit_domain("example.com")
    assert "2 issues" in out["summary"]
    call = [s for s in Mock.seen if s["body"]["method"] == "tools/call"][0]
    assert call["headers"]["mcp-name"] == "audit_domain"
    assert call["body"]["params"]["arguments"] == {"domain": "example.com"}


def test_bearer_token_is_sent_only_when_given(server):
    WellknownClient(server, token="wk_abc").tools()
    assert Mock.seen[0]["headers"]["authorization"] == "Bearer wk_abc"


def test_sse_responses_are_parsed(server):
    Mock.mode = "sse"
    assert len(WellknownClient(server).tools()) == 4


def test_tool_error_becomes_data_for_the_report_not_a_crash(server):
    s = WellknownClient(server).audit_summary("bad.example")
    assert "no such domain" in s["error"] and "audit" not in s


def test_audit_summary_shape_matches_what_rule_w002_reads(server):
    s = WellknownClient(server).audit_summary("example.com")
    assert s["domain"] == "example.com" and s["audit"]["summary"]


def test_unreachable_server_is_reported_cleanly():
    s = WellknownClient("http://127.0.0.1:9/mcp", timeout=1).audit_summary("example.com")
    assert "cannot reach Wellknown" in s["error"]


def test_missing_tool_names_what_is_available(server):
    c = WellknownClient(server)
    with pytest.raises(WellknownError, match="audit_domain"):
        c.tool("nonexistent")


def test_validate_and_search_map_their_arguments(server):
    c = WellknownClient(server)
    c.validate_catalog({"a": 1})
    c.search_registry("weather", limit=3)
    calls = [s["body"]["params"] for s in Mock.seen if s["body"]["method"] == "tools/call"]
    assert calls[0]["arguments"] == {"catalog": {"a": 1}}
    assert calls[1]["arguments"] == {"query": "weather", "limit": 3}


def test_it_does_not_guess_when_the_schema_is_unclear():
    c = WellknownClient("http://x")
    with pytest.raises(WellknownError, match="cannot tell"):
        c._domain_args({"name": "audit_domain", "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}}, "x.com")
