"""Test doubles. FakeSandcoveryTransport answers the real Sandcovery SDK from memory, so the adapter can be tested
against the SDK's real request building and response parsing without any network."""
import json
import time
from typing import Any, Dict, List

import httpx2

SANDBOX_ID = "sbx_0190a5d0-6f1e-7abc-8def-0123456789ab"  # the SDK insists on sbx_ + UUIDv7


def _fill(schema: Dict[str, Any], defs: Dict[str, Any], name: str = "") -> Any:
    if "$ref" in schema:
        return _fill(defs[schema["$ref"].split("/")[-1]], defs, name)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    if "anyOf" in schema or "oneOf" in schema:
        opts = schema.get("anyOf") or schema.get("oneOf")
        non_null = [o for o in opts if o.get("type") != "null"]
        return _fill(non_null[0], defs, name) if non_null else None
    t = schema.get("type")
    if t == "object" or "properties" in schema:
        return {k: _fill(v, defs, k) for k, v in (schema.get("properties") or {}).items() if k in (schema.get("required") or [])}
    if t == "array":
        return []
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return False
    if t == "string":
        fmt = schema.get("format")
        return "2026-12-11T00:00:00Z" if (fmt == "date-time" or name.endswith("_at")) else "x"
    return None


def payload_for(model_cls, **override) -> Dict[str, Any]:
    sch = model_cls.model_json_schema()
    defs = sch.get("$defs", {})
    data = _fill(sch, defs)
    data.update(override)
    return data


class FakeSandcoveryTransport(httpx2.BaseTransport):
    """Records every request. Replies with schema-valid payloads taken from the SDK's own models."""

    def __init__(self, exec_stdout: str = "/root\n", exec_exit: int = 0):
        import sandcovery
        self.sandcovery = sandcovery
        self.requests: List[Dict[str, Any]] = []
        self.exec_stdout, self.exec_exit = exec_stdout, exec_exit
        self.files: Dict[str, bytes] = {}

    def handle_request(self, request):
        body = request.content
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            parsed = None
        path = request.url.path
        self.requests.append({"method": request.method, "path": path, "auth": request.headers.get("authorization"),
                              "json": parsed, "raw": body[:2000], "query": dict(request.url.params)})
        S = self.sandcovery
        if request.method == "POST" and path.endswith("/sandboxes"):
            return httpx2.Response(200, json=payload_for(S.SandboxRunning, id=SANDBOX_ID, status="running",
                                                         slug=(parsed or {}).get("slug", "sandcovery/2x4:cheapest")))
        if path.endswith("/exec"):
            return httpx2.Response(200, json=payload_for(S.ExecResult, stdout=self.exec_stdout, stderr="",
                                                         exit_code=self.exec_exit, duration_ms=5))
        return httpx2.Response(200, json={})


class HostBackedSandcoveryTransport(FakeSandcoveryTransport):
    """Like the fake above, but exec really runs the command on this machine inside a temp HOME, and files are
    really written there. Lets the whole product run through the real SDK's HTTP shapes with no network."""

    def __init__(self):
        import tempfile
        super().__init__()
        self.home = tempfile.mkdtemp(prefix="fake-sandcovery-home-")

    def handle_request(self, request):
        import os
        import subprocess
        S = self.sandcovery
        path = request.url.path
        if path.endswith("/exec") and request.method == "POST":
            body = json.loads(request.content)
            self.requests.append({"method": "POST", "path": path, "auth": request.headers.get("authorization"),
                                  "json": body, "raw": b"", "query": {}})
            env = dict(os.environ)
            env["HOME"] = self.home
            env.update(body.get("env") or {})
            try:
                p = subprocess.run(body["command"], shell=True, cwd=body.get("cwd") or self.home, env=env, capture_output=True,
                                   text=True, timeout=body.get("timeout_seconds", 300))
                out = dict(stdout=p.stdout, stderr=p.stderr, exit_code=p.returncode)
            except subprocess.TimeoutExpired:
                out = dict(stdout="", stderr="killed", exit_code=137)
            return httpx2.Response(200, json=payload_for(S.ExecResult, duration_ms=1, **out))
        if path.endswith("/files/content"):
            target = request.url.params.get("path")
            self.requests.append({"method": request.method, "path": path, "auth": request.headers.get("authorization"),
                                  "json": None, "raw": b"", "query": {"path": target}})
            if request.method == "PUT":
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as fh:
                    fh.write(request.content)
                return httpx2.Response(200, json=payload_for(S.FileEntry, name=os.path.basename(target), path=target, size=len(request.content)))
            if request.method == "GET":
                try:
                    with open(target, "rb") as fh:
                        return httpx2.Response(200, content=fh.read())
                except OSError:
                    return httpx2.Response(404, json={"error": "not_found"})
        return super().handle_request(request)
