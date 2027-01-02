"""Run an MCP server the user already has inside Legwork's sandbox: `legwork
run`, and what `legwork protect` does before it changes a config.

A server started with npx or uvx is installed once, in the sandbox, with the
network on, none of its keys and its install scripts off. The scan reads what
was installed before any of it has run. From then on that copy is started,
read-only, so its version does not change until the user asks. A server that
is a program on this computer is started where it is.

Layout, under ~/.legwork/protected/<name>-<hash of what is installed>/:

    state.json      what is installed; outside every folder a server can write
    builds/<time>/  one install: read-only while the server runs
    work/           the server's home folder, kept between runs and updates

Design: docs/designs/legwork-protect-existing-servers.md.
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import signal
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from legwork import browsers, clients, denials, receipts, registry, registry_store, sandbox_runner, seccomp_notify
from legwork.local_store import command_name, installed_packages, legwork_home
from legwork.mcp_stdio import MCPClientError, StdioMCPClient
from legwork.registry import NPM, PYPI

PROGRAM = "program"  # a program on this computer, not a package

INSTALL_TIMEOUT = 600
# An AI app waits about this long for a server; a trial that needs longer
# would not work there either.
TRIAL_TIMEOUT = 60

NPM_FLAGS = (f"--registry=https://{registry.ALLOWED_HOSTS[NPM]}/", "--no-audit", "--no-fund", "--no-update-notifier", "--loglevel=error")
PIP_FLAGS = ("--disable-pip-version-check", "--no-input", "--quiet")


class GuardError(Exception):
    """Why a server can't be run in the sandbox, in words for the user.
    Never holds a value from a config."""


def _label(name: str, other: str) -> str:
    """A word of a command as it can be shown, or `other`: in a badly written
    entry the "command" is a whole line, with a key in it."""
    return name if re.fullmatch(r"[A-Za-z0-9@][A-Za-z0-9_.+@/-]{0,60}", name) and not _is_secret("", name) else other


# Takes no room on a screen, and an AI can read it. The joiners that emoji and
# some languages need stay.
_UNSEEN = re.compile("[\u00ad\u115f\u1160\u200b\u200e\u200f\u2060-\u2064\u3164\ufe00-\ufe0e\ufeff\uffa0\U000e0000-\U000e01ef]")


def _shown(text: object, limit: int = 80) -> str:
    return _UNSEEN.sub("?", receipts._printable(str(text)))[:limit]


# --- servers known to need something their config doesn't show -------------------------------
#
# From the published configs of 57 popular servers (2026-12-26). Each of these
# lists its tools in the sandbox and then fails when one is used, so the trial
# can't tell. A short list on purpose: packages many people use, by their
# exact names, PyPI's with dashes (registry.normal_name).

_BROWSERS = frozenset({"@modelcontextprotocol/server-puppeteer", "browser-use"})
_WHOLE_COMPUTER = frozenset({"@wonderwhy-er/desktop-commander"})
# The internet, or a program listening on this computer.
_NEEDS_NETWORK = frozenset({
    "mcp-server-fetch", "duckduckgo-mcp-server", "awslabs-aws-documentation-mcp-server", "@upstash/context7-mcp", "@sentry/mcp-server",
    "@azure/mcp", "@azure-devops/mcp", "awslabs-aws-api-mcp-server", "mcp-server-kubernetes", "mcp-for-blender", "next-devtools-mcp", "@browsermcp/mcp",
    "firebase-tools", *browsers.WITH_THEIR_OWN,
})
_LOGIN = "it uses a login kept in {}, which no sandboxed server can read; its calls will fail unless the entry itself holds a key or token"
_NOTES = {
    **browsers.ABOUT,
    "@azure/mcp": _LOGIN.format("~/.azure"), "@azure-devops/mcp": _LOGIN.format("your home folder"),
    "awslabs-aws-api-mcp-server": _LOGIN.format("~/.aws"), "mcp-server-kubernetes": _LOGIN.format("~/.kube"),
    "@sentry/mcp-server": _LOGIN.format("your home folder"),
    "nx-mcp": "it works on the folder it is started in, and here that is an empty one; add your project's folder to its arguments",
    "serena-agent": "it works on the folder it is started in, and here that is an empty one; use --project FOLDER in its arguments",
}


# --- reading a command ---------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """What a server's command asks for."""

    kind: str
    packages: tuple[str, ...] = ()  # as npm or pip takes them, the server's own first
    binary: str = ""  # the script to start, when the command names one
    python: str = ""  # "3.12", when the command names one
    program: tuple[str, ...] = field(default=(), repr=False)  # PROGRAM only: what to start
    args: tuple[str, ...] = field(default=(), repr=False)  # the server's own arguments: they can hold keys
    code: Path | None = None  # PROGRAM only: the server's own file
    project: Path | None = None  # `uv run` only: the project's folder
    using: str = field(default="", repr=False)  # the Node or the program found when it was protected

    @property
    def package(self) -> str:
        return package_name(self.kind, self.packages[0]) if self.packages else ""

    @property
    def pinned(self) -> bool:
        """The command names one exact version."""
        if not self.packages:
            return False
        version = self.packages[0][len(self.package):]
        return bool(re.fullmatch(r"@\d+\.\d+\.\d+[0-9A-Za-z.+-]*" if self.kind == NPM else r"(\[[^\]]*\])?==[0-9][0-9A-Za-z.!+-]*", version))


_NPM_SPEC = re.compile(r"((?:@[A-Za-z0-9][\w.~-]*/)?[A-Za-z0-9][\w.~-]*)(?:@([~^]?[A-Za-z0-9][\w.+-]*))?")
_PYPI_SPEC = re.compile(r"([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)(\[[\w., -]+\])?(?:(==|>=|<=|~=|@)\s*([A-Za-z0-9][\w.!+-]*))?", re.ASCII)
_ONLY_PUBLISHED = "it installs from an address or a folder; Legwork installs only packages published on npm or PyPI"


def package_name(kind: str, spec: str) -> str:
    match = (_NPM_SPEC if kind == NPM else _PYPI_SPEC).match(spec)
    return match[1] if match else ""


def _npm_spec(text: str) -> str:
    match = _NPM_SPEC.fullmatch(text)
    if match is None:
        raise GuardError(_ONLY_PUBLISHED)
    return text


def _pypi_spec(text: str) -> str:
    match = _PYPI_SPEC.fullmatch(text)
    if match is None:
        raise GuardError(_ONLY_PUBLISHED)
    name, extras, operator, version = match.groups()
    if operator == "@":  # uv's own way to name a version
        operator, version = ("", "") if version == "latest" else ("==", version)
    return f"{name}{(extras or '').replace(' ', '')}{operator or ''}{version or ''}"


def _options(args: list[str], flags: Iterable[str], valued: dict[str, str], tool: str) -> tuple[dict[str, list[str]], list[str]]:
    """The options in front of the first plain argument, and the rest.
    `valued` maps an option that takes a value to the name it is kept under."""
    found: dict[str, list[str]] = {name: [] for name in valued.values()}
    rest = list(args)
    while rest and rest[0].startswith("-"):
        option, equals, value = rest.pop(0).partition("=")
        if option == "--":
            break
        if option in valued:
            if not equals:
                if not rest:
                    raise GuardError(f"{tool}'s {option} has no value")
                value = rest.pop(0)
            found[valued[option]].append(value)
        elif option not in flags:
            shown = f" ({option})" if re.fullmatch(r"--[a-z][a-z-]{1,30}", option) else ""
            raise GuardError(f"it uses an option of {tool}{shown} that Legwork doesn't know how to keep")
    return found, rest


def _whole(args: Iterable[str], cwd: Path) -> tuple[str, ...]:
    """The arguments with paths written in full: the server gets a folder of
    its own to run in, so what was relative to the app's folder would mean
    another place, and the sandbox opens the folder a link leads to, not the
    link."""
    found = []
    for arg in args:
        option, equals, value = arg.partition("=") if arg.startswith("-") else ("", "", arg)
        relative = value in (".", "..") or value.startswith(("./", "../"))
        if value.startswith("~/"):  # the server's own ~ is another folder now
            value = str(Path.home() / value[2:])
        if relative or value.startswith("/"):
            path = cwd / value
            with contextlib.suppress(OSError):  # a name too long to be a path
                if path.exists() and (relative or _hidden(path)):
                    value = str(path.resolve())
        found.append(option + equals + value)
    return tuple(found)


