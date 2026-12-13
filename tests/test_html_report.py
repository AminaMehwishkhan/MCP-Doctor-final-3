"""The visual dashboard: it must be safe (server text is escaped), offline (no external loads) and honest."""
import os
import re

from mcp_doctor import cli, html_report, rules
from mcp_doctor import report as reports

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures")
EVIL = '<script>alert(1)</script>'


def finding(rule="R002", sev="high", subject="", title="Text on stdout", evidence="it printed a banner", fix="use stderr"):
    return {"rule": rule, "severity": sev, "category": "conformance", "subject": subject,
            "title": title, "evidence": evidence, "fix": fix}


def make_report(score, grade, findings, backend="sandcovery", cats=None):
    counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in rules.SEVERITY_ORDER}
    return {"schema": 1, "generated_at": "2026-12-13T08:00:00Z", "target": {"command": "python3 server.py"},
            "backend": backend, "score": score, "grade": grade, "spec_2026_ready": score >= 90, "counts": counts,
            "categories": cats or {"conformance": score, "robustness": score},
            "findings": findings, "summary": {"tools": 5, "calls": 11, "probe_seconds": 0.1, "tool_names": []}}


def test_text_from_the_probed_server_is_escaped_everywhere():
    bad = finding(subject='"><img src=x onerror=alert(1)>', title=EVIL, evidence=EVIL, fix=EVIL)
    rep = make_report(40, "D", [bad])
    rep["target"] = {"command": EVIL}
    page = html_report.to_html(rep, actions=[EVIL], patch="+" + EVIL + "\n</pre>" + EVIL)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert page.count("<script") == 1                      # only our own counter script
    assert "<img" not in page and "</pre><script" not in page


def test_page_loads_nothing_from_the_internet():
    page = html_report.to_html(make_report(92, "A", []))
    assert not re.search(r"https?://", page)
    assert not re.search(r"<link|<img|@import|url\(|src=", page)


def test_before_and_after_page_shows_both_scores_and_the_gain():
    before = make_report(18, "F", [finding("R002"), finding("R017", "critical", "debug_info", "Secrets exposed")],
                         cats={"conformance": 50, "robustness": 40})
    after = make_report(92, "A", [finding("R002", "low", "", "Text on stdout")],
                        cats={"conformance": 100, "robustness": 100})
    page = html_report.to_html(after, delta=reports.diff(before, after), before=before,
                               actions=["model rewrote server.py"], patch="--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new")
    assert 'data-to="18"' in page and 'data-to="92"' in page
    assert ">+74<" in page
    assert "Fixed (1)" in page and "Still open (1)" in page
    assert 'class="ghost"' in page                          # the red "was before" tick
    assert 'class="dl add"' in page and 'class="dl del"' in page
    assert "model rewrote server.py" in page


def test_a_worse_result_is_shown_as_a_drop_not_hidden():
    before = make_report(80, "B", [])
    after = make_report(60, "C", [finding("R002")])
    page = html_report.to_html(after, delta=reports.diff(before, after), before=before)
    assert "delta down" in page and ">-20<" in page and "New after the change (1)" in page


def test_unisolated_backend_is_labelled_loudly():
    page = html_report.to_html(make_report(99, "A", [], backend="local"))
    assert "NOT isolated: local" in page and "NOT isolated: local (NOT isolated)" not in page
    assert "isolated sandbox: sandcovery" in html_report.to_html(make_report(99, "A", []))


def test_single_report_groups_findings_by_severity():
    page = html_report.to_html(make_report(60, "C", [finding(sev="critical"), finding("R007", "low")]))
    assert "Critical (1)" in page and "Low (1)" in page and "Fixed" not in page


def test_cli_writes_the_page_for_a_real_probe(tmp_path):
    out = tmp_path / "r.html"
    code = cli.main(["diagnose", "--path", os.path.join(FIXTURES, "good_modern"), "--cmd", "python3 server.py",
                     "--install", "", "--backend", "local", "--out", str(tmp_path / "r.md"), "--html", str(out)])
    assert code == 0
    page = out.read_text(encoding="utf-8")
    assert "MCP <span>Doctor</span>" in page and "NOT isolated" in page and 'data-to="9' in page
