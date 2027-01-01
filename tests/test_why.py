"""`legwork why`, on logs in the forms in which the apps write them. Claude
Code's are from servers that were broken on purpose (2027-01-01)."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

import pytest

from legwork import clients, why
from tests.test_protect import SECRET, home, write  # noqa: F401  (home is a fixture)

CLOSED = "Connection failed (CONNECTION_CLOSED): Connection closed"


@pytest.fixture
def setup(home, monkeypatch):
    monkeypatch.setattr(why.platform, "system", lambda: "Darwin")

    def add(name="s", entry=None, *said, app="code", ago=60):
        entry = entry or {"command": sys.executable, "args": ["-c", "0"]}
        path = home / {"code": ".claude.json", "cursor": ".cursor/mcp.json", "desktop": "Library/Application Support/Claude/claude_desktop_config.json"}[app]
        have = json.loads(path.read_text()) if path.exists() else {"mcpServers": {}}
        have["mcpServers"][name] = entry
        write(path, have)
        if said and app == "code":
            at = datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace("+00:00", "Z")
            lines = [{"debug": "Starting connection with timeout of 30000ms"}, *({"error" if "ailed" in s or "stderr" in s else "debug": s} for s in said)]
            write(home / f"Library/Caches/claude-cli-nodejs/-p/mcp-logs-{name.replace(' ', '-').replace('.', '-')}/{ago}.jsonl", "".join(json.dumps({**one, "timestamp": at, "cwd": "/p"}) + "\n" for one in lines))
        elif said:
            write(home / {"cursor": f"Library/Application Support/Cursor/logs/20270101T100000/mcp-server-user-{name}.log", "desktop": f"Library/Logs/Claude/mcp-server-{name}.log"}[app], "\n".join(said) + "\n")
        return path
    return add


@pytest.mark.parametrize("stderr, wanted", [
    ("Error: WEATHER_API_KEY environment variable is required", ["its setting WEATHER_API_KEY isn't there", 'under "env" in ~/.claude.json']), ("Missing required environment variable: GITHUB_TOKEN", ["its setting GITHUB_TOKEN isn't there"]),
    ("npm error code E404\nnpm error 404 Not Found", ["doesn't exist under that name", "the config has @x/y"]), ("ModuleNotFoundError: No module named 'requests'", ["a part that it needs is missing: requests"]),
    ("Error: Cannot find module '/gone/server.js'\n  at x", ["the file it should start isn't there: /gone/server.js"]), ("Error: listen EADDRINUSE: address already in use :::3000", ["the port it wants is taken: 3000"]),
    ("Error: connect ECONNREFUSED 127.0.0.1:5432", ["a program it has to reach isn't running (127.0.0.1:5432)"]), ("docker: Cannot connect to the Docker daemon at unix:///x", ["Docker isn't running"]),
    ("npm warn EBADENGINE Unsupported engine", ["its Node is too old"]), ("HTTP 401 Unauthorized", ["refused its key or sign-in"]), ("Error: getaddrinfo ENOTFOUND api.example.com", ["it can't reach the internet, or its service: api.example.com"]),
    ("/usr/bin/env: node: No such file or directory", ["node"]), ("sh: some-server: command not found", ["some-server isn't installed"]),
])
def test_the_reason_is_in_the_app_s_log(stderr, wanted, setup, capsys):
    setup("s", {"command": "npx" if "E404" in stderr else sys.executable, "args": ["-y", "@x/y"] if "E404" in stderr else ["-c", "0"]}, f"Server stderr: {stderr}\n", CLOSED)
    assert why.why() == 1
    said = capsys.readouterr().out
    for words in wanted:
        assert words in said, said
    assert "started nothing" in said


def test_one_that_works_now_is_not_blamed_for_yesterday(setup, capsys):
    setup("s", None, "Server stderr: Error: A_KEY is required\n", CLOSED, ago=90_000)
    setup("s", None, "Successfully connected (transport: stdio) in 35ms", "Server stderr: a warning: B_KEY not set", ago=60)
    assert why.why() == 0
    said = capsys.readouterr().out
    assert "✓ s (Claude Code): it worked 1 min ago" in said and "KEY" not in said


def test_when_the_log_has_no_reason_it_says_how_to_find_one(setup, capsys):
    setup("s", None, CLOSED)
    setup("quiet")
    assert why.why() == 1
    said = capsys.readouterr().out
    assert "no reason was written down" in said and "why s --start" in said and "no record of a start, and nothing wrong to see: quiet" in said


DESKTOP = """2026-09-28T18:50:31.551Z [s] [info] Initializing server... { metadata: undefined }
2026-09-28T18:50:31.552Z [s] [info] Using MCP server command: npx with path: {
  metadata: {
    paths: [
      '/nowhere/bin',
      '/usr/sbin',
      [length]: 2
    ]
  }
} %o
"""


def test_claude_desktop_can_look_elsewhere_than_the_terminal(setup, home, monkeypatch, capsys):
    """The most asked question of all: spawn npx ENOENT."""
    for name in ("npx", "node"):
        write(home / f"node/bin/{name}", "#!/bin/sh\n").chmod(0o755)
    monkeypatch.setenv("PATH", f"{home}/node/bin:/usr/bin:/bin")
    path = setup("s", {"command": "npx", "args": ["-y", "pkg"], "env": {"A": "b"}}, DESKTOP + "2026-09-28T18:50:31.560Z [s] [error] spawn npx ENOENT { metadata: undefined }", app="desktop")
    assert why.why() == 1
    said = capsys.readouterr().out
    assert "Claude Desktop can't find npx. Your terminal can: it is at ~/node/bin/npx" in said and "why s --fix" in said and "it said: spawn npx ENOENT" in said
    assert why.why("s", fix=True) == 0
    entry = json.loads(path.read_text())["mcpServers"]["s"]
    assert entry["command"] == f"{home}/node/bin/npx" and entry["args"] == ["-y", "pkg"] and entry["env"]["A"] == "b" and entry["env"]["PATH"].startswith(f"{home}/node/bin:")
    assert "old config is in" in capsys.readouterr().out
    assert why.why("s", fix=True) == 1 and "nothing that Legwork can surely repair" in capsys.readouterr().out


def test_cursor_s_log(setup, capsys):
    setup("s", {"command": "no-such-program-here"}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command: no-such-program-here", "2026-10-03 11:35:33.200 [error] Client error for command spawn no-such-program-here ENOENT", app="cursor")
    assert why.why() == 1 and "s (Cursor): no-such-program-here isn't installed" in capsys.readouterr().out


@pytest.mark.parametrize("entry, words", [
    ({"command": "/gone/program"}, "the program it should start isn't there: /gone/program"), ({"command": sys.executable, "args": ["/gone/server.py"]}, "the file it should start isn't there: /gone/server.py"),
    ({"command": sys.executable, "args": ["~/notes"]}, "apps don't know ~"), ({"command": sys.executable, "env": {"API_KEY": "YOUR_API_KEY"}}, "API_KEY still has the example"), ({"command": sys.executable, "env": {"API_KEY": "<your-key>"}}, "API_KEY still has the example"),
    ({"command": sys.executable, "env": {"API_KEY": ""}}, "API_KEY is empty"), ({"command": sys.executable, "args": ["/path/to/folder"]}, "an argument still has the example"),
])
def test_what_is_wrong_in_the_config_is_seen_without_a_log(entry, words, setup, capsys):
    setup("s", entry)
    assert why.why() == 1 and words in capsys.readouterr().out


@pytest.mark.parametrize("entry", [{"command": sys.executable, "args": ["-c", "0", "--level=info", "[a]", "{b}"], "env": {"MODE": "token-based", "URL": "https://x.y/here-it-is?a=b", "NAME": "x"}}, {"command": "/bin/sh", "args": ["-c", "true"]}])
def test_what_only_looks_odd_is_no_cause(entry, setup, capsys):
    setup("s", entry)
    assert why.why() == 0 and "✗" not in capsys.readouterr().out


def test_no_secret_is_shown(setup, capsys):
    setup("s", {"command": sys.executable, "env": {"K": SECRET}}, f"Server stderr: 401 Unauthorized for {SECRET} and ghp_" + "a1B2" * 9 + "\x1b[31m\n", CLOSED)
    why.why()
    said = capsys.readouterr().out
    assert SECRET not in said and "ghp_a1" not in said and "•••" in said and "\x1b" not in said


def test_a_config_that_cannot_be_read_stops_all_of_them(home, capsys):
    write(home / ".cursor/mcp.json", '{"mcpServers": {"s": ')
    assert why.why() == 1 and "none of its servers starts" in capsys.readouterr().out


def test_a_comma_too_many_is_found_though_legwork_can_read_it(home, capsys):
    write(home / "Library/Application Support/Claude/claude_desktop_config.json", '{"mcpServers": {\n  "s": {"command": "/bin/sh"},\n}}')
    assert why.why() == 1
    said = capsys.readouterr().out
    assert "isn't valid JSON, at line 3, character 1" in said and "may then start none" in said


# --- --start ------------------------------------------------------------------------------


OK = """import json,sys
for line in sys.stdin:
    m=json.loads(line)
    if "id" in m: print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{"tools":[{"name":"a"}]} if m["method"]=="tools/list" else {"protocolVersion":"2025-06-18","capabilities":{}}}),flush=True)
