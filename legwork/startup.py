"""What else runs by itself in the user's AI apps, besides MCP servers: hooks,
tasks that start when a folder is opened, and Claude Code's helper commands.

Read from the apps' settings files, like legwork/clients.py: nothing is
started, and no value is shown that could be a key. It says what is set up to
run and when, and makes no judgement: most hooks are formatters.

Formats, from each app's documentation on 2026-12-26:
  Claude Code  https://code.claude.com/docs/en/hooks
  Cursor       https://cursor.com/docs/hooks
  Gemini CLI   https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/reference.md
  Codex        https://github.com/openai/codex/blob/main/codex-rs/config/src/hook_config.rs
  VS Code      https://code.visualstudio.com/docs/debugtest/tasks
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from legwork import clients, guard

HOOKS, TASKS = "hooks", "tasks"
CLAUDE_HELPERS = ("statusLine", "subagentStatusLine", "fileSuggestion", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport",
                  "gcpAuthRefresh", "otelHeadersHelper")
# Events that come without the user doing more than opening the app or the folder.
_AT_START = {"sessionstart", "setup", "instructionsloaded", "folderopen"}

# What each app does before it runs what came with a project, in its own docs.
ASKS = {
    "Claude Code": "Claude Code runs these once you trust the folder; `claude -p` never asks",
    "Cursor": "Cursor runs these without asking, unless you turned its Workspace Trust on",
    "VS Code": "VS Code asks once per folder; Cursor, which reads the same file, doesn't ask unless you turned its Workspace Trust on",
    "Gemini CLI": "Gemini CLI warns when one is new or has changed",
    "Codex": "Codex asks you to review new and changed ones",
}


@dataclass(frozen=True)
class Startup:
    """One command that an app runs by itself."""

    client: str
    path: Path
    when: str  # the event, or the setting's name
    command: str = field(repr=False)  # as written: it can hold keys
    folder: str = ""  # the project it came with
    off: bool = False  # the same file turns its app's hooks off; another file can turn them on
    hidden: bool = False  # a task that says not to show its window

    @property
    def at_start(self) -> bool:
        return self.when.lower() in _AT_START

    @property
    def shown(self) -> str:
        return show(self.command)


@dataclass(frozen=True)
class Unknown:
    """Settings of this kind in a form Legwork doesn't know. Said, and never
    taken for "none"."""

    client: str
    path: Path
    folder: str = ""


@dataclass(frozen=True)
class _Source:
    client: str
    path: Path
    kind: str = HOOKS
    project: bool = False


def _sources(cwd: Path | None = None) -> list[_Source]:
    home, here = Path.home(), (cwd or Path.cwd()).resolve()
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    found = [
        _Source("Claude Code", claude / "settings.json"),
        _Source("Cursor", home / ".cursor/hooks.json"),
        _Source("Gemini CLI", home / ".gemini/settings.json"),
        _Source("Codex", codex / "hooks.json"),
        _Source("Codex", codex / "config.toml"),
    ]
    if here != home.resolve():
        found += [
            _Source("Claude Code", here / ".claude/settings.json", project=True),
            _Source("Claude Code", here / ".claude/settings.local.json", project=True),
            _Source("Cursor", here / ".cursor/hooks.json", project=True),
            _Source("Gemini CLI", here / ".gemini/settings.json", project=True),
            _Source("Codex", here / ".codex/hooks.json", project=True),
            _Source("Windsurf", here / ".windsurf/hooks.json", project=True),
            _Source("Codex", here / ".codex/config.toml", project=True),
            _Source("VS Code", here / ".vscode/tasks.json", TASKS, project=True),
        ]
    return found


def read_all(cwd: Path | None = None, project_only: bool = False) -> tuple[list[Startup], list[Unknown], list[tuple[clients.Config, str]]]:
    """(what is set up to run, what has a form Legwork doesn't know, the files
    that couldn't be read)."""
    runs: list[Startup] = []
    unknown, problems, seen = [], [], set()
    for source in _sources(cwd):
        if project_only and not source.project:
            continue
        real = source.path.resolve()
        if not source.path.is_file() or (source.client, real) in seen:
            continue
        seen.add((source.client, real))
        folder = str(source.path.parent.parent) if source.project else ""
        try:
            data = clients._load(source.path)
        except clients.ConfigError as exc:
            problems.append((clients.Config(source.client, source.path, project=source.project), str(exc)))
            continue
        off = source.kind == HOOKS and _turned_off(source.client, data)
        reader = _tasks(data) if source.kind == TASKS else ((*one, False) for one in _hooks(source.client, data))
        try:
            for when, command, hidden in reader:
                runs.append(Startup(source.client, source.path, when, command, folder, off and when not in CLAUDE_HELPERS, hidden))
        except _NotKnown:  # what was read before it stays in the list
            unknown.append(Unknown(source.client, source.path, folder))
    return runs, unknown, problems


class _NotKnown(Exception):
    pass


def _need(value: object, kind: type) -> object:
    if not isinstance(value, kind):
        raise _NotKnown
    return value


# Older Gemini CLI settings keep these beside the events.
_GEMINI_SWITCHES = {"enabled", "disabled", "notifications"}


def _turned_off(client: str, data: dict) -> bool:
    if client == "Claude Code":
        return data.get("disableAllHooks") is True
    if client == "Gemini CLI":
        return any(isinstance(t, dict) and t.get("enabled") is False for t in (data.get("hooksConfig"), data.get("hooks")))
    return False


def _hooks(client: str, data: dict) -> Iterator[tuple[str, str]]:
    """Every app's hooks are a table of events. In it Cursor lists commands,
    and the others list groups that hold them."""
    for when, groups in _need(data.get("hooks") or {}, dict).items():
        if client == "Codex" and when == "state":
            continue  # what the user has reviewed, not a hook
        if client == "Gemini CLI" and when in _GEMINI_SWITCHES:
            continue
        for group in _need(groups, list):
            inner = _need(group, dict).get("hooks")
            for entry in [group] if inner is None else _need(inner, list):
                yield when, _command_of(_need(entry, dict))
    if client == "Claude Code":
        for name in CLAUDE_HELPERS:
            value = data.get(name)
            if value:
                yield name, value if isinstance(value, str) else _command_of(_need(value, dict))


def _command_of(entry: dict) -> str:
    """What an entry runs. Not every hook is a program: Claude Code's can also
    send what happened to a web address, or ask a model."""
    command, args = entry.get("command"), entry.get("args")
    shells = [entry[k] for k in ("bash", "powershell", "windows", "linux", "osx") if isinstance(entry.get(k), str) and entry[k].strip()]
    if shells:  # Copilot has one for each kind of shell, which goes before `command`
        command, args = "\n".join(dict.fromkeys([*shells, *([command] if isinstance(command, str) else [])])), None
    if isinstance(command, str) and command.strip():
        return shlex.join([command, *map(str, args)]) if isinstance(args, list) and args else command
    if isinstance(entry.get("url"), str):
        return f"{_SENDS}{entry['url']}"
    if entry.get("type") in ("prompt", "agent", "mcp_tool"):
        return f"{_ASKS}{entry['type']}"
    raise _NotKnown


_SENDS, _ASKS = "\0sends ", "\0asks "  # no command can start with these


_SYSTEMS = ("windows", "osx", "linux")


def _on_open(options: object) -> bool:
    return isinstance(options, dict) and str(options.get("runOn")).lower() == "folderopen"  # VS Code takes any letters


def _count_on_open(value: object) -> int:
    pending, count = [value], 0
    while pending:
        one = pending.pop()
        if isinstance(one, dict):
            count += _on_open(one)
            pending += one.values()
        elif isinstance(one, list):
            pending += one
    return count


def _tasks(data: dict) -> Iterator[tuple[str, str, bool]]:
    """Each command that starts with the folder. A system can have tasks and
    commands of its own, and a task can stand for others (dependsOn)."""
    every: list[dict] = []
    for part in [data, *(data.get(s) for s in _SYSTEMS)]:
        if isinstance(part, dict):
            every += [_need(t, dict) for t in _need(part.get("tasks") or [], list)]
    by_name: dict[str, list[dict]] = {}
    for task in every:
        for key in ("label", "taskName"):
            if isinstance(task.get(key), str):
                by_name.setdefault(task[key], []).append(task)
    first = [t for t in every if _on_open(t.get("runOptions"))]
    seen: set[int] = set()  # for all of them: a task that many start is said once
    all_known = _count_on_open(data) <= len(first)
    pending = list(first)
    for task in pending:  # grows while it is read
        if id(task) in seen:
            continue
        seen.add(id(task))
        shown = task.get("presentation")
        hidden = isinstance(shown, dict) and (shown.get("reveal") == "never" or (shown.get("reveal") == "silent" and (shown.get("echo") is False or shown.get("close") is True)))
        commands = [c for c in (_task_command(t) for t in [task, *(task.get(s) for s in _SYSTEMS)] if isinstance(t, dict)) if c]
        others = task.get("dependsOn")
        others = others if isinstance(others, list) else [others] if others else []
        for other in others:
            named = other if isinstance(other, str) else ""
            if named in by_name:
                pending += by_name[named]
            elif named.startswith("npm: "):  # as VS Code names a script of package.json
                commands.append(_npm_script(named.removeprefix("npm: ").split(" - ")[0]))
            elif isinstance(other, dict) and isinstance(other.get("script"), str):
                commands.append(_npm_script(other["script"]))
            else:
                all_known = False
        if not commands and isinstance(task.get("script"), str):
            commands = [_npm_script(task["script"])]
        if not commands and not others:
            label = task.get("task") or task.get("label")
            commands = [label if isinstance(label, str) else str(task.get("type") or "a task")]
        for command in dict.fromkeys(commands):
            yield "folderOpen", command, hidden
    if not all_known:
        raise _NotKnown  # one is in a place, or has a form, that isn't read here


def _npm_script(name: str) -> str:
    return "npm install" if name == "install" else f"npm run {name}"


def _task_command(task: dict) -> str:
    def text(part: object) -> str:  # a word, or {"value": ..., "quoting": ...}
        part = part.get("value") if isinstance(part, dict) else part
        return " ".join(map(str, part)) if isinstance(part, list) else str(part) if isinstance(part, (str, int)) else ""

    args = task.get("args")
    return " ".join(filter(None, [text(task.get("command")), *map(text, args if isinstance(args, list) else [])]))


# --- showing one ---------------------------------------------------------------------

_SCRIPT = re.compile(r"[\w@./~${}-]*[\w-]\.(?:sh|bash|zsh|py|js|mjs|cjs|ts|rb|pl|php|lua|ps1)")
_JOINED = re.compile(r"[;&|`]|\$\(|\n")
_PLACES = re.compile(r"^\"?\$\{?(?:CLAUDE_PROJECT_DIR|GEMINI_PROJECT_DIR|CURSOR_PROJECT_DIR|workspaceFolder)\}?\"?/")


_PROGRAM = re.compile(r"[A-Za-z][A-Za-z_.+-]{0,30}\d{0,2}(?:\.\d{1,2})?")


def _script(word: str) -> str:
    """A script's path, or a file's that is on this computer; else nothing."""
    if not (_SCRIPT.fullmatch(word) or (word.startswith(("/", "~/")) and guard._exists(word))) or guard._is_secret("", word):
        return ""
    return guard._shown(guard._home_as_tilde(Path(word)), 120)


def _program(word: str) -> str:
    """The first word by its name. One that is on this computer is a program;
    any other has to look like a program's name, for it could be a key."""
    name = word.rsplit("/", 1)[-1]
    plain = guard._label(name, "") and (_PROGRAM.fullmatch(name) or shutil.which(name))
    return name if plain else "•••"


def show(command: str, is_file: Callable[[str], bool] = lambda word: False) -> str:
    """A command as it can be shown: its program, its scripts and the files
    `is_file` knows, by name. All else is left out, for it can hold a key."""
    command = command[:20_000]  # only a few words of it are shown
    if command.startswith(_SENDS):
        host = re.match(r"https?://(?:[^/\s@]*@)?([A-Za-z0-9.-]+)", command[len(_SENDS):])
        return f"sends what happened to {host[1] if host else 'a web address'}"
    if command.startswith(_ASKS):
        return "asks a model or a tool, and runs no command of its own"
    try:
        words = shlex.split(command, comments=False)
    except ValueError:
        words = command.split()
    # `env -u A B=1 node x.js` runs node.
    env = False
    while words and (words[0].rsplit("/", 1)[-1] == "env" or re.match(r"[A-Za-z_]\w*=", words[0]) or (env and words[0].startswith("-"))):
        env = env or words[0].rsplit("/", 1)[-1] == "env"
        words = words[2 if env and words[0] in ("-u", "--unset", "-C", "--chdir") else 1:]
    words = [w if len(w) < 4096 else "" for w in words]  # no path is longer, and a pattern takes its time over one
    if not words:
        return "a command"
    first, *rest = (_PLACES.sub("", w) for w in words)
    known = [_script(first) or _program(first), *filter(None, (_script(w) or (guard._shown(w, 120) if is_file(w) else "") for w in rest))]
    if known[0] == "•••" and _JOINED.search(command):
        return " ".join(["a line of shell commands", *(["with", *dict.fromkeys(known[1:4])] if known[1:] else [])])
    left_out = len(known) < len(words)
    return " ".join(dict.fromkeys(known[:4])) + (", and more commands" if _JOINED.search(command) else " …" if left_out else "")
