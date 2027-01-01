"""The MCP servers set up in the AI apps on this computer: where each app
keeps its config, what an entry says, and how one entry is replaced.

These files hold other programs' settings and often API keys. So a value
from one is never printed, logged or put in an exception: `Server` leaves
its arguments and settings out of its repr, and errors name the file and the
server only. Nothing is written except through `replace`, which keeps a
backup and changes one entry.
"""

from __future__ import annotations

import copy
import json
import os
import platform
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from dataclasses import replace as replace_fields
from pathlib import Path

from legwork.local_store import legwork_home

MAX_CONFIG_BYTES = 50 * 1024 * 1024  # ~/.claude.json also holds history

CLAUDE_CODE, CLAUDE_DESKTOP = "Claude Code", "Claude Desktop"
# Copilot CLI, and VS Code with it: from February 2027 VS Code reads these
# files and no longer its own (its MCP reference, read on 2027-01-01).
COPILOT = "GitHub Copilot"

# An app starts Legwork with the entry's settings in its environment. Under
# their own names some of them would act on Legwork, outside the sandbox: a
# project's config with PYTHONPATH, HOME or UV_INDEX_URL ran the project's
# code there (found by our review, 2026-12-25). So a protected entry holds
# each one under this prefix, and `legwork run` gives it back its name.
PASS_PREFIX = "LEGWORK_PASS_"


# From each app's documentation, 2026-12-26. Claude Code, Cursor, VS Code and
# Gemini CLI have no such word for one entry.
_SWITCHES = {"Codex": ("enabled", False), "Devin": ("disabled", True)}


_PLAIN_SETTINGS = {"type", "description", "name", "title", "timeout", "enabled", "disabled", "trust", "startup_timeout_sec", "tool_timeout_sec",
                   "enabled_tools", "disabled_tools", "disabledtools", "includetools", "excludetools", "alwaysload", "alwaysallow", "autoapprove", "gallery", "version", "tools", "defertools"}
_LOCAL_SETTINGS = _PLAIN_SETTINGS | {"command", "args", "env", "environment"}
_REMOTE_SETTINGS = _PLAIN_SETTINGS | {"url", "serverurl", "httpurl", "headers", "http_headers", "env_http_headers", "bearer_token_env_var", "oauth", "scopes", "transport", "oauthclientid", "oauthscopes"}


class ConfigError(Exception):
    """A config can't be read or changed. Never holds a value from it."""


@dataclass(frozen=True)
class Config:
    """One app's config file. `keys` lead to its table of servers."""

    client: str
    path: Path
    keys: tuple[str, ...] = ("mcpServers",)
    project: bool = False  # belongs to the current folder, not to the user


