"""Client for Wellknown's MCP endpoint (https://wellknownhq.com/mcp), the agent/MCP registry.

Wellknown's docs list the tools (search_registry, get_capability, audit_domain,
validate_catalog, generate_catalog) but not their argument schemas, so this client
asks the server for its own tool list and maps arguments from each tool's
inputSchema. It never invents a catalog format: generate_catalog's output is
whatever Wellknown returns.

Transport: Streamable HTTP, anonymous access allowed. Optional WELLKNOWN_TOKEN
(wk_...) is only needed for private registries.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

PROTOCOL = "2026-07-28"
DEFAULT_URL = "https://wellknownhq.com/mcp"
DOMAIN_KEYS = ("domain", "host", "hostname", "url", "site", "origin")


class WellknownError(RuntimeError):
    pass


class WellknownClient:
    def __init__(self, url: str = DEFAULT_URL, token: Optional[str] = None, timeout: float = 30.0, opener: Any = None) -> None:
        self.url = url
        self.token = token or os.environ.get("WELLKNOWN_TOKEN")
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen
        self._id = 0
        self._tools: Optional[List[Dict[str, Any]]] = None

    # ------------------------------------------------------------ transport
    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None, name: Optional[str] = None) -> Dict[str, Any]:
        self._id += 1
        params = dict(params or {})
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL,
            "io.modelcontextprotocol/clientInfo": {"name": "mcp-doctor", "version": "0.1.0"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL, "Mcp-Method": method}
        if name:
            headers["Mcp-Name"] = name
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with self._open(req, timeout=self.timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise WellknownError(f"Wellknown HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from e
        except (urllib.error.URLError, OSError) as e:
            raise WellknownError(f"cannot reach Wellknown at {self.url}: {e}") from e
        msg = self._parse(raw, ctype, self._id)
        if "error" in msg:
            err = msg["error"]
            raise WellknownError(f"Wellknown error {err.get('code')}: {err.get('message')}")
        return msg.get("result") or {}

    @staticmethod
    def _parse(raw: str, ctype: str, want_id: int) -> Dict[str, Any]:
        if "event-stream" in ctype:
            last = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        obj = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and obj.get("id") == want_id:
                        return obj
                    last = obj
            if isinstance(last, dict):
                return last
            raise WellknownError("empty event stream from Wellknown")
        try:
            obj = json.loads(raw)
        except ValueError as e:
            raise WellknownError(f"Wellknown returned non-JSON: {raw[:200]!r}") from e
        if not isinstance(obj, dict):
            raise WellknownError("unexpected Wellknown response shape")
        return obj

    # ------------------------------------------------------------ tools
    def tools(self) -> List[Dict[str, Any]]:
        if self._tools is None:
            out, cursor = [], None
            for _ in range(10):
                res = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
                out.extend(res.get("tools") or [])
                cursor = res.get("nextCursor")
                if not cursor:
                    break
            self._tools = out
        return self._tools

    def tool(self, name: str) -> Dict[str, Any]:
        for t in self.tools():
            if t.get("name") == name:
                return t
        raise WellknownError(f"Wellknown has no tool named {name!r}; it offers: {[t.get('name') for t in self.tools()]}")

    def call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        res = self._rpc("tools/call", {"name": name, "arguments": arguments}, name=name)
        if res.get("isError"):
            raise WellknownError(f"Wellknown tool {name} failed: {self.text(res)[:300]}")
        return res

    @staticmethod
    def text(result: Dict[str, Any]) -> str:
        parts = [c.get("text", "") for c in (result.get("content") or []) if isinstance(c, dict) and c.get("type") == "text"]
        return "\n".join(p for p in parts if p)

    def _domain_args(self, tool: Dict[str, Any], domain: str) -> Dict[str, Any]:
        schema = tool.get("inputSchema") or {}
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        for key in DOMAIN_KEYS:
            if key in props:
                value = f"https://{domain}" if key in ("url", "origin") and "://" not in domain else domain
                return {key: value}
        strings = [k for k in required if (props.get(k) or {}).get("type") == "string"]
        if len(strings) == 1:
            return {strings[0]: domain}
        raise WellknownError(f"cannot tell which argument of {tool.get('name')} takes the domain; its schema is {json.dumps(schema)[:300]}")

    # ------------------------------------------------------------ high level
    def audit_domain(self, domain: str) -> Dict[str, Any]:
        t = self.tool("audit_domain")
        res = self.call("audit_domain", self._domain_args(t, domain))
        return {"summary": self.text(res)[:2000] or json.dumps(res.get("structuredContent") or {})[:2000],
                "structured": res.get("structuredContent")}

    def validate_catalog(self, catalog: Any) -> Dict[str, Any]:
        t = self.tool("validate_catalog")
        props = (t.get("inputSchema") or {}).get("properties") or {}
        key = next((k for k in ("catalog", "content", "json", "document", "data") if k in props), None)
        if key is None:
            raise WellknownError(f"cannot tell which argument of validate_catalog takes the catalog; schema: {json.dumps(t.get('inputSchema'))[:300]}")
        value = catalog if (props[key].get("type") == "object" or not isinstance(catalog, (dict, list))) else json.dumps(catalog)
        res = self.call("validate_catalog", {key: value})
        return {"summary": self.text(res)[:2000], "structured": res.get("structuredContent")}

    def generate_catalog(self, **arguments: Any) -> Dict[str, Any]:
        """Pass-through: arguments must match generate_catalog's own schema (see self.tool('generate_catalog'))."""
        res = self.call("generate_catalog", arguments)
        return {"text": self.text(res), "structured": res.get("structuredContent")}

    def search_registry(self, query: str, limit: int = 5) -> Dict[str, Any]:
        t = self.tool("search_registry")
        props = (t.get("inputSchema") or {}).get("properties") or {}
        key = next((k for k in ("query", "q", "text", "search") if k in props), None)
        if key is None:
            raise WellknownError(f"cannot tell which argument of search_registry takes the query; schema: {json.dumps(t.get('inputSchema'))[:300]}")
        args: Dict[str, Any] = {key: query}
        for lk in ("limit", "max_results", "top_k"):
            if lk in props:
                args[lk] = limit
                break
        res = self.call("search_registry", args)
        return {"summary": self.text(res)[:2000], "structured": res.get("structuredContent")}

    def audit_summary(self, domain: str) -> Dict[str, Any]:
        """Shape the rules expect in obs['wellknown']. Network trouble becomes data, not a crash."""
        try:
            return {"domain": domain, "audit": self.audit_domain(domain)}
        except WellknownError as e:
            return {"domain": domain, "error": str(e)}