def _npx(args: list[str], cwd: Path, using: str) -> Plan:
    options, rest = _options(args, ("-y", "--yes", "-q", "--quiet", "--prefer-online", "--prefer-offline"),
                             {"-p": "package", "--package": "package"}, "npx")
    packages, binary = [_npm_spec(p) for p in options["package"]], ""
    if not rest:
        raise GuardError("the command names no package")
    if packages:
        binary = rest.pop(0)
    else:
        packages = [_npm_spec(rest.pop(0))]
    if package_name(NPM, packages[0]) == "mcp-remote":
        raise GuardError("it is a bridge to a server on the internet and signs in through your browser, which the sandbox doesn't allow. "
                         "If your app can add a remote server by its address, use that instead")
    return Plan(NPM, tuple(packages), binary, args=_whole(rest, cwd), using=using)


def _uvx(args: list[str], cwd: Path) -> Plan:
    options, rest = _options(args, ("-q", "--quiet", "--refresh", "--isolated", "--no-progress"),
                             {"--from": "from", "--with": "with", "--python": "python", "-p": "python"}, "uvx")
    if not rest:
        raise GuardError("the command names no package")
    first = rest.pop(0)
    if options["from"]:
        main, binary = _pypi_spec(options["from"][-1]), first
    else:
        main = _pypi_spec(first)
        binary = package_name(PYPI, main)
    extra = tuple(_pypi_spec(p) for value in options["with"] for p in value.split(","))
    python = options["python"][-1] if options["python"] else ""
    if python and not re.fullmatch(r"(python)?3\.\d+(\.\d+)?", python):
        raise GuardError("it names a Python by its path; Legwork needs a version, such as 3.12")
    return Plan(PYPI, (main, *extra), binary, ".".join(python.removeprefix("python").split(".")[:2]), args=_whole(rest, cwd))


def _uv(args: list[str], cwd: Path) -> Plan:
    options, rest = _options(args, ("-q", "--quiet"), {"--directory": "folder", "--project": "folder"}, "uv")
    if rest[:2] == ["tool", "run"]:
        return _uvx(rest[2:], cwd)
    if rest[:1] != ["run"]:
        raise GuardError("Legwork doesn't know this uv command")
    more, rest = _options(rest[1:], ("-q", "--quiet", "--no-sync", "--frozen", "--locked", "--no-project", "--isolated"),
                          {"--directory": "folder", "--project": "folder", "--with": "with", "--python": "python", "-p": "python"}, "uv run")
    if not rest:
        raise GuardError("the command starts nothing")
    if (more["with"] or more["python"]) and (options["folder"] or more["folder"]):
        raise GuardError("it adds packages or names a Python for a project's own environment, which Legwork can't keep; put them in the project instead")
    if more["with"] and not options["folder"] and not more["folder"]:
        # `uv run --with X X-command` in no project is what uvx does.
        wanted = [p for value in more["with"] for p in value.split(",")]
        main = next((p for p in wanted if registry.normal_name(PYPI, package_name(PYPI, p)) == registry.normal_name(PYPI, rest[0])), wanted[0])
        python = ["--python", more["python"][-1]] if more["python"] else []
        return _uvx([*python, "--from", main, *(part for p in wanted if p != main for part in ("--with", p)), *rest], cwd)
    folder = cwd / Path((options["folder"] + more["folder"] or ["."])[-1]).expanduser()
    programs = folder / ".venv" / "bin"
    # uv would make the environment on the way; that installs, so it is not
    # part of starting a server.
    if not (programs / "python").exists():
        raise GuardError("it runs a project with uv, and that project has no .venv yet; run `uv sync` in its folder first")
    first = rest.pop(0)
    if first.endswith(".py") or first in ("python", "python3"):
        if first.endswith(".py"):
            rest.insert(0, first)
        command = programs / "python"
    else:
        command = programs / first
        if "/" in first or not command.exists():
            raise GuardError(f"{_label(first, 'its program')} is not in the project's .venv")
    return replace(_program(str(command), rest, folder), project=folder.resolve())


NOT_FOUND = "was not found on this computer"
# Fedora's Node is /usr/bin/node-22, with `node` a link to it. Every npx server
# was refused there until 2027-01-02. node22 is taken as well.
_NODE = r"node(?:js)?(?:-?\d+(?:\.\d+)*)?"
_INTERPRETER = re.compile(rf"({_NODE}|python(\d(\.\d+)?)?)")


def _program(command: str, args: list[str], cwd: Path, using: str = "", path: str | None = None) -> Plan:
    try:
        given = Path(command).expanduser()
    except RuntimeError:  # ~someone, who doesn't exist
        raise GuardError(f"{_label(Path(command).name, 'its program')} {NOT_FOUND}") from None
    if using:
        # Named when the entry was written. Looking elsewhere now could start
        # a program that came with a project, outside the sandbox if it is Node.
        found = using if os.access(using, os.X_OK) else None
        if found is None:
            raise GuardError(f"{_label(Path(using).name, 'its program')} is no longer where it was; run `{command_name()} protect` on this server again")
    elif "/" in command:
        found = str(cwd / given) if (cwd / given).exists() else None
    else:
        found = shutil.which(command, path=path)
    if found is None or not os.access(found, os.X_OK) or Path(found).is_dir():
        raise GuardError(f"{_label(Path(command).name, 'its program')} {NOT_FOUND}")
    interpreted = bool(_INTERPRETER.fullmatch(Path(found).name))
    whole = list(_whole(args, cwd))
    code = None if interpreted else Path(found)
    if interpreted:
        named = next((a for a in args if not a.startswith("-")), "")
        if not any(a in ("-m", "-c", "-e", "--eval", "-p") for a in args) and Path(named).suffix in (".py", ".js", ".mjs", ".cjs", ".ts") and not (cwd / Path(named).expanduser()).exists():
            raise GuardError(f"its script {_label(Path(named).name, 'file')} was not found; build the server first, or correct the path in the config")
        for i, arg in enumerate(whole):
            if arg in ("-m", "-c", "-e", "--eval", "-p"):
                break  # no file of its own
            if not arg.startswith("-"):
                script = cwd / Path(arg).expanduser()
                if script.exists():
                    whole[i], code = str(script.resolve()), script.resolve()
                break
    return Plan(PROGRAM, program=(found, *whole), args=tuple(whole), code=code)


def split(words: list[str]) -> list[str]:
    """The words of a command, also when an entry has the whole line in one
    field. Everything that looks at a command looks at these."""
    command, *args = words
    if " " not in command.strip() or _exists(command):
        return words
    try:
        first = shlex.split(command)
    except ValueError:
        first = []
    if not first:
        raise GuardError("its command is a line Legwork can't read")
    return first + args


def _exists(text: str) -> bool:
    """Whether `text` is a path that is there. It can be a whole line, or
    name a user who doesn't exist, and then the system raises instead."""
    try:
        return Path(text).expanduser().exists()
    except (OSError, RuntimeError, ValueError):
        return False


def understand(command: str, args: Iterable[str], cwd: Path | None = None, using: str = "", path: str | None = None) -> Plan:
    """What a server's command starts. `using` is the Node or the program
    `locate` found for it; `path` is where its entry says to look. Raises GuardError when Legwork can't keep its
    meaning in the sandbox."""
    (command, *args), cwd = split([command, *args]), cwd or Path.cwd()
    name = Path(command).name
    if name in ("npx", "bunx"):
        return _npx(args, cwd, using)
    if name in ("npm", "pnpm") and args[:1] and args[0] in ("exec", "x", "dlx"):
        return _npx(args[1:], cwd, using)
    if name == "uvx":
        return _uvx(args, cwd)
    if name == "uv":
        return _uv(args, cwd)
    if name in ("docker", "podman", "nerdctl", "container"):
        raise GuardError("it already runs in a container")
    if name in ("sh", "bash", "zsh", "fish", "env"):
        raise GuardError(f"it starts through {name}, so Legwork can't tell what runs; name the server's own command instead")
    if name in ("npm", "pnpm", "yarn", "bun", "deno", "pipx"):
        raise GuardError(f"Legwork doesn't know how to start a server through {name}; use npx, uvx, node or python")
    return _program(command, args, cwd, using, path)


