"""`legwork back` on made-up records, in the form in which Claude Code writes them."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

import pytest

from legwork import back


class Record:
    def __init__(self, root, folder, name="a") -> None:
        self.folder, self.n, self.at = str(folder), 0, time.time() - 3600
        self.file = root / "projects" / re.sub(r"[^A-Za-z0-9]", "-", self.folder) / f"{name}.jsonl"
        self.file.parent.mkdir(parents=True, exist_ok=True)

    def add(self, kind, content, **more) -> None:
        self.n += 1
        self.at += 1
        one = {"type": kind, "uuid": f"{self.file.stem}{self.n}", "cwd": self.folder, "timestamp": datetime.fromtimestamp(self.at, timezone.utc).isoformat().replace("+00:00", "Z"), "message": {"content": content}, **more}
        with self.file.open("a") as file:
            file.write(json.dumps(one, separators=(",", ":")) + "\n")

    def you(self, text, **more) -> None:
        self.add("user", text, **more)

    def ai(self, text) -> None:
        self.add("assistant", [{"type": "text", "text": text}])

    def ran(self, command, out="", **more) -> None:
        self.add("assistant", [{"type": "tool_use", "id": f"t{self.n}", "name": "Bash", "input": {"command": command}}])
        self.add("user", [{"type": "tool_result", "tool_use_id": f"t{self.n - 1}", "content": out}], toolUseResult={"stdout": out, "stderr": "", **more})


@pytest.fixture
def record(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    folder = tmp_path / "my project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return Record(tmp_path / "claude", folder)


def test_what_waits_and_what_was_done(record, capsys):
    record.you("an older thing")
    record.ran("git commit -m x", "[main 1111111] old one\n")
    record.you("fix the login")
    record.ran("python fix.py", bashEditDiff={"files": [{"filePath": "/p/login.py", "hunks": [{"lines": [" a", "+b", "+c", "-d"]}]}]})
    record.ran("uv run pytest -q", "3 failed, 40 passed in 2s")
    record.ran("uv run pytest -q", "43 passed in 2s")
    record.ran("git commit -qam x && git log --oneline -1", "abc1234 fix: the login\n")
    record.ran("git push origin fix", "To github.com:me/p\n * [new branch]      fix -> fix\n")
    record.ran("gh pr create --fill", "https://github.com/me/p/pull/7\n")
    record.ai("It works.\n\n**Shall I merge [it](https://x.y/z?q=1)?**")
    assert back.back() == 0
    said = capsys.readouterr().out
    for wanted in ("WAITS FOR YOU", "? Shall I merge it?", "You said: fix the login", "1 changed, +2 -1: login.py", "✓ 43 passed", "abc1234 fix: the login", "Pushed:   fix", "pull/7"):
        assert wanted in said, said
    assert "old one" not in said
    assert back.back(since="1d") == 0 and "old one" in capsys.readouterr().out


@pytest.mark.parametrize("words, asks", [
    ("Done.", ""), ("Is it good? I think so.\n\nIt is.\n\nAll done.", ""), ("Which one do you want: v1.2 or the new one?", "Which one do you want: v1.2 or the new one?"),
    ("Shall I push it?\n\nIt takes a minute.", "Shall I push it?"), ("See `a?b` in the file.", ""), ('It asked "why?" and I fixed it.', ""), ("x = a ? b : c", ""), ('Do you mean "all of them?"', 'Do you mean "all of them?'),
    ("See https://x.y/?a=b for it.", ""),
])
def test_a_question_at_the_end_is_one(words, asks):
    assert back.question(words) == asks


def test_what_a_machine_wrote_is_not_you(record, capsys):
    record.you("build it")
    for text in ("<task-notification>x</task-notification>", "Tool loaded.", "<system-reminder>a</system-reminder>", "This session is being continued from"):
        record.you(text)
    record.you("a rule", isMeta=True)
    record.you("a helper's task", isSidechain=True)
    record.ai("Built.")
    back.back()
    said = capsys.readouterr().out
    assert "You said: build it" in said and "done, and asks nothing" in said


def test_one_that_stopped_in_the_middle_is_named_and_one_at_work_is_not(record, capsys):
    record.you("build it")
    record.add("assistant", [{"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "sleep 9"}}])
    back.back()
    assert "STOPPED IN THE MIDDLE" in capsys.readouterr().out
    record.at = time.time() - 5
    record.add("assistant", [{"type": "tool_use", "id": "y", "name": "Bash", "input": {"command": "sleep 9"}}])
    back.back()
    assert "still at work" in capsys.readouterr().out


def test_what_waits_comes_first_over_all_folders(record, tmp_path, capsys):
    record.at += 1000
    record.you("one")
    record.ai("Done.")
    other = Record(tmp_path / "claude", tmp_path / "other", "b")
    other.you("two")
    other.ai("May I?")
    back.back(everywhere=True)
    said = capsys.readouterr().out
    assert said.index("May I?") < said.index("You said: one")
    back.back()
    assert "May I?" not in capsys.readouterr().out


def test_no_key_and_no_command_for_the_terminal_is_shown(record, capsys):
    record.you("use sk-ant-" + "api03-" + "Ab1" * 20 + " \x1b[31m now")
    record.ai("Done.")
    back.back()
    said = capsys.readouterr().out
    assert "(a key)" in said and "Ab1Ab1" not in said and "\x1b" not in said


def test_odd_lines_and_no_record_at_all(record, capsys):
    record.you("x")
    with record.file.open("a") as file:
        file.write('{"type":"user"\n{"type":"user","message":7}\n[]\n{"type":"assistant","message":{"content":[7,{"type":"tool_use"}]},"timestamp":"2026-01-01T00:00:00Z"}\n')
    record.add("user", [{"type": "tool_result"}], toolUseResult={"filePath": "/a", "structuredPatch": ["x"], "bashEditDiff": {"files": [3]}})
    assert back.back() == 0
    record.file.unlink()
    assert back.back() == 0 and "no record" in capsys.readouterr().out
    assert back.back(since="soon") == 2


@pytest.mark.parametrize("command, out, shown, not_shown", [
    ("pytest -q", "43 passed, 2 errors in 1s", "✗ 2 failed, 43 passed", "✓"), ("cd app && uv run pytest -q | tail -3", "===== 7 passed, 1 skipped in 0.31s =====", "✓ 7 passed", "✗"),
    ("npx jest", "Test Suites: 1 failed, 2 passed, 3 total\nTests:       1 failed, 9 passed, 10 total", "✗ 1 failed, 9 passed", "11 passed"), ("cargo test", "test result: ok. 5 passed; 0 failed; 0 ignored", "✓ 5 passed", "✗"),
    ("cat tests/README.md", "99 passed in 1s", "You said", "Tests:"), ("pytest -q", "A good run says 99 passed", "You said", "Tests:"),
    ("cat docs/git-guide.md", "[main abc1234] All reviewed and approved", "You said", "Commits:"), ("git commit --help; git log --oneline", "abc1234 Another's commit", "You said", "Commits:"),
    ("git -C /p commit -m x && cat a", "[main abc1234] mine\n[main abc9999] not mine", "abc1234 mine", "abc9999"),
    ("git push --dry-run", "To x\n   abc1234..abc1235  main -> main", "You said", "Pushed:"), ("git fetch; git push", "From x\n   abc1234..abc1235  feature-long-name -> origin/feature-long-name", "You said", "Pushed:"),
    ("test -f old.log && tail -1 old.log", "120 passed in 3s", "You said", "Tests:"), ("grep -A1 '; git commit' build.log", "[main abc1234] from a log", "You said", "Commits:"),
    ("cat > x.sh <<'E'\ngit commit -m x\npytest\nE\ncat notes", "[main abc1234] from a file\n9 passed in 1s", "You said", "Commits:"),
    ("gh pr create --fill || true", "a pull request for branch x already exists:\nhttps://github.com/x/y/pull/1", "You said", "Opened:"), ("yarn test", "Tests:       9 passed, 9 total", "✓ 9 passed", "✗"),
    ("gh pr create", "a pull request already exists: https://github.com/x/y/pull/1", "You said", "Opened:"),
])
def test_only_what_was_really_run_is_told(command, out, shown, not_shown, record, capsys):
    """A stranger's file can hold the words of any program (the third review)."""
    record.you("do it")
    record.ran(command, out)
    record.ai("Done.")
    back.back()
    said = capsys.readouterr().out
    assert shown in said and not_shown not in said, said


