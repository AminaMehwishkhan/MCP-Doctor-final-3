"""Fixers: mechanical print() repair, the model-based fixer with a fake model, and the path guard."""
import json
import os
import shutil

import pytest

from conftest import DATA
from mcp_doctor.fixer import (CompositeFixer, LLM, LLMFixer, RuleBasedFixer, _ensure_import_sys, _fix_python_prints,
                              _parse_edits, make_fixer)
from mcp_doctor.runner import DoctorError, Target, fix_and_verify
from mcp_doctor.sandbox.local import LocalSandbox


# ---- AST print fixer ---------------------------------------------------------------------------------
@pytest.mark.parametrize("src,expect", [
    ('print("hi")\n', 'print("hi", file=sys.stderr)'),
    ('print("hi")  # trailing comment\n', 'print("hi", file=sys.stderr)  # trailing comment'),
    ('print()\n', 'print(file=sys.stderr)'),
    ('print(f"a {x(1)} b")\n', 'print(f"a {x(1)} b", file=sys.stderr)'),
    ('print("a",)\n', 'print("a", file=sys.stderr)'),
    ('print("héllo ünï")\n', 'print("héllo ünï", file=sys.stderr)'),
])
def test_print_fix_single_line(src, expect):
    out, n = _fix_python_prints(src, [1])
    assert n == 1 and expect in out
    compile(out, "x", "exec")


def test_print_fix_multiline_call():
    src = 'print(\n    "a",\n    "b",\n)\n'
    out, n = _fix_python_prints(src, [1])
    assert n == 1
    compile(out.replace("file=sys.stderr", "file=__import__('sys').stderr"), "x", "exec")
    assert "file=sys.stderr" in out


def test_print_fix_leaves_calls_that_already_choose_a_file():
    out, n = _fix_python_prints('print("a", file=log)\n', [1])
    assert n == 0 and out == 'print("a", file=log)\n'


def test_print_fix_only_touches_the_requested_lines():
    src = 'print("a")\nprint("b")\n'
    out, n = _fix_python_prints(src, [2])
    assert n == 1 and out.splitlines()[0] == 'print("a")'


def test_print_fix_survives_a_syntax_error():
    out, n = _fix_python_prints("print(", [1])
    assert n == 0 and out == "print("


def test_import_sys_goes_after_future_imports():
    out = _ensure_import_sys('"""doc"""\nfrom __future__ import annotations\nimport os\n')
    compile(out, "x", "exec")
    assert out.index("from __future__") < out.index("import sys")


def test_import_sys_not_added_twice():
    src = "import os, sys\nprint(1)\n"
    assert _ensure_import_sys(src) == src


# ---- rules fixer through the whole loop ---------------------------------------------------------------------
def test_rules_fixer_resolves_stdout_pollution_and_changes_nothing_else(broken_copy):
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), RuleBasedFixer())
    assert "R002" in {f["rule"] for f in res["before"]["findings"]}
    assert "R002" not in {f["rule"] for f in res["after"]["findings"]}
    assert res["after"]["score"] > res["before"]["score"]
    changed = [ln for ln in res["patch"].splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))]
    assert len(changed) == 2, changed
    assert res["actions"] == ["R002: moved 1 stdout write(s) to stderr in server.py"]


def test_rules_fixer_does_nothing_on_a_healthy_server(tmp_path):
    from conftest import FIXTURES
    dst = tmp_path / "good"
    shutil.copytree(os.path.join(FIXTURES, "good_modern"), dst)
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=str(dst), install=""), RuleBasedFixer())
    assert res["actions"] == [] and res["patch"].strip() == ""
    assert res["after"]["score"] == res["before"]["score"]


# ---- model fixer with a fake model --------------------------------------------------------------------------
class FakeLLM(LLM):
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def complete(self, prompt):
        self.prompts.append(prompt)
        return self.reply


def fixed_server_text():
    with open(os.path.join(DATA, "fixed_weather_server.py"), encoding="utf-8") as fh:
        return fh.read()


def test_llm_fixer_pipeline_improves_the_score_and_reports_spec_readiness(broken_copy):
    llm = FakeLLM(json.dumps({"edits": [{"path": "server.py", "content": fixed_server_text()}], "notes": "rewrote"}))
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), LLMFixer(llm), rounds=1)
    assert res["before"]["score"] <= 30
    assert res["after"]["score"] >= 95
    assert res["after"]["spec_2026_ready"] is True
    assert res["actions"] == ["model rewrote server.py"]
    added = [ln for ln in res["patch"].splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    removed = [ln for ln in res["patch"].splitlines() if ln.startswith("-") and not ln.startswith("---")]
    assert not any("AKIAIOSFODNN7EXAMPLE" in ln for ln in added), "the leaked key must not be in the new code"
    assert any("AKIAIOSFODNN7EXAMPLE" in ln for ln in removed), "and the patch should show it being removed"


def test_the_prompt_contains_findings_and_source_but_never_the_secret_value(broken_copy):
    llm = FakeLLM("{}")
    fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), LLMFixer(llm), rounds=1)
    prompt = llm.prompts[0]
    assert "R002" in prompt and "=== server.py ===" in prompt and "stdout is the protocol channel" in prompt
    # the rule evidence must not echo the secret value (source files do contain the fixture's fake key)
    findings_part = prompt.split("SOURCE FILES:")[0]
    assert "AKIAIOSFODNN7EXAMPLE" not in findings_part


def test_garbage_model_output_changes_nothing(broken_copy):
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""),
                         LLMFixer(FakeLLM("I cannot do that")), rounds=1)
    assert res["actions"] == [] and res["patch"].strip() == ""
    assert res["after"]["score"] == res["before"]["score"]


