# Demo plan (90 seconds)

Record only things that really ran. Do the live run once before you film, so you know it works.

## Before you film (10 minutes)

1. Claim the Sandcovery credits (team leader: Billing, then Redeem). Create an API key (starts with `ak_`).
2. `pip install -e .` in this folder, then:
   - Windows PowerShell: `$env:SANDCOVERY_API_KEY="ak_..."` and `$env:GEMINI_API_KEY="..."`
   - Mac or Linux: `export SANDCOVERY_API_KEY=ak_...` and `export GEMINI_API_KEY=...`
3. The live runs already worked (18 -> 92 with Gemini). Do one more so you see it before you film:
   `mcp-doctor diagnose --path fixtures/broken_legacy --cmd "python3 server.py" --install "true" --backend sandcovery`
4. If Gemini says 503 (busy), the tool retries by itself. Wait for it.

## The video

The easiest way to film: run the `fix` command once with `--html report.html --open` added at the end. The page opens by itself and animates (the rings fill and the numbers count up).

On Windows, type `python -m mcp_doctor.cli` wherever this plan says `mcp-doctor`.

| Time | Show | Say |
|---|---|---|
| 0:00 | Title card: "MCP Doctor" | "MCP changed on July 28. Most servers will break. And you can't safely test a stranger's server on your laptop." |
| 0:10 | Terminal: `mcp-doctor diagnose ... --backend sandcovery` | "MCP Doctor runs the server in a Sandcovery sandbox, and calls every tool." |
| 0:25 | Add `--html report.html --open` to the command: the dashboard opens in the browser. Show the score ring and the red findings | "18 out of 100. A banner on stdout, a leaked key, a crash on bad input, no server/discover." |
| 0:40 | `mcp-doctor fix ... --fixer both` running | "It fixes the code inside the sandbox, then runs the server again." |
| 0:55 | The dashboard: the ring going from 18 to the new score, the area bars, the green "Fixed" cards and the code diff | "Same server, measured again: 18 to 92. Here is what changed." |
| 1:10 (optional: only if you tried it and it worked) | An agent (Claude Desktop or any client) calling `diagnose_mcp_server` | "It is also an MCP server, so agents can check other servers themselves." |
| 1:20 | The tests passing, then the end card with the repo link | "138 tests. It even checks itself: 99 out of 100." |

## Do not claim

- Say the 92 came from Gemini only if it did in the take you film. Film it live, it takes about a minute.
- Say "92, three small findings left". Do not say "fixed everything".
- The fixture pair in `tests/data` (a fake model's canned answer) is for tests only. Do not film it as a model result.
- Do not say Wellknown was used unless you ran with `--domain` against a real domain and it answered.
