import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXTURES = os.path.join(ROOT, "fixtures")
DATA = os.path.join(ROOT, "tests", "data")

from mcp_doctor.runner import Target, diagnose  # noqa: E402
from mcp_doctor.sandbox.local import LocalSandbox  # noqa: E402


def run_local(path, command="python3 server.py", **kw):
    """Diagnose a folder with the local backend. Returns (report, session) and leaves the session open."""
    rep, session = diagnose(LocalSandbox(), Target(command=command, path=path, install=""), keep_open=True, **kw)
    return rep, session


@pytest.fixture(scope="session")
def good(tmp_path_factory):
    rep, session = run_local(os.path.join(FIXTURES, "good_modern"))
    yield rep, session
    session.close()


@pytest.fixture(scope="session")
def broken():
    rep, session = run_local(os.path.join(FIXTURES, "broken_legacy"))
    yield rep, session
    session.close()


@pytest.fixture
def broken_copy(tmp_path):
    dst = tmp_path / "broken"
    shutil.copytree(os.path.join(FIXTURES, "broken_legacy"), dst, ignore=shutil.ignore_patterns("deleted.marker", "__pycache__"))
    return str(dst)