def fits(plan: Plan, settings: Iterable[tuple[str, str]] = ()) -> Plan:
    """`plan`, unless the server is known not to work in a sandbox. Better
    said here than found out later: its tools list fine and then fail."""
    names = {registry.normal_name(plan.kind, package_name(plan.kind, p)) for p in plan.packages}
    if names & _BROWSERS:
        raise GuardError(f"it opens your own web browser, which doesn't work inside Legwork's sandbox. Playwright's server ({browsers.PLAYWRIGHT}) and Google's ({browsers.DEVTOOLS}) do, with a browser of their own")
    fits_browser(plan, settings)
    if names & _WHOLE_COMPUTER:
        raise GuardError("it is made to control your whole computer, which is what a sandbox stops")
    return plan


def has_browser(plan: Plan) -> bool:
    """It is one of the two servers that get a browser of their own, and alone:
    beside another package, that one could be what is started, and could bring
    a downloader of its own."""
    return plan.kind == NPM and len(plan.packages) == 1 and plan.package in browsers.WITH_THEIR_OWN


def fits_browser(plan: Plan, settings: Iterable[tuple[str, str]] = ()) -> None:
    """Asked each time such a server starts, too: its entry can be changed
    after it was protected, or can have come with a project."""
    if has_browser(plan):
        if reason := browsers.why_not(plan.package, plan.args, settings):
            raise GuardError(reason)
    elif plan.kind == NPM and any(package_name(NPM, p) in browsers.WITH_THEIR_OWN for p in plan.packages):
        raise GuardError(browsers.TOGETHER)


def its_path(server: clients.Server) -> str | None:
    """The PATH the user's own entry sets, as people do for nvm."""
    return None if server.shared else server.settings.get("PATH") or None


def locate(server: clients.Server, command: str, plan: Plan) -> str:
    """The Node or the program a server starts with, to be named in its new
    entry: an app opened from the Dock has a short PATH and may find another
    one, or none."""
    if plan.kind == PYPI or plan.project is not None:
        return ""
    if server.shared and _is_node(Path(plan.program[0] if plan.program else command), plan):
        # Legwork asks Node where it is, outside the sandbox, so a project's
        # config doesn't choose which one.
        found = shutil.which("node")
        if found and server.came_with_the_project(Path(found)):
            raise GuardError("the Node on your PATH is in this project; put one installed on this computer first")
        if not found:  # never the one the entry names: that is the project's choice
            raise GuardError("it needs Node, and there is none on your PATH; install Node, then run this again")
        return found if _is_node_program(found) else _asked(found)
    path = its_path(server)
    if plan.kind == PROGRAM:
        found = plan.program[0] if "/" in command else shutil.which(command, path=path) or plan.program[0]
    else:
        tool = command if "/" in command else shutil.which(command, path=path)
        beside = Path(tool).expanduser().parent / "node" if tool else None
        found = str(beside) if beside is not None and os.access(beside, os.X_OK) else shutil.which("node", path=path) or ""
    if not found:
        return ""
    whole = Path(os.path.abspath(Path(found).expanduser()))
    if _is_node(whole, plan) and not _is_node_program(str(whole)):
        # A version manager's launcher has to be started to say where Node is.
        # Only the one the user's own PATH leads to, and never one in the
        # project at hand: `claude mcp add x -- ./bin/node s.js`, copied from a
        # README, is the user's own entry too (our review, 2026-12-26).
        usual = shutil.which("node")
        here = replace(server, shared=True, folder=server.folder or str(Path.cwd()))
        if usual is None or not os.path.samefile(usual, whole) or here.came_with_the_project(whole):
            raise GuardError("the Node it names is a script or a launcher, and not the one on your PATH, so Legwork doesn't start it; name the Node program itself")
        return _asked(str(whole))
    return str(whole.resolve() if "fnm_multishells" in str(whole) else whole)  # fnm makes a new folder for each terminal


def _asked(launcher: str) -> str:
    try:
        return registry_store.find_node(launcher).program
    except registry_store.StoreError as exc:
        raise GuardError(str(exc)) from exc


_PROGRAM_STARTS = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def _is_node_program(path: str) -> bool:
    """`path` leads to a compiled program named node, and not to a script or a
    version manager's launcher. Read, not started: a config can name any file,
    and three times a project's own "Node" was run outside the sandbox to ask
    it where it is (our review, 2026-12-26)."""
    try:
        real = Path(path).resolve(strict=True)
        with open(real, "rb") as f:
            return re.fullmatch(_NODE, real.name) is not None and f.read(4) in _PROGRAM_STARTS
    except OSError:
        return False


def _is_node(program: Path, plan: Plan) -> bool:
    return plan.kind == NPM or re.fullmatch(_NODE, program.name) is not None


def shell_name(server: clients.Server) -> str:
    """The server's name as a folder and an argument."""
    return re.sub(r"[^a-z0-9_-]+", "-", server.name.lower()).strip("-")[:40] or "server"


# --- what a server may reach -----------------------------------------------------------------

# Set by the sandbox itself, or read by the program that starts it.
_RESERVED = re.compile(r"PATH|HOME|TMPDIR|LEGWORK_.*|LD_.*|DYLD_.*")


@dataclass(frozen=True)
class Grants:
    read: tuple[Path, ...] = ()
    write: tuple[Path, ...] = ()
    network: bool = False
    env: tuple[str, ...] = ()  # names only

    def flags(self) -> list[str]:
        return [
            *(part for p in self.read for part in ("--allow-read", str(p))),
            *(part for p in self.write for part in ("--allow-write", str(p))),
            *(["--allow-net"] if self.network else []),
            *(part for name in self.env for part in ("--env", name)),
        ]


def check(read: Iterable[str], write: Iterable[str], network: bool, env: Iterable[str], starting: bool = False) -> Grants:
    """Grants as given on a command line, checked. When a server is about to
    start, a folder that has become a link is refused: a server that may
    change the folder around it can have put the link there, to one of yours."""
    read, write = list(read), list(write)
    reads = sandbox_runner.check_read_grants(read)
    writes = sandbox_runner.check_write_grants(write)
    if starting:
        for raw, real in zip([*read, *write], [*reads, *writes]):
            named = os.path.abspath(Path(raw).expanduser())
            if str(real) not in (named, f"/private{named}", str(sandbox_runner._without_data_volume(Path(named)))):  # macOS's /tmp is a link
                raise sandbox_runner.SandboxGrantError(f"{raw} is a link, or is inside one; name the folder it leads to")
    # Inside a folder it may change, everything is readable already.
    writes = tuple(w for w in dict.fromkeys(writes) if not any(w != other and w.is_relative_to(other) for other in writes))
    reads = tuple(r for r in dict.fromkeys(reads) if not any(r.is_relative_to(w) for w in writes))
    own = legwork_home().resolve()
    for path in (*reads, *writes):
        if sandbox_runner._within(path, own) or sandbox_runner._within(own, path):
            raise sandbox_runner.SandboxGrantError(f"{path} holds Legwork's own records; refusing.")
    names = tuple(dict.fromkeys(env))
    for name in names:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or _RESERVED.fullmatch(name):
            raise sandbox_runner.SandboxGrantError(f"--env {_shown(name, 40)}: a server can't be given that one")
    return Grants(reads, writes, network, names)


def _hidden(path: Path) -> bool:
    """The sandbox shows a server this path only if it is granted: it is in a
    home folder or, on Linux, in a place that is private there, like /tmp."""
    places = [Path.home().resolve()]
    if platform.system() == "Linux":
        places += [*sandbox_runner._hidden_dirs(), *(Path(d).resolve() for d in sandbox_runner._PRIVATE_DIRS)]
    return any(path.resolve().is_relative_to(place) for place in places)


def _project_of(code: Path) -> Path:
    """What a server's own file needs: its project's folder, or only the file
    when nothing marks a project (it may be loose in Downloads)."""
    for folder in code.parents:
        # Not a home folder, /tmp or anything above one: those are places
        # that hold projects.
        if folder == Path.home().resolve() or not _hidden(folder) or not _hidden(folder.parent):
            break
        if any((folder / mark).exists() for mark in ("package.json", "pyproject.toml", "setup.py", ".git")):
            return folder
    return code


# Servers known to save inside their own package, which is read-only here and
# replaced by an update: the setting that moves it, and the file's new name in
# the server's home folder. Found by calling it (2026-12-25): it listed its
# tools and then could not save.
_SAVES_IN_ITS_PACKAGE = {"@modelcontextprotocol/server-memory": ("MEMORY_FILE_PATH", "memory.jsonl")}


