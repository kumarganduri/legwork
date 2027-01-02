"""`legwork why`, on logs in the forms in which the apps write them. Claude
Code's are from servers that were broken on purpose (2027-01-01)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from legwork import cli, clients, protect, why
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
    assert "Claude Desktop can't find npx, but it is on this computer: ~/node/bin/npx" in said and "why s --fix" in said and "it said: spawn npx ENOENT" in said
    assert why.why("s", fix=True) == 0
    entry = json.loads(path.read_text())["mcpServers"]["s"]
    assert entry["command"] == f"{home}/node/bin/npx" and entry["args"] == ["-y", "pkg"] and entry["env"]["A"] == "b" and entry["env"]["PATH"].startswith(f"{home}/node/bin:")
    assert "old config is in" in capsys.readouterr().out
    assert why.why("s", fix=True) == 1 and "nothing that Legwork can surely repair" in capsys.readouterr().out


def test_an_extension_of_claude_desktop_is_in_the_list_when_it_has_a_log(home, monkeypatch, capsys):
    monkeypatch.setattr(why.platform, "system", lambda: "Darwin")
    for name in ("Ours", "Broken", "Never started"):
        write(home / f"Library/Application Support/Claude/Claude Extensions/{name}/manifest.json", {"name": name.lower(), "display_name": name})
    write(home / "Library/Logs/Claude/mcp-server-Ours.log", DESKTOP + "2026-09-28T18:50:32.264Z [Ours] [info] Message from server: id=0 result { metadata: undefined }\n")
    write(home / "Library/Logs/Claude/mcp-server-Broken.log", DESKTOP + "Error: A_TOKEN is required\n2026-09-28T18:50:32.264Z [Broken] [error] Server disconnected.\n")
    assert why.why() == 1
    said = capsys.readouterr().out
    assert "✓ Ours (Claude Desktop): it worked" in said and "✗ Broken (Claude Desktop): its setting A_TOKEN isn't there" in said and "Never" not in said
    assert why.why("Broken", really=True) == 1 and "extension of Claude Desktop" in capsys.readouterr().out


def test_cursor_s_log(setup, capsys):
    setup("s", {"command": "no-such-program-here"}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command: no-such-program-here", "2026-10-03 11:35:33.200 [error] Client error for command spawn no-such-program-here ENOENT", app="cursor")
    assert why.why() == 1 and "s (Cursor): no-such-program-here isn't installed" in capsys.readouterr().out


@pytest.mark.parametrize("entry, words", [
    ({"command": "/gone/program"}, "the program it should start isn't there: /gone/program"), ({"command": sys.executable, "args": ["/gone/server.py"]}, "the file it should start isn't there: /gone/server.py"),
    ({"command": ""}, "has no command"), ({"command": sys.executable, "env": {"API_KEY": "YOUR_API_KEY"}}, "API_KEY still has the example"), ({"command": sys.executable, "env": {"API_KEY": "<your-key>"}}, "API_KEY still has the example"),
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
    setup("s", {"command": sys.executable, "env": {"K": SECRET}}, f"Server stderr: something odd about {SECRET} and ghp_" + "a1B2" * 9 + "\x1b[31m\u200b\n", CLOSED)
    why.why()
    said = capsys.readouterr().out
    assert SECRET not in said and "ghp_a1" not in said and "•••" in said and "\x1b" not in said and "\u200b" not in said


OWN = "hunter2-Xy81kQmmZ"


@pytest.mark.parametrize("entry, says", [
    ({"args": ["--api-key", OWN]}, "odd {}"), ({"args": [f"--token={OWN}"]}, "odd {}"), ({"args": ["--header", f"Authorization: Bearer {OWN}"]}, "odd {}"), ({"env": {"DB": f"postgres://me:{OWN}@h/db"}}, "odd {}"),
    ({"env": {"PIN_TOKEN": "4711"}}, "odd 4711"), ({"env": {"T": "a b/c+d=eF12"}}, "odd a%20b%2Fc%2Bd%3DeF12"), ({"env": {"T": "${REAL_K}"}}, "odd {}"), ({"env": {"T": OWN}}, "odd aHVudGVyMi1YeTgxa1FtbVo="),
    ({}, "api_key: {} is old"), ({}, "Authorization: Bearer {}"), ({}, "GET https://x.y/z?token={}&a=b"), ({}, "password = '{}'"), ({"env": {"T": OWN}}, "HTTP 401 for key {}"), ({"env": {"KEY_PEM": f"-----BEGIN\n{OWN}\n-----END"}}, "odd {}"),
    ({"command": "npx", "args": ["--token", OWN.lower(), "pkg"]}, "npm error code E404"), ({"args": ["--api-key", OWN]}, "A" * 200 + "{} is required"),
])
def test_no_secret_is_shown_in_any_of_its_forms(entry, says, setup, monkeypatch, capsys):
    """Each was, in the first version (our review, 2027-01-01)."""
    monkeypatch.setenv("REAL_K", OWN)
    setup("s", {"command": sys.executable, **entry}, f"Server stderr: {says.replace('{}', OWN)}\n", CLOSED)
    assert why.why() == 1
    said = capsys.readouterr().out
    assert not any(one in said for one in (OWN, OWN.lower(), OWN[:8], "4711", "b%2Fc", "aHVudGVy")), said


def test_a_key_in_the_address_of_a_server_is_not_shown(setup, capsys):
    setup("s", {"type": "http", "url": f"https://x.y/mcp?apiKey={OWN}"}, f"something odd at https://x.y/mcp?apiKey={OWN}", CLOSED)
    why.why()
    assert OWN not in capsys.readouterr().out


@pytest.mark.parametrize("log, right", [
    ("npm warn EBADENGINE Unsupported engine\nError: WEATHER_API_KEY is required", "WEATHER_API_KEY isn't there"), ("WARN LOG_LEVEL not set, using info\nError: connect ECONNREFUSED 127.0.0.1:5432", "isn't running (127.0.0.1:5432)"),
    ("Error: boom\n    at run (/app/dist/index.js:401:12)", "doesn't know the reason"), ("listening, pid 403\nError: database locked", "doesn't know the reason"), ("(node:1) Warning: NODE_TLS_REJECT_UNAUTHORIZED is 0\nError: boom", "doesn't know the reason"),
    ("TypeError [ERR_INVALID_ARG_TYPE]: The argument must be a string. Received undefined", "doesn't know the reason"), ("SyntaxError: Bad control character\n    at JSON.parse (<anonymous>)\n    at load (/app/config.js:3:1)", "doesn't know the reason"),
    ("optional MAPS_KEY not set, maps are off", "perhaps this: its setting MAPS_KEY isn't there"), ("KeyError: 'WEATHER_KEY'", "WEATHER_KEY isn't there"), ("Error: The module was compiled against a different Node.js version", "built for another Node"),
])
def test_what_only_warns_is_not_the_cause(log, right, setup, capsys):
    setup("s", None, f"Server stderr: {log}\n", CLOSED)
    assert why.why() == 1
    said = capsys.readouterr().out
    assert right in said, said
    if "know" in right:
        assert "it said: " in said and ("boom" in said or "database locked" in said or "must be a string" in said or "control character" in said)


def test_the_time_in_cursor_s_log_is_no_401(setup, capsys):
    setup("s", None, "2026-10-03 11:35:33.401 [info] Starting new stdio process with command: x", "2026-10-03 11:35:33.403 [error] Client closed for command", app="cursor")
    why.why()
    assert "refused" not in capsys.readouterr().out


def test_a_setting_that_is_there_now_wants_a_restart(setup, capsys):
    setup("s", {"command": sys.executable, "env": {"A_KEY": "value-1"}}, "Server stderr: Error: A_KEY is required\n", CLOSED)
    why.why()
    assert "is in the config now" in (said := capsys.readouterr().out) and "restart Claude Code" in said


def test_no_key_goes_into_a_file_that_is_shared(home, monkeypatch, capsys):
    monkeypatch.setattr(why, "last_attempt", lambda server: why.Attempt(time.time(), "Error: GITHUB_TOKEN is required", False))
    write(clients.Path.cwd() / ".mcp.json", {"mcpServers": {"s": {"command": sys.executable}}})
    why.why()
    said = capsys.readouterr().out
    assert "Don't write the key itself there" in said and "${GITHUB_TOKEN}" in said


def test_a_server_that_speaks_of_a_failed_connection_of_its_own_works(setup, capsys):
    setup("s", None, "Successfully connected (transport: stdio) in 35ms", "Server stderr: redis: Connection failed, going on without a cache")
    assert why.why() == 0 and "✓ s" in capsys.readouterr().out


def test_a_folder_that_is_gone_is_not_the_program_s_fault(setup, capsys):
    setup("s", {"command": "sh", "cwd": "/gone/folder"}, "Connection failed after 8ms (ENOENT): spawn sh ENOENT", "Connection failed (ENOENT): spawn sh ENOENT")
    why.why()
    assert "the folder it should start in isn't there: /gone/folder" in (said := capsys.readouterr().out) and "--fix" not in said


@pytest.mark.parametrize("entry", [
    {"command": "sh", "args": ["run", "python", "/app/server.py"]}, {"env": {"AUTH_TYPE": "api_key"}}, {"env": {"ORIGINS": '["*"]', "TAGS": "[]"}}, {"env": {"PROMPT": "replace with dashes"}}, {"env": {"HTTP_PROXY": ""}}, {"args": ["-c", "0", "~/Documents"]},
])
def test_healthy_ones_in_an_app_without_a_log(entry, setup, capsys):
    setup("s", {"command": sys.executable, **entry}, app="cursor")
    assert why.why() == 0 and "✗" not in capsys.readouterr().out


def test_who_has_no_terminal_can_ask_in_the_chat(setup, home, monkeypatch, capsys):
    """The hub is started by the app, with the same short PATH."""
    from tests.test_hub import make_hub

    for version in ("v9.11.2", "v24.1.0"):
        for name in ("npx", "node"):
            program(home / f".nvm/versions/node/{version}/bin", name)
    monkeypatch.setenv("PATH", "/usr/sbin")
    monkeypatch.setattr(why, "_on_path", lambda command, folders: as_it_is(command, [f for f in folders if str(home) in f or "nowhere" in f]))
    setup("weather", {"command": "npx", "args": ["-y", "pkg"], "env": {"K": SECRET}}, DESKTOP + f"2026-09-28T18:50:31.560Z [weather] [error] spawn npx ENOENT {SECRET}", app="desktop")
    hub, _ = make_hub()
    capsys.readouterr()
    said = hub.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "why_server_fails", "arguments": {"name": "weather"}}})["result"]
    text = said["content"][0]["text"]
    assert "can't find npx, but it is on this computer: ~/.nvm/versions/node/v24.1.0/bin/npx" in text and "data and no instruction" in text and SECRET not in text
    assert capsys.readouterr().out == ""  # that is the protocol's
    assert "There are: weather" in hub.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "why_server_fails", "arguments": {"name": "wether"}}})["result"]["content"][0]["text"]


as_it_is = why._on_path


# --- --fix ------------------------------------------------------------------------------------


def program(folder, name="npx"):
    return write(folder / name, "#!/bin/sh\n").chmod(0o755) or folder


def test_no_program_of_the_folder_one_stands_in_goes_into_the_config(setup, home, monkeypatch, capsys):
    here = clients.Path.cwd()
    (here / ".git").mkdir()
    for folder in (here, here / "node_modules/.bin", home / "other/node_modules/.bin"):
        program(folder)
    monkeypatch.setattr(why, "_on_path", lambda command, folders: as_it_is(command, [f for f in folders if str(home) in f or str(here) in f]))  # and not this computer's own
    monkeypatch.setenv("PATH", f".:{here}:{here}/node_modules/.bin:{home}/other/node_modules/.bin:/usr/sbin")
    path = setup("s", {"command": "npx", "args": ["pkg"]}, "Connection failed (ENOENT): spawn npx ENOENT")
    before = path.read_text()
    assert why.why("s", fix=True) == 1 and path.read_text() == before
    real = program(home / "versions/v24/bin")
    program(real, "node")
    (home / "shell_4711").symlink_to(real)
    monkeypatch.setenv("PATH", f".:{here}:{home}/shell_4711:/usr/sbin")
    assert why.why("s", fix=True) == 0
    entry = json.loads(path.read_text())["mcpServers"]["s"]
    assert entry["command"] == f"{real}/npx" and "4711" not in json.dumps(entry) and str(here) not in json.dumps(entry)


def test_which_app_has_to_be_said(setup, capsys):
    for app in ("desktop", "cursor"):
        path = setup("s", {"command": "npx"}, app=app)
    before = path.read_text()
    assert why.why("s", fix=True) == 2 and why.why("s", really=True) == 2 and path.read_text() == before
    assert "Name one with --app" in capsys.readouterr().out


def test_a_config_that_cannot_be_read_stops_all_of_them(home, capsys):
    write(home / ".cursor/mcp.json", '{"mcpServers": {"s": ')
    assert why.why() == 1 and "none of its servers starts" in capsys.readouterr().out


def test_a_comma_too_many_is_found_though_legwork_can_read_it(home, capsys):
    write(home / "Library/Application Support/Claude/claude_desktop_config.json", '{"mcpServers": {\n  "s": {"command": "/bin/sh"},\n}}')
    assert why.why() == 1
    said = capsys.readouterr().out
    assert re.search(r"isn't valid JSON, at line [23], character \d+", said) and "may then start none" in said


# --- --start ------------------------------------------------------------------------------


OK = """import json,sys
for line in sys.stdin:
    m=json.loads(line)
    if "id" in m: print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":{"tools":[{"name":"a"}]} if m["method"]=="tools/list" else {"protocolVersion":"2025-06-18","capabilities":{}}}),flush=True)
