"""The Sandcovery adapter, driven through the REAL sandcovery SDK with a fake network underneath.

This proves our calls become the right HTTP requests (URL, Bearer auth, body) and that we parse the SDK's answers.
It cannot prove the live service behaves the same. That needs a real key.
"""
import os

import httpx2
import pytest

from fakes import SANDBOX_ID, FakeSandcoveryTransport, HostBackedSandcoveryTransport
from conftest import FIXTURES
from mcp_doctor.fixer import RuleBasedFixer
from mcp_doctor.runner import Target, diagnose, fix_and_verify
from mcp_doctor.sandbox.sandcovery import SandcoverySandbox


def reqs(tr, method=None, suffix=None):
    return [r for r in tr.requests if (not method or r["method"] == method) and (not suffix or r["path"].endswith(suffix))]


def test_start_creates_one_sandbox_with_ttl_and_cheapest_slug_and_bearer_auth():
    tr = FakeSandcoveryTransport()
    sb = SandcoverySandbox(api_key="ak_test123", transport=tr, ttl_seconds=900)
    sb.start()
    create = reqs(tr, "POST", "/api/v1/sandboxes")[0]
    assert create["json"] == {"slug": "sandcovery/2x4:cheapest", "ttl_seconds": 900}
    assert create["auth"] == "Bearer ak_test123"
    assert sb.id == SANDBOX_ID
    assert sb.workdir.endswith("/mcp-doctor")


def test_it_never_sends_a_provider_key_so_sponsored_hours_apply():
    tr = FakeSandcoveryTransport()
    SandcoverySandbox(api_key="ak_test123", transport=tr).start()
    body = reqs(tr, "POST", "/api/v1/sandboxes")[0]["json"]
    assert "provider" not in body and "snapshot_id" not in body and "env" not in body


def test_exec_passes_cwd_env_and_timeout():
    tr = FakeSandcoveryTransport()
    sb = SandcoverySandbox(api_key="ak_test123", transport=tr)
    sb.start()
    r = sb.exec("echo hi", timeout=42, cwd="/work", env={"A": "1"})
    last = reqs(tr, "POST", "/exec")[-1]["json"]
    assert last == {"command": "echo hi", "cwd": "/work", "env": {"A": "1"}, "timeout_seconds": 42}
    assert r.exit_code == 0 and r.ok


def test_write_and_read_file_use_the_files_endpoint_with_the_path():
    tr = HostBackedSandcoveryTransport()
    sb = SandcoverySandbox(api_key="ak_test123", transport=tr)
    sb.start()
    target = sb.path("a", "x.txt")
    sb.write_file(target, "héllo")
    assert sb.read_file(target).decode("utf-8") == "héllo"
    assert reqs(tr, "PUT", "/files/content")[-1]["query"]["path"] == target


def test_destroy_is_called_and_the_sandbox_is_gone_even_when_the_run_fails():
    tr = FakeSandcoveryTransport(exec_exit=1)  # python3 lookup fails -> DoctorError
    sb = SandcoverySandbox(api_key="ak_test123", transport=tr)
    from mcp_doctor.runner import DoctorError
    with pytest.raises(DoctorError):
        diagnose(sb, Target(command="python3 server.py", path=os.path.join(FIXTURES, "good_modern"), install=""))
    assert reqs(tr, "DELETE"), "the sandbox must be destroyed even when diagnosis fails"
    assert sb.id is None


def test_destroy_failure_is_swallowed_so_the_real_error_survives():
    class Boom:
        class sandboxes:
            @staticmethod
            def destroy(_):
                raise RuntimeError("network down")
    sb = SandcoverySandbox(client=Boom())
    sb.id = "x"
    sb.destroy()  # must not raise
    assert sb.id is None


def test_missing_api_key_gives_a_clear_message(monkeypatch):
    monkeypatch.delenv("SANDCOVERY_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SANDCOVERY_API_KEY"):
        SandcoverySandbox().start()


def test_upload_dir_skips_git_and_node_modules(tmp_path):
    src = tmp_path / "proj"
    (src / "node_modules" / "big").mkdir(parents=True)
    (src / "node_modules" / "big" / "x.js").write_text("x")
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("c")
    (src / ".env").write_text("SECRET=1")
    (src / "server.py").write_text("print('hi')")
    tr = HostBackedSandcoveryTransport()
    sb = SandcoverySandbox(api_key="ak_test123", transport=tr)
    sb.start()
    dest = sb.path("src")
    sb.upload_dir(str(src), dest)
    assert os.path.exists(os.path.join(dest, "server.py"))
    assert not os.path.exists(os.path.join(dest, "node_modules"))
    assert not os.path.exists(os.path.join(dest, ".git"))
    assert not os.path.exists(os.path.join(dest, ".env")), "secrets files must not be uploaded"


def test_full_diagnosis_through_the_real_sdk_matches_the_local_run():
    tr = HostBackedSandcoveryTransport()
    rep = diagnose(SandcoverySandbox(api_key="ak_test123", transport=tr),
                   Target(command="python3 server.py", path=os.path.join(FIXTURES, "good_modern"), install=""))
    assert rep["backend"] == "sandcovery"
    assert rep["score"] >= 95 and rep["spec_2026_ready"]
    assert len(reqs(tr, "POST", "/api/v1/sandboxes")) == 1
    assert len(reqs(tr, "DELETE")) == 1


def test_full_fix_and_verify_through_the_real_sdk(broken_copy):
    tr = HostBackedSandcoveryTransport()
    res = fix_and_verify(SandcoverySandbox(api_key="ak_test123", transport=tr),
                         Target(command="python3 server.py", path=broken_copy, install=""), RuleBasedFixer())
    assert res["after"]["score"] > res["before"]["score"]
    assert "R002" in {f["rule"] for f in res["before"]["findings"]}
    assert "R002" not in {f["rule"] for f in res["after"]["findings"]}
    assert "file=sys.stderr" in res["patch"]
    assert len(reqs(tr, "POST", "/api/v1/sandboxes")) == 1, "one sandbox must serve diagnose, fix and verify"
    assert len(reqs(tr, "DELETE")) == 1


# ---- a rejected key must be a short message, never a traceback ----------------------------------------------------
class _Rejecting(httpx2.BaseTransport):
    def handle_request(self, request):
        return httpx2.Response(401, json={"error": "unauthorized"})


def test_a_rejected_api_key_becomes_a_short_error_with_a_hint():
    sb = SandcoverySandbox(api_key="ak_not_real", transport=_Rejecting())
    with pytest.raises(RuntimeError) as err:
        sb.start()
    msg = str(err.value)
    assert msg.startswith("Sandcovery error:") and "SANDCOVERY_API_KEY" in msg and "ak_not_real" not in msg


def test_cli_prints_error_not_a_traceback_when_the_key_is_rejected(monkeypatch, capsys):
    import mcp_doctor.sandbox.sandcovery as sc
    orig = sc.SandcoverySandbox.__init__

    def init(self, *a, **k):
        orig(self, *a, **{**k, "api_key": "ak_not_real", "transport": _Rejecting()})

    monkeypatch.setattr(sc.SandcoverySandbox, "__init__", init)
    from mcp_doctor import cli
    code = cli.main(["diagnose", "--path", os.path.join(os.path.dirname(__file__), "..", "fixtures", "good_modern"),
                     "--cmd", "python3 server.py", "--install", "true", "--backend", "sandcovery"])
    err = capsys.readouterr().err
    assert code == 2 and err.startswith("error: Sandcovery error:") and "Traceback" not in err