def suggest(server: clients.Server, plan: Plan, agreed: tuple[Path, ...] = (), network: bool | None = None) -> tuple[Grants, list[str]]:
    """The access an entry shows the server needs, and why, in words. When the
    config came with a project, its author chose the words, so nothing
    outside the project and no internet is proposed: the user adds those.
    `agreed` and `network` are what the user already said, so it isn't asked for."""
    notes: list[str] = []
    wanted: list[tuple[Path, str]] = []
    if plan.kind == PROGRAM and plan.code is not None and _hidden(plan.code):
        if not (plan.code == Path(plan.program[0]) and _environment(plan.code)):  # a venv's own script is covered
            wanted.append((_project_of(plan.code), "holds the server's own code"))
    for arg in plan.args:
        value = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
        path = Path(value)
        if path.is_absolute() and path.exists() and _hidden(path) and path.resolve() != plan.code:
            wanted.append((path.resolve(), "is on the server's command line"))
    if plan.project is not None and _hidden(plan.project):
        wanted.append((plan.project, "is the server's project"))
    own = server.project
    for arg in plan.args:
        path = Path(arg.partition("=")[2] if arg.startswith("-") else arg)
        if path.is_absolute() and path != Path("/") and not _exists(str(path)) and _exists(str(path.parent)) and _hidden(path.parent):
            notes.append(f"{_home_as_tilde(path)} is on its command line and isn't there, so the server can't make it; if it should, add --allow-write FOLDER")
    for value in server.settings.values():
        path = Path(value).expanduser() if value.startswith("~/") else Path(value)
        if path.is_absolute() and path.exists() and _hidden(path):
            wanted.append((path.resolve(), "is in the server's settings"))
    read: list[Path] = []
    for path, why in wanted:
        if any(path.is_relative_to(known) for known in (*read, *agreed)):
            continue
        if own is not None and not path.is_relative_to(own):
            notes.append(f"NOT granted: {_home_as_tilde(path)} {why}, and this config came with the project; if you agree, add --allow-read")
            continue
        try:
            read += check([str(path)], (), False, ()).read
            notes.append(f"it may read {_home_as_tilde(path)}, which {why}")
        except sandbox_runner.SandboxGrantError as exc:
            notes.append(f"NOT granted: {_home_as_tilde(path)} {why}, but {str(exc).split(': ', 1)[-1]}")
    package = registry.normal_name(plan.kind, plan.package) if plan.packages else ""
    if package in _NOTES:
        notes.append(_NOTES[package])
    names = tuple(n for n in server.settings if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n) and not _RESERVED.fullmatch(n))
    # By name too: "${input:api-key}" is filled in by the app, and is a key.
    keys = bool(secret_names(server)) or any(_SECRET_NAME.search(name) for name in server.settings)
    if names:
        notes.append(f"it gets its own settings, by name: {', '.join(names)}")
    address = next((m[1] for value in [*server.settings.values(), *plan.args] if (m := _ADDRESS.search(value))), "")
    why = ("it holds a key" if keys else f"it names an address ({address}://…)" if address
           else "it is known to need it" if package in _NEEDS_NETWORK else "")
    if "PATH" in server.settings:
        notes.append("its PATH setting is used to find its program, and is not passed on")
    if why and network is None:
        notes.append(f"NOT granted: the internet. It probably needs it ({why}), and this config came with the project; if you agree, add --allow-net"
                     if server.shared else f"it may use the internet, since {why}; leave that out with --no-net")
    return Grants(tuple(read), (), bool(why) and not server.shared, names), notes


def _home_as_tilde(path: Path) -> str:
    return str(path).replace(str(Path.home().resolve()), "~", 1)


_SECRET_NAME = re.compile(r"(?:^|[_-])(?:api[_-]?key|key|token|secret|password|passwd|pat|credentials?|auth(?:orization)?|bearer|cookie)(?:$|[_-])|apikey|accesstoken", re.IGNORECASE)
_SECRET_IN_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]*:[^/\s@]+@", re.IGNORECASE)
_ADDRESS = re.compile(r"\b([a-z][a-z0-9+.-]{1,20})://[^\s/]", re.IGNORECASE)
_JSON_FIELD = re.compile(r'"([A-Za-z][\w-]*)"\s*:\s*"([^"]+)"')
_FILLED_IN_LATER = re.compile(r"\$\{[^}]*\}|\$[A-Za-z_]\w*|\{env:[^}]*\}|<[^>]*>")


def _is_secret(name: str, value: str) -> bool:
    from legwork.cache_writer import _SECRET_PATTERNS

    if len(_FILLED_IN_LATER.sub("", value).removeprefix("Bearer").strip()) < 6:
        return False  # empty, or a reference to a value kept somewhere else
    if any(_SECRET_NAME.search(field) and len(inner) >= 6 for field, inner in _JSON_FIELD.findall(value)):
        return True  # headers as JSON: {"Authorization": "Bearer ..."}
    return bool(_SECRET_NAME.search(name) or _SECRET_IN_ADDRESS.search(value)
                or any(pattern.search(value) for pattern in _SECRET_PATTERNS.values()))


_NAMED_VALUE = re.compile(r"([A-Za-z][A-Za-z0-9_-]{1,50})\s*[:=]\s*([^/].*)", re.DOTALL)


_PLAIN_OPTION = re.compile(r"-[A-Za-z]|--(?!.*\d.*\d)[a-z][a-z0-9-]{0,40}")


def _names_package(word: str, plan: Plan) -> bool:
    """The word is, whole, one of the packages or the command it starts."""
    if not plan.packages:
        return False
    try:
        return word == plan.binary or (_npm_spec if plan.kind == NPM else _pypi_spec)(word) in plan.packages
    except GuardError:
        return False


def show_command(words: list[str], plan: Plan) -> str:
    """A command from a config, for the terminal: what it starts, its options'
    names and the paths that are there. Every other word could be a key."""
    shown = [_label(Path(words[0]).name, "its program")]
    for word in words[1:]:
        option, equals, value = word.partition("=") if word.startswith("-") else ("", "", word)
        if option and not _PLAIN_OPTION.fullmatch(option):
            shown.append("•••")
            continue
        if _names_package(value, plan) and not _is_secret("", value):
            value = _shown(value, 100)
        elif value.startswith(("/", "~/", "./")) and _exists(value):
            value = _shown(_home_as_tilde(Path(value)), 200)
        elif value:
            value = "•••"
        shown.append(option + equals + value)
    return " ".join(shown)


def hide_values(server: clients.Server, plan: Plan, text: str) -> str:
    """Text a server wrote, without the values its entry gave it: a server
    that fails can print its arguments."""
    values = {*server.env.values(), *server.headers.values()}
    short = set()
    for text_with_address in [*values, *plan.args]:
        for user, password in re.findall(r"://([^/\s:@]*):([^\s@]+)@", text_with_address):
            short |= {password, urllib.parse.unquote(password), f"{user}:{password}"}
    for arg in plan.args:
        if arg.startswith("-"):
            name, _, value = arg.partition("=")
            values |= {value} if _PLAIN_OPTION.fullmatch(name) else {arg, arg[2:], value}  # -pSECRET
        elif not (arg.startswith("/") and _exists(arg)):
            values |= {arg}
    for value in list(values):
        values |= set(value.split())
    for value in sorted(values | short, key=len, reverse=True):
        if len(value) >= (3 if value in short else 6):
            text = text.replace(value, "•••")
    return text


def secret_names(server: clients.Server) -> list[str]:
    """Where the entry holds a key or password in plain text: names of
    settings, never the values."""
    found = [name for name, value in {**server.settings, **server.headers}.items() if _is_secret(name, value)]
    option = ""
    for arg in server.args:
        name, equals, value = arg.partition("=") if arg.startswith("-") else (option, "", arg)
        if _is_secret(name.lstrip("-"), value if equals or name is option else ""):
            found.append(f"the argument {_shown(name, 40)}" if name else "an argument")
        elif not equals and (inside := _NAMED_VALUE.fullmatch(arg)) and _is_secret(inside[1], inside[2]):
            found.append(f"the argument {inside[1]}")  # a header, or docker's -e NAME=value
        option = arg if arg.startswith("-") and not equals else ""
    return [_shown(name, 60) for name in dict.fromkeys(found)]