"""


@pytest.mark.parametrize("code, works, words", [
    (OK, True, "has 1 tools"), ("print('Starting up',flush=True)\n" + OK, True, "writes ordinary text"), ("import sys; print('Error: A_TOKEN is not set', file=sys.stderr); sys.exit(1)", False, "its setting A_TOKEN isn't there"),
    ("raise SystemExit(4)", False, "ended by itself (number 4) and said nothing"), ("print('hello')", False, "it said: hello"),
])
def test_it_is_started_as_the_app_does(code, works, words, setup, tmp_path, capsys):
    file = write(tmp_path / "server.py", code)
    setup("s", {"command": sys.executable, "args": [str(file)]})
    assert why.why("s", really=True) == (0 if works else 1)
    assert words in capsys.readouterr().out


def test_nothing_is_left_running(setup, tmp_path):
    file = write(tmp_path / "server.py", f"import os,subprocess,sys,time\nopen({str(tmp_path / 'pid')!r},'w').write(str(subprocess.Popen(['/bin/sleep','60']).pid))\ntime.sleep(60)")
    setup("s", {"command": sys.executable, "args": [str(file)]})
    (server,) = clients.read_all()[0]
    works, _, cause = why.start(server, None, seconds=2)
    assert not works and "said nothing for 2 s" in cause.what
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


def test_a_project_s_server_is_not_started(home, capsys):
    write(clients.Path.cwd() / ".mcp.json", {"mcpServers": {"s": {"command": sys.executable, "args": ["-c", "0"]}}})
    assert why.why("s", really=True) == 1 and "came with the project" in capsys.readouterr().out
