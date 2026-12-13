"""Safety nets around the model fixer (added after a real Gemini run produced a file that did not compile)."""
import json
import os

import pytest

from conftest import DATA
from mcp_doctor.fixer import LLM, LLMFixer, _syntax_problem
from mcp_doctor.runner import Session, Target, fix_and_verify
from mcp_doctor.sandbox.local import LocalSandbox


class SeqLLM(LLM):
    """Returns its replies one after another and remembers every prompt."""
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def complete(self, prompt):
        self.prompts.append(prompt)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def edit(content, path="server.py"):
    return json.dumps({"edits": [{"path": path, "content": content}]})


def good_text():
    with open(os.path.join(DATA, "fixed_weather_server.py"), encoding="utf-8") as fh:
        return fh.read()


# The exact kind of damage seen in the real run: a stray token and a missing bracket.
CORRUPT = good_text().replace('(params or {}).get("name"), (params or {}).get("arguments")',
                              'params["nameಗದ", (params or {}).get("arguments")')


def test_the_corrupt_sample_really_does_not_compile():
    assert CORRUPT != good_text()
    assert _syntax_problem("server.py", CORRUPT).startswith("SyntaxError")


def test_syntax_check_only_applies_to_python_and_accepts_good_code():
    assert _syntax_problem("server.py", good_text()) is None
    assert _syntax_problem("index.js", "this is not ( valid") is None
    assert "line 1" in _syntax_problem("a.py", "print(")


def test_a_file_that_does_not_compile_is_rejected_and_the_model_is_asked_again(broken_copy):
    llm = SeqLLM(edit(CORRUPT), edit(good_text()))
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install="true"), LLMFixer(llm), rounds=1)
    assert len(llm.prompts) == 2
    assert "REJECTED" in llm.prompts[1] and "SyntaxError" in llm.prompts[1]
    assert any(a.startswith("rejected the model's edit to server.py") for a in res["actions"])
    assert "model rewrote server.py (after one correction)" in res["actions"]
    assert res["after"]["score"] >= 95


def test_two_bad_answers_change_nothing(broken_copy):
    llm = SeqLLM(edit(CORRUPT))
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install="true"), LLMFixer(llm), rounds=1)
    assert len(llm.prompts) == 2
    assert res["patch"] == ""
    assert not any(a.startswith("model rewrote") for a in res["actions"])
    assert res["after"]["score"] == res["before"]["score"]


def test_a_fix_that_lowers_the_score_is_reverted(broken_copy):
    ruins = "import sys\nsys.exit(1)\n"  # compiles, but the server never answers
    res = fix_and_verify(LocalSandbox(), Target(command="python3 server.py", path=broken_copy, install="true"),
                         LLMFixer(SeqLLM(edit(ruins))), rounds=2)
    assert any(a.startswith("reverted server.py: it lowered the score") for a in res["actions"])
    assert res["patch"] == "", "the broken server must be put back exactly as it was"
    assert res["after"]["score"] == res["before"]["score"]
    assert res["delta"]["delta"] == 0


# ---- revert unit tests (no probe needed) --------------------------------------------------------------------
def session_for(tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n")
    sb = LocalSandbox()
    sb.start()
    s = Session(sb, Target(command="python3 a.py", path=str(src), install="true"))
    s.prepare()
    return s


def test_revert_restores_changed_files_and_removes_new_ones(tmp_path):
    s = session_for(tmp_path)
    try:
        s.begin_round()
        s.write_src("a.py", "x = 2\n")
        s.write_src("b.py", "y = 1\n")
        s.write_src("a.py", "x = 3\n")  # a second write must not lose the true original
        assert s.revert_round() == ["a.py", "b.py"]
        assert s.read_src("a.py") == "x = 1\n"
        assert "b.py" not in s.list_src()
        assert s.patch() == ""
    finally:
        s.close()


def test_bad_paths_are_refused_before_anything_is_recorded_or_written(tmp_path):
    from mcp_doctor.runner import DoctorError
    s = session_for(tmp_path)
    try:
        s.begin_round()
        with pytest.raises(DoctorError):
            s.write_src("../escape.py", "x")
        assert s.round_originals == {}
    finally:
        s.close()
