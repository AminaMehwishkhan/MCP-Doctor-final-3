"""The sandbox image may not have git. Patch and file listing must not depend on it (found in the first live run)."""
import os
import stat

import pytest

from mcp_doctor.runner import Target, Session
from mcp_doctor.sandbox.local import LocalSandbox


@pytest.fixture
def no_git(tmp_path, monkeypatch):
    stub = tmp_path / "bin"
    stub.mkdir()
    g = stub / "git"
    g.write_text("#!/bin/sh\necho 'git: command not found' >&2\nexit 127\n")
    g.chmod(g.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{stub}{os.pathsep}{os.environ['PATH']}")


def make_session(src):
    sb = LocalSandbox()
    sb.start()
    s = Session(sb, Target(command="python3 server.py", path=str(src), install="true"))
    s.prepare()
    return s


def project(tmp_path):
    src = tmp_path / "proj"
    (src / "sub").mkdir(parents=True)
    (src / "node_modules" / "x").mkdir(parents=True)
    (src / "node_modules" / "x" / "i.js").write_text("ignored")
    (src / "server.py").write_text("print('a')\nx = 1\n")
    (src / "sub" / "util.py").write_text("y = 2")  # no trailing newline on purpose
    return src


def test_patch_shows_edits_and_new_files_without_git(tmp_path, no_git):
    s = make_session(project(tmp_path))
    try:
        s.write_src("server.py", "print('a', file=sys.stderr)\nx = 1\n")
        s.write_src("sub/util.py", "y = 3")
        s.write_src("new_file.py", "z = 4\n")
        patch = s.patch()
    finally:
        s.close()
    assert "--- a/server.py" in patch and "+++ b/server.py" in patch
    assert "+print('a', file=sys.stderr)" in patch
    assert "--- /dev/null" in patch and "+++ b/new_file.py" in patch and "+z = 4" in patch
    assert "+y = 3" in patch and "No newline at end of file" in patch
    assert "node_modules" not in patch


def test_unchanged_project_gives_an_empty_patch(tmp_path, no_git):
    s = make_session(project(tmp_path))
    try:
        assert s.patch() == ""
    finally:
        s.close()


def test_install_side_effects_are_not_part_of_the_patch(tmp_path, no_git):
    src = project(tmp_path)
    sb = LocalSandbox()
    sb.start()
    s = Session(sb, Target(command="python3 server.py", path=str(src), install="echo built > generated.txt"))
    try:
        s.prepare()
        assert s.patch() == ""
    finally:
        s.close()


def test_list_src_skips_dependencies_and_works_without_git(tmp_path, no_git):
    s = make_session(project(tmp_path))
    try:
        assert s.list_src() == ["server.py", "sub/util.py"]
    finally:
        s.close()


def test_patch_applies_with_the_standard_patch_tool(tmp_path, no_git):
    import subprocess
    src = project(tmp_path)
    s = make_session(src)
    try:
        s.write_src("server.py", "print('changed')\nx = 1\n")
        patch = s.patch()
    finally:
        s.close()
    (tmp_path / "fix.patch").write_text(patch)
    r = subprocess.run(["patch", "-p1", "-i", str(tmp_path / "fix.patch")], cwd=src, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (src / "server.py").read_text() == "print('changed')\nx = 1\n"
