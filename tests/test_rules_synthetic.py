"""Rules that the two fixture servers never trigger, tested on hand-built probe records.

Rules only read the recorded JSON, so each one can be checked in milliseconds: it must fire on a bad record and stay
quiet on a healthy one.
"""
import copy

import pytest

from mcp_doctor import rules

HEALTHY_TOOL = {"name": "get_thing", "description": "Fetch a thing by its id and return the name and size.",
                "inputSchema": {"type": "object", "properties": {"id": {"type": "string", "description": "the id"}}, "required": ["id"]},
                "annotations": {"readOnlyHint": True}, "outputSchema": {"type": "object"}}


def healthy():
    return {
        "build": {"install": {"exit_code": 0, "tail": ""}},
        "static": {"stdout_writes": [], "deprecated_usage": [], "catalog_files": ["ai-catalog.json"]},
        "modern": {
            "discover": {"ok": True, "result": {"supportedVersions": ["2026-07-28"]}},
            "tools_list": {"ok": True, "result": {"tools": [HEALTHY_TOOL], "ttlMs": 60000, "cacheScope": "public", "resultType": "complete"}},
            "tool_names_first": ["get_thing"], "tool_names_second": ["get_thing"],
            "bad_version": {"ok": False, "error": {"code": -32022, "message": "unsupported"}},
            "stdout_noise": {"count": 0}, "notifications": [], "first_message_ms": 120,
        },
        "legacy": {"initialize": {"ok": True, "result": {"protocolVersion": "2025-11-25", "capabilities": {}, "serverInfo": {"name": "x"}}},
                   "first_message_ms": 120},
        "era_used": "modern",
        "tools": [copy.deepcopy(HEALTHY_TOOL)],
        "calls": [{"tool": "get_thing", "kind": "happy", "outcome": "result", "is_error": False, "elapsed_ms": 40, "size_bytes": 100}],
        "unknown_tool": {"tool": "nope", "kind": "unknown", "outcome": "result", "is_error": True},
        "shutdown": {"exited_after_stdin_close": True},
    }


def fired(obs):
    return {f["rule"]: f for f in rules.evaluate(obs)}


def test_the_healthy_record_has_no_findings_above_low():
    out = fired(healthy())
    assert not [r for r, f in out.items() if f["severity"] in ("critical", "high", "medium")], out
    assert rules.score(rules.evaluate(healthy())) >= 98


def test_every_rule_is_covered_by_a_positive_case_in_this_file_or_the_fixture_tests():
    """Guard against adding a rule without ever seeing it fire."""
    here = set(CASES) | {"R002", "R007", "R009", "R011", "R012", "R013", "R014", "R015", "R017", "R018", "R019", "R020", "S001", "S002", "W001"}
    assert set(rules.RULES) <= here, f"rules with no test that makes them fire: {sorted(set(rules.RULES) - here)}"


def make(path, value):
    def mutate(o):
        cur = o
        for k in path[:-1]:
            cur = cur[k]
        cur[path[-1]] = value
        return o
    return mutate


def no_replies(o):
    o["modern"]["discover"] = {"ok": False, "timed_out": True}
    o["modern"]["tools_list"] = {"ok": False, "timed_out": True}
    o["legacy"]["initialize"] = {"ok": False, "timed_out": True}
    o["era_used"] = None
    return o


def legacy_init_lacks_server_info(o):
    o["modern"]["discover"] = {"ok": False}
    o["modern"]["tools_list"] = {"ok": False, "error": {"code": -32002, "message": "Server not initialized"}}
    o["era_used"] = "legacy"
    o["legacy"]["initialize"] = {"ok": True, "result": {"protocolVersion": "2025-11-25"}}
    o["legacy"]["tools_list"] = {"ok": True}
    return o


def legacy_init_fails(o):
    o["modern"]["tools_list"] = {"ok": False}
    o["modern"]["discover"] = {"ok": True, "result": {"supportedVersions": ["2026-07-28"]}}
    o["legacy"]["initialize"] = {"ok": False, "error": {"code": -32601, "message": "no"}}
    return o


def list_failed(o):
    o["modern"]["tools_list"] = {"ok": False, "error": {"code": -1, "message": "boom"}}
    o["legacy"]["initialize"]["ok"] = False
    o["era_used"] = None
    return o


def bad_names(o):
    o["tools"] = [dict(HEALTHY_TOOL, name="bad name!"), dict(HEALTHY_TOOL, name="dup"), dict(HEALTHY_TOOL, name="dup")]
    return o


def schema_missing(o):
    o["tools"] = [dict(HEALTHY_TOOL, inputSchema=None), dict(HEALTHY_TOOL, name="b", inputSchema={"type": "string"})]
    return o


def crash_call(o):
    o["calls"].append({"tool": "get_thing", "kind": "happy", "outcome": "crash", "args": {"id": "x"}, "stderr_tail": "Traceback"})
    return o


def hang_call(o):
    o["calls"].append({"tool": "get_thing", "kind": "happy", "outcome": "timeout", "args": {"id": "x"}})
    return o


def huge_output(o):
    o["calls"].append({"tool": "get_thing", "kind": "happy", "outcome": "result", "size_bytes": 300_000})
    return o


def no_result_type(o):
    del o["modern"]["tools_list"]["result"]["resultType"]
    return o


def no_cache_hints(o):
    del o["modern"]["tools_list"]["result"]["ttlMs"]
    del o["modern"]["tools_list"]["result"]["cacheScope"]
    return o