@pytest.mark.parametrize("bad_path", ["../evil.py", "/etc/passwd", ".git/config", "a/../../x.py", "..\\evil.py"])
def test_model_cannot_write_outside_the_source_tree(broken_copy, bad_path):
    llm = FakeLLM(json.dumps({"edits": [{"path": bad_path, "content": "x"}]}))
    with pytest.raises(DoctorError, match="outside the source tree"):
        fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), LLMFixer(llm), rounds=1)


def test_a_bad_fix_is_visible_because_the_score_is_measured_again(broken_copy):
    worse = "import sys\nsys.exit(1)\n"
    llm = FakeLLM(json.dumps({"edits": [{"path": "server.py", "content": worse}]}))
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), LLMFixer(llm), rounds=1)
    assert res["after"]["score"] >= res["before"]["score"], "a fix that makes things worse must never be what we report"
    assert any(a.startswith("reverted") for a in res["actions"])
    assert "R002" in {f["rule"] for f in res["before"]["findings"]}


def test_parse_edits_handles_fences_and_prose():
    assert _parse_edits('```json\n{"edits":[{"path":"a","content":"b"}]}\n```') == [{"path": "a", "content": "b"}]
    assert _parse_edits('Sure! {"edits":[{"path":"a","content":"b"}]} done') == [{"path": "a", "content": "b"}]
    assert _parse_edits("nothing") == [] and _parse_edits('{"edits": 5}') == []


def test_composite_runs_rules_first_then_model_skips_what_rules_handled(broken_copy):
    llm = FakeLLM(json.dumps({"edits": []}))
    fixer = CompositeFixer(RuleBasedFixer(), LLMFixer(llm))
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install=""), fixer, rounds=1)
    assert any(a.startswith("R002") for a in res["actions"])
    first_prompt_findings = llm.prompts[0].split("SOURCE FILES:")[0]
    assert '"rule": "R002"' not in first_prompt_findings


def test_make_fixer_requires_a_key_for_model_fixers(monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert make_fixer("rules").name == "rules"
    with pytest.raises(DoctorError, match="GEMINI_API_KEY"):
        make_fixer("llm")
    with pytest.raises(DoctorError, match="ANTHROPIC_API_KEY"):
        make_fixer("both", provider="anthropic")


# ---- Gemini client (no network: urlopen is replaced) -----------------------------------------------------------
class _Resp:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_gemini_default_model_is_the_one_the_api_recommended(monkeypatch):
    monkeypatch.delenv("MCP_DOCTOR_MODEL", raising=False)
    from mcp_doctor.fixer import GeminiClient
    assert GeminiClient(api_key="k").model == "gemini-3.5-flash-lite"
    monkeypatch.setenv("MCP_DOCTOR_MODEL", "other-model")
    assert GeminiClient(api_key="k").model == "other-model"


def test_gemini_skips_thought_parts_and_sends_key_in_header(monkeypatch):
    import urllib.request
    from mcp_doctor.fixer import GeminiClient
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"], seen["headers"] = req.full_url, {k.lower(): v for k, v in req.header_items()}
        return _Resp({"candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True}, {"text": '{"edits": []}'}]}}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = GeminiClient(api_key="secret-key", model="m1").complete("hi")
    assert out == '{"edits": []}'
    assert seen["url"].endswith("/models/m1:generateContent") and "secret-key" not in seen["url"]
    assert seen["headers"]["x-goog-api-key"] == "secret-key"


def test_gemini_empty_answer_is_a_clear_error(monkeypatch):
    import urllib.request
    from mcp_doctor.fixer import GeminiClient
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: _Resp({"candidates": []}))
    with pytest.raises(DoctorError, match="no text"):
        GeminiClient(api_key="k").complete("hi")


# ---- temporary API trouble must not kill a run --------------------------------------------------------------------
def _http_error(code):
    import io
    import urllib.error
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b'{"error": "busy"}'))


def test_gemini_retries_a_503_and_then_succeeds(monkeypatch):
    import urllib.request
    import mcp_doctor.fixer as fx
    sleeps, calls = [], {"n": 0}
    monkeypatch.setattr(fx.time, "sleep", lambda s: sleeps.append(s))

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _http_error(503)
        return _Resp({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert fx.GeminiClient(api_key="k").complete("hi") == "ok"
    assert calls["n"] == 3 and sleeps == [3, 8]


def test_gemini_gives_up_with_a_clear_message_and_never_prints_the_key(monkeypatch):
    import urllib.request
    import mcp_doctor.fixer as fx
    monkeypatch.setattr(fx.time, "sleep", lambda s: None)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: (_ for _ in ()).throw(_http_error(503)))
    with pytest.raises(DoctorError) as err:
        fx.GeminiClient(api_key="SECRET-KEY-123").complete("hi")
    assert "gave up after 5 tries" in str(err.value) and "503" in str(err.value)
    assert "SECRET-KEY-123" not in str(err.value)


def test_a_404_is_not_retried(monkeypatch):
    import urllib.request
    import mcp_doctor.fixer as fx
    sleeps, calls = [], {"n": 0}
    monkeypatch.setattr(fx.time, "sleep", lambda s: sleeps.append(s))

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        raise _http_error(404)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(DoctorError, match="404"):
        fx.GeminiClient(api_key="k").complete("hi")
    assert calls["n"] == 1 and sleeps == []


def test_dropped_connection_is_retried(monkeypatch):
    import urllib.error
    import urllib.request
    import mcp_doctor.fixer as fx
    monkeypatch.setattr(fx.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("connection reset")
        return _Resp({"content": [{"type": "text", "text": "hello"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert fx.AnthropicClient(api_key="k").complete("hi") == "hello"