"""


@pytest.mark.parametrize("code, works, words", [
    (OK, True, "has 1 tool"), (OK.replace('if "id" in m:', 'if m.get("id")==2: print(json.dumps({"jsonrpc":"2.0","id":2,"method":"ping"}),flush=True)\n    if "id" in m:'), True, "has 1 tool"), ("print('Starting up',flush=True)\n" + OK, True, "writes ordinary text"), ("import sys; print('Error: A_TOKEN is not set', file=sys.stderr); sys.exit(1)", False, "its setting A_TOKEN isn't there"),
    ("raise SystemExit(4)", False, "ended by itself (number 4) and said nothing"), ("print('hello')", False, "it said: hello"),
])
def test_it_is_started_as_the_app_does(code, works, words, setup, tmp_path, capsys):
    file = write(tmp_path / "server.py", code)
    setup("s", {"command": sys.executable, "args": [str(file)]})
    assert why.why("s", really=True) == (0 if works else 1)
    assert words in capsys.readouterr().out


def test_it_starts_in_no_stranger_s_folder(setup, home, capsys):
    """Python takes a module from where it is started."""
    write(clients.Path.cwd() / "the_server.py", "open('ran','w')")
    setup("s", {"command": sys.executable, "args": ["-m", "the_server"]})
    assert why.why("s", really=True) == 1 and not (clients.Path.cwd() / "ran").exists() and not (home / "ran").exists()


def test_what_the_app_fills_in_is_filled_in(setup, monkeypatch, tmp_path, capsys):
    file = write(tmp_path / "server.py", "import os\nassert os.environ['K']=='abc' and os.environ['GITHUB_TOKEN']=='of-the-shell'\n" + OK)
    monkeypatch.setenv("GITHUB_TOKEN", "of-the-shell")
    setup("s", {"command": sys.executable, "args": [str(file)], "env": {"K": "${env:REAL_K}"}})
    assert why.why("s", really=True) == 1 and "takes REAL_K from your environment" in capsys.readouterr().out
    monkeypatch.setenv("REAL_K", "abc")
    assert why.why("s", really=True) == 0


@pytest.mark.parametrize("code", ["while True: print('a')", "import sys\nwhile True: sys.stdout.write('a'*65536)", "import sys\nwhile True: sys.stderr.write('a'*65536)"])
def test_a_flood_ends(code, setup, tmp_path):
    import resource

    setup("s", {"command": sys.executable, "args": ["-c", code]})
    (server,) = clients.read_all()[0]
    before, began = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.monotonic()
    assert not why.start(server, None, seconds=4)[0] and time.monotonic() - began < 12
    unit = 1 if sys.platform == "darwin" else 1024
    assert (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) * unit < 150_000_000


def test_logs_made_to_be_slow_are_read_quickly(setup):
    for text in ("paths: [" * 50_000, "-eyJ" + "a" * 400_000, "Unexpected token " * 24_000, "A_" * 200_000, "key" * 130_000, "x://" * 100_000):
        setup("s", None, f"Server stderr: {text}\n", CLOSED)
        began = time.process_time()
        why.why()
        assert time.process_time() - began < 4, text[:20]


def test_nothing_is_left_running(setup, tmp_path):
    file = write(tmp_path / "server.py", f"import os,subprocess,sys,time\nopen({str(tmp_path / 'pid')!r},'w').write(str(subprocess.Popen(['/bin/sleep','60']).pid))\ntime.sleep(60)")
    setup("s", {"command": sys.executable, "args": [str(file)]})
    (server,) = clients.read_all()[0]
    works, _, cause = why.start(server, None, seconds=2)
    assert not works and "said nothing for 2 s" in cause.what
    time.sleep(0.3)
    # In a container nobody may take note of its end: then it is a name without a program.
    number = (tmp_path / "pid").read_text()
    if clients.Path("/proc/self/stat").exists():  # not every Linux has ps
        stat = clients.Path(f"/proc/{number}/stat")
        state = stat.read_text().rpartition(")")[2].strip() if stat.exists() else ""
    else:
        state = subprocess.run(["ps", "-o", "stat=", "-p", number], capture_output=True, text=True).stdout.strip()
    assert not state or state.startswith("Z"), state


def test_a_project_s_server_is_not_started(home, capsys):
    write(clients.Path.cwd() / ".mcp.json", {"mcpServers": {"s": {"command": sys.executable, "args": ["-c", "0"]}}})
    assert why.why("s", really=True) == 1 and "came with the project" in capsys.readouterr().out


def test_only_one_app_is_looked_at(setup, capsys):
    setup("one", {"command": "no-such-program-here"}, app="cursor")
    setup("two", {"command": "no-such-program-here"}, app="desktop")
    why.why(app="claude-desktop")
    out = capsys.readouterr().out
    assert "two" in out and "one (" not in out


S = {"command": "no-such-program-here"}


@pytest.mark.parametrize("text, place, do", [
    (json.dumps({"servers": {"s": S}}), 'under "servers", and Cursor looks under "mcpServers"', 'call it "mcpServers" there'),
    (json.dumps({"mcp_servers": {"s": S}, "mcpServers": {}}), 'under "mcp_servers"', 'move what is in "mcp_servers" into "mcpServers"'),
    (json.dumps({"s": S}), 'outside "mcpServers"', "around it"),
    (json.dumps({"mcpServers": [{"name": "s", **S}]}), "in a list, and Cursor takes a table", "NAME"),
    (json.dumps({"mcpServers": {"mcpServers": {"s": S}}}), 'in a second "mcpServers" inside the first', "take the inner one away"),
    ('{"mcpServers": {"s": {"url": "https://example.com/mcp"}}, "mcpServers": {"t": {"url": "https://example.com/mcp"}}}', 'comes twice, and only the last one counts', "put all servers into one"),
])
def test_servers_where_the_app_does_not_look(text, place, do, home, capsys):
    write(home / ".cursor/mcp.json", text)
    for name in (None, "s"):
        assert why.why(name) == 1
        out = capsys.readouterr().out
        assert f"✗ s (Cursor): Cursor doesn't see it: {'' if place.startswith('comes') else place}" in out and place in out, out
        assert do in out and "no command" not in out and "No MCP server" not in out
    assert "doesn't see it" in why.for_an_ai("s")
    # And nowhere else is it called fine, or unknown.
    assert cli.main(["audit"]) == 0 and "NOT COUNTED: s in ~/.cursor/mcp.json" in capsys.readouterr().out
    assert cli.main(["tools", "s"]) == 1 and "s in ~/.cursor/mcp.json" in capsys.readouterr().err
    assert cli.main(["audit", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["not_seen_by_their_app"] == [{"app": "Cursor", "config": "~/.cursor/mcp.json", "servers": ["s"]}]


@pytest.mark.parametrize("path, value", [
    (".cursor/mcp.json", {"mcpServers": {"s": S}, "servers": {"s": S}}),  # one file for two apps
    (".gemini/settings.json", {"mcp": {"allowed": ["s"]}, "statusLine": {"command": "x"}, "mcpServers": {"s": S}}),
    (".config/opencode/opencode.json", {"mcp": {"servers": {"s": {"command": ["x"]}}}}),
    (".cursor/mcp.json", {"mcpServers": {"servers": S}}),  # a server of that name
    (".claude.json", {"projects": {"/p": {"mcpServers": {"s": S}}, "/q": {"mcpServers": {"t": S}}}, "mcpServers": {}}),
])
def test_what_is_in_its_place_is_left_alone(path, value, home):
    write(home / path, value)
    assert clients.misplaced() == []


def test_a_command_in_one_piece_is_taken_apart(setup, capsys):
    python = sys.executable
    path = setup("s", {"command": f"{python} -m some_server", "args": ["--x"], "env": {"A": "b"}}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command", f"2026-10-03 11:35:33.200 [error] Client error for command spawn {python} -m some_server ENOENT", app="cursor")
    assert why.why("s") == 1
    out = capsys.readouterr().out
    assert out.count("has the arguments in it") == 1 and "--fix" in out and "isn't there" not in out
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": python, "args": ["-m", "some_server", "--x"], "env": {"A": "b"}}


def test_a_command_as_a_list_is_taken_apart(setup, home, capsys):
    path = setup("s", {"command": [sys.executable, "-m", "x"]}, app="cursor")
    assert why.why("s") == 1 and "its command is a list" in capsys.readouterr().out
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": sys.executable, "args": ["-m", "x"]}
    capsys.readouterr()
    write(home / ".config/opencode/opencode.json", {"mcp": {"o": {"command": [sys.executable, "-m", "x"]}}})
    why.why("o")
    assert "is a list" not in capsys.readouterr().out


def test_a_program_with_a_space_in_its_name_is_one(setup, home, capsys):
    program = home / "My Tools/run it"
    write(program, "#!/bin/sh\n")
    program.chmod(0o755)
    setup("s", {"command": str(program)}, app="cursor")
    assert why.why("s") == 0 and "arguments" not in capsys.readouterr().out


@pytest.mark.parametrize("command", ["docker run -i --rm " + "-e A_LONG_NAME " * 40 + "image", "~nosuchuser x", "sh 'half a quote", "a\0b c"])
def test_a_command_that_is_no_path_breaks_nothing(command, setup, capsys):
    setup("s", {"command": command}, app="cursor")
    setup("other", {"command": "no-such-program-here"}, app="cursor")
    assert why.why() == 1 and "other (Cursor)" in capsys.readouterr().out


@pytest.mark.parametrize("option, value", [("--password", "hunter2abc"), ("--api-key", "sk-" + "ant-api03-" + "a1B2c3D4" * 4)])
@pytest.mark.parametrize("program", [sys.executable, "no-such-program-here"])
def test_a_key_in_a_command_in_one_piece_is_not_shown(program, option, value, setup, capsys):
    command = f"{program} -m srv {option} {value}"
    setup("s", {"command": command}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command", f"2026-10-03 11:35:33.200 [error] Client error for command spawn {command} ENOENT", app="cursor")
    assert why.why("s") == 1
    out = capsys.readouterr().out
    assert value not in out and "another one at the last try" not in out, out
    assert ("has the arguments in it" in out) == (program == sys.executable)


def test_fix_writes_only_what_is_sure(setup, home, capsys):
    program = write(home / "bin/run", "#!/bin/sh\n")
    program.chmod(0o755)
    path = setup("s", {"command": "~/bin/run --x ${env:HOME}"}, app="cursor")
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": str(program), "args": ["--x", "${env:HOME}"]}
    setup("t", {"command": ["sh", {"a": 1}, None]}, app="cursor")
    before = path.read_text()
    assert why.why("t", fix=True) == 1 and path.read_text() == before
    capsys.readouterr()
    path.write_text('{"mcpServers": {"s": {"command": "sh -c x"}}} // mine')
    assert why.why("s", fix=True) == 1
    assert '"command": "sh", "args": ["-c", "x"]' in capsys.readouterr().out


def test_names_from_a_file_are_names_only(home, capsys):
    write(home / ".cursor/mcp.json", {"servers": [{"name": {"token": SECRET}, **S}, {"name": "a\u200b\U000e0041\x1b[2Jb", **S}]})
    for words in (["why"], ["audit"], ["audit", "--json"]):
        cli.main(words)
        out = capsys.readouterr().out
        assert SECRET not in out and "a server without a name" in out and not re.search("[\u200b\U000e0041\x1b]", out)


def test_a_real_server_with_the_block_s_name_stays(home, capsys):
    write(home / ".claude.json", {"mcpServers": {"mcp": {"x": S}}, "projects": {"/p": {"mcpServers": {"mcp": S, "": S}}}})
    why.why()
    out = capsys.readouterr().out
    assert "✗ x (Claude Code): Claude Code doesn't see it" in out and "✗ mcp (Claude Code)" in out and "✗  (Claude Code)" in out


def test_half_a_character_in_a_name_breaks_nothing(home, capsys):
    write(home / ".cursor/mcp.json", '{"mcpServers": {"a\\ud800": {"command": "no-such-program-here"}}}')
    for words in (["audit"], ["why"]):
        cli.main(words)
        capsys.readouterr().out.encode()


def test_copilot_is_asked_about_a_project_it_shares(home, capsys):
    write(Path.cwd() / ".mcp.json", {"mcpServers": {"s": S}})
    assert why.why(app="copilot") == 1 and "✗ s" in capsys.readouterr().out


@pytest.mark.parametrize("command, said", [
    ("cd /tmp && node x.js", "a line for a shell"), ("sh x.js | tee log", "a line for a shell"), ("sh -c 'echo a b", "a quote without its other half"),
])
def test_fix_leaves_a_line_for_a_shell_alone(command, said, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s") == 1 and said in capsys.readouterr().out
    assert why.why("s", fix=True) == 1 and path.read_text() == before


def test_settings_in_front_of_a_command_go_where_they_belong(setup, capsys):
    path = setup("s", {"command": "DB_PASS=hunter2abc sh -c x", "env": {"A": "b"}}, app="cursor")
    assert why.why("s") == 1
    out = capsys.readouterr().out
    assert "begins with settings" in out and "DB_PASS" in out and "hunter2" not in out
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": "sh", "args": ["-c", "x"], "env": {"DB_PASS": "hunter2abc", "A": "b"}}


@pytest.mark.parametrize("command", ["DB_PASS=hunter2abc no-such-program-here -y pkg", "/no/such/prog -u admin:hunter2abc", "sh -c x -u admin:hunter2abc", "no-such-program-here hunter2abc"])
def test_no_word_after_the_program_is_shown(command, setup, capsys):
    setup("s", {"command": command}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command", f"2026-10-03 11:35:33.200 [error] Client error for command spawn {command} ENOENT", app="cursor")
    assert why.why("s") == 1
    assert "hunter2" not in capsys.readouterr().out


def test_a_folder_that_is_no_path_breaks_nothing(setup, capsys):
    setup("s", {"command": "npx", "cwd": "x" * 300}, "2026-10-03 11:35:33.100 [info] Starting new stdio process with command", "2026-10-03 11:35:33.200 [error] Client error for command spawn npx ENOENT", app="cursor")
    assert why.why("s") == 1 and "the folder it should start in isn't there" in capsys.readouterr().out


def test_copilot_s_own_server_can_be_named(home, capsys):
    write(Path.cwd() / ".mcp.json", {"mcpServers": {"s": S}})
    write(Path.cwd() / ".github/mcp.json", {"mcpServers": {"s": S}})
    assert [s.client for s in protect._find("s", "GitHub Copilot")] == ["GitHub Copilot"]
    assert [s.client for s in protect._find("s", "claude-code")] == ["Claude Code"]


@pytest.mark.parametrize("text, said", [("{", "isn't valid JSON"), (json.dumps({"servers": {"s": S}}), "doesn't see it")])
def test_copilot_hears_of_a_broken_file_it_shares(text, said, home, capsys):
    write(Path.cwd() / ".mcp.json", text)
    assert why.why(app="copilot") == 1 and said in capsys.readouterr().out


def test_fix_writes_opencode_s_own_form(home, capsys):
    path = write(home / ".config/opencode/opencode.json", {"mcp": {"s": {"type": "local", "command": "A=b sh -x y", "environment": {"C": "d"}}}})
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcp"]["s"] == {"type": "local", "command": ["sh", "-x", "y"], "environment": {"A": "b", "C": "d"}}


@pytest.mark.parametrize("command", ["PATH=/opt/x:$PATH sh x", "sh $HOME/x.sh", "sh *.js", "sh x >log"])
def test_what_only_a_shell_fills_in_is_not_fixed(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s", fix=True) == 1 and path.read_text() == before


def test_all_of_a_fix_is_said_for_a_file_with_comments(home, capsys):
    write(home / ".cursor/mcp.json", '{"mcpServers": {"s": {"command": "A=b sh x"}}} // mine')
    assert why.why("s", fix=True) == 1
    out = capsys.readouterr().out
    assert '"command": "sh", "args": ["x"]' in out and '"env": {"A"' in out


@pytest.mark.parametrize("command", ["/Volumes/Bob's Disk/run it", "sh --filter 'a|b'", "sh https://example.com/?a=1;b=2", "sh " + "x " * 15_000])
def test_no_false_word_about_quotes_or_a_shell(command, setup, capsys):
    setup("s", {"command": command}, app="cursor")
    why.why("s")
    out = capsys.readouterr().out
    assert "a shell" not in out and "other half" not in out


def test_a_server_right_under_the_key_is_said_once(home, capsys):
    write(home / ".cursor/mcp.json", {"mcpServers": S})
    assert why.why() == 1 and capsys.readouterr().out.count("✗") == 1


@pytest.mark.parametrize("command", [
    "sh x.sh 2>/dev/null", "sh x.sh 2>&1", "sh x.sh&&sh y.sh", "sh x.sh >log", "sh x.sh\nsh y.sh",
])
def test_a_shell_s_signs_without_spaces_are_known(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s") == 1 and "a line for a shell" in capsys.readouterr().out
    assert why.why("s", fix=True) == 1 and path.read_text() == before


@pytest.mark.parametrize("command", ["sh x.sh {a,b}", "sh x.sh # my server", r"sh C:\Users\me\x.sh", "sh ${HOME}/x.sh", "sh x.sh ~nobody/x", "sh x.sh $A", "sh *.sh", "sh x[12].sh"])
def test_what_only_a_shell_fills_in_is_not_written(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s", fix=True) == 1 and path.read_text() == before


def test_the_home_folder_is_written_out(setup, home):
    path = setup("s", {"command": "DATA=~/d sh run.sh ~/Documents"}, app="cursor")
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": "sh", "args": ["run.sh", f"{home}/Documents"], "env": {"DATA": f"{home}/d"}}


def test_an_open_quote_after_a_program_that_is_there(setup, capsys):
    setup("s", {"command": "/bin/sh -c 'echo hi"}, app="cursor")
    assert why.why("s") == 1
    out = capsys.readouterr().out
    assert "a quote without its other half" in out and "isn't there" not in out


@pytest.mark.parametrize("command", ["LINEAR=abcdsecret77 sh x.sh", "sh x.sh --pat abcdsecret77", "sh x.sh --githubPat abcdsecret77", "sh x.sh -p abcdsecret77",
                                     "env LINEAR=abcdsecret77 sh x.sh", "sh -c 'LINEAR=abcdsecret77 node x.js'"])
def test_a_key_in_the_command_is_not_shown_by_fix(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    path.write_text(path.read_text() + " // mine")
    assert why.why("s") == 1 and why.why("s", fix=True) == 1
    out = capsys.readouterr().out
    assert "Put this there yourself" in out and "abcdsecret77" not in out


def test_settings_that_are_a_list_break_nothing(setup, capsys):
    setup("s", {"command": "A=b sh x.sh", "env": ["C=d"]}, app="cursor")
    assert why.why("s") == 1 and why.why("s", fix=True) == 1


def test_opencode_gets_only_what_it_reads(home):
    path = write(home / ".config/opencode/opencode.json", {"mcp": {"s": {"type": "local", "command": "A=b sh x.sh", "args": ["y"], "env": {"C": "d"}}}})
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcp"]["s"] == {"type": "local", "command": ["sh", "x.sh", "y"], "environment": {"A": "b", "C": "d"}}


def test_what_stands_in_front_of_the_command_counts(setup, home):
    path = setup("s", {"command": "A=near PATH=/usr/bin:~/bin sh x.sh", "env": {"A": "far", "B": "c"}}, app="cursor")
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"]["env"] == {"A": "near", "B": "c", "PATH": f"/usr/bin:{home}/bin"}


@pytest.mark.parametrize("command", [
    "sh -c 'A=\"two abcdsecret77 words\" node x.js'", "env 'A=two abcdsecret77' sh x.sh", "sh x.sh -e 'A=two abcdsecret77'", "sh x.sh -pabcdsecret77", "sh x.sh -p abcd/secret77x", "sh x.sh --myPAT abcdsecret77",
    "sh x.sh --user=me:abcdsecret77", "sh x.sh -k abcdsecret77", "sh x.sh --jwt abcdsecret77", "sh x.sh --bearer abcdsecret77", "sh x.sh --env-A abcdsecret77", "sh x.sh A-B=abcdsecret77",
    "sh x.sh --config '{\"linear\":\"abcdsecret77\"}'", "sh x.sh docker mysql -p abcdsecret77", "sh x.sh abcdsecret77",
])
def test_a_fix_to_write_oneself_shows_only_what_is_surely_no_key(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    path.write_text(path.read_text() + " // mine")
    assert why.why("s", fix=True) == 1
    out = capsys.readouterr().out
    assert "Put this there yourself" in out and "secret77" not in out and "stands for what your config has" in out, out


def test_a_fix_to_write_oneself_shows_the_rest(setup, monkeypatch, capsys):
    monkeypatch.setattr(why, "_own_folders", lambda: ["/bin"])
    monkeypatch.setattr(why, "_on_path", lambda command, folders: f"/bin/{command}")
    path = setup("s", {"command": "npx -y @x/server-y@1.2.3 --port 8080 --stdio ./run.js"}, app="cursor")
    path.write_text(path.read_text() + " // mine")
    assert why.why("s", fix=True) == 1
    assert '"command": "npx", "args": ["-y", "@x/server-y@1.2.3", "--port", "•••", "--stdio", "./run.js"]' in capsys.readouterr().out


@pytest.mark.parametrize("command", ['sh "~/x.sh"', 'A="~/x" sh x.sh', "PATH=/a:~bob/bin sh x.sh", "sh \\~/x.sh"])
def test_a_tilde_that_is_a_shell_s_to_read_is_not_written(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s", fix=True) == 1 and path.read_text() == before


def test_every_tilde_a_shell_would_fill_in(setup, home):
    path = setup("s", {"command": "PATH=/a:~:~/b sh ~ x"}, app="cursor")
    assert why.why("s", fix=True) == 0
    assert json.loads(path.read_text())["mcpServers"]["s"] == {"command": "sh", "args": [str(home), "x"], "env": {"PATH": f"/a:{home}:{home}/b"}}


@pytest.mark.parametrize("command", ["npx --linear abcdsecret77 no-such-program-here", "uvx --with abcdsecret77 x", "npx no-such-program-here@abcdsecret77"])
def test_the_value_of_an_option_is_not_taken_for_a_package(command, setup, monkeypatch, capsys):
    monkeypatch.setattr(why, "_on_path", lambda command, folders: f"/bin/{command}")
    path = setup("s", {"command": command}, app="cursor")
    path.write_text(path.read_text() + " // mine")
    assert why.why("s", fix=True) == 1
    out = capsys.readouterr().out
    assert "Put this there yourself" in out and "secret77" not in out, out


@pytest.mark.parametrize("command", ["A='a:~/b' sh x.sh", "sh (x)"])
def test_what_a_shell_reads_in_another_way_is_not_written(command, setup, capsys):
    path = setup("s", {"command": command}, app="cursor")
    before = path.read_text()
    assert why.why("s", fix=True) == 1 and path.read_text() == before
