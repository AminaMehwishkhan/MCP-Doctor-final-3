"""CLI, the Doctor-as-MCP-server, and the dogfood check (MCP Doctor must pass its own checks)."""
import json
import os

import pytest

from conftest import FIXTURES, ROOT, run_local
from mcp_doctor import cli, server
from mcp_doctor.runner import Target, diagnose
from mcp_doctor.sandbox.local import LocalSandbox


def test_explain_lists_rules_and_explains_one(capsys):
    assert cli.main(["explain"]) == 0
    assert "R002" in capsys.readouterr().out
    assert cli.main(["explain", "s001"]) == 0
    assert "server/discover" in capsys.readouterr().out


def test_explain_unknown_rule_is_an_error(capsys):
    assert cli.main(["explain", "ZZZ"]) == 2
    assert "no rule named" in capsys.readouterr().err


def test_diagnose_json_on_the_good_server_exits_zero(capsys, tmp_path):
    out = tmp_path / "r.json"
    code = cli.main(["diagnose", "--path", os.path.join(FIXTURES, "good_modern"), "--cmd", "python3 server.py",
                     "--install", "", "--backend", "local", "--json", "--out", str(out)])
    assert code == 0
    rep = json.loads(out.read_text())
    assert rep["score"] >= 95 and rep["spec_2026_ready"] is True
    assert "NOT isolated" in capsys.readouterr().err


def test_fix_prints_before_after_and_a_patch(tmp_path, broken_copy):
    out, patch = tmp_path / "r.md", tmp_path / "fix.patch"
    code = cli.main(["fix", "--path", broken_copy, "--cmd", "python3 server.py", "--install", "", "--backend", "local",
                     "--fixer", "rules", "--rounds", "1", "--out", str(out), "--patch-out", str(patch)])
    assert code == 1  # still below 75: the rules fixer only repairs one thing
    md = out.read_text()
    assert "Changes made" in md and "file=sys.stderr" in md
    assert "file=sys.stderr" in patch.read_text()


def test_cli_needs_a_source_and_a_command():
    with pytest.raises(SystemExit):
        cli.main(["diagnose", "--cmd", "x"])


# ---- Doctor as an MCP server ---------------------------------------------------------------------------------
def test_local_backend_is_blocked_unless_the_operator_allows_it(monkeypatch):
    monkeypatch.delenv("MCP_DOCTOR_ALLOW_LOCAL", raising=False)
    with pytest.raises(ValueError, match="not isolated"):
        server._backend("local")
    monkeypatch.setenv("MCP_DOCTOR_ALLOW_LOCAL", "1")
    assert server._backend("local") == "local"
    with pytest.raises(ValueError):
        server._backend("docker")


def test_target_requires_exactly_one_source_and_a_command():
    with pytest.raises(ValueError, match="exactly one"):
        server._target("x", "", "", None, None, None)
    with pytest.raises(ValueError, match="exactly one"):
        server._target("x", "https://g/r", "/p", None, None, None)
    with pytest.raises(ValueError, match="command is required"):
        server._target(" ", "https://g/r", "", None, None, None)


def test_explain_rule_tool():
    assert server.explain_rule("R002")["severity"] == "critical"
    with pytest.raises(ValueError):
        server.explain_rule("nope")
    assert len(server.list_rules()["rules"]) >= 30


def test_dogfood_mcp_doctor_server_passes_its_own_checks():
    """The server we ship is probed by the probe we ship. No high or critical findings allowed."""
    rep, session = run_local(ROOT, command="python3 -m mcp_doctor.server")
    try:
        bad = [f for f in rep["findings"] if f["severity"] in ("critical", "high", "medium")]
        assert not bad, [(f["rule"], f["subject"], f["evidence"]) for f in bad]
        assert rep["score"] >= 90
        names = {t["name"] for t in session.last_obs["tools"]}
        assert {"diagnose_mcp_server", "fix_and_verify_mcp_server", "explain_rule", "list_rules"} <= names
    finally:
        session.close()


def test_the_scanner_does_not_mistake_python_logging_for_the_deprecated_mcp_feature(tmp_path):
    (tmp_path / "server.py").write_text("import logging\nlogging.getLogger().setLevel(logging.INFO)\n")
    import mcp_doctor.probe as probe
    assert probe.static_scan(str(tmp_path))["deprecated_usage"] == []