def old_versions_only(o):
    o["modern"]["discover"]["result"]["supportedVersions"] = ["2025-11-25"]
    return o


def bad_version_error(o):
    o["modern"]["bad_version"] = {"ok": False, "error": {"code": -32000, "message": "bad"}}
    return o


def deprecated(o):
    o["static"]["deprecated_usage"] = [{"feature": "sampling", "file": "s.py", "line": 3}]
    return o


def audit(o):
    o["wellknown"] = {"domain": "example.com", "audit": {"summary": "2 issues found"}}
    return o


# rule id -> (mutation that makes it fire, fragment its evidence should contain)
CASES = {
    "B001": (make(["build", "install", "exit_code"], 1), "exit code 1"),
    "R001": (no_replies, "timed out"),
    "R003": (legacy_init_lacks_server_info, "serverInfo"),
    "R004": (list_failed, "boom"),
    "R005": (make(["tools"], []), "empty"),
    "R006": (bad_names, "bad name!"),
    "R008": (schema_missing, "inputSchema"),
    "R010": (crash_call, "exited"),
    "R016": (huge_output, "KiB"),
    "R021": (make(["modern", "first_message_ms"], 7000), "7.0s"),
    "S003": (no_result_type, "resultType"),
    "S004": (no_cache_hints, "ttlMs"),
    "S005": (make(["modern", "tool_names_second"], ["zzz"]), "first call"),
    "S006": (bad_version_error, "-32022"),
    "S007": (deprecated, "sampling"),
    "S008": (make(["modern", "notifications"], ["notifications/message"]), "log level"),
    "W002": (audit, "2 issues"),
}


@pytest.mark.parametrize("rid", sorted(CASES))
def test_rule_fires_on_a_bad_record(rid):
    mutate, fragment = CASES[rid]
    out = fired(mutate(healthy()))
    assert rid in out, f"{rid} did not fire; got {sorted(out)}"
    assert fragment in out[rid]["evidence"], out[rid]["evidence"]
    assert out[rid]["fix"] and out[rid]["title"]


@pytest.mark.parametrize("rid", sorted(CASES))
def test_rule_is_quiet_on_a_healthy_record(rid):
    assert rid not in fired(healthy())


def test_hang_is_reported_at_medium_not_high():
    f = fired(hang_call(healthy()))["R010"]
    assert f["severity"] == "medium"


def test_crash_is_reported_at_high():
    assert fired(crash_call(healthy()))["R010"]["severity"] == "high"


def test_duplicate_tool_names_are_high_and_bad_names_medium():
    sev = {f["subject"]: f["severity"] for f in rules.evaluate(bad_names(healthy())) if f["rule"] == "R006"}
    assert sev["dup"] == "high" and sev["bad name!"] == "medium"


def test_r003_failed_initialize_is_flagged_but_modern_only_servers_are_exempt():
    assert "R003" in fired(legacy_init_fails(healthy()))  # modern tools/list failed, so initialize matters
    modern_only = healthy()
    modern_only["legacy"]["initialize"] = {"ok": False, "error": {"code": -32601}}
    assert "R003" not in fired(modern_only)


def test_s001_advertising_only_old_versions_is_medium():
    assert fired(old_versions_only(healthy()))["S001"]["severity"] == "medium"


def test_s006_a_server_that_accepts_a_fake_version_is_flagged():
    o = healthy()
    o["modern"]["bad_version"] = {"ok": True, "result": {}}
    assert "1999-01-01" in fired(o)["S006"]["evidence"]


def test_r015_very_slow_calls_are_medium():
    o = healthy()
    o["calls"].append({"tool": "slow", "kind": "happy", "outcome": "result", "elapsed_ms": 12000, "args": {}})
    assert fired(o)["R015"]["severity"] == "medium"


def test_a_rule_that_raises_does_not_hide_the_others(monkeypatch):
    def boom(obs):
        raise KeyError("oops")
    monkeypatch.setitem(rules.RULES, "R005", rules.Rule("R005", "info", "conformance", "t", "w", "f", boom))
    o = crash_call(healthy())
    out = rules.evaluate(o)
    assert any(f["rule"] == "R010" for f in out)
    assert any(f["rule"] == "R005" and "could not run" in f["title"] for f in out)


def test_unknown_or_empty_observations_never_crash_the_engine():
    for obs in ({}, {"modern": None}, {"tools": [None, 3, "x"]}, {"calls": [{}]}):
        rules.evaluate(obs)
        assert 0 <= rules.score(rules.evaluate(obs)) <= 100


def test_a_server_that_never_answers_scores_below_a_working_but_buggy_one():
    dead = rules.score(rules.evaluate(no_replies(healthy())))
    buggy = rules.score(rules.evaluate(crash_call(healthy())))
    assert dead <= rules.UNUSABLE_CAP < buggy


def test_install_failure_and_failed_tool_list_are_also_capped():
    assert rules.score(rules.evaluate(make(["build", "install", "exit_code"], 1)(healthy()))) <= rules.UNUSABLE_CAP
    assert rules.score(rules.evaluate(list_failed(healthy()))) <= rules.UNUSABLE_CAP


def test_the_cap_does_not_touch_other_scores():
    assert rules.score([{"severity": "high", "rule": "R010", "subject": "a"}]) == rules.score([{"severity": "high", "rule": "R010", "subject": "a"}]) > rules.UNUSABLE_CAP