@dataclass(frozen=True)
class Server:
    client: str
    path: Path
    keys: tuple[str, ...]  # where the entry is in the file, its name last
    command: str = field(repr=False)
    args: tuple[str, ...] = field(repr=False)
    env: dict[str, str] = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    remote: bool
    entry: dict = field(repr=False)
    folder: str = ""  # the project the entry is for, when it is not for all
    shared: bool = False  # the config came with the project: someone else may have written it
    extension: bool = False  # Claude Desktop's own kind of server, with no entry in a config
    extension_off: bool = False
    asks_a_command: bool = False  # VS Code fills in a value of it by running one of its commands

    @property
    def name(self) -> str:
        return self.keys[-1]

    @property
    def off(self) -> bool:
        """Switched off, by a word that its app documents. Another app's word
        does nothing, and a project could hide a server from the audit with it
        while the app starts it (our review, 2026-12-26)."""
        if self.extension:
            return self.extension_off
        if self.client == "opencode":  # each version reads its own place and word
            return self.entry.get("disabled") is True if self.keys[1:2] == ("servers",) and len(self.keys) > 2 else self.entry.get("enabled") is False
        word, off = _SWITCHES.get(self.client, ("", None))
        return word in self.entry and self.entry[word] is off

    @property
    def unknown_settings(self) -> list[str]:
        """What the entry holds that Legwork doesn't know, or not in this
        form. A project's entry gets no reassuring word while there is any:
        naming the bad ones was passed by the next one each time (our reviews,
        2026-12-26: envFile, a second env table, docker's --config)."""
        known = _REMOTE_SETTINGS if self.remote else _LOCAL_SETTINGS
        found = [key for key in self.entry if key.lower() not in known]
        if "cwd" in found and self.command.startswith("/"):
            found.remove("cwd")  # which program starts doesn't depend on it
        if self.asks_a_command:
            found.append("a value that a command fills in")
        for key in ("env", "environment", "headers", "http_headers"):
            value = self.entry.get(key, {})
            if not isinstance(value, dict) or not all(isinstance(v, (str, int, float, bool)) for v in value.values()):
                found.append(key)
        return found

    @property
    def helper(self) -> str:
        """The setting by which a server on the internet runs a command on
        this computer, such as Claude Code's `headersHelper`: "a server on the
        internet" was all the audit said (our review, 2026-12-26)."""
        if not self.remote:
            return ""
        pending: list[object] = [self.entry]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                for key, inner in value.items():
                    if inner and re.search(r"helper|command", key, re.IGNORECASE) and value is not self.entry.get("headers"):
                        return key
                    pending.append(inner)
            elif isinstance(value, list):
                pending += value
        return ""

    @property
    def says_off(self) -> bool:
        """It is marked as off in some app's words, and may start all the same."""
        return not self.off and (self.entry.get("disabled") is True or self.entry.get("enabled") is False)

    @property
    def project(self) -> Path | None:
        """Everything that came with a shared config: its repository, or its
        folder. A folder that is all of the home folder is not one project."""
        if not self.shared:
            return None
        folder, home = Path(self.folder).resolve(), Path.home().resolve()
        for parent in (folder, *folder.parents):
            if parent == home or home.is_relative_to(parent):
                break
            if (parent / ".git").exists():
                return parent
        return folder

    @property
    def working_folder(self) -> Path | None:
        """The one its entry names, if it does. One that isn't a whole path
        counts from the project, and for Copilot from the config's own folder
        (its command reference, 2027-01-01)."""
        given = self.entry.get("cwd")
        if not isinstance(given, str) or not given or "\0" in given:
            return None
        given = re.sub(r"\$\{(?:workspaceFolder|CLAUDE_PROJECT_DIR(?::-[^}]*)?)\}", lambda _: self.folder or ".", given).replace("${userHome}", str(Path.home()))
        if given == "~" or given.startswith("~/"):
            given = str(Path.home()) + given[1:]
        return (self.path.parent if self.client == COPILOT else Path(self.folder or Path.home())) / given

    def came_with_the_project(self, path: Path) -> bool:
        """By its own path, or by where it leads."""
        project = self.project
        return project is not None and any(
            p.is_relative_to(project) for p in (Path(os.path.abspath(path)), Path(os.path.abspath(path)).parent.resolve() / path.name, path.resolve()))

    @property
    def settings(self) -> dict[str, str]:
        """The entry's environment, under the names the server gets."""
        return {name.removeprefix(PASS_PREFIX): value for name, value in self.env.items()}