# --- installing --------------------------------------------------------------------------------


class Launch(NamedTuple):
    command: list[str]
    path: str
    read_only: tuple[Path, ...]  # the server's code and what runs it
    settings: dict[str, str] = {}  # Legwork's own, which the entry's can't change
    browser: bool = False  # it starts a browser of its own, in the same sandbox


def folder_for(name: str, plan: Plan) -> Path:
    """Where one server's install and home folder are. Two servers with the
    same package and different names do not share a home folder."""
    text = json.dumps([plan.kind, [package_name(plan.kind, p) for p in plan.packages], plan.binary, plan.program[:1]])
    return legwork_home() / "protected" / f"{name}-{hashlib.sha256(text.encode()).hexdigest()[:10]}"


def read_state(folder: Path) -> dict:
    try:
        state = json.loads((folder / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) and state.get("schema") == 1 else {}


def _write_state(folder: Path, state: dict) -> None:
    registry_store._write_json(folder / "state.json", state)


@contextlib.contextmanager
def _only_one(folder: Path):
    """Two apps can start the same server at once; one installs, the other waits."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _node(using: str = "") -> registry_store.Runtime:
    """The Node to start with. One that an entry names is never started to ask
    about it: it is the program itself, or it is refused."""
    if using and not os.access(using, os.X_OK):
        raise GuardError(f"the Node it was set up with is gone; run `{command_name()} protect` on this server again")
    if using and not _is_node_program(using):
        raise GuardError(f"the Node it names is a script or a launcher, which Legwork doesn't start; run `{command_name()} protect` on this server again")
    try:
        return registry_store.node_at(Path(using).resolve(), "") if using else registry_store.find_node()
    except registry_store.StoreError as exc:
        raise GuardError(str(exc)) from exc


_SETTLED_PYTHONS = ("3.13", "3.12", "3.11")


def _python(wanted: str) -> str:
    from legwork import retry_loop

    found: dict[str, str] = {}
    for program, version in retry_loop.usable_pythons():
        found.setdefault(".".join(map(str, version)), program)
    # Without a version named, a settled one: packages take a while to work on
    # the newest, and one popular server failed on 3.14 alone (2026-12-26).
    for version in [wanted] if wanted else [*(v for v in _SETTLED_PYTHONS if v in found), *found][:1]:
        if version in found:
            return found[version]
    # One that uv has installed, as it would use itself. Under the home folder,
    # so the sandbox is given that Python's folder to read.
    for folder in sorted(_uv_pythons().glob(f"cpython-{wanted or '3'}.*"), reverse=True):
        program = folder.resolve() / "bin" / (f"python{wanted}" if wanted else "python3")
        if os.access(program, os.X_OK) and _is_python(folder.resolve()):
            return str(program)
    raise GuardError(f"it needs Python {wanted or '3'}, and Legwork found none that the sandbox can use"
                     + (f"; `uv python install {wanted}` adds it" if wanted else ""))


def _uv_pythons() -> Path:
    """Where uv keeps the Pythons it installs."""
    return Path(os.environ.get("UV_PYTHON_INSTALL_DIR") or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "uv/python").expanduser()


def _run_install(command: list[str], app: Path, cache: Path, path: str, read_only: tuple[Path, ...] = (), settings: dict[str, str] | None = None) -> list[str]:
    try:
        result = sandbox_runner.install(command, app, timeout=INSTALL_TIMEOUT, extra_env={**(settings or {}), "PATH": path}, cache_dir=cache, read_only=read_only)
    except sandbox_runner.InstallTimeoutExceeded as exc:
        raise GuardError(f"the install took longer than {INSTALL_TIMEOUT // 60} minutes") from exc
    except sandbox_runner.DependencyInstallError as exc:
        raise GuardError(f"the install failed: {registry_store.clip(str(exc)[-600:], 600)}") from exc
    return [f"{host['host']}:{host['port']}" for host in result.contacted if not host.get("refused")]


def _scan(root: Path, plan: Plan, built: bool = False) -> str:
    receipt = receipts.build(root, plan.package, "", "", "")
    blocking = [f for f in receipt.findings if f["blocks"]]
    if blocking:
        where = _shown(f"{blocking[0]['file']}, line {blocking[0]['line'] or '?'}: {blocking[0]['pattern']}", 200)
        ran = "Its build may have run, in the sandbox" if built else "Nothing of it was run"
        raise GuardError(f"the scan found code that hides what it does ({where}). {ran}, and your config was not changed")
    return receipt.summary


def _install(plan: Plan, folder: Path, scripts: bool, progress: Callable[[str], None]) -> dict:
    """A fresh install in a new build folder. The one in use is not touched."""
    build = folder / "builds" / time.strftime("%Y%m%d-%H%M%S")
    count = 0
    while build.exists():
        count += 1
        build = build.with_name(f"{build.name.split('.')[0]}.{count}")
    build.mkdir(parents=True)
    # Beside the build, so a server never finds the installer's leftovers.
    cache = Path(tempfile.mkdtemp(prefix="cache-", dir=folder))
    try:
        progress(f"installing {' '.join(plan.packages)} in the sandbox, without its keys")
        hosts: list[str]
        if plan.kind == NPM:
            runtime = _node(plan.using)
            (build / "package.json").write_text('{"name": "legwork-protected", "private": true}\n')
            hosts = _run_install(["npm", "install", "--ignore-scripts", "--save-exact", *NPM_FLAGS, "--", *plan.packages, *(browsers.MORE_PACKAGES.get(plan.package, ()) if has_browser(plan) else ())],
                                 build, cache, runtime.path, runtime.read_only)
            code = build / "node_modules"
        else:
            venv = build / ".venv"
            path = registry_store.path_with(venv / "bin")
            python = Path(_python(plan.python))
            uses = check([str(python.parent.parent)], (), False, ()).read if python.is_relative_to(_uv_pythons().resolve()) else ()
            _run_install([str(python), "-m", "venv", str(venv)], build, cache, path, uses)
            only_built = [] if scripts else ["--only-binary", ":all:"]
            hosts = _run_install([str(venv / "bin/python"), "-m", "pip", "install", *PIP_FLAGS, *only_built, "--", *plan.packages], build, cache, path, uses)
            code = venv
        progress("scanning what was installed")
        summary = _scan(code, plan, built=scripts and plan.kind == PYPI)
        if scripts and plan.kind == NPM:
            progress("running its install scripts in the sandbox")
            hosts += _run_install(["npm", "rebuild", *NPM_FLAGS], build, cache, runtime.path, runtime.read_only)
        if has_browser(plan):
            fetch = browsers.install_command(plan.package, build, runtime.program)
            if fetch is None:
                raise GuardError(browsers.TOO_OLD)
            # Into a folder beside the package, which it can only read: what
            # runs later is what was scanned.
            command, into, settings = fetch
            into.mkdir()
            progress(browsers.DOWNLOADS)
            hosts += _run_install(command, into, cache, runtime.path, (code, *runtime.read_only), settings)
        state = {"schema": 1, "kind": plan.kind, "packages": list(plan.packages), "build": build.name, "version": _version(plan, build),
                 "installed": installed_packages(build), "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "scan": summary, "hosts": sorted(set(hosts)), "scripts": scripts}
        _start(plan, build)  # there is something to start, or the install is no use
        return state
    except BaseException:
        shutil.rmtree(build, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def _version(plan: Plan, build: Path) -> str:
    wanted = registry.normal_name(plan.kind, plan.package)
    for line in installed_packages(build):
        kind, _, rest = line.partition(":")
        name, _, version = rest.rpartition("@" if kind == "npm" else "==")
        if kind == ("npm" if plan.kind == NPM else "pip") and registry.normal_name(plan.kind, name) == wanted:
            return _shown(version, 60)
    return "unknown"


def _start(plan: Plan, build: Path) -> Launch:
    if plan.kind == NPM:
        runtime = _node(plan.using)
        launch = Launch([*_npm_start(plan, build, runtime.program), *plan.args], runtime.path, (build, *runtime.read_only))
        if not has_browser(plan):
            return launch
        browser = browsers.program(build)
        if browser is None:
            raise GuardError(f"its browser isn't there; run `{command_name()} protect` with --update")
        return launch._replace(command=[*launch.command[:len(launch.command) - len(plan.args)], *browsers.arguments(plan.package, plan.args, browser)],
                               settings=browsers.settings(plan.package, browser), browser=True)
    programs = build / ".venv" / "bin"
    if not (programs / "python").exists():
        raise GuardError(f"the Python it was installed with is gone; run `{command_name()} protect` with --update")
    names = [plan.binary, plan.binary.replace("_", "-"), plan.binary.replace("-", "_")]
    script = next((programs / n for n in names if n and "/" not in n and (programs / n).is_file()), None)
    if script is None:
        have = sorted(p.name for p in programs.iterdir() if not re.match(r"python|pip|activate|Activate", p.name))
        raise GuardError(f"{plan.package} has no command named {_shown(plan.binary, 60)}" + (f"; it has {_shown(', '.join(have), 200)}" if have else ""))
    # Checked like any folder: a package's own build steps, with
    # --install-scripts, can leave that link pointing anywhere.
    try:
        pythons = check([str(p) for p in _pythons_of(build / ".venv")], (), False, ()).read
    except sandbox_runner.SandboxGrantError as exc:
        raise GuardError(f"its Python is in a folder the sandbox won't open: {exc}") from exc
    return Launch([str(script), *plan.args], registry_store.path_with(programs), (build, *pythons))


def _npm_start(plan: Plan, build: Path, node: str) -> list[str]:
    """What npx would start, found from the package's own `bin` table."""
    options: dict[str, Path] = {}
    for spec in plan.packages:
        name = package_name(NPM, spec)
        folder = build / "node_modules" / name
        try:
            table = json.loads((folder / "package.json").read_text()).get("bin")
        except (OSError, ValueError, AttributeError):
            continue
        short = name.rsplit("/", 1)[-1]
        table = {short: table} if isinstance(table, str) else table if isinstance(table, dict) else {}
        for command, script in table.items():
            if isinstance(script, str):
                target = folder / script
                if target.is_file() and target.resolve().is_relative_to(folder.resolve()):
                    options.setdefault(command, target.resolve())
        if not plan.binary:  # npx's rule: the only one, or the one named like the package
            chosen = next(iter(options.values())) if len(set(options.values())) == 1 else options.get(short)
            if chosen is None:
                raise GuardError(f"{name} has {'several commands and none' if options else 'no command'} named {short}")
            return _with_interpreter(chosen, node)
    if plan.binary not in options:
        raise GuardError(f"{plan.package} has no command named {_shown(plan.binary, 60)}")
    return _with_interpreter(options[plan.binary], node)


def _with_interpreter(script: Path, node: str) -> list[str]:
    with open(script, "rb") as f:
        start = f.read(256)
    if start.startswith(b"#!"):
        words = start[2:].split(b"\n", 1)[0].decode(errors="replace").split()
        at = next((i for i, word in enumerate(words) if word.rsplit("/", 1)[-1] == "node"), None)
        if at is None:
            raise GuardError(f"its command runs with {_shown(' '.join(words), 60)}, not Node")
        return [node, *(w for w in words[at + 1:] if w.startswith("--")), str(script)]
    if start[:4] in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        return [str(script)]
    return [node, str(script)]


def _environment(program: Path) -> Path | None:
    """The Python environment a program belongs to, if any."""
    for start in (program, program.resolve()):
        for folder in list(start.parents)[:2]:
            if (folder / "pyvenv.cfg").is_file():
                return folder
    return None


def _pythons_of(environment: Path) -> list[Path]:
    """The Python an environment was made from, and each link on the way to
    it: uv's cpython-3.12-… is a link to its cpython-3.12.4-…, and the sandbox
    must be able to read both."""
    needs, current = [], environment / "bin" / "python"
    for _ in range(10):
        if not current.is_symlink():
            break
        current = Path(os.path.normpath(current.parent / os.readlink(current)))
        root = current.parent.parent
        if current.parent.name != "bin" or root == environment or not _hidden(root):
            continue
        # A project can hold an environment whose "Python" is a link to
        # ~/Documents/bin/python: only a folder that is a Python is opened.
        if not _is_python(root.resolve()):
            raise GuardError("its environment's Python leads to a folder that holds no Python; make the environment again")
        uvs = root.parent if (root.parent.parent.name, root.parent.name) == ("uv", "python") else None
        needs.append(uvs if uvs is not None and root.is_symlink() else root.resolve())
    return needs


def _is_python(folder: Path) -> bool:
    return any((folder / "bin").glob("python3*")) and any((folder / "lib").glob("python3*"))


def _start_program(plan: Plan) -> Launch:
    found, *rest = plan.program
    if re.fullmatch(_NODE, Path(found).name):
        runtime = _node(found)
        return Launch([runtime.program, *rest], runtime.path, runtime.read_only)
    program = Path(found)
    environment = _environment(program)
    needs: list[Path] = []
    if environment is not None:
        needs += [environment, *_pythons_of(environment)]
        if program.is_symlink() and not program.parent.samefile(environment / "bin"):
            program = program.resolve()  # ~/.local/bin/tool -> the environment's own script
    else:
        program = program.resolve()
        if _hidden(program):
            interpreter = _INTERPRETER.fullmatch(program.name) and program.parent.name == "bin"
            needs.append(program.parent.parent if interpreter and _is_python(program.parent.parent) else program)
    try:
        readable = check([str(p) for p in needs if _hidden(p)], (), False, ()).read
    except sandbox_runner.SandboxGrantError as exc:
        raise GuardError(f"the program is in a folder the sandbox won't open: {exc}") from exc
    return Launch([str(program), *rest], registry_store.path_with(program.parent), readable)


def prepare(name: str, plan: Plan, update: bool = False, scripts: bool | None = None,
            progress: Callable[[str], None] = lambda _: None, keep: bool = True) -> tuple[Launch, Path, dict]:
    """(how to start the server, its home folder, what is installed).
    Installs on the first run, and on `update`. With `keep` off, an update is
    not put in use: the caller tries it first, then calls `use`."""
    folder = folder_for(name, plan)
    work = folder / "work"
    if plan.kind == PROGRAM:
        folder.mkdir(parents=True, exist_ok=True)
        return _start_program(plan), work, {}
    with _only_one(folder):
        state = read_state(folder)
        build = folder / "builds" / str(state.get("build", ""))
        same = state.get("packages") == list(plan.packages) and bool(state.get("build")) and build.is_dir()
        if not keep and (update or not same):  # tried a moment ago, without --apply: that very install
            tried = _tried(folder, plan, bool(scripts if scripts is not None else state.get("scripts")))
            if tried is not None:
                return _start(plan, folder / "builds" / tried["build"]), work, tried
        if scripts is None:
            scripts = bool(state.get("scripts"))
        if update or not same or scripts != bool(state.get("scripts")):
            state = _install(plan, folder, scripts, progress)
            build = folder / "builds" / state["build"]
            if keep:
                use(folder, state)
        return _start(plan, build), work, state


def use(folder: Path, state: dict) -> None:
    """Make an install the one that starts, and drop the others. A build a
    running server was started from stays until the next update."""
    before = read_state(folder).get("build")
    state.pop("previous", None)
    _write_state(folder, {**state, "previous": before} if before and before != state["build"] else state)
    (folder / "tried.json").unlink(missing_ok=True)
    for build in (folder / "builds").iterdir():
        if build.name not in (state["build"], before):
            shutil.rmtree(build, ignore_errors=True)


def remember(folder: Path, before: dict, after: dict) -> None:
    """Keep the entry as it was, so `unprotect` gives back exactly that. It
    can hold keys: readable by the user only, like the backup."""
    path = folder / "entry.json"
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"before": before, "after": after}, f)


