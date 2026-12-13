# MCP Doctor

**Point it at an MCP server. It runs the server in a sandbox, tests every tool, gives it a score, fixes what it can, and runs it again to prove the score went up.**

Built for the Agent Stack 48 hackathon (Track 2: Tools). MCP Doctor is also an MCP server itself, so an agent can check and repair other MCP servers on its own.

## Why this exists

The MCP spec changed on 2026-07-28. Servers no longer do the `initialize` handshake. They must answer `server/discover`, add `resultType` to results, and add cache hints to `tools/list`. Many servers will break or fall behind. Also, most MCP servers fail in boring ways: a `print()` that corrupts the protocol stream, a tool that crashes on a missing argument, an error that leaks a stack trace.

You cannot safely check this by running a stranger's server on your own laptop. So MCP Doctor runs it inside an isolated **Sandcovery** sandbox, and throws the sandbox away afterwards.

## The loop

```mermaid
flowchart LR
    A[Repo or folder] --> B[Sandcovery sandbox]
    B --> C[Install and start the server]
    C --> D[Probe: list tools, call each one, send bad input]
    D --> E[Rules: 32 checks and a 0-100 score]
    E --> F{Fixable?}
    F -->|yes| G[Fixer edits the source inside the sandbox]
    G --> D
    F -->|no| H[Report]
    E --> H
    H --> I[Before and after score + a patch]
    W[Wellknown: audit the domain] --> E
```

One sandbox serves the whole run. The "after" score is measured on the same files the fixer just changed, so the improvement is real, not claimed.

## What it checks (32 rules)

| Area | Rules | Examples |
|---|---|---|
| spec-2026 | 8 | no `server/discover`, still needs the old handshake, missing `resultType`, no `ttlMs`/`cacheScope`, wrong error for an unsupported version, removed features |
| conformance | 7 | text on stdout, invalid `tools/list`, bad tool names or schemas |
| robustness | 8 | crash on missing or wrong-type arguments, accepts unknown tools, slow tools, does not exit when stdin closes |
| security | 2 | secrets in output (the value is never copied into the report), stack traces and server paths in errors |
| ai-usability | 4 | missing tool or parameter descriptions, no annotations |
| discoverability | 2 | no `ai-catalog.json`, Wellknown domain audit |
| build | 1 | install failed |

Run `mcp-doctor explain` to list them. `mcp-doctor explain R002` says why a rule matters and how to fix it.

## Safety choices

- **The probe never calls a tool that looks destructive** (delete, drop, reset, and similar). It lists them as skipped. A test proves the side effect of the planted `delete_everything` tool never happens.
- **Everything runs in the sandbox.** The local backend is for development only. It is labelled "NOT isolated" in every report, and it is switched off in MCP-server mode unless the operator sets `MCP_DOCTOR_ALLOW_LOCAL=1`.
- **The model fixer cannot write outside the source folder** (no `..`, no absolute paths, no `.git`).
- **A fix is never trusted.** The score is measured again after every change.
- **A model edit that does not compile is rejected.** The model is told what is wrong and asked once more. (We added this after the very first live run, where the model returned a file with a broken line.)
- **A fix that lowers the score is rolled back.** The files are put back exactly as they were, and the report says so.
- **A server that cannot start scores 10 at most**, so a dead server can never look better than a buggy one that runs.
- **Busy model APIs are retried** (429 and 5xx) with a growing pause, then a clear error.
- **`.env` files, `.git` and `node_modules` are not uploaded** to the sandbox.
- **Fixes come back as a patch.** Nothing is written to your disk.
- We do not add our own provider key to sandboxes, so the Sandcovery sponsored hours apply.

## Quick start

```bash
pip install -e .                       # Python 3.11.4 or newer
export SANDCOVERY_API_KEY=ak_...       # from sandcovery.com

# Check a server
mcp-doctor diagnose --path ./my-server --cmd "node dist/index.js" --backend sandcovery

# Check, fix, and prove it
mcp-doctor fix --path ./my-server --cmd "python server.py" --fixer rules --backend sandcovery

# See it visually: score rings, area bars, findings and the code diff, opened in your browser
mcp-doctor fix --path ./my-server --cmd "python server.py" --fixer rules --backend sandcovery --html report.html --open

# Add the model fixer for everything the mechanical fixer cannot do
export GEMINI_API_KEY=...              # free key from Google AI Studio
mcp-doctor fix --repo https://github.com/you/server --cmd "python -m server" --fixer both
```