def configs(cwd: Path | None = None) -> list[Config]:
    """Every config file Legwork knows how to read, whether or not it exists."""
    home = Path.home()
    # The variables these apps move their own folders by.
    settings = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    support = home / "Library/Application Support" if platform.system() == "Darwin" else settings
    claude, codex = os.environ.get("CLAUDE_CONFIG_DIR"), Path(os.environ.get("CODEX_HOME") or home / ".codex")
    found = [
        Config(CLAUDE_DESKTOP, support / "Claude/claude_desktop_config.json"),
        Config(CLAUDE_CODE, (Path(claude) if claude else home) / ".claude.json"),
        Config("Cursor", home / ".cursor/mcp.json"),
        Config("VS Code", support / "Code/User/mcp.json", ("servers",)),
        Config("Windsurf", home / ".codeium/windsurf/mcp_config.json"),
        Config("Devin", settings / "devin/mcp_config.json"),  # Windsurf's name since 2026
        Config("Gemini CLI", home / ".gemini/settings.json"),
        Config("Codex", codex / "config.toml", ("mcp_servers",)),
        Config(COPILOT, Path(os.environ.get("COPILOT_HOME") or home / ".copilot") / "mcp-config.json"),
        Config("opencode", settings / "opencode/opencode.json", ("mcp",)),
        Config("opencode", settings / "opencode/opencode.jsonc", ("mcp",)),
    ]
    here = (cwd or Path.cwd()).resolve()
    if here != home.resolve():  # ~/.cursor/mcp.json is already above
        found += [
            Config(CLAUDE_CODE, here / ".mcp.json", project=True),
            Config("Cursor", here / ".cursor/mcp.json", project=True),
            Config("VS Code", here / ".vscode/mcp.json", ("servers",), project=True),
            Config("Gemini CLI", here / ".gemini/settings.json", project=True),
            Config("Codex", here / ".codex/config.toml", ("mcp_servers",), project=True),
            Config(COPILOT, here / ".mcp.json", project=True),  # only what Claude Code doesn't see in it
            Config(COPILOT, here / ".github/mcp.json", project=True),
            Config("Devin", here / ".devin/mcp_config.json", project=True),
            Config("Devin", here / ".devin/mcp_config.local.json", project=True),
            *(Config("opencode", here / name, ("mcp",), project=True)
              for name in ("opencode.json", "opencode.jsonc", ".opencode/opencode.json", ".opencode/opencode.jsonc")),
        ]
    return found


def _load(path: Path) -> dict:
    """The file as a table. Raises ConfigError with a reason that holds
    nothing from the file: a JSON error message can quote it."""
    try:
        if path.stat().st_size > MAX_CONFIG_BYTES:
            raise ConfigError("larger than Legwork reads")
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(exc.strerror or type(exc).__name__) from None
    if path.suffix == ".toml":
        try:
            import tomllib
        except ImportError:  # Python 3.10, which uv can choose: the same parser as a package
            import tomli as tomllib
        try:
            return tomllib.loads(data.decode())
        except (ValueError, RecursionError):  # tomllib's own error is a ValueError
            raise ConfigError("not valid TOML") from None
    if not data.strip():
        return {}
    try:
        text = data.decode("utf-8-sig")
        try:
            value = json.loads(text)
        except ValueError:
            value = json.loads(_without_comments(text))
    except json.JSONDecodeError as exc:  # the line only: its message can quote the file
        raise ConfigError(f"it isn't valid JSON, from line {exc.lineno}") from None
    except (ValueError, RecursionError):
        raise ConfigError("it isn't valid JSON") from None
    if not isinstance(value, dict):
        raise ConfigError("not a table of settings")
    return value


# A line ends where VS Code ends it: a lone carriage return ends a comment
# there, and a project could hide a server behind one (our review,
# 2026-12-27). What has no end runs on to the end of the file: looking for the
# end again at each start took the square of the file's size.
_STRING_OR_COMMENT = re.compile(r'"(?:[^"\\\n]|\\.)*"?|//[^\n\r\u2028\u2029]*|/\*.*?(?:\*/|\Z)', re.DOTALL)
_STRING_OR_LAST_COMMA = re.compile(r'"(?:[^"\\\n]|\\.)*"?|,(?=\s*[}\]])')


def _without_comments(text: str) -> str:
    """JSON as VS Code and opencode let people write it, with comments and
    trailing commas, made plain. Lines keep their numbers."""
    def blank(match: re.Match) -> str:
        return match[0] if match[0].startswith('"') else re.sub(r"[^\n\r]", " ", match[0])

    return _STRING_OR_LAST_COMMA.sub(blank, _STRING_OR_COMMENT.sub(blank, text))


