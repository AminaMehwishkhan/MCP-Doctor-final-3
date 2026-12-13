# MCP Doctor report: python3 server.py

**Score 18/100 (grade F)**. Ready for MCP 2026-07-28: **no**. 5 tool(s) tested with 11 calls in 23.2s on `local (NOT isolated)`.

| Area | Score |
|---|---|
| build | 100 |
| conformance | 70 |
| robustness | 75 |
| security | 57 |
| ai-usability | 78 |
| spec-2026 | 75 |
| discoverability | 99 |

## Critical (2)

- **CRITICAL** `R002` Non-protocol text written to stdout
  - Seen: 1 non-JSON-RPC line(s) on stdout, e.g. 'Starting weather-tools server v1.0 ...'. Likely source: server.py:20 `print("Starting weather-tools server v1.0 ...")  # BUG: stdout is the protocol channel`
  - Fix: Send logs to stderr. In Python use print(..., file=sys.stderr) or logging; in Node use console.error.
- **CRITICAL** `R017` `debug_info` Secrets exposed in tool output
  - Seen: output matches secret pattern(s): aws_access_key (value not shown)
  - Fix: Remove the secret from the output, rotate it, and never dump environment variables or config files.

## High (5)

- **HIGH** `R007` `get_weather` Tool has no useful description
  - Seen: no description
  - Fix: Write one or two sentences: what the tool does, when to use it, and what it returns.
- **HIGH** `R011` `calculate` Tool crashes on missing or wrongly typed arguments
  - Seen: missing_required -> crash; wrong_type -> crash
  - Fix: Validate arguments (the SDKs do this from the schema) and wrap the handler so errors become isError results.
- **HIGH** `R013` `get_weather` Errors leak internals (stack traces or file paths)
  - Seen: a missing_required call returned a stack trace: 'Traceback (most recent call last):\n  File "/tmp/mcp-doctor-ecsityg3/src/server.py", line 53, in call_tool\n    return tex'
  - Fix: Log the details to stderr and return a short, safe message to the caller.
- **HIGH** `S001` No server/discover (required by MCP 2026-07-28)
  - Seen: server/discover: error -32002: Server not initialized
  - Fix: Upgrade the SDK to a release that supports 2026-07-28, or implement server/discover.
- **HIGH** `S002` Server needs the old initialize handshake
  - Seen: tools/list without a handshake: error -32002: Server not initialized
  - Fix: Handle each request without session state. Read the protocol version and client capabilities from each request's _meta.

## Medium (4)

- **MEDIUM** `R007` `calculate` Tool has no useful description
  - Seen: description is only 4 characters: 'calc'
  - Fix: Write one or two sentences: what the tool does, when to use it, and what it returns.
- **MEDIUM** `R012` `slow_lookup` Missing required arguments are accepted
  - Seen: call with no arguments succeeded: 'no records for None'
  - Fix: Validate against inputSchema and return an error when a required argument is missing.
- **MEDIUM** `R013` `debug_info` Errors leak internals (stack traces or file paths)
  - Seen: output contains a server file path: /home/deploy/app/config.py
  - Fix: Log the details to stderr and return a short, safe message to the caller.
- **MEDIUM** `R014` Unknown tool name is not rejected
  - Seen: call to a non-existent tool succeeded: 'ok'
  - Fix: Return a JSON-RPC error (invalid params) or an isError result for unknown tool names.

## Low (6)

- **LOW** `R009` `calculate` Parameters are not described
  - Seen: undescribed parameter(s): expression
  - Fix: Add a description for every parameter (a Field(description=...) or schema 'description').
- **LOW** `R009` `get_weather` Parameters are not described
  - Seen: undescribed parameter(s): city
  - Fix: Add a description for every parameter (a Field(description=...) or schema 'description').
- **LOW** `R015` `slow_lookup` Tool is slow
  - Seen: took 5.5s on args {"q": "test"}
  - Fix: Make the tool faster, or return early and let the caller poll for the result.
- **LOW** `R018` Server does not exit when stdin closes
  - Seen: still running 3s after stdin was closed; had to be killed
  - Fix: Exit the read loop on end-of-input and let the process finish.
- **LOW** `R019` No tool annotations
  - Seen: none of the 5 tool(s) declare annotations
  - Fix: Add annotations (readOnlyHint, destructiveHint, idempotentHint, openWorldHint) to each tool.
- **LOW** `W001` No agent catalog (ai-catalog.json) in the repository
  - Seen: no ai-catalog.json or .well-known/ file found in the source tree
  - Fix: Generate a catalog with Wellknown's generate_catalog tool, validate it, and publish it at the well-known path or let Wellknown host the listing.

## Info (1)

- **INFO** `R020` No output schema
  - Seen: no tool declares outputSchema (5 tools)
  - Fix: Declare outputSchema and return structuredContent where results are structured.
