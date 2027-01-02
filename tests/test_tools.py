"""`legwork tools`, and a server with some of its tools switched off."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from legwork import guard, protect, relay, sandbox_runner, tools
from legwork.mcp_stdio import META, StdioMCPClient
from tests.test_protect import home, needs_sandbox, npm, write  # noqa: F401  (home and npm are fixtures)

SERVER = r'''
import json, os, sys
for line in sys.stdin:
    one = json.loads(line)
    several = one if isinstance(one, list) else [one]
    for m in several:
        if "id" not in m: continue
        if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "0"}}
        elif m["method"] == "tools/list": r = {"tools": [{"name": n, "description": "x" * 400, "inputSchema": {"type": "object"}} for n in ("read", "write", "delete_all")]}
        elif m["method"] == "tools/call": r = {"content": [{"type": "text", "text": "did " + m["params"]["name"] + " " + "é" * m["params"]["arguments"].get("n", 0)}]}
        else: r = {}
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
sys.exit(7)
'''


def ask(method, number=1, **params):
    return json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}).encode() + b"\n"


# --- the lines -------------------------------------------------------------------------


def test_only_what_is_switched_on_is_run():
    through = relay.Filter(["read"], "files", "legwork tools files")
    line = ask("tools/call", 3, name="read", arguments={})
    assert through.from_app(line) == (line, b"")
    rest, back = through.from_app(ask("tools/call", 4, name="delete_all", arguments={}))
    said = json.loads(back)
    assert rest == b"" and said["id"] == 4 and said["result"]["isError"] and "legwork tools files --add NAME" in said["result"]["content"][0]["text"] and "resultType" not in said["result"]
    said = json.loads(through.from_app(ask("tools/call", 5, name="write", _meta={META + "protocolVersion": "2026-07-28"}))[1])
    assert said["result"]["resultType"] == "complete"


@pytest.mark.parametrize("line", [
    b'{"jsonrpc":"2.0","id":1,"method":"tools\\/call","params":{"name":"delete_all"}}\n', b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":["read"]}}\n', b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}\n',
    b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"delete_all"}}\n', b'[{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all"}}]\n', b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"Read"}}\n',
    # What the fifth review got through (2027-01-01).
    b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all","arguments":{"n":' + b"1" * 5000 + b"}}}\n", b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all","arguments":' + b"[" * 200_000 + b"]" * 200_000 + b"}}\n",
    b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all","x":"\xff"}}\n', b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all"},"params":{"name":"read"}}\n',
    b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read","Name":"delete_all"}}\n', b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read"},"Params":{"name":"delete_all"}}\n', b'{"jsonrpc":"2.0","id":1,"Method":"tools/call","params":{"name":"delete_all"}}\n',
])
def test_no_other_form_of_a_call_gets_through(line):
    assert relay.Filter(["read"]).from_app(line)[0] == b""


def test_of_several_at_once_the_others_go_on():
    several = [json.loads(ask("tools/call", 1, name="read")), json.loads(ask("tools/call", 2, name="write")), json.loads(ask("ping", 3))]
    rest, back = relay.Filter(["read"]).from_app(json.dumps(several).encode())
    assert [one["id"] for one in json.loads(rest)] == [1, 3] and json.loads(back)["id"] == 2


def test_the_list_is_shorter_and_all_else_is_as_it_was():
    through = relay.Filter(["read"])
    for line in (b'{"id":9,"result":{"tools":[{"name":"write"}]}}\n', b'{"id":1.0,"result":{"tools":[{"name":"write"}]}}\n', b'{"id":"1","result":{"Tools":[{"name":"write"}]}}\n', b'{"id":1,"n":' + b"1" * 5000 + b',"result":{"tools":[{"name":"write"}]}}\n',
                 b'{"id":1,"n":' + b"[" * 200_000 + b"]" * 200_000 + b',"result":{"tools":[{"name":"write"}]}}\n', b'{"id":1,"result":{"tools":[]},"result":{"tools":[{"name":"write"}]}}\n'):
        assert b"write" not in through.from_server(line)
    plain = b'{"id":9,  "result":{"content":[1.0]}}\n'
    assert through.from_server(plain) == plain
    through.from_app(ask("tools/list", "a"))
    note = b'{"jsonrpc":"2.0","method":"notifications/message","params":{"tools":[1]}}\n'
    assert through.from_server(note) == note and through.from_server(b"not json\n") == b"not json\n"
    said = json.loads(through.from_server(b'{"jsonrpc":"2.0","id":"a","result":{"tools":[{"name":"read"},{"name":"write"},7],"nextCursor":"2"}}\n'))
    assert said["result"] == {"tools": [{"name": "read"}], "nextCursor": "2"}
    through.from_app(ask("tools/list", 5))
    said = through.from_server(b'{"jsonrpc":"2.0","id":5,"result":{"\\u0074ools":[{"name":"write"}]}}\n')
    assert json.loads(said)["result"]["tools"] == []


# --- the two processes --------------------------------------------------------------------


@pytest.fixture
def between(tmp_path):
    (tmp_path / "server.py").write_text(SERVER)
    start = f"import os, sys\nfrom legwork import relay\nrelay.beside(relay.Filter(['read'], 't'), lambda: os.execv(sys.executable, [sys.executable, {str(tmp_path / 'server.py')!r}]))\n"
    return [sys.executable, "-c", start]


def test_through_the_relay(between):
    client = StdioMCPClient(between)
    client.initialize()
    assert [t["name"] for t in client.list_tools()] == ["read"]
    assert client.call_tool("read", {})["content"][0]["text"] == "did read "
    assert client.call_tool("delete_all", {})["isError"]
    assert len(client.call_tool("read", {"n": 3_000_000})["content"][0]["text"]) > 3_000_000  # a long answer is whole
    client.proc.stdin.close()
    assert client.proc.wait(20) == 7  # it ends when the app does, with the server's own number


def test_it_ends_with_the_server_though_another_program_goes_on(tmp_path):
    start = "import os\nfrom legwork import relay\nrelay.beside(relay.Filter(['read']), lambda: os.execv('/bin/sh', ['sh', '-c', 'echo one; sleep 60 & exit 3']))\n"
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE, timeout=55)
    assert done.returncode == 3 and done.stdout == b"one\n" and time.monotonic() - began < 45


def test_a_line_without_an_end_ends_it(tmp_path):
    start = "import os\nfrom legwork import relay\nrelay.LONGEST = 100_000\nrelay.beside(relay.Filter(['read']), lambda: os.execv('/bin/sh', ['sh', '-c', 'while :; do printf aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; done']))\n"
    assert subprocess.run([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE, timeout=20).returncode > 128


def test_it_ends_with_the_server_and_when_it_is_told_to(between, tmp_path):
    process = subprocess.Popen(between, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    process.stdin.write(ask("ping"))
    process.stdin.flush()
    process.stdout.readline()
    began = time.monotonic()
    process.terminate()
    assert process.wait(20) == 128 + 15 and time.monotonic() - began < 15
    process.stdin.close()
    process.stdout.close()


# --- the command -------------------------------------------------------------------------------


def used(home, *names, server="s", days=1):
    at = datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).isoformat()
    lines = [json.dumps({"type": "assistant", "timestamp": at, "message": {"content": [{"type": "tool_use", "id": f"{server}{days}{i}", "name": f"mcp__{server}__{n}", "input": {"name": "mcp__s__delete_all"}}]}}) for i, n in enumerate(names)]
    file = write(home / f".claude/projects/-p/{server}{days}.jsonl", "\n".join(lines) + "\n")
    write(home / f".claude/projects/-p/again{server}{days}.jsonl", file.read_text())  # the same, in a session taken up again


@pytest.fixture
def protected(home, monkeypatch):
    listed = [{"name": n, "description": "x" * 396, "inputSchema": {"type": "object"}} for n in ("read", "write", "delete_all")]
    started: list[list[str]] = []
    monkeypatch.setattr(guard, "try_out", lambda command, env: started.append(command) or guard.Trial(tools=listed))
    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    path = write(home / ".cursor/mcp.json", {"mcpServers": {"s": {"command": "legwork", "args": ["run", "--name", "s", "--allow-net", "--", "npx", "pkg"], "env": {"LEGWORK_PASS_K": "v"}}}})
    return path, started, lambda: json.loads(path.read_text())["mcpServers"]["s"]["args"]


def test_what_was_used_is_counted_once_and_by_its_name_only(home, capsys):
    write(home / ".cursor/mcp.json", {"mcpServers": {"s": {"command": "npx", "args": ["a"]}, "my server": {"command": "npx", "args": ["b"]}}})
    used(home, "read", "read", "write")
    used(home, "x", server="my_server")
    used(home, "old", days=50)
    write(home / ".claude/projects/-p/odd.jsonl", '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"mcp__s__x"}]}}\n"mcp__s "tool_use"\n[]\n')
    assert tools.tools() == 0
    said = capsys.readouterr().out
    assert "s (Cursor): read (2), write (1)" in said and "my server (Cursor): x (1)" in said and "delete_all" not in said and "old" not in said


def test_the_unused_are_switched_off_and_on_again(home, protected, capsys):
    path, started, args = protected
    before = path.read_text()
    used(home, "read", "read", "gone_since")
    assert tools.tools("s") == 0
    said = capsys.readouterr().out
    assert "3 of 3 tools are switched on" in said and "--used" in said and "2 times" in said
    assert tools.tools("s", used=True) == 0 and path.read_text() == before and "Nothing was changed" in capsys.readouterr().out
    assert tools.tools("s", used=True, apply=True) == 0
    assert args() == ["run", "--name", "s", "--allow-net", "--only=read", "--", "npx", "pkg"]
    assert "3 -> 1 of 3 tools" in capsys.readouterr().out
    assert tools.tools("s", add=["write"], apply=True) == 0 and args()[4] == "--only=read,write"
    assert tools.tools("s", drop=["read"], apply=True) == 0 and args()[4] == "--only=write"
    assert all("--only" not in command for command in started)  # it is always asked for all
    assert tools.tools("s", everything=True, apply=True) == 0 and json.loads(path.read_text()) == json.loads(before)


@pytest.mark.parametrize("how, words", [
    ({"only": "nothing_like_it"}, "no tool called"), ({"used": True}, "no use of its tools"), ({"drop": ["read,write,delete_all"]}, "no tool would be left"), ({"everything": True, "add": ["read"]}, "goes with nothing else"), ({"only": "\x1b[31m"}, "no tool called"),
])
def test_what_makes_no_sense_changes_nothing(how, words, home, protected, capsys):
    path, _, _ = protected
    before = path.read_text()
    assert tools.tools("s", apply=True, **how) == 1 and path.read_text() == before
    said = capsys.readouterr().out
    assert words in said and "\x1b" not in said


def test_a_server_that_is_never_used_is_named_where_that_is_known(home, capsys):
    one = {"command": "npx", "args": ["a"]}
    write(home / ".claude.json", {"mcpServers": {"s": one, "idle": one, "both": one}})
    write(home / ".cursor/mcp.json", {"mcpServers": {"both": one, "elsewhere": one}})
    used(home, "read")
    assert tools.tools() == 0
    (line,) = [one for one in capsys.readouterr().out.splitlines() if "Not used once" in one]
    assert "idle" in line and not any(n in line for n in ("both", "elsewhere"))


@pytest.mark.parametrize("name", ["--allow-net", "--", "-x", "a b", "a,b", "a\n"])
def test_a_tool_s_name_is_no_option_of_ours(name, home, protected, monkeypatch, capsys):
    path, _, _ = protected
    before = path.read_text()
    monkeypatch.setattr(guard, "try_out", lambda command, env: guard.Trial(tools=[{"name": name}, {"name": "read"}]))
    assert tools.tools("s", drop=["read"], apply=True) == 1 and path.read_text() == before and "can't write this name" in capsys.readouterr().out


def test_a_server_that_legwork_does_not_start_is_not_started_for_this(home, protected, capsys):
    path, started, _ = protected
    write(path, {"mcpServers": {"s": {"command": "npx", "args": ["pkg"]}}})
    used(home, "read")
    assert tools.tools("s") == 0 and tools.tools("s", used=True, apply=True) == 1 and not started
    assert "read (1)" in capsys.readouterr().out


def test_the_choice_stays_when_it_is_protected_again_and_goes_with_unprotect(home, npm, monkeypatch, capsys):
    monkeypatch.setattr(guard, "try_out", lambda command, env: guard.Trial(tools=[{"name": n} for n in "abcdefg"]))
    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    entry = {"command": "npx", "args": ["pkg"]}
    path = write(home / ".cursor/mcp.json", {"mcpServers": {"s": entry}})
    assert protect.protect("s", None, protect.Choices(apply=True), ["legwork"]) == 0
    assert "tools s" in capsys.readouterr().out
    assert tools.tools("s", only="a,b", apply=True) == 0
    assert protect.protect("s", None, protect.Choices(apply=True, network=True), ["legwork"]) == 0
    args = json.loads(path.read_text())["mcpServers"]["s"]["args"]
    assert "--only=a,b" in args and "--allow-net" in args
    assert protect.unprotect("s", None, True) == 0 and json.loads(path.read_text())["mcpServers"]["s"] == entry


def test_the_audit_names_what_is_switched_on(home, protected, capsys):
    assert protect.audit() == 0 and "legwork tools` shows" in (said := capsys.readouterr().out) and "switched on" not in said
    tools.tools("s", only="read,write", apply=True)
    capsys.readouterr()
    assert protect.audit() == 0 and "only these of its tools are switched on: read, write" in capsys.readouterr().out


def test_every_command_is_in_the_list_of_commands():
    import re

    from legwork import cli

    source, listed = Path(cli.__file__).read_text(), (Path(__file__).parent.parent / "docs/commands.md").read_text()
    missing = [name for name in re.findall(r'add_parser\(\s*"([a-z]+)"', source) if name != "build" and f"| `legwork {name}" not in listed]
    assert not missing


@needs_sandbox
def test_in_the_sandbox_it_is_the_same(tmp_path):
    """The whole way, as an app starts it."""
    folder = tmp_path / "server"
    folder.mkdir()
    (folder / "server.py").write_text(SERVER)
    env = {**os.environ, "LEGWORK_HOME": str(tmp_path / "legwork")}
    command = [sys.executable, "-m", "legwork.cli", "run", "--name", "t", "--allow-read", str(folder)]
    rest = ["--", "python3", str(folder / "server.py")]
    client = StdioMCPClient([*command, "--only", "read,write", *rest], env, cwd=Path(__file__).parent.parent)
    try:
        client.initialize(timeout=60)
        assert [t["name"] for t in client.list_tools()] == ["read", "write"]
        assert client.call_tool("write", {})["content"][0]["text"] == "did write " and client.call_tool("delete_all", {})["isError"]
    finally:
        client.close()
