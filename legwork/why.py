"""`legwork why`: why an MCP server doesn't start.

An app says "failed" or "Connection closed", and leaves it at that. The
reason is nearly always written down already: the app keeps what the server
said before it ended, in a log of its own. Of five servers broken on purpose
Claude Code named the cause of one on the screen, and had three more in its
log (2027-01-01). So this reads the last attempt there, and the entry in the
config, and says what is wrong and what to do. It starts nothing.

With --start it starts one server as the app does, with the same access, and
looks at what it says itself: for when no log has the answer.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from legwork import clients, protect
from legwork.guard import _shown

# --- what the apps wrote down ---------------------------------------------------------


@dataclass
class Attempt:
    """The last time an app started it."""

    at: float
    text: str
    worked: bool
    path: list[str] = field(default_factory=list)  # where the app looks for programs, if it says


LAST_BYTES = 400_000


def _tail(file: Path) -> str:
    with file.open("rb") as open_file:
        open_file.seek(max(0, file.stat().st_size - LAST_BYTES))
        return open_file.read().decode("utf-8", "replace")


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _newest(files: Iterator[Path]) -> list[Path]:
    found = []
    for file in files:
        with contextlib.suppress(OSError):
            if file.stat().st_size:
                found.append((file.stat().st_mtime, file))
    return [file for _, file in sorted(found, reverse=True, key=lambda one: one[0])[:5]]


def _claude_code(name: str) -> Attempt | None:
    home = Path.home()
    root = home / "Library/Caches/claude-cli-nodejs" if platform.system() == "Darwin" else Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "claude-cli-nodejs"
    last: Attempt | None = None
    for file in _newest(f for folder in root.glob("*/mcp-logs-*") if _plain(folder.name.removeprefix("mcp-logs-")) == _plain(name) for f in folder.glob("*.jsonl")):
        said: list[tuple[float, str]] = []
        for line in _tail(file).splitlines():
            with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                one = json.loads(line)
                text = str(one.get("error") or one.get("debug") or "")
                if text.startswith("Starting connection"):
                    said = []
                said.append((datetime.fromisoformat(one["timestamp"].replace("Z", "+00:00")).timestamp(), text))
        if not any(t.startswith(("Starting connection", "Connection failed", "Successfully connected")) for _, t in said):
            continue
        text = "\n".join(t.removeprefix("Server stderr: ") for _, t in said)
        attempt = Attempt(said[0][0], text, "Successfully connected" in text and "Connection failed" not in text)
        if last is None or attempt.at > last.at:
            last = attempt
    return last


_BEGINS = re.compile(r"^.*(?:Initializing server|Starting new stdio process|Creating transport).*$", re.MULTILINE)
_WHEN = re.compile(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(\.\d+)?(Z)?")


def _by_lines(file: Path, works: str) -> Attempt | None:
    text = _tail(file)
    begins = [m.start() for m in _BEGINS.finditer(text)]
    text = text[begins[-1]:] if begins else text
    when = _WHEN.search(text)
    at = file.stat().st_mtime
    if when:
        with contextlib.suppress(ValueError):
            at = datetime.fromisoformat(f"{when[1]}T{when[2]}" + ("+00:00" if when[4] else "")).timestamp()
    path = re.search(r"paths: \[(.*?)\]\s*\n", text, re.DOTALL)
    return Attempt(at, text, re.search(works, text) is not None, re.findall(r"'([^'\n]+)'", path[1]) if path else [])


def _claude_desktop(name: str) -> Attempt | None:
    home = Path.home()
    root = home / "Library/Logs/Claude" if platform.system() == "Darwin" else home / ".config/Claude/logs"
    for file in _newest(f for f in root.glob("mcp-server-*.log") if _plain(f.stem.removeprefix("mcp-server-")) == _plain(name)):
        return _by_lines(file, r"Message from server: ")
    return None


def _cursor(name: str) -> Attempt | None:
    home = Path.home()
    root = home / "Library/Application Support/Cursor/logs" if platform.system() == "Darwin" else home / ".config/Cursor/logs"
    for file in _newest(f for f in root.glob("*/mcp-server-*.log") if _plain(f.stem.removeprefix("mcp-server-")) in (_plain(name), _plain(f"user {name}"), _plain(f"project {name}"))):
        return _by_lines(file, r"Successfully connected|Found \d+ tools")
    return None


_LOGS = {clients.CLAUDE_CODE: _claude_code, clients.CLAUDE_DESKTOP: _claude_desktop, "Cursor": _cursor}


def last_attempt(server: clients.Server) -> Attempt | None:
    try:
        return _LOGS[server.client](server.name) if server.client in _LOGS else None
    except OSError:
        return None


# --- what is wrong -------------------------------------------------------------------------


@dataclass
class Cause:
    what: str
    do: str = ""
    said: str = ""  # the words it is known by
    entry: dict | None = None  # the entry that would work, where that is sure


_TAKES_NODE = {"npx", "npm", "pnpm", "yarn"}  # programs that start with `env node`


def _on_path(command: str, folders: list[str]) -> str | None:
    return shutil.which(command, path=os.pathsep.join(folders))


def _not_found(server: clients.Server, command: str, said: str = "") -> Cause:
    here = shutil.which(command)
    shown = _shown(command, 80)
    if not here:
        how = {"npx": "install Node.js", "node": "install Node.js", "npm": "install Node.js", "uvx": "install uv: https://docs.astral.sh/uv/", "uv": "install uv: https://docs.astral.sh/uv/", "docker": "install Docker, or start it once"}.get(command, "install it, or write its whole path in the config")
        return Cause(f"{shown} isn't installed, or isn't where programs are looked for", how, said)
    # It is there for the terminal and not for the app.
    entry = None
    if server.command == command and not server.shared:
        entry = clients.with_command(server, [here, *server.args], protected=any(n.startswith(clients.PASS_PREFIX) for n in server.env))
        if command in _TAKES_NODE and (node := shutil.which("node")):
            key = "environment" if "environment" in entry or server.client == "opencode" else "env"
            if "PATH" not in (entry.get(key) or {}):
                entry[key] = {**(entry.get(key) or {}), "PATH": os.pathsep.join(dict.fromkeys([str(Path(node).parent), str(Path(here).parent), "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))}
    return Cause(f"{server.client} can't find {shown}. Your terminal can: it is at {protect._tilde(here)}", f"write that path as its command in {protect._tilde(server.path)}", said, entry)


def _line_with(text: str, match: re.Match) -> str:
    start, end = text.rfind("\n", 0, match.start()) + 1, text.find("\n", match.end())
    return text[start: end if end >= 0 else len(text)].strip()


_A_NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
_RULES: list[tuple[str, str, str]] = [
    (r"Cannot connect to the Docker daemon|docker daemon (?:is not )?running", "Docker isn't running", "start Docker, then restart the app"),
    (r"Cannot find module '(/[^']+)'|can't open file '(/?[^']+)'|Cannot find module \"(/[^\"]+)\"", "the file it should start isn't there: {0}", "correct the path in {config}"),
    (r"npm (?:error|ERR!) code E404|(?:was|were) not found in the package registry|No matching distribution found for (\S+)", "its package doesn't exist under that name, or only with a sign-in", "look up the right name; the config has {package}"),
    (r"npm (?:error|ERR!) could not determine executable to run", "the package has no program in it that npx could start", "look up how it is started in its README; the config has {package}"),
    (r"EBADENGINE|Unsupported engine|requires (?:a )?Node(?:\.js)? ?(?:version )?[v>=^ ]*(\d+)|does not provide an export named|ReferenceError: (?:File|ReadableStream|fetch) is not defined|No such built-in module: node:", "its Node is too old for it", "install a newer Node.js. Node that the app finds can be another one than your terminal's"),
    (r"requires-python|requires Python ?[><=~ ]*([\d.]+)|No interpreter found for Python", "it needs another version of Python", "with uvx: put \"--python\", \"3.12\" before its name"),
    (r"Cannot find (?:module|package) '([^'/.][^']*)'|ModuleNotFoundError: No module named '([^']+)'|Error \[ERR_MODULE_NOT_FOUND\]", "a part that it needs is missing: {0}", "{reinstall}"),
    (rf"\b({_A_NAME})\b[^\n]{{0,60}}?\b(?:(?:is|are|must be|was|has to be)\s+)?(?:required|not set|missing|not defined|not provided|undefined|must be set|be set)\b|(?:missing|required|set|provide|need|expected)\b[^\n]{{0,60}}?\b({_A_NAME})\b",
     "its setting {0} isn't there", "put it under \"env\" in {config}, as \"{0}\": \"…\""),
    (r"\b(?:401|403)\b[^\n]{0,40}|(?:bad credentials|invalid (?:api[ _-]?key|token|credentials)|unauthori[sz]ed|authentication failed|invalid_grant|token (?:has )?expired)", "the service refused its key or sign-in", "renew the key, or sign in again in the app"),
    (r"(?:EADDRINUSE|address already in use)(?:[^\n]*:(\d+))?", "the port it wants is taken: {0}", "end the other program, often an older copy of the same server, or give this one another port"),
    (r"(?:ECONNREFUSED|Connection refused)(?:[^\n]*?((?:127\.0\.0\.1|localhost|::1)[: ]\d+))?", "a program it has to reach isn't running{at}", "start it first, such as the database or the app that the server belongs to"),
    (r"403 Refused by Legwork", "Legwork refused it the internet", "see what was refused: legwork audit"),
    (r"getaddrinfo (?:ENOTFOUND|EAI_AGAIN) (\S+)|ETIMEDOUT|ENETUNREACH|network is unreachable|Could not resolve host", "it can't reach the internet, or its service: {0}", "look at your connection, VPN or proxy, and at the address in the config"),
    (r"(?:EACCES|Permission denied|EPERM|Operation not permitted)(?:[^\n]*?(/[^\s'\":,]+))?", "it isn't allowed to use {0}", "look at who owns it. On a Mac, folders such as Documents also need a yes under Privacy & Security"),
    (r"is not valid JSON|Unexpected token [^\n]* in JSON|JSON\.parse|invalid JSON|Failed to parse (?:JSON|message)", "it writes ordinary text where only the protocol may be", "that is the server's fault: look for a newer version, or an option such as --quiet"),
    (r"CONNECT_TIMEOUT|connection timed out|Request timed out|-32001|timeout triggered", "it didn't answer in time", "the first start often downloads much: try once more.{longer}"),
]


def _read_rules(server: clients.Server, text: str) -> Iterator[Cause]:
    package = next((a for a in server.args if not a.startswith("-")), "")
    config = protect._tilde(server.path)
    program = Path(server.command).name
    reinstall = ("npx can hold a half-finished copy. Remove the folder ~/.npm/_npx, and it is fetched again" if program == "npx" else "in a terminal: uv cache clean, and it is fetched again" if program in ("uvx", "uv")
                 else "install what the project needs, such as with npm install, in its folder" if program == "node" else "install it in the Python that the config names")
    for pattern, what, do in _RULES:
        if not (match := re.search(pattern, text, re.IGNORECASE if not pattern.startswith(r"\b([A-Z]") else 0)):
            continue
        found = next((g for g in match.groups() if g), "")
        if server.remote and what.startswith(("a program it has to reach", "it can't reach")):
            what, do = "nobody answers at its address", "look at the address in {config}, and whether you need a VPN for it"
        if "{0}" in what and not found:
            what = re.sub(r"(?:: |\s)?\{0\}", "", what) if ": {0}" in what else what.replace("{0}", "something")
        at = f" ({found})" if found else ""
        longer = " Or give it longer: MCP_TIMEOUT=60000 claude" if server.client == clients.CLAUDE_CODE else ""
        fill = {"{0}": _shown(found, 120), "{config}": config, "{package}": _shown(package, 80) or "no name", "{reinstall}": reinstall, "{at}": _shown(at, 60), "{longer}": longer}
        for name, value in fill.items():
            what, do = what.replace(name, value), do.replace(name, value)
        yield Cause(what, do, _line_with(text, match))


def from_words(server: clients.Server, text: str) -> Cause | None:
    """The cause, by what the app or the server said."""
    if match := re.search(r"spawn (\S+) ENOENT|Executable not found in \$PATH: \\?\"([^\"\\]+)|exec: \"([^\"]+)\": executable file not found|(?:^|\n)(?:[\w/]*sh: )?(?:line \d+: )?([\w.-]+): command not found|env: ([\w.-]+): No such file", text):
        command = next(g for g in match.groups() if g)
        if "/" not in command:
            return _not_found(server, command, _line_with(text, match))
        return Cause(f"the program it should start isn't there: {_shown(protect._tilde(command), 120)}", f"correct the path in {protect._tilde(server.path)}", _line_with(text, match))
    return next(_read_rules(server, text), None)


_TO_FILL_IN = re.compile(r"<[^>]*>|\[[^\]]*\]|\{[A-Z_ ]+\}|your[-_ ].*|.*[-_ ]here|x{4,}|\*{3,}|\.{3}|change[-_ ]?me|replace[-_ ]?(?:me|this|with).*|(?:sk|ghp|xoxb)-?_?(?:\.{3}|x{3,}).*|api[-_ ]?key|/path/to/.*|/users/(?:your|username|me|name)[-_/].*", re.IGNORECASE)


def from_entry(server: clients.Server, attempt: Attempt | None) -> Iterator[Cause]:
    """What can be seen without anybody having said it. Only what is surely
    wrong: a server can have an argument that looks odd."""
    config = protect._tilde(server.path)
    words = protect.original(server) or [server.command, *server.args]
    for name, value in server.settings.items():
        if not value.strip():
            yield Cause(f"its setting {_shown(name, 60)} is empty", f"fill it in, in {config}")
        elif _TO_FILL_IN.fullmatch(value.strip()):
            yield Cause(f"its setting {_shown(name, 60)} still has the example from the instructions", f"put your own in its place, in {config}")
    for word in words[1:]:
        value = word.partition("=")[2] if word.startswith("-") else word
        if _TO_FILL_IN.fullmatch(value) and value.startswith(("/", "<")):
            yield Cause(f"an argument still has the example from the instructions: {_shown(value, 80)}", f"put your own in its place, in {config}")
        elif value.startswith("~/"):
            yield Cause(f"{_shown(value, 80)} is taken as it stands: apps don't know ~ in an argument", f"write the whole path in {config}: {_shown(str(Path(value).expanduser()), 200)}")
        elif re.fullmatch(r"/[^:*?\"<>|]+\.(?:m?[jt]s|cjs|py)", value) and not Path(value).exists():
            yield Cause(f"the file it should start isn't there: {_shown(protect._tilde(value), 120)}", f"correct the path in {config}")
    command = words[0]
    if "$" in command or "{" in command:
        return
    if "/" in command:
        path = Path(command).expanduser()
        if path.is_absolute() and not path.exists():
            yield Cause(f"the program it should start isn't there: {_shown(protect._tilde(path), 120)}", f"correct the path in {config}")
        elif path.is_absolute() and not os.access(path, os.X_OK):
            yield Cause(f"its program may not be run: {_shown(protect._tilde(path), 120)}", f"chmod +x {_shown(str(path), 200)}")
    elif attempt and attempt.path and not _on_path(command, attempt.path) or not shutil.which(command):
        yield _not_found(server, command)


# --- starting it ---------------------------------------------------------------------------


def start(server: clients.Server, attempt: Attempt | None, seconds: float = 45) -> tuple[bool, str, Cause | None]:
    """(whether it works, what to say of it, the cause)."""
    words = protect._filled(server, [server.command, *server.args])
    path = os.pathsep.join(attempt.path) if attempt and attempt.path else os.environ.get("PATH", "")
    env = {**protect._plain_env(), "PATH": path, **server.env}
    program = shutil.which(words[0], path=env["PATH"]) if "/" not in words[0] else words[0]
    if not program or not os.access(program, os.X_OK):
        return False, "", _not_found(server, words[0]) if "/" not in words[0] else Cause(f"the program it should start isn't there: {_shown(words[0], 120)}", f"correct the path in {protect._tilde(server.path)}")
    folder = server.entry.get("cwd") if isinstance(server.entry.get("cwd"), str) else None
    began = time.monotonic()
    try:
        running = subprocess.Popen([program, *words[1:]], env=env, cwd=folder or protect._cwd(server), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        return False, "", Cause(f"it can't be started: {exc.strerror}")
    lines: queue.Queue[bytes | None] = queue.Queue()
    errors: list[bytes] = []

    def read() -> None:
        for line in running.stdout:
            lines.put(line[:100_000])
        lines.put(None)

    def read_errors() -> None:
        for line in running.stderr:
            if len(errors) < 2000:
                errors.append(line[:2000])
    threads = [threading.Thread(target=one, daemon=True) for one in (read, read_errors)]
    [one.start() for one in threads]
    noise, tools, ended = [], None, False

    def send(**message: object) -> None:
        with contextlib.suppress(OSError):
            running.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
            running.stdin.flush()
    try:
        send(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "legwork", "version": "0"}})
        while time.monotonic() - began < seconds and tools is None:
            try:
                line = lines.get(timeout=max(0.1, seconds - (time.monotonic() - began)))
            except queue.Empty:
                break
            if line is None:
                ended = True
                break
            try:
                said = json.loads(line)
            except ValueError:
                noise.append(line.decode("utf-8", "replace").strip())
                continue
            if isinstance(said, dict) and said.get("id") == 1:
                if "error" in said:
                    return False, "", from_words(server, json.dumps(said["error"])) or Cause("it refused the first question of the protocol", "look for a newer version of it", json.dumps(said["error"]))
                send(method="notifications/initialized")
                send(id=2, method="tools/list", params={})
            elif isinstance(said, dict) and said.get("id") == 2:
                listed = (said.get("result") or {}).get("tools") if isinstance(said.get("result"), dict) else None
                tools = len(listed) if isinstance(listed, list) else 0
        took = time.monotonic() - began
        if tools is None and ended:
            threads[1].join(2)
    finally:
        for how in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(running.pid, how)
            with contextlib.suppress(subprocess.TimeoutExpired):
                running.wait(timeout=3)
    talk = [one for one in noise if one]
    if tools is not None:
        said = f"it starts, in {took:.1f} s, and has {tools} tools"
        if talk:
            return True, said, Cause("it writes ordinary text where only the protocol may be, and some apps end it for that", "look for a newer version, or an option such as --quiet", talk[0])
        return True, said, Cause("it took long to start, and an app may not wait so long", "start it once more: what was downloaded is kept") if took > 25 else None
    text = b"".join(errors).decode("utf-8", "replace") + "\n" + "\n".join(talk)
    if cause := from_words(server, text):
        return False, "", cause
    last = next((line for line in reversed(text.splitlines()) if line.strip()), "")
    if ended:
        return False, "", Cause(f"it ended by itself (number {running.returncode})" + ("" if last else " and said nothing"), "ask whoever makes it; the last words help them" if last else "look at its README for what it needs", last)
    if talk:
        return False, "", Cause("it writes ordinary text and doesn't speak the protocol", "its command may start another program than the server: look at its README", talk[0])
    return False, "", Cause(f"it said nothing for {int(seconds)} s", "it may wait for something, such as a sign-in in a browser. Run its command in a terminal to see", last)


# --- the screen ------------------------------------------------------------------------------


def _without_secrets(server: clients.Server, text: str) -> str:
    from legwork import back, chips

    for value in sorted({*server.env.values(), *server.headers.values()}, key=len, reverse=True):
        if len(value) >= 6:
            text = text.replace(value, "•••")
    return back._MORE_KEYS.sub("•••", chips._HOLDS_ONE.sub("•••", text))


def _say(server: clients.Server, cause: Cause, mark: str) -> None:
    print(f"  {mark} {_shown(server.name, 60)} ({server.client}): {_shown(_without_secrets(server, cause.what), 300)}")
    if cause.said:
        said = re.sub(r"^\d{4}-\d\d-\d\d[T ]\S+ (?:\[[^\]]*\] )*", "", " ".join(_without_secrets(server, cause.said).split()))
        print(f"      it said: {_shown(said, 220)}")
    if cause.do:
        print(f"      → {_shown(_without_secrets(server, cause.do), 400)}")
    if cause.entry:
        print(f"      → or let Legwork do it: {protect._command('why', server.name)} --fix")


def _ago(at: float) -> str:
    from legwork.back import _ago as ago

    return ago(at, time.time())


def why(name: str | None = None, app: str | None = None, really: bool = False, fix: bool = False) -> int:
    servers, problems = clients.read_all()
    if name is not None:
        matches = protect._find(name, app)
        if not matches:
            return 1
        servers = matches
    elif really or fix:
        protect._err("name the server")
        return 2
    for config, reason in problems if name is None else ():
        print(f"  ✗ {config.client}: none of its servers starts, for its config can't be read: {reason} ({protect._tilde(config.path)})")
    spoiled = _not_strict(servers)
    for path, (client, where) in spoiled.items():
        print(f"  ✗ {client}: its config isn't valid JSON, at {where}. {client} may then start none of the servers in it. Often it is a comma too many, or a remark ({protect._tilde(path)})")
    if not servers:
        print("No MCP server is set up in your AI apps." if not problems else "")
        return 1 if problems else 0
    bad, good, silent, off = [], [], [], []
    for server in servers:
        if server.off:
            off.append(server)
            continue
        attempt = last_attempt(server)
        causes = [] if server.remote else list(from_entry(server, attempt))
        if attempt and not attempt.worked and (read := from_words(server, attempt.text)):
            # What was said and what can be seen are often the same thing.
            causes = [read, *(c for c in causes if c.what.partition(":")[0] != read.what.partition(":")[0] and not (c.entry and read.entry))]
        unclear = bool(attempt and not attempt.worked and not causes)
        if attempt and attempt.worked and not any(c.what.startswith("the ") for c in causes):
            good.append((server, attempt))
        elif causes:
            bad.append((server, attempt, causes))
        elif unclear:
            bad.append((server, attempt, [Cause("it ended, and no reason was written down", f"start it here and see: {protect._command('why', server.name)} --start" if not server.remote else "look at the address in the config, and sign in again in the app")]))
        else:
            silent.append(server)
    if fix:
        return _fix(bad, good, name or "")
    if really:
        return _start(servers)
    for server, attempt, causes in bad:
        seen = set()
        for cause in causes[:3]:
            if cause.what not in seen:
                seen.add(cause.what)
                _say(server, cause, "✗")
        if attempt:
            print(f"      {server.client} last tried {_ago(attempt.at)} ago")
    for server, attempt in good:
        print(f"  ✓ {_shown(server.name, 60)} ({server.client}): it worked {_ago(attempt.at)} ago")
    if silent:
        print(f"  ? no record of a start, and nothing wrong to see: {_shown(', '.join(f'{s.name} ({s.client})' for s in silent), 600)}")
        local = next((s for s in silent if not s.remote), None)
        if local:
            print(f"      to start one here and see: {protect._command('why', local.name)} --start")
    if off and name:
        print(f"  – {_shown(off[0].name, 60)} ({off[0].client}): it is switched off in its config")
    print("\nLegwork read the configs and the apps' own logs. It started nothing and sent nothing." if name is None else "")
    return 1 if bad or spoiled or problems and name is None else 0


def _not_strict(servers: list[clients.Server]) -> dict[Path, tuple[str, str]]:
    """Configs that Legwork can read and their app can't: a comma after the
    last entry is enough. Cursor and VS Code don't mind one."""
    found = {}
    for server in servers:
        if server.client not in (clients.CLAUDE_DESKTOP, clients.CLAUDE_CODE) or server.path.suffix != ".json" or server.path in found:
            continue
        with contextlib.suppress(OSError):
            try:
                json.loads(server.path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as exc:
                found[server.path] = (server.client, f"line {exc.lineno}, character {exc.colno}")
            except ValueError:
                pass
    return found


def _start(servers: list[clients.Server]) -> int:
    if len(servers) > 1:
        protect._err(f"several apps have it: {', '.join(s.client for s in servers)}. Name one with --app")
        return 2
    server = servers[0]
    if server.remote:
        print("It runs on another computer, so there is nothing to start here.")
        return 1
    if server.shared:
        print("This config came with the project, and whoever wrote that wrote the command. Legwork doesn't start it with your access. In the sandbox: " + protect._command("protect", server.name))
        return 1
    print(f"Starting {_shown(server.name, 60)} as {server.client} does, with the same access …", flush=True)
    works, said, cause = start(server, last_attempt(server))
    if said:
        print(f"  ✓ {said}")
    if cause:
        _say(server, cause, "!" if works else "✗")
    if works and not cause:
        print(f"      If {server.client} still shows it as failed: restart {server.client}.")
    return 0 if works else 1


def _fix(bad: list, good: list, name: str) -> int:
    for server, _, causes in bad:
        for cause in causes:
            if cause.entry is None:
                continue
            if not clients.can_write(server.path):
                print(f"Legwork can't change {protect._tilde(server.path)} without losing its comments. Put this there yourself: \"command\": {json.dumps(cause.entry.get('command'))}")
                return 1
            if not protect._may_write(server):
                return 1
            try:
                backup = clients.replace(server, cause.entry)
            except (clients.ConfigError, OSError) as exc:
                print(f"✗ the config was not changed: {exc if isinstance(exc, clients.ConfigError) else exc.strerror}")
                return 1
            command = cause.entry.get("command")
            print(f"✓ {_shown(server.name, 60)} ({server.client}) now starts {_shown(protect._tilde(command[0] if isinstance(command, list) else str(command)), 120)}. The old config is in {protect._tilde(backup)}. Restart {server.client}.")
            return 0
    print(f"There is nothing that Legwork can surely repair by itself. What is wrong: {protect._command('why', name)}")
    return 1
