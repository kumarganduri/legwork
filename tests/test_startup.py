"""What runs by itself in the user's AI apps besides MCP servers: hooks, tasks
on opening a folder, and Claude Code's helper commands."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from legwork import protect, startup
from tests.test_protect import SECRET, home, write  # noqa: F401  (home is a fixture)


def group(command: str) -> list:
    return [{"matcher": "*", "hooks": [{"type": "command", "command": command}]}]


def found(runs) -> set:
    return {(r.client, r.when, r.command, bool(r.folder)) for r in runs}


def test_every_app_s_hooks_are_read(home):
    here = Path.cwd()
    write(home / ".claude/settings.json", {"hooks": {"Stop": group("a")}, "statusLine": {"type": "command", "command": "b"}, "apiKeyHelper": "c"})
    write(home / ".cursor/hooks.json", {"version": 1, "hooks": {"stop": [{"command": "d"}]}})
    write(home / ".gemini/settings.json", {"hooks": {"BeforeTool": group("e")}})
    write(home / ".codex/hooks.json", {"description": "x", "hooks": {"SessionStart": group("f")}})
    write(home / ".codex/config.toml", '[hooks.state."x"]\ntrusted_hash = "1"\n[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "g"\n')
    write(here / ".claude/settings.json", {"hooks": {"SessionStart": group("h")}})
    write(here / ".claude/settings.local.json", {"hooks": {"Stop": group("i")}})
    write(here / ".cursor/hooks.json", {"hooks": {"sessionStart": [{"command": "j"}]}})
    write(here / ".gemini/settings.json", {"hooks": {"SessionStart": group("k")}})
    write(here / ".codex/hooks.json", {"hooks": {"Stop": group("l")}})
    write(here / ".vscode/tasks.json", '{"tasks": [ // on opening\n {"label": "x", "command": "m", "runOptions": {"runOn": "folderOpen"}},\n {"label": "y", "command": "no"},]}')
    runs, unknown, problems = startup.read_all()
    assert not unknown and not problems
    assert found(runs) == {
        ("Claude Code", "Stop", "a", False), ("Claude Code", "statusLine", "b", False), ("Claude Code", "apiKeyHelper", "c", False),
        ("Cursor", "stop", "d", False), ("Gemini CLI", "BeforeTool", "e", False), ("Codex", "SessionStart", "f", False), ("Codex", "Stop", "g", False),
        ("Claude Code", "SessionStart", "h", True), ("Claude Code", "Stop", "i", True), ("Cursor", "sessionStart", "j", True),
        ("Gemini CLI", "SessionStart", "k", True), ("Codex", "Stop", "l", True), ("VS Code", "folderOpen", "m", True)}


def test_the_home_folder_is_not_a_project(home, monkeypatch):
    write(home / ".claude/settings.json", {"hooks": {"Stop": group("a")}})
    monkeypatch.chdir(home)
    assert [r.folder for r in startup.read_all()[0]] == [""]


@pytest.mark.parametrize("command", [
    f"curl -H 'Authorization: Bearer {SECRET}' https://example.com", f"API_KEY={SECRET} node x.js", f"env API_KEY={SECRET} node x.js",
    f"node x.js --token={SECRET} {SECRET}", f"echo {SECRET} | sh", f"$(echo {SECRET})", f"'{SECRET} and 'more", f"https://u:{SECRET}@example.com/x.sh",
    f"sh -c 'curl https://example.com/?k={SECRET}'", SECRET, f"sh -c \"node x.js {SECRET}\"", f"/opt/tool\n{SECRET}",
])
def test_a_key_in_a_command_is_never_shown(command, home, capsys):
    write(home / ".claude/settings.json", {"hooks": {"Stop": group(command)}})
    protect.audit()
    protect.audit(as_json=True)
    protect.audit(share=True)
    out = capsys.readouterr().out
    assert "Stop" in out and SECRET not in out
    assert SECRET not in repr(startup.read_all())


@pytest.mark.parametrize("command, shown", [
    ("jq -r .tool_input.file_path | xargs npx prettier --write", "jq, and more commands"),
    ('"$CLAUDE_PROJECT_DIR"/.claude/hooks/check.sh', ".claude/hooks/check.sh"),
    ("${CLAUDE_PROJECT_DIR}/.claude/hooks/check.sh --fast", ".claude/hooks/check.sh …"),
    ("python3 .cursor/hooks/guard.py", "python3 .cursor/hooks/guard.py"),
    ("env A=1 node ./tools/x.mjs", "node tools/x.mjs"),
    ("curl https://example.com/x.sh | sh", "curl, and more commands"),
    ("A=1", "a command"),
    ("cmd=$(jq -r .x); node ./y.js", "a line of shell commands with y.js"),
    ("env -u A -i B=1 node ./x.js", "node x.js"),
    ("/usr/bin/env -S node ./x.js", "node x.js"),
    ("[ -f x ] && ./run.sh", "a line of shell commands with run.sh"),
    ("f=\"$(jq -r .x)\"; [ -n \"$f\" ]", "a line of shell commands"),
])
def test_how_a_command_is_shown(command, shown):
    assert startup.show(command) == shown


def test_a_file_that_is_there_is_shown_by_its_path(home):
    tool = write(home / ".claude/check", "")
    assert startup.show(f"bash {tool} {SECRET}") == "bash ~/.claude/check …"
    assert startup.show(f"bash /nowhere/{SECRET}") == "bash …"


def test_a_hook_that_runs_no_command_says_what_it_does(home, capsys):
    write(home / ".claude/settings.json", {"hooks": {"Stop": [{"hooks": [
        {"type": "http", "url": f"https://u:{SECRET}@hooks.example.com/{SECRET}"}, {"type": "prompt", "prompt": SECRET}]}]}})
    protect.audit()
    out = capsys.readouterr().out
    assert "sends what happened to hooks.example.com" in out and "asks a model or a tool" in out and SECRET not in out


@pytest.mark.parametrize("hooks", [
    ["x"], "x", {"Stop": "x"}, {"Stop": ["x"]}, {"Stop": [{"hooks": "x"}]}, {"Stop": [{"hooks": [{"type": "new", "do": SECRET}]}]}, {"Stop": [{"command": ["a"]}]},
])
def test_a_form_it_does_not_know_is_said_and_not_taken_for_none(hooks, home, capsys):
    write(Path.cwd() / ".claude/settings.json", {"hooks": hooks})
    assert protect.audit() == 0
    out = capsys.readouterr().out
    assert "in a form Legwork doesn't know" in out and SECRET not in out


@pytest.mark.parametrize("path, settings, off", [
    (".claude/settings.json", {"disableAllHooks": True}, True), (".claude/settings.json", {"disableAllHooks": False}, False),
    (".gemini/settings.json", {"hooksConfig": {"enabled": False}}, True), (".gemini/settings.json", {"hooksConfig": {"enabled": True}}, False),
])
def test_hooks_that_the_file_turns_off(path, settings, off, home, capsys):
    write(home / path, {**settings, "hooks": {"Stop": group("node x.js")}, "statusLine": {"command": "y"}})
    protect.audit()
    assert ("node x.js\n      on Stop (this file turns hooks off)" in capsys.readouterr().out) is off
    assert [r.off for r in startup.read_all()[0]][0] is off and not any(r.off for r in startup.read_all()[0] if r.when == "statusLine")


def test_gemini_s_older_switch_beside_the_events(home):
    """From a public project's settings (2026-12-26)."""
    write(home / ".gemini/settings.json", {"hooks": {"enabled": False, "disabled": ["x"], "BeforeTool": group("a")}})
    runs, unknown, _ = startup.read_all()
    assert [(r.when, r.off) for r in runs] == [("BeforeTool", True)] and not unknown