def test_a_run_that_breaks_takes_the_place_of_one_that_passed(record, capsys):
    record.you("do it")
    record.ran("pytest -q", "43 passed in 1s")
    record.ran("pytest -q", "ERROR tests/test_a.py\n1 error in 0.1s")
    record.ai("Done.")
    back.back()
    assert "43" not in capsys.readouterr().out


def test_a_run_whose_count_is_not_seen_is_no_old_one(record, capsys):
    record.you("do it")
    record.ran("pytest -q", "43 passed in 1s")
    record.ran("pytest -q > log; echo", "")
    record.ai("Done.")
    back.back()
    assert "43" not in capsys.readouterr().out


def test_no_record_ends_the_list_or_takes_long(record, capsys):
    record.you("\ud800 hi")
    for odd in ({"filePath": "a", "structuredPatch": [{"lines": 5}]}, {"bashEditDiff": {"files": None}}, {"filePath": "a", "structuredPatch": [{"lines": None}]}):
        record.add("user", [{"type": "tool_result", "tool_use_id": ["z"]}], toolUseResult=odd)
    record.you("<system-reminder " * 40_000)
    record.ai("a." * 40_000 + " x")
    record.ai("The password is hunter2 and AKIA" + "ABCDEFGH12345678, ok?")
    began = time.process_time()
    assert back.back() == 0 and time.process_time() - began < 2
    said = capsys.readouterr().out
    assert "WAITS" in said and "hunter2" not in said and "AKIA" not in said