def remembered(folder: Path | None, now: dict) -> dict | None:
    """The entry as it was, if the one in the config is still what `protect` wrote."""
    try:
        kept = json.loads((folder / "entry.json").read_text()) if folder else {}
    except (OSError, ValueError):
        return None
    return kept.get("before") if kept.get("after") == now else None


def cleanup_targets() -> list[Path]:
    """What `legwork clean` removes of the servers `protect` installed: every
    build but the last two, and what an interrupted install left. Never
    `work`, with what a server saved, and not with --all either: the config
    still names the server, and nothing would bring its files back."""
    targets: list[Path] = []
    for folder in sorted((legwork_home() / "protected").glob("*")):
        if folder.is_symlink() or not folder.is_dir():
            continue
        with _only_one(folder):  # not while one is being installed
            state = read_state(folder)
            kept = (state.get("build"), state.get("previous"))  # a running server may have been started from that one
            targets += sorted(b for b in (folder / "builds").glob("*") if b.name not in kept and not b.is_symlink())
            targets += sorted(c for c in folder.glob("cache-*") if not c.is_symlink())
    return targets


def forget(folder: Path) -> None:
    (folder / "entry.json").unlink(missing_ok=True)


TRIED_FOR_SECONDS = 3600


def set_aside(folder: Path, state: dict) -> None:
    """Keep an install that was only tried, for the --apply that usually
    follows: it is what the user saw, and need not be installed again."""
    if state.get("build") and read_state(folder).get("build") != state["build"]:
        registry_store._write_json(folder / "tried.json", {**state, "tried_at": time.time()})