Use it from an agent: add `mcp-doctor-server` (or `python -m mcp_doctor.server`) as an MCP server. It offers `diagnose_mcp_server`, `fix_and_verify_mcp_server`, `explain_rule` and `list_rules`.

Try it with no account at all, on the included deliberately broken server (development only, not isolated):

```bash
mcp-doctor diagnose --path fixtures/broken_legacy --cmd "python3 server.py" --install "true" --backend local
```

`docs/sample-report-broken-server.md` is the real output of that command: 18/100, grade F.

## How it is built

| Piece | File | What it does |
|---|---|---|
| Probe | `mcp_doctor/probe.py` | Standard library only, so it runs in any sandbox. Starts the server, speaks the 2026-07-28 and 2025-11-25 protocols, calls tools with generated arguments, sends bad input, records everything as JSON. |
| Rules | `mcp_doctor/rules.py` | 32 checks over the recorded JSON, plus the score. Runs on the host, so adding a rule never needs a new sandbox run. |
| Report | `mcp_doctor/report.py`, `mcp_doctor/html_report.py` | Markdown and JSON reports, the before/after diff, and a visual HTML dashboard (one file, works offline, all server text escaped). |
| Sandboxes | `mcp_doctor/sandbox/` | `sandcovery.py` (the real one), `local.py` (development only). Adding another provider is one short class. |
| Runner | `mcp_doctor/runner.py` | Uploads the source and probe, installs, probes, keeps the sandbox open for fix and re-check. |
| Fixer | `mcp_doctor/fixer.py` | `RuleBasedFixer` (certain, mechanical: stdout to stderr, using the Python AST). `LLMFixer` (Gemini or Claude, returns whole-file edits). Both are re-checked by the probe. |
| Wellknown | `mcp_doctor/wellknown.py` | Calls Wellknown's MCP endpoint (`audit_domain` and friends). Reads each tool's own schema to build arguments. |
| CLI and server | `cli.py`, `server.py` | `mcp-doctor` command, and MCP Doctor as an MCP server. |

The score is `100 * exp(-penalty / 70)`. Penalties: critical 25, high 10, medium 4, low 1. Each rule counts at most 3 times. A server with one critical bug is not "0", and fixing it visibly moves the number.

## Live results

All of these ran for real, on the included broken server, with a real Sandcovery sandbox:

| Run | Result |
|---|---|
| `diagnose` in a Sandcovery sandbox | **18/100, grade F.** 5 tools, 11 calls, 23 seconds. |
| `fix --fixer rules` | 18 -> 25. The stdout banner (R002) is fixed with a one-line patch. |
| `fix --fixer both`, Gemini (`gemini-3.5-flash-lite`) | **18 -> 92, grade A.** 15 findings fixed, 1 new, 3 still open (one medium, two low). Measured again in the same sandbox after the edit. |

Fixed by the model in that run: secrets in tool output, stack traces in errors, missing tool and parameter descriptions, crashes on missing arguments, unknown tool names accepted, the old `initialize` handshake, and missing `ttlMs`, `cacheScope` and `resultType`.

## Tested, and what is not

147 tests (`pytest`). The slow part is about 9 minutes, because the broken server is slow on purpose and every run probes it. The 48 rule tests take under a second.

| Tested for real | Tested against a stand-in only |
|---|---|
| The live runs above: Sandcovery, the sandbox probe, the rules fixer, the Gemini fixer | **Wellknown.** Tested against a local mock server. The real endpoint has not been called, and its tool arguments are inferred from its own `tools/list`. |
| All 32 rules: each one is seen firing on a bad record and staying quiet on a healthy one (a guard test fails if a new rule has no case) | **The Claude (Anthropic) fixer.** Tested with a fake. Only Gemini has run live. |
| The probe against a healthy server (99/100) and a broken server (18/100) | **MCP-server mode inside a desktop agent app.** Tested through code, not in an app. |
| The guards: a non-compiling edit is rejected, a worse fix is rolled back, busy-API retries | |
| MCP Doctor checks itself: 99/100, no serious findings | |
| The probe never calls the planted `delete_everything` tool (checked inside the sandbox) | |

## Known limits

- stdio servers only. HTTP servers are not probed yet.
- The sandbox image needs `python3` for the probe. Node servers need `node` and `npm` in the image.
- The mechanical fixer repairs stdout pollution. Everything else needs the model fixer.
- Tools are called with generated test values. A correct server may answer "invalid input"; that is not counted as a failure. Only crashes and hangs are.
- The local backend needs a POSIX shell (Linux, macOS, or WSL on Windows).
- MCP spec 2026-07-28 rules come from the published spec text. If a rule is wrong, `explain` names its source.