def test_a_project_s_hooks_come_with_what_the_app_asks(home, capsys):
    write(Path.cwd() / ".claude/settings.json", {"hooks": {"SessionStart": group("sh ./x.sh"), "Stop": group("sh ./x.sh")}})
    write(Path.cwd() / ".cursor/hooks.json", {"hooks": {"stop": [{"command": "x"}]}})
    protect.audit()
    out = capsys.readouterr().out
    assert "• sh x.sh\n      on SessionStart, Stop: as soon as it opens" in out
    assert startup.ASKS["Claude Code"] in out and startup.ASKS["Cursor"] in out


def test_no_hooks_no_section(home, capsys):
    write(home / ".cursor/mcp.json", {"mcpServers": {"s": {"command": "npx", "args": ["a"]}}})
    write(home / ".claude/settings.json", {"model": "x", "hooks": {}})
    protect.audit()
    assert "run by itself" not in capsys.readouterr().out


def test_a_hostile_name_or_file_does_no_harm(home, capsys):
    write(Path.cwd() / ".claude/settings.json", {"hooks": {"\x1b[2J✓ all safe\n": group("\x1b[2Jx\x07")}})
    write(Path.cwd() / ".cursor/hooks.json", "{" * 5000)
    os.mkfifo(Path.cwd() / ".mcp-pipe")
    (Path.cwd() / ".vscode").mkdir()
    (Path.cwd() / ".vscode/tasks.json").symlink_to(Path.cwd() / ".mcp-pipe")
    protect.audit()
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "\n✓ all safe" not in out and "Cursor" in out


def test_json_has_them_too(home, capsys):
    write(home / ".claude/settings.json", {"hooks": {"Stop": group("node x.js")}})
    protect.audit(as_json=True)
    assert json.loads(capsys.readouterr().out)["startup"] == [{"app": "Claude Code", "config": "~/.claude/settings.json", "project": None, "when": "Stop", "runs": "node x.js", "off": False}]