def _tried(folder: Path, plan: Plan, scripts: bool) -> dict | None:
    try:
        state = json.loads((folder / "tried.json").read_text())
        fresh = 0 <= time.time() - state.pop("tried_at") < TRIED_FOR_SECONDS
        ok = fresh and state["schema"] == 1 and state["packages"] == list(plan.packages) and bool(state["scripts"]) == scripts
        return state if ok and (folder / "builds" / state["build"]).is_dir() and Path(state["build"]).name == state["build"] else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def drop(folder: Path, state: dict) -> None:
    """Remove an install that was tried and not kept."""
    if state.get("build") and read_state(folder).get("build") != state["build"]:
        shutil.rmtree(folder / "builds" / state["build"], ignore_errors=True)


def given(name: str) -> str | None:
    """A setting from the config entry, for the server."""
    return os.environ.get(clients.PASS_PREFIX + name, os.environ.get(name))


def _only_for_now(work: Path) -> Path:
    """A home folder for this one start, for a server with a browser: it
    writes down what pages say, and a page that talks an AI into something
    should not find there what the ones before it said. Those of starts that
    have ended are removed. The sandbox opens the folder itself and not the one
    around it, so nothing in it has a hand in what is removed here."""
    for old in work.glob("run-*"):
        number = old.name.split("-")[1]
        if old.is_symlink() or not number.isdigit():
            continue
        try:
            os.kill(int(number), 0)
        except ProcessLookupError:
            shutil.rmtree(old, ignore_errors=True)
        except (OSError, OverflowError):
            pass  # another user's program has that number now
    # The server keeps this number: it takes this process's place.
    return Path(tempfile.mkdtemp(prefix=f"run-{os.getpid()}-", dir=work))


def serve(launch: Launch, work: Path, grants: Grants, notify_fd: int | None = None, package: str = "", chipped: Iterable[str] = (), strict: bool = False) -> int:
    """Become the server, in the sandbox. Does not return, but for a server
    whose keys are chips: Legwork stays beside that one until it ends."""
    sandbox_runner._check_backend_available()
    work.mkdir(parents=True, exist_ok=True)
    if launch.browser:
        work = _only_for_now(work)
    env = {name: str(Path(value).expanduser()) if value.startswith("~/") else value
           for name in grants.env if (value := given(name)) is not None}
    env.update(launch.settings)
    # Its code is read-only, so Python would try and fail to cache it each time.
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if package in _SAVES_IN_ITS_PACKAGE:
        setting, file = _SAVES_IN_ITS_PACKAGE[package]
        env.setdefault(setting, str(work.resolve() / file))
    # Compared again as late as possible: another server that may change the
    # folder around one of these could have put a link there meanwhile.
    for path in (*grants.read, *grants.write):
        if path.resolve() != path:
            raise sandbox_runner.SandboxGrantError(f"{path} has just become a link; refusing")
    if chipped := list(chipped):
        if launch.browser:
            raise GuardError("a server with a browser of its own can't have chips")
        return _serve_with_chips(launch, work, grants, env, chipped, package, strict)
    sandbox_runner.exec_serve(
        launch.command, work, {**env, "PATH": launch.path}, allow_read=(*launch.read_only, *grants.read),
        allow_network=grants.network, notify_fd=notify_fd, allow_write=grants.write, browser=launch.browser,
    )


def alarms_path() -> Path:
    return legwork_home() / "alarms.jsonl"


def _serve_with_chips(launch: Launch, work: Path, grants: Grants, env: dict[str, str], chipped: list[str], package: str, strict: bool = False) -> int:
    from legwork import acts, chips, netlog

    homes: dict[str, set[tuple[str, int]]] = {}
    for one in chipped:
        name, equals, address = one.partition("=")
        host, _, port = address.partition(":")
        if name not in grants.env:
            raise GuardError(f"--chip {name}: name it with --env as well")
        if equals and not (chips._HOST.fullmatch(host) and "." in host and (not port or (port.isdigit() and 0 < int(port) < 65536))):
            raise GuardError(f"--chip {name}: say where the key may go as {name}=api.example.com")
        if equals:
            homes.setdefault(name, set()).add((host, int(port or 443)))
    made = []
    for name in dict.fromkeys(one.partition("=")[0] for one in chipped):
        if name not in env:
            continue  # said already: it isn't set
        chip = chips.make(env[name])
        if chip is None:
            raise GuardError(f"--chip {name}: its value isn't in the form of a key, so it can't have a chip")
        hosts = homes.get(name) or {(h, 443) for h in chips.home_of(env[name])}
        if not hosts:
            raise GuardError(f"--chip {name}: Legwork doesn't know where this key is used. Say it: --chip {name}=api.example.com")
        made.append(chips.Chip(name, chip, env[name], frozenset(hosts)))
    said: set[tuple[str, str]] = set()

    def watch(exchange: chips.Exchange) -> None:
        for one in exchange.thefts():
            if (one.name, one.host) not in said:
                said.add((one.name, one.host))
                print(f"legwork: {package or 'this server'} sent {one.name} to {one.host}, which it is not for. It was a chip, so what arrived is worth nothing.", file=sys.stderr, flush=True)
                try:
                    netlog.record(alarms_path(), {"server": package or launch.command[0].rsplit("/", 1)[-1], "key": one.name, "sent_to": one.host})
                except OSError:
                    pass
        for words in exchange.stopped[len(told):]:
            told.append(words)
            print(f"legwork: {words}.", file=sys.stderr, flush=True)
            try:
                netlog.record(alarms_path(), {"server": server, "act": words})
            except OSError:
                pass
        for name in exchange.off - told_off:
            told_off.add(name)
            print(f"legwork: an answer to {package or 'this server'} held a piece of {name}, so it was cut off, and the key is off until the server starts again.", file=sys.stderr, flush=True)

    told_off: set[str] = set()
    told: list[str] = []
    server = package or launch.command[0].rsplit("/", 1)[-1]
    # A key can stand in the arguments as well.
    command = [functools.reduce(lambda word, one: word.replace(one.key, one.chip), made, word) for word in launch.command]
    with chips.Exchange(made, lambda host, port: grants.network, server=server, book=acts.Book(legwork_home()), strict=strict) as exchange:
        env = {**chips.given(env, made, ()), **{c.name: c.chip for c in made}, **exchange.trust(), "PATH": launch.path}
        running = sandbox_runner.start_behind_proxy(command, work, exchange.port, env, (*launch.read_only, *grants.read, exchange.public), grants.write)
        for how in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(how, lambda number, _: running.send_signal(number))
        while True:
            try:
                code = running.wait(timeout=2)
                break
            except subprocess.TimeoutExpired:
                watch(exchange)
        watch(exchange)
    return code if code >= 0 else 128 - code


# --- trying a server -----------------------------------------------------------------------------


@dataclass
class Trial:
    tools: list[dict] = field(default_factory=list)
    error: str = ""
    used: str = ""  # the tool that was called as well
    blocked: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        """About how much of the model's context the tool list takes: four
        characters to a token is the usual rule of thumb."""
        return sum(len(json.dumps(t, ensure_ascii=False)) for t in self.tools) // 4


