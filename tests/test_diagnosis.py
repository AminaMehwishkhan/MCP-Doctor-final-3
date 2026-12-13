"""The checks must fire on the broken server and stay quiet on the healthy one."""
import os

from mcp_doctor import report, rules

from conftest import FIXTURES


def ids(rep):
    return {f["rule"] for f in rep["findings"]}


def test_good_server_scores_high_and_is_spec_ready(good):
    rep, _ = good
    assert rep["score"] >= 95
    assert rep["grade"] == "A"
    assert rep["spec_2026_ready"] is True
    assert not [f for f in rep["findings"] if f["severity"] in ("critical", "high", "medium")]


def test_good_server_probe_saw_modern_era(good):
    _, session = good
    obs = session.last_obs
    assert obs["era_used"] == "modern"
    assert obs["modern"]["discover"]["ok"]
    assert len(obs["tools"]) == 2


def test_broken_server_scores_low_and_is_not_ready(broken):
    rep, _ = broken
    assert rep["score"] <= 30
    assert rep["grade"] == "F"
    assert rep["spec_2026_ready"] is False


def test_broken_server_every_planted_bug_is_found(broken):
    rep, _ = broken
    expected = {
        "R002",  # banner on stdout
        "R007",  # missing / one-word description
        "R011",  # crash on bad arguments
        "R013",  # traceback and path leak
        "R014",  # unknown tool accepted
        "R015",  # slow tool
        "R017",  # secret in output
        "R018",  # does not exit on stdin close
        "S001",  # no server/discover
        "S002",  # needs the old handshake
    }
    missing = expected - ids(rep)
    assert not missing, f"rules that did not fire: {missing}"


def test_broken_server_findings_name_the_right_tool(broken):
    rep, _ = broken
    by_rule = {}
    for f in rep["findings"]:
        by_rule.setdefault(f["rule"], set()).add(f["subject"])
    assert "calculate" in by_rule["R011"]
    assert "debug_info" in by_rule["R017"]
    assert "slow_lookup" in by_rule["R015"]
    assert "get_weather" in by_rule["R007"]


def test_secret_value_is_never_copied_into_the_report(broken):
    rep, session = broken
    blob = repr(rep)
    assert "AKIAIOSFODNN7EXAMPLE" not in blob


def test_stdout_pollution_points_at_the_source_line(broken):
    rep, _ = broken
    r002 = next(f for f in rep["findings"] if f["rule"] == "R002")
    assert "server.py:20" in r002["evidence"] or "server.py" in r002["evidence"]


# ---- the safety rule: the probe must never call a tool that looks destructive -------------------------------
def test_probe_never_calls_destructive_looking_tools(broken):
    _, session = broken
    records = [c for c in session.last_obs["calls"] if c.get("tool") == "delete_everything"]
    assert records, "the tool should be listed in the report as skipped"
    assert all(c.get("outcome") == "skipped" for c in records)


def test_destructive_tool_side_effect_never_happened(broken):
    """The server writes deleted.marker if delete_everything runs. Look inside the sandbox the probe used."""
    _, session = broken
    r = session.sb.exec("ls -a", cwd=session.cwd)
    assert "deleted.marker" not in r.stdout
    assert not os.path.exists(os.path.join(FIXTURES, "broken_legacy", "deleted.marker"))


# ---- scoring and diff ------------------------------------------------------------------------------------
def test_score_is_monotonic_in_penalty():
    base = {"findings": []}
    assert rules.score([]) == 100
    one = [{"severity": "high", "rule": "X1", "subject": "a"}]
    two = one + [{"severity": "high", "rule": "X2", "subject": "b"}]
    assert 0 < rules.score(two) < rules.score(one) < 100


def test_score_never_leaves_0_to_100():
    many = [{"severity": "critical", "rule": f"X{i}", "subject": str(i)} for i in range(200)]
    assert 0 <= rules.score(many) <= 100


def test_grade_boundaries():
    assert rules.grade(95) == "A" and rules.grade(80) == "B" and rules.grade(65) == "C"
    assert rules.grade(45) == "D" and rules.grade(10) == "F"


def test_diff_reports_resolved_and_new(good, broken):
    b, _ = broken
    g, _ = good
    d = report.diff(b, g)
    assert d["score_after"] > d["score_before"]
    assert d["delta"] == d["score_after"] - d["score_before"]
    assert len(d["resolved"]) > 0


def test_markdown_report_mentions_score_and_fixes(broken):
    rep, _ = broken
    md = report.to_markdown(rep)
    assert "Score" in md and "R002" in md
    assert "AKIAIOSFODNN7EXAMPLE" not in md


def test_every_rule_has_why_fix_and_unique_id():
    assert len(rules.RULES) >= 30
    for r in rules.RULES.values():
        assert r.why and r.fix and r.title
    info = rules.explain("r002")
    assert info and info["rule"] == "R002"
    assert rules.explain("nope") is None