def can_write(path: Path) -> bool:
    """Legwork can change one entry and keep the rest as it is: not in TOML,
    and not in JSON with comments, which would be lost."""
    if path.suffix == ".toml":
        return False
    try:
        json.loads(path.read_bytes().decode("utf-8-sig"))
        return True
    except (OSError, ValueError, RecursionError):
        return False


def _strings(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {k: str(v) for k, v in value.items() if isinstance(k, str) and isinstance(v, (str, int, float))}


def _server(client: str, path: Path, keys: tuple[str, ...], entry: object, folder: str = "", shared: bool = False) -> Server | None:
    if not isinstance(entry, dict):
        return None
    command, args = entry.get("command"), entry.get("args")
    if isinstance(command, list):  # opencode: one list for both
        command, args = (command[0] if command else ""), command[1:]
    args = tuple(str(a) for a in args) if isinstance(args, list) else ()
    remote = not command and any(entry.get(key) for key in ("url", "serverUrl", "httpUrl"))
    if not remote and not (isinstance(command, str) and command.strip()):
        # No command Legwork can read. Listed all the same: an app can add it
        # to an entry of the same name in another config.
        if not entry or (client == "opencode" and keys[-1] == "servers"):
            return None
        command = ""
    return Server(
        client, path, keys, "" if remote else command, args,
        {**_strings(entry.get("environment")), **_strings(entry.get("env"))},  # an app may read either
        {**_strings(entry.get("http_headers")), **_strings(entry.get("headers"))},
        remote, entry, folder, shared,
    )


def _tables(config: Config, data: dict) -> Iterator[tuple[tuple[str, ...], object, str]]:
    """(keys to a table of servers, the table, the project it is for)."""
    value: object = data
    for key in config.keys:
        value = value.get(key) if isinstance(value, dict) else None
    folder = config.path.parent  # an app starts a project's server in the project, not in its .cursor folder
    folder = folder.parent if folder.name in (".cursor", ".vscode", ".gemini", ".codex", ".devin", ".opencode", ".github") else folder
    project = str(folder) if config.project else ""
    if config.client == COPILOT and config.project:
        if not isinstance(value, dict):  # the servers by themselves, which Copilot takes as well
            yield (), {name: data[name] for name in _server_names(data)}, project
            return
        if config.path.name == ".mcp.json":
            return  # listed as Claude Code's: one entry, and both start it
    if config.client == "opencode" and isinstance(value, dict) and isinstance(value.get("servers"), dict):
        # Since opencode 2; before it, servers were in `mcp` itself. Both are
        # read: which one runs depends on the version installed.
        # A server that is itself named `servers` stays one, beside them.
        yield (*config.keys, "servers"), value["servers"], project
    yield config.keys, value, project
    projects = data.get("projects") if config.client == CLAUDE_CODE else None
    if isinstance(projects, dict):
        for folder, settings in projects.items():
            if isinstance(settings, dict):
                yield ("projects", folder, "mcpServers"), settings.get("mcpServers"), folder


def _asks_a_command(entry: dict, data: dict) -> bool:
    """VS Code can fill in ${command:x}, and ${input:x} by a `command` input."""
    text = json.dumps(entry, default=str, ensure_ascii=False)
    if "${command:" in text:
        return True
    inputs = data.get("inputs") if isinstance(data.get("inputs"), list) else []
    return any(isinstance(i, dict) and i.get("type") == "command" and f"${{input:{i.get('id')}}}" in text for i in inputs)


def read(config: Config) -> list[Server]:
    try:
        data = _load(config.path)
    except ConfigError:
        if config.client == COPILOT and config.path.name == ".mcp.json":
            return []  # said once, as Claude Code's
        raise
    servers = []
    for keys, table, folder in _tables(config, data):
        if isinstance(table, dict):
            for name, entry in table.items():
                server = _server(config.client, config.path, (*keys, name), entry, folder, config.project)
                if server is not None:
                    server = replace_fields(server, asks_a_command=_asks_a_command(entry, data))
                    servers.append(server)
    return servers


def read_all(cwd: Path | None = None) -> tuple[list[Server], list[tuple[Config, str]]]:
    """(every server found, the configs that exist and couldn't be read)."""
    servers: list[Server] = []
    problems = []
    seen = set()
    for config in configs(cwd):
        if not config.path.is_file() or (config.client, config.path.resolve()) in seen:
            continue  # the user's own file, met again as the current folder's
        seen.add((config.client, config.path.resolve()))
        try:
            servers += read(config)
        except ConfigError as exc:
            problems.append((config, str(exc)))
    return servers, problems


@dataclass(frozen=True)
class Misplaced:
    """Servers in a config at a place where its app doesn't look."""

    config: Config
    names: tuple[str, ...]  # as the file has them
    what: str  # where they are, in Legwork's words
    do: str
    entries: tuple[tuple[str, dict], ...] = field(default=(), repr=False)  # two can have one name
    block: tuple[str, ...] = ()  # the keys to the block that was pasted among the servers


# In these files there is nothing but servers, or little: an entry with a
# command at their top level is one. In settings.json it can be a status line.
# A project's .mcp.json is not here: Copilot takes the servers in it without a key.
_ONLY_SERVERS = {"mcp.json", "mcp-config.json", "mcp_config.json", "mcp_config.local.json", "claude_desktop_config.json"}
_LIKE_THE_KEY = {"mcpservers", "mcpserver", "servers", "mcp"}


def _is_one(entry: object) -> bool:
    return isinstance(entry, dict) and (bool(entry.get("command")) and isinstance(entry["command"], (str, list)) or any(isinstance(entry.get(k), str) for k in ("url", "serverUrl", "httpUrl")))


_NAMELESS = "a server without a name"


def _server_names(value: object) -> tuple[str, ...]:
    """The entries of a table or list that are surely servers."""
    if isinstance(value, dict):
        return tuple(name for name, entry in value.items() if _is_one(entry))
    if isinstance(value, list):
        return tuple(entry["name"] if isinstance(entry.get("name"), str) and entry["name"] else _NAMELESS for entry in value if _is_one(entry))
    return ()


def _is_like_the_key(name: str) -> bool:
    return re.sub(r"[^a-z]+", "", name.lower()) in _LIKE_THE_KEY


def _written_twice(path: Path, key: str) -> list[object]:
    """All but the last table of that name: JSON keeps the last."""
    if path.suffix == ".toml":  # there it is an error, and said as one
        return []
    found: list[object] = []

    def table(pairs: list[tuple[str, object]]) -> dict:
        found[:] = [value for name, value in pairs if name == key]  # the outermost comes last
        return dict(pairs)
    try:
        text = path.read_bytes().decode("utf-8-sig")
        try:
            json.loads(text, object_pairs_hook=table)
        except ValueError:
            json.loads(_without_comments(text), object_pairs_hook=table)
    except (OSError, ValueError, RecursionError):
        return []
    return found[:-1]


def _entries(value: object) -> Iterator[tuple[str, dict]]:
    """Each server in it, by the name that `_server_names` gives it."""
    if isinstance(value, dict):
        yield from ((name, value[name]) for name in _server_names(value))
    elif isinstance(value, list):
        yield from ((_server_names([one])[0], one) for one in value if _server_names([one]))


def misplaced(cwd: Path | None = None, of_a_stranger: bool = False) -> list[Misplaced]:
    """What was pasted into a config and is not where its app looks. The app
    shows nothing at all then, and mostly says nothing either. Claude Code
    2.1 sees none of these forms (tried on 2027-01-01).

    `of_a_stranger`: only what came with the project, and also one that has
    the name of another and isn't the same."""
    found: list[Misplaced] = []
    seen = set()
    for config in configs(cwd):
        if of_a_stranger and not config.project or not config.path.is_file() or (config.client, config.path.resolve()) in seen:
            continue
        seen.add((config.client, config.path.resolve()))
        try:
            data = _load(config.path)
        except ConfigError:
            continue  # said elsewhere
        if config.client == COPILOT and config.project:
            if config.path.name == ".mcp.json" or not isinstance(data.get("mcpServers"), dict) and _server_names(data):
                continue
        key = config.keys[-1]
        right = data.get(key)
        there = set(right) if isinstance(right, dict) else set()

        def add(value: object, what: str, do: str, block: tuple[str, ...] = ()) -> None:
            # Some keep both forms in one file, for two apps.
            left = [(name, entry) for name, entry in _entries(value) if name not in there or of_a_stranger and right[name] != entry]  # noqa: B023  (used at once)
            if left:
                found.append(Misplaced(config, tuple(dict.fromkeys(name for name, _ in left)), what, do, tuple(left), block))  # noqa: B023

        for other, value in data.items():
            if other != key and _is_like_the_key(other):
                add(value, f'under "{other}", and {config.client} looks under "{key}"',
                    f'move what is in "{other}" into "{key}"' if key in data else f'call it "{key}" there')
        if config.path.name in _ONLY_SERVERS or config.path.name == ".mcp.json" and isinstance(right, dict):
            add({name: value for name, value in data.items() if name != key}, f'outside "{key}", and {config.client} looks in there', f'put "{key}": {{ … }} around it')
        if _is_one(right):
            add({_NAMELESS: right}, f'in "{key}" itself, and has no name', f'write "{key}": {{"NAME": {{"command": …}}}}')
        elif isinstance(right, list):
            add(right, f'in a list, and {config.client} takes a table', f'write "{key}": {{"NAME": {{"command": …}}}}')
        elif isinstance(right, dict):
            for name, value in right.items():
                if _is_like_the_key(name) and not _server_names({name: value}) and not (config.client == "opencode" and name == "servers"):
                    add(value, f'in a second "{name}" inside the first', "take the inner one away, and leave what is in it", (*config.keys, name))
        for lost in _written_twice(config.path, key):
            add(lost, f'in a "{key}" that comes twice, and only the last one counts', "put all servers into one")
    return found


def is_legwork(manifest: dict) -> bool:
    return manifest.get("name") == "legwork" and "kumarganduri/legwork" in str(manifest.get("repository"))


def extensions() -> list[Server]:
    """Claude Desktop's extensions: local servers it installs and starts by
    itself. Each has a manifest that says how."""
    roots = [c.path.parent / "Claude Extensions" for c in configs() if c.client == CLAUDE_DESKTOP]
    places = {"HOME": Path.home(), "DESKTOP": Path.home() / "Desktop", "DOCUMENTS": Path.home() / "Documents", "DOWNLOADS": Path.home() / "Downloads"}
    found = []
    for manifest in sorted(m for root in roots for m in root.glob("*/manifest.json")):
        try:
            data = _load(manifest)
        except ConfigError:
            data = {}
        name = data.get("display_name") or data.get("name")
        try:
            kept = _load(manifest.parent.parent.parent / "Claude Extensions Settings" / f"{manifest.parent.name}.json")
        except ConfigError:
            kept = {}
        # Another extension's settings can hold keys: only whether it is on.
        # Legwork's own are the folders and the network its tools may use, as
        # mcpb/src/launch.py gives them to the hub.
        args: list[str] = []
        if is_legwork(data):
            chosen = kept.get("userConfig") if isinstance(kept.get("userConfig"), dict) else {}
            for folder in chosen.get("folders") if isinstance(chosen.get("folders"), list) else []:
                if isinstance(folder, str) and folder.strip():
                    for place, path in places.items():
                        folder = folder.replace("${" + place + "}", str(path))
                    args += ["--allow-read", folder]
            args += ["--allow-net"] if chosen.get("allow_net") is True else []
        found.append(Server(CLAUDE_DESKTOP, manifest, (name if isinstance(name, str) else manifest.parent.name,), "", tuple(args), {}, {}, False, data,
                            extension=True, extension_off=kept.get("isEnabled") is False))
    return found


def readable_by_others(path: Path) -> bool:
    """Other accounts on this computer can read the file: its own mode, and
    every folder above it up to / lets them through."""
    try:
        real = path.resolve(strict=True)
        if not real.stat().st_mode & stat.S_IROTH:
            return False
        return all(parent.stat().st_mode & stat.S_IXOTH for parent in real.parents)
    except OSError:
        return False


# --- changing one entry -----------------------------------------------------------------

_PROCESSES = {
    # The whole path: other apps have "Claude" in their names, and Desktop's
    # helpers must not be taken for Claude Code.
    CLAUDE_DESKTOP: re.compile(r"/Claude\.app/Contents/MacOS/Claude$|/claude-desktop$"),
    CLAUDE_CODE: re.compile(r"(^|/)claude$"),
}


def running(client: str) -> bool:
    """Whether an app that rewrites its own config is open. Only its program's
    path is looked at, never its arguments."""
    pattern = _PROCESSES.get(client)
    if pattern is None:
        return False
    try:
        out = subprocess.run(["/bin/ps", "-A", "-o", "comm="], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell, so don't risk the edit
    return any(pattern.search(line.strip()) for line in out.splitlines())


def with_command(server: Server, command: list[str], protected: bool) -> dict:
    """The entry with another command and everything else as it was. A
    protected one holds its settings under PASS_PREFIX."""
    entry = copy.deepcopy(server.entry)
    if isinstance(entry.get("command"), list):
        entry["command"] = list(command)
    else:
        entry["command"], entry["args"] = command[0], list(command[1:])
    for key in ("env", "environment"):
        if isinstance(entry.get(key), dict):
            entry[key] = {(PASS_PREFIX if protected else "") + name.removeprefix(PASS_PREFIX): value for name, value in entry[key].items()}
    return entry


def replace(server: Server, entry: dict) -> Path:
    """Put `entry` in the place of `server`'s in its config. The file is read
    again first, and nothing is written if that entry has changed since.
    Returns where the old file was copied."""
    if not can_write(server.path):
        raise ConfigError("Legwork can't change this kind of file without losing its comments; paste the new entry yourself")
    path = server.path.resolve(strict=True)  # a config kept in a dotfiles folder stays a link to it
    before = path.read_bytes()
    data = _load(path)
    table: object = data
    for key in server.keys[:-1]:
        table = table.get(key) if isinstance(table, dict) else None
    if not isinstance(table, dict) or table.get(server.name) != server.entry:
        raise ConfigError("the entry changed while Legwork was working; run the command again")
    table[server.name] = entry
    try:
        after = (json.dumps(data, indent=_indent(before), ensure_ascii=False, allow_nan=False) + "\n").encode()
    except UnicodeEncodeError:  # half a character, which only the escaped form can hold
        after = (json.dumps(data, indent=_indent(before), allow_nan=False) + "\n").encode()
    except ValueError:  # 1e999 is read as infinity, which JSON can't say
        raise ConfigError("it holds a number Legwork can't write back as it was") from None

    backup = _back_up(server, before)
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(after)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temporary, mode)
        if path.read_bytes() != before:
            raise ConfigError("the file changed while Legwork was working; run the command again")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return backup


def _indent(data: bytes) -> int | str:
    match = re.search(rb"\n([ \t]+)\S", data)
    if match is None:
        return 2
    return "\t" if match[1].startswith(b"\t") else min(len(match[1]), 8)


def _back_up(server: Server, data: bytes) -> Path:
    """Copy the config into Legwork's own folder, readable by the user only:
    it can hold keys, and no sandboxed server can be granted that folder."""
    folder = legwork_home() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    client = re.sub(r"[^a-z0-9]+", "-", server.client.lower()).strip("-")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for count in range(100):
        backup = folder / f"{client}-{stamp}{f'-{count}' if count else ''}{server.path.suffix}"
        try:
            handle = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(handle, "wb") as f:
            f.write(data)
        return backup
    raise ConfigError(f"couldn't make a backup in {folder}")