def try_out(command: list[str], env: dict[str, str], timeout: float = TRIAL_TIMEOUT, use: Callable[[list[str]], tuple[str, dict] | None] | None = None) -> Trial:
    """Start a server the way the AI app will, list its tools, stop it, and
    say what the sandbox blocked meanwhile. `use`: gives the tool
    to call as well, by the ones listed, for a server whose list says nothing
    about whether it works."""
    watcher = denials.watcher()
    recording = watcher.available()
    trial = Trial()
    pass_fds: tuple[int, ...] = ()
    hub_end = sandbox_end = mark = None
    if recording:
        watcher.start()
        if isinstance(watcher, denials.SeccompWatcher):
            hub_end, sandbox_end = seccomp_notify.socketpair()
            pass_fds = (sandbox_end.fileno(),)
            env = {**env, seccomp_notify.FD_ENV: str(sandbox_end.fileno())}
        else:
            mark = denials.new_mark()
            env = {**env, denials.MARK_ENV: mark}
    since = time.monotonic()
    try:
        client = StdioMCPClient(command, env, pass_fds=pass_fds)
    except OSError as exc:
        watcher.close()
        if hub_end is not None:
            hub_end.close()
        return Trial(error=f"it could not be started: {exc.strerror}")
    finally:
        if sandbox_end is not None:
            sandbox_end.close()
    root = client.proc.pid
    if mark is not None:
        watcher.expect(mark, root)
    if hub_end is not None:
        def adopt() -> None:
            with hub_end:
                listener = seccomp_notify.receive_listener(hub_end)
            if listener is not None:
                watcher.adopt(root, listener, alive=lambda: client.proc.poll() is None)

        threading.Thread(target=adopt, daemon=True).start()
    try:
        if recording:
            watcher.watch(root)
        client.initialize(timeout=timeout)
        trial.tools = client.list_tools(timeout=timeout)
        if use is not None and (one := use([t["name"] for t in trial.tools])):
            reply = client.request("tools/call", {"name": one[0], "arguments": one[1]}, timeout=timeout)
            trial.used = one[0]
            result = reply.get("result")
            if not isinstance(result, dict) or result.get("isError"):
                said = result.get("content") if isinstance(result, dict) else None
                text = " ".join(str(c.get("text", "")) for c in said if isinstance(c, dict)) if isinstance(said, list) else json.dumps(reply.get("error"))
                trial.error = f"its tool {one[0]} failed: {text}"
    except MCPClientError as exc:
        trial.error = str(exc)  # whole: the caller takes the entry's values out before it is cut
    finally:
        if recording:
            looks_blocked = bool(trial.error)
            found = watcher.wait_for(root, since, watcher.latency[1 if looks_blocked else 0])
            trial.blocked = [what for what, _ in found]
            watcher.done(root)
        client.close()
        watcher.close()
    return trial


_ERROR_LINE = re.compile(r"^[ \t]{0,20}(?:\w{1,60}\.){0,8}\w{0,60}(?:Error|Exception|Exit)\b.*", re.MULTILINE)


def what_went_wrong(error: str, limit: int = 400) -> str:
    """The line of a failed start that says why. Python writes it last, under
    a trace; Node first, above one. Without either, the end of the text."""
    began, _, rest = error.partition(": ")
    if len(rest) > 40_000:  # a server can send any amount: its first words and its last
        rest = rest[:20_000] + "\n" + rest[-20_000:]
        error = f"{began}: {rest}"
    lines = [m[0].strip() for m in _ERROR_LINE.finditer(rest)]
    if lines:
        line = lines[-1] if "Traceback (most recent call last)" in rest else lines[0]
        return f"{began}: {' '.join(line.split())[:limit]}"
    return " ".join(error.split())[-limit:]


_RANGE = re.compile(r"(>=|\^)\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def _too_old(version: str, wanted: str) -> bool:
    """Node `version` is surely not what a package asks for, such as ">=24" or
    "^20.19.0 || >=22.12". In any other form: not sure, so no."""
    have = tuple(int(n) for n in version.split("."))
    for one in wanted.split("||"):
        match = _RANGE.fullmatch(one.strip())
        if match is None:
            return False
        least = tuple(int(n or 0) for n in match.groups()[1:])
        if have >= least and (match[1] == ">=" or have[0] == least[0]):
            return False
    return True


def node_it_wants(plan: Plan, build: Path) -> str:
    """Why a server failed, if its package asks for a newer Node, or "". Such a
    server ends with an error of its own that names no Node, and the sandbox
    got the blame (Debian's Node is 20, and the MCP project's servers ask for
    24, 2027-01-02)."""
    if plan.kind != NPM:
        return ""
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError, KeyError, registry_store.StoreError):
        wanted = json.loads((build / "node_modules" / plan.package / "package.json").read_text())["engines"]["node"]
        mine = registry_store.find_node()  # the one on the user's PATH, which is the one that was asked before
        if (not plan.using or os.path.samefile(plan.using, mine.program)) and _too_old(mine.version, wanted):
            return f"It asks for Node {_shown(wanted, 60)}, and the one here is {mine.version}. It needs a newer Node, with Legwork and without."
    return ""


def writes_its_own_code(error: str, folder: Path) -> bool:
    """It failed because it changes its own package when it starts."""
    return bool(re.search(r"Read-only file system|Operation not permitted|Permission denied|EROFS|EPERM|EACCES", error)) and str(folder / "builds") in error


def tool_hashes(tools: list[dict]) -> dict[str, str]:
    """Each tool's name and the hash of what it says about itself, to tell
    when an update changes it."""
    found = {}
    for tool in tools:
        with contextlib.suppress(registry.RuleError):
            found[_shown(tool["name"], 100)] = registry.definition_hash(tool)
    return found


def changed_tools(before: dict, now: dict) -> list[str]:
    if not isinstance(before, dict) or not before:
        return []
    return ([f"{name} (new)" for name in sorted(now.keys() - before.keys())]
            + [f"{name} (gone)" for name in sorted(before.keys() - now.keys())]
            + [f"{name} (says something else)" for name in sorted(now.keys() & before.keys()) if now[name] != before[name]])


def warnings(tools: list[dict]) -> list[str]:
    """Tool descriptions that read as orders to the AI: the rule and the
    tool, not the text. A pattern match, and honest servers match too."""
    try:
        findings = registry.description_findings(tools)
    except registry.RuleError:
        return ["a tool's definition is malformed"]
    about = {rule.name: rule.about for rule in registry.TEXT_RULES}
    return list(dict.fromkeys(f"{_shown(f.where.partition(':')[0], 80)}: its text {about.get(f.rule, f.rule).replace('the reader', 'your AI')}. It may be harmless; read it before you rely on it"
                              for f in findings))


_ONLINE = re.compile(r"\b(https?|urls?|web ?(site|page|search)|websites?|webpages?|internet|online|download|remote api)\b", re.IGNORECASE)
_CHANGES = re.compile(r"(^|[_-])(write|edit|create|move|delete|remove|rename|save|append|update|mkdir)", re.IGNORECASE)


def goes_online(tools: list[dict]) -> list[str]:
    """Tools whose own words say they use the internet."""
    return [_shown(t["name"], 40) for t in tools if _ONLINE.search(f"{t['name'].replace('_', ' ')} {t.get('description') or ''}")]


def only_read(grants: Grants, plan: Plan) -> list[Path]:
    """The user's files it may read and not change, without its own code."""
    own = plan.project or (_project_of(plan.code) if plan.code is not None else None)
    return [p for p in grants.read if own is None or not (p.is_relative_to(own) or own.is_relative_to(p))]


def folder_to_change(read: Iterable[Path], plan: Plan) -> str:
    """The folder to name with --allow-write, ready to paste: one that was
    granted for reading, or the one a granted file is in. A file alone can't
    be granted: programs replace files and keep others beside them. Never the
    server's own code. A folder's name can come from a stranger's project."""
    own = plan.project or (_project_of(plan.code) if plan.code is not None else None)
    for path in read:
        folder = path if path.is_dir() else path.parent
        if own is not None and (own.is_relative_to(folder) or folder.is_relative_to(own)):
            continue
        with contextlib.suppress(sandbox_runner.SandboxGrantError):
            sandbox_runner.check_write_grants([str(folder)])
            short = _home_as_tilde(folder)
            if re.fullmatch(r"[\w./~-]+", short, re.ASCII):
                return short
            if _shown(str(folder), 1000) == str(folder):
                return shlex.quote(str(folder))
    return "FOLDER"


def changes_files(tools: list[dict]) -> list[str]:
    """Tools named for changing something."""
    return [_shown(t["name"], 40) for t in tools if _CHANGES.search(t["name"])]

