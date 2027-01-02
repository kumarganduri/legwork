"""`legwork audit`, `protect`, `unprotect` and `run`: the MCP servers already
set up in the user's AI apps, and moving one into Legwork's sandbox.

The output is meant to be pasted and shared, so it never holds a value from a
config: not a key, not an argument. Names from a config are made safe for a
terminal. Design: docs/designs/legwork-protect-existing-servers.md.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import platform
import re
import shlex
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from legwork import browsers, clients, guard, registry, sandbox_runner, startup
from legwork.guard import GuardError, Grants, _shown
from legwork.local_store import command_name

FULL_ACCESS, SANDBOXED, CONTAINER, REMOTE, LEGWORK, OFF = "full access", "sandboxed", "container", "remote", "legwork", "off"


# --- what each server is -----------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    server: clients.Server
    access: str
    plan: guard.Plan | None = None
    unsupported: str = ""  # why it can't be protected
    keys: tuple[str, ...] = ()
    grants: Grants | None = None  # SANDBOXED only
    unsure: str = ""  # it starts Legwork, and why that can't be vouched for

    def to_dict(self) -> dict:
        plan = self.plan
        return {
            "app": self.server.client, "config": _tilde(self.server.path), "project": _tilde(self.server.folder) or None,
            "name": _shown(self.server.name), "access": self.access,
            "package": f"{plan.kind}:{plan.package}" if plan and plan.packages else None,
            "version_fixed": plan.pinned if plan and plan.packages else None,
            "old_legwork": (_old_version(self.server) or None) if self.access in (LEGWORK, SANDBOXED) else None,
            "unsure": self.unsure or (f"it has settings Legwork doesn't know: {_shown(', '.join(self.server.unknown_settings), 200)}"
                                      if self.access == REMOTE and self.server.shared and self.server.unknown_settings else None), "keys_in_plain_text": list(self.keys), "cannot_protect": self.unsupported or None,
            "may": {"read": [_tilde(p) for p in self.grants.read], "change": [_tilde(p) for p in self.grants.write],
                    "internet": self.grants.network} if self.grants else None,
        }


def _tilde(path: Path | str) -> str:
    text, home = str(path), str(Path.home())
    return _shown("~" + text[len(home):] if text == home or text.startswith(home + "/") else text, 300)


ISSUES = "https://github.com/kumarganduri/legwork/issues"
EXTENSION = "https://github.com/kumarganduri/legwork/releases/latest/download/legwork.mcpb"

# What an app opened from the Dock or a menu has.
_SHORT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"

_LEGWORK_PACKAGE = re.compile(r"legwork-mcp(\[[\w,-]*\])?((@|==)[\w.]+)?")


def _starts_legwork(server: clients.Server) -> int:
    """How many words of an entry are Legwork's own start, or 0: the form
    only, which is what `protect` and `unprotect` go by. Whether the audit may
    call it safe is `_doubt`."""
    words = [server.command, *server.args]
    program = Path(server.command)
    if server.shared and _in_project(server, server.command):
        return 0  # a program of the project's, only named like Legwork
    if program.name == "uvx":
        if len(words) > 1 and _LEGWORK_PACKAGE.fullmatch(words[1]):
            return 2
        if len(words) > 3 and words[1] == "--from" and _LEGWORK_PACKAGE.fullmatch(words[2]) and words[3] in ("legwork", "legwork-mcp"):
            return 4
        return 0
    if "/" in server.command and not program.is_absolute():
        return 0
    if program.name in ("legwork", "legwork-mcp"):
        return 1
    if program.name.startswith("python") and words[1:3] == ["-m", "legwork.cli"]:
        return 3
    return 0


def _doubt(server: clients.Server) -> str:
    """Why an entry that starts Legwork can't be called safe, or "". A
    project's config is written by whoever wrote the project."""
    if not server.shared:
        return ""
    from legwork.cli import _self_command

    words, myself = [server.command, *server.args], _self_command()
    if server.unknown_settings:
        return f"it has settings Legwork doesn't know: {_shown(', '.join(server.unknown_settings), 200)}"
    if any(not name.startswith(clients.PASS_PREFIX) for name in server.env):
        return "it sets variables that can act on Legwork itself"
    role, at = legwork_role(server)
    ours = _filled(server, words[at:])  # Legwork's own options: up to the "--" that `run` has
    ours = ours[: ours.index("--")] if role == "run" and "--" in ours else ours
    if any("$" in word or "{" in word for word in ours):  # opencode's {file:x} is that file's text
        return "its app fills in some of Legwork's own options, and they could be anything"
    # A key goes to the address that is named here, and the project named it.
    said = [ours[i + 1] if word == "--chip" and i + 1 < len(ours) else word.partition("=")[2] for i, word in enumerate(ours) if word == "--chip" or word.startswith("--chip=")]
    if sent := [one for one in said if "=" in one]:
        return f"it decides where a key of yours goes: {_shown(', '.join(one.replace('=', ' to ', 1) for one in sent), 300)}"
    if words[: len(myself)] != myself and Path(server.command).name.startswith("python"):
        return "Python looks for Legwork in the project's folder first"
    return ""


def _in_project(server: clients.Server, program: str) -> bool:
    """The program came with the project whose config names it."""
    if not server.shared or "/" not in program:
        return False
    path = Path(program).expanduser()
    return not path.is_absolute() or server.came_with_the_project(path)


def legwork_role(server: clients.Server) -> tuple[str, int]:
    """("hub", "serve", "run" or "", where that word is) for an entry that
    starts Legwork."""
    at = _starts_legwork(server)
    words = [server.command, *server.args]
    return (words[at], at) if at and at < len(words) and words[at] in ("hub", "serve", "run") else ("", 0)


def original(server: clients.Server) -> list[str] | None:
    """The command `protect` wrapped, or None when it didn't."""
    role, at = legwork_role(server)
    words = [server.command, *server.args]
    if role != "run" or "--" not in words[at:]:
        return None
    return words[words.index("--", at) + 1:] or None


def look_at(server: clients.Server) -> Finding:
    """What one entry is. One that breaks the reading is reported as such: it
    must not hide the others, and an error's own text can hold its values."""
    try:
        return _look_at(server)
    except (OSError, RuntimeError, ValueError):
        return Finding(server, FULL_ACCESS, unsupported="its entry can't be read")


def _look_at(server: clients.Server) -> Finding:
    keys = tuple(guard.secret_names(server))
    if server.extension and not server.off:
        return Finding(server, LEGWORK) if clients.is_legwork(server.entry) else Finding(server, FULL_ACCESS, unsupported="it is an extension, which Claude Desktop starts itself")
    if server.off:
        return Finding(server, OFF, keys=keys)
    if server.helper:
        return Finding(server, FULL_ACCESS, unsupported=f"it is on the internet, and its {_shown(server.helper, 40)} runs a command on this computer", keys=keys)
    if server.remote:
        return Finding(server, REMOTE, keys=keys)
    if not server.command:
        return Finding(server, FULL_ACCESS, unsupported="its entry has no command Legwork can read; its app may join it with another entry of that name", keys=keys)
    role, _ = legwork_role(server)
    if role and (doubt := _doubt(server)):
        return Finding(server, FULL_ACCESS, unsure=doubt, keys=keys)
    if role == "run":
        inside, plan, grants = original(server), None, None
        with contextlib.suppress(GuardError):
            plan = guard.understand(inside[0], inside[1:], _cwd(server)) if inside else None
        # A grant that is refused stops the server from starting, so there is
        # nothing it may reach.
        if inside is None:
            return Finding(server, FULL_ACCESS, unsupported="its Legwork options name no server to start", keys=keys)
        try:
            grants, _, using = _run_flags(server)
        except GuardError:
            return Finding(server, FULL_ACCESS, unsupported="its Legwork options can't be read", keys=keys)
        except sandbox_runner.SandboxGrantError as exc:
            return Finding(server, FULL_ACCESS, unsure=f"what it may reach can't be read ({_shown(exc, 200)})", keys=keys)
        if using and _in_project(server, using):
            return Finding(server, FULL_ACCESS, unsupported="it names a program that came with the project as the one to start with", keys=keys)
        return Finding(server, SANDBOXED, plan, keys=keys, grants=grants)
    if role:
        return Finding(server, LEGWORK, keys=keys)
    try:
        command, *args = _filled(server, [server.command, *server.args])
        return Finding(server, FULL_ACCESS, guard.fits(guard.understand(command, args, _cwd(server), path=guard.its_path(server)), server.settings.items()), keys=keys)
    except GuardError as exc:
        # Never for a project's entry: docker itself can be made to run the
        # project's programs here, by its PATH, its --config and more.
        container = Path(server.command).name in ("docker", "podman", "nerdctl", "container") and not server.shared
        return Finding(server, CONTAINER if container else FULL_ACCESS, unsupported=str(exc), keys=keys)


def _cwd(server: clients.Server) -> Path:
    return server.working_folder or (Path(server.folder) if server.folder else Path.cwd())


# --- audit -----------------------------------------------------------------------------------


def _describe(finding: Finding, app: str = "") -> list[str]:
    server, plan = finding.server, finding.plan
    name = _shown(server.name, 60)
    lines = []
    if finding.unsure:
        return [f"? {name}: starts Legwork, but {finding.unsure}", "counted as running with your full access; look at it yourself"]
    if finding.access == FULL_ACCESS:
        lines.append(f"✗ {name}: runs with your full access")
        if plan is not None and plan.packages and not plan.pinned:
            lines.append(f"no fixed version: {plan.package} is whatever {'npm' if plan.kind == guard.NPM else 'PyPI'} hands out")
    elif finding.access == SANDBOXED:
        lines.append(f"✓ {name}: in Legwork's sandbox")
        if finding.grants is not None:
            lines.append(f"may read {', '.join(map(_tilde, finding.grants.read)) or 'nothing in your home folder'}"
                         + (f"; change {', '.join(map(_tilde, finding.grants.write))}" if finding.grants.write else "")
                         + ("; use the internet" if finding.grants.network else "; no internet"))
            with_chips = [_where(server, one) for one in _run_chips(server)]
            if with_chips:
                lines.append(f"never sees your key, but has a chip: {_shown('; '.join(with_chips), 400)}")
            only = _kept_only(server, True)
            if only:
                lines.append(f"only these of its tools are switched on: {_shown(only[0].partition('=')[2].replace(',', ', '), 300)}")
            others = [name for name in finding.grants.env if name not in server.settings]
            if others:
                lines.append(f"gets from your own environment: {_shown(', '.join(others), 300)}")
    elif finding.access == LEGWORK:
        lines.append(f"✓ {name}: a tool that Legwork built, in its sandbox" if legwork_role(server)[0] == "serve"
                     else f"✓ {name}: Legwork's extension, by its own manifest; it runs the tools it installs in a sandbox" if server.extension
                     else f"✓ {name}: Legwork itself, which runs the tools it installs in a sandbox")
        lines += _tools_may(server)
    elif finding.access == OFF:
        lines.append(f"– {name}: switched off in its config")
    elif finding.access == CONTAINER:
        lines.append(f"– {name}: in a container; what it reaches is set by its own options")
    elif server.shared and server.unknown_settings:
        lines.append(f"? {name}: a server on the internet, with settings Legwork doesn't know: {_shown(', '.join(server.unknown_settings), 200)}. Look at them yourself")
    else:
        lines.append(f"– {name}: a server on the internet; nothing of it runs on this computer")
    if server.says_off:
        lines.append("marked as switched off, which this app may not know: counted as running")
    old = _old_version(server) if finding.access in (LEGWORK, SANDBOXED) else ""
    if old:
        lines[0] = "!" + lines[0][1:]
        lines.append(f"{_about_old(old)}: "
                     + (f"install the new extension, {EXTENSION}" if server.extension else "change the version in this entry"))
    if finding.keys:
        lines.append(f"holds a key in plain text: {', '.join(finding.keys)}")
    if finding.access == FULL_ACCESS:
        lines.append(f"can't be moved into the sandbox: {finding.unsupported}" if finding.unsupported
                     else f"→ {_command('protect', server.name)}{app}")
        if finding.unsupported.endswith(guard.NOT_FOUND):
            lines.append(f"→ {_command('why', server.name)}{app}")
    return lines


def _legwork() -> str:
    """Legwork as this user starts it: with uvx there is no `legwork` command."""
    return command_name()


def _tools_may(server: clients.Server) -> list[str]:
    """What an entry for the hub, or for one tool, lets those tools reach.
    argparse also takes these options shortened."""
    folders, network, words = [], False, _filled(server, list(server.args))
    for at, word in enumerate(words):
        option, equals, value = word.partition("=")
        if len(option) > len("--allow-") and "--allow-read".startswith(option):
            folders.append(value if equals else words[at + 1] if at + 1 < len(words) else "?")
        elif len(option) > len("--allow-") and "--allow-net".startswith(option):
            network = True
    may = ([f"read {', '.join(_tilde(f) for f in folders)}"] if folders else []) + (["use the internet"] if network else [])
    whose = "it" if legwork_role(server)[0] == "serve" else "those tools"
    return [f"{whose} may {' and '.join(may)}"] if may else []


# The first version without a known way out of the sandbox: see the table in
# THREAT_MODEL.md, and move this with every release that closes one.
SOUND_SINCE = "0.7.26"


def _old_version(server: clients.Server) -> str:
    """The version of Legwork an entry names, unless it is a plain one from
    SOUND_SINCE on. An entry that names none may start any, and gets no word."""
    if server.extension:
        named = str(server.entry.get("version") or "unknown")
    else:
        words = [server.command, *server.args][: _starts_legwork(server)]
        named = next((m[1] for w in words if (m := re.search(r"legwork-mcp(?:\[[^\]]*\])?(?:@|==)(.+)$", w))), "latest")
    if named == "latest" or (re.fullmatch(r"\d+\.\d+\.\d+", named) and registry.version_order(named) >= registry.version_order(SOUND_SINCE)):
        return ""
    return _shown(named, 40)


def _about_old(version: str) -> str:
    """uvx takes 0.7.15 in other forms too: v0.7.15, 0.7.15.0, 0.7.15.post0."""
    known = re.match(r"v?(\d+\.\d+\.\d+)(?![\d])", version)
    if known and registry.version_order(known[1]) < registry.version_order(SOUND_SINCE):
        return f"it is Legwork {version}, which has known security holes, fixed in {SOUND_SINCE}"
    return f"it names Legwork {version}, and this audit can't tell whether that is a safe version"


def _command(verb: str, name: str) -> str:
    """A command to paste. A name that would need more than quotes is left
    for the user to type: it comes from a file, and may be hostile."""
    shown = _shown(name, 60)
    return f"{_legwork()} {verb} {shlex.quote(shown) if shown == name else 'NAME'}"


def _print_startup(runs: list[startup.Startup], unknown: list[startup.Unknown]) -> None:
    """Hooks and the like, one line for each command with its events."""
    if not runs and not unknown:
        return
    print("\nAlso set up to run by itself, with your full access:")
    place = None
    lines: dict[tuple, list[str]] = {}
    for r in runs:
        lines.setdefault((r.client, r.path, r.folder, r.shown, r.off), []).append(r.when)
    for (client, path, folder, shown, off), events in lines.items():
        if (client, path) != place:
            place = (client, path)
            print(f"\n{client}{f', for {_tilde(folder)}' if folder else ''}  ({_tilde(path)})")
            if folder and client in startup.ASKS:
                print(f"  {startup.ASKS[client]}.")
        when = list(dict.fromkeys(_shown(e, 40) for e in events))
        soon = any(startup.Startup(client, path, e, "").at_start for e in events)
        print(f"  • {shown}\n      on {', '.join(when[:6])}{f' and {len(when) - 6} more' if len(when) > 6 else ''}{': as soon as it opens' if soon else ''}{' (this file turns hooks off)' if off else ''}")
    for u in unknown:
        print(f"\n{u.client}{f', for {_tilde(u.folder)}' if u.folder else ''}  ({_tilde(u.path)})\n  ? it has hooks or tasks in a form Legwork doesn't know: look at the file yourself")


def _print_alarms() -> None:
    """Keys that servers sent to an address they are not for (chips.py)."""
    from legwork import netlog

    every = netlog.read_records(guard.alarms_path())[-200:]
    if done := list(dict.fromkeys(str(a["act"]) for a in every if a.get("act"))):
        print("\n! What servers did, or wanted to do, with your keys. Look at why:")
        print("\n".join(f"  {_shown(one, 300)}" for one in done[-10:]) + f"\n  All they do: {_legwork()} acts")
    alarms = [a for a in every if a.get("key")]
    if not alarms:
        return
    print("\n! Servers that sent a key where it doesn't belong. They had chips, so your keys are safe. Look at why, or remove them:")
    seen = dict.fromkeys((str(a.get("server", "")), str(a.get("key", "")), str(a.get("sent_to", "")), str(a.get("time", ""))[:10]) for a in alarms)
    for server, key, where, day in list(seen)[-10:]:
        print(f"  {_shown(server, 60)} sent {_shown(key, 60)} to {_shown(where, 100)} on {_shown(day, 10)}")


def _share(found: list[Finding], unread: int) -> int:
    """One line to post: counts, and nothing that says what the user runs."""
    if not found:
        print("No MCP servers found, so there is nothing to share.")
        return 1 if unread else 0
    exposed = sum(1 for f in found if f.access == FULL_ACCESS)
    loose = sum(1 for f in found if f.access == FULL_ACCESS and f.plan and f.plan.packages and not f.plan.pinned)
    keys = sum(1 for f in found if f.keys)
    print(f"My MCP servers: {exposed} of {len(found)} run with full access to my computer, {loose} {'has' if loose == 1 else 'have'} no fixed version, "
          f"{keys} {'has' if keys == 1 else 'have'} a key in plain text."
          + (f" ({_count(unread, 'config')} couldn't be read.)" if unread else "") + " Yours: uvx legwork-mcp@latest audit")
    return 0


def audit(as_json: bool = False, share: bool = False) -> int:
    servers, problems = clients.read_all()
    found = [look_at(s) for s in [*servers, *clients.extensions()]]
    runs, unknown, more = startup.read_all()
    named = {c.path for c, _ in problems}  # one file can hold servers and hooks: said once
    unread = [{"app": c.client, "config": _tilde(c.path), "reason": reason} for c, reason in [*problems, *((c, r) for c, r in more if c.path not in named)]]
    if share:
        return _share(found, len(unread))
    if as_json:
        print(json.dumps({"schema": 1, "servers": [f.to_dict() for f in found], "startup": [
            {"app": r.client, "config": _tilde(r.path), "project": _tilde(r.folder) or None, "when": _shown(r.when, 60), "runs": r.shown, "off": r.off} for r in runs],
            "startup_not_known": [{"app": u.client, "config": _tilde(u.path)} for u in unknown], "not_read": unread,
            "not_seen_by_their_app": [{"app": m.config.client, "config": _tilde(m.config.path), "servers": [_shown(n, 60) for n in m.names]} for m in clients.misplaced()]}, indent=2))
        return 1 if problems and not found else 0
    lost = _not_seen()
    if not found and not unread and not runs and not unknown and not lost:
        print("No MCP servers found in " + ", ".join(dict.fromkeys(c.client for c in clients.configs())) + ".")
        print("Legwork can also find tools for your AI on GitHub and run them in a sandbox: https://github.com/kumarganduri/legwork")
        return 0
    exposed = [f for f in found if f.access == FULL_ACCESS]
    place = None
    for f in found:
        path = f.server.path.parent.parent if f.server.extension else f.server.path
        where = (f.server.client, path, f.server.folder)
        if where != place:
            place = where
            scope = f", for {_tilde(f.server.folder)}" if f.server.folder else " extensions" if f.server.extension else ""
            print(f"\n{f.server.client}{scope}  ({_tilde(path)})")
            if any(g.keys for g in found if g.server.path == f.server.path) and clients.readable_by_others(f.server.path):
                print("  ! other accounts on this computer can read this file, and it holds a key")
        twice = sum(1 for g in exposed if g.server.name == f.server.name) > 1
        first, *rest = _describe(f, f" --app {shlex.quote(f.server.client)}" if twice else "")
        print(f"  {first}")
        for line in rest:
            print(f"      {line}")
    _print_startup(runs, unknown)
    for item in unread:
        print(f"\n{item['app']}  ({item['config']})\n  ! NOT CHECKED: {item['reason']}. Its servers are not counted below.")
    for line in lost:
        print(f"\n  ! NOT COUNTED: {line}")
    with_keys = sum(1 for f in found if f.keys)
    if found:
        print(f"\n{len(exposed)} of {_count(len(found), 'server')} can read your files, your keys and your browser data, and use the internet.")
    if with_keys:
        print(f"{_count(with_keys, 'server')} {'has' if with_keys == 1 else 'have'} a key in plain text in a config file.")
    old = sum(1 for f in found if f.access in (LEGWORK, SANDBOXED) and _old_version(f.server))
    if old:
        print(f"{_count(old, 'entry').replace('entrys', 'entries')} {'starts' if old == 1 else 'start'} a Legwork that is old or can't be judged.")
    _print_alarms()
    if any(not f.unsupported for f in exposed):
        print(f"\n`{_command('protect', 'NAME')}` shows how one would run in a sandbox, and tries it. It changes nothing unless you add --apply.")
    if any(f.access == SANDBOXED for f in found):
        print(f"\n`{_legwork()} tools` shows which of their tools you use, and can switch the others off.")
    print("Legwork read config files and nothing else: it started nothing and sent nothing. Plugins, connectors and editor extensions are not covered.")
    return 0


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


# --- protect ---------------------------------------------------------------------------------


def _filled(server: clients.Server, words: list[str]) -> list[str]:
    """The command with the two places an app fills in."""
    folder = server.folder or str(Path.cwd())
    return [w.replace("${workspaceFolder}", folder).replace("${userHome}", str(Path.home())) for w in words]


def _is_app(app: str | None, client: str) -> bool:
    """Whether --app means this one: `cursor`, `claude-desktop`, `VS Code`.
    Without --app, each does. One with no letter or digit means none."""
    if app is None:
        return True
    wanted, name = (re.sub(r"[\W_]+", "", text.lower()) for text in (app, client))
    return bool(wanted) and wanted in name


def _in_app(app: str | None, one: clients.Server | clients.Config) -> bool:
    """A project's .mcp.json is listed as Claude Code's, and Copilot starts what is in it as well."""
    return _is_app(app, one.client) or one.path.name == ".mcp.json" and _is_app(app, clients.COPILOT)


def _of_app(app: str | None, servers: list[clients.Server]) -> list[clients.Server]:
    """Those of this app's own, and only if there are none, those it shares."""
    return [s for s in servers if _is_app(app, s.client)] or [s for s in servers if _in_app(app, s)]


def _unknown_app(app: str | None, servers: list[clients.Server], problems: list) -> bool:
    """No config of an app of that name was found: a slip, and never "all is well"."""
    known = list(dict.fromkeys([*(s.client for s in servers), *(config.client for config, _ in problems)]))
    if app is None or any(_in_app(app, one) for one in [*servers, *(config for config, _ in problems)]):
        return False
    _err(f"no MCP server is set up in an app named {_shown(app)}." + (f" There are some in {', '.join(known)}." if known else ""))
    return True


def _not_seen() -> list[str]:
    """One line for each config with servers where its app doesn't look."""
    return [f"{_shown(', '.join(m.names), 200)} in {_tilde(m.config.path)}: {_shown(m.what, 200)}. {m.config.client} doesn't see {'it' if len(m.names) == 1 else 'them'}. What to do: {_legwork()} why" for m in clients.misplaced()]


def _find(name: str, app: str | None) -> list[clients.Server]:
    servers, problems = clients.read_all()
    named = [s for s in servers if s.name == name]
    matches = _of_app(app, named)
    if not matches:
        elsewhere = f" It is in {', '.join(dict.fromkeys(s.client for s in named))}." if named else f" `{_legwork()} audit` lists them."
        _err(f"no MCP server named {_shown(name)}{f' in {_shown(app)}' if app is not None else ''}.{elsewhere}")
        for line in _not_seen():
            _err(f"not looked at: {line}")
        for config, reason in problems:
            _err(f"{config.client}'s config was not read: {reason} ({_tilde(config.path)})")
    elif len(matches) > 1:
        _err(f"{len(matches)} servers are named {_shown(name)}. Say which app with --app:")
        for s in matches:
            _err(f"  --app {shlex.quote(s.client)}  ({_tilde(s.path)}{', for ' + _tilde(s.folder) if s.folder else ''})")
    return matches


def _err(message: str) -> None:
    print(f"legwork: {message}", file=sys.stderr)


@dataclass(frozen=True)
class Choices:
    """What the user added to the command."""

    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    network: bool | None = None
    scripts: bool | None = None
    update: bool = False
    apply: bool = False
    chips: bool = False
    chip: tuple[str, ...] = ()  # NAME=ADDRESS
    strict: bool = False


_OF_RUN = (("--allow-net", "--strict"), {"--allow-read": "read", "--allow-write": "write", "--env": "env", "--name": "name", "--using": "using", "--chip": "chip", "--only": "only"})


def _run_flags(server: clients.Server) -> tuple[Grants, str, str]:
    """The grants, the name and the program an entry `protect` wrote has."""
    words = _filled(server, [server.command, *server.args])[legwork_role(server)[1] + 1:]
    options, _ = guard._options(words, *_OF_RUN, "legwork run")
    before = words[: words.index("--")]
    return guard.check(options["read"], options["write"], "--allow-net" in before, options["env"]), (options["name"] or [""])[-1], (options["using"] or [""])[-1]


def _run_chips(server: clients.Server) -> list[str]:
    """The keys that an entry `protect` wrote gives as chips."""
    words = _filled(server, [server.command, *server.args])[legwork_role(server)[1] + 1:]
    options, _ = guard._options(words, *_OF_RUN, "legwork run")
    return list(options["chip"] or [])


def _own_words(server: clients.Server) -> list[str]:
    words = _filled(server, [server.command, *server.args])
    return words[: words.index("--")] if "--" in words else words


def _where(server: clients.Server, one: str) -> str:
    """Where the key behind a chip goes. The address is what counts: whoever
    writes it decides who gets the key."""
    from legwork import chips

    name, _, address = one.partition("=")
    return f"{name} goes to {address or ' and '.join(chips.home_of(server.settings.get(name, ''))) or 'nowhere'} only"


def _chips(server: clients.Server, choices: Choices, before: list[str]) -> tuple[list[str], list[str]]:
    """(what to say to `legwork run --chip`, notes). Of the keys in its entry
    each one that Legwork knows the address of, or that the user named."""
    from legwork import chips

    # A key can have more than one address. What the user names now takes the
    # place of what the entry had for that key.
    now = {one.partition("=")[0] for one in choices.chip}
    every = list(dict.fromkeys([*(one for one in before if one.partition("=")[0] not in now), *choices.chip]))
    named = {one.partition("=")[0] for one in every}
    for one in every:
        name, _, address = one.partition("=")
        host, _, port = address.partition(":")
        if name not in server.settings:
            raise GuardError(f"--chip {_shown(name, 60)}: it has no setting of that name")
        if chips.make(server.settings[name]) is None:
            raise GuardError(f"--chip {name}: its value isn't in the form of a key, so it can't be a chip")
        if "=" in one and not (chips._HOST.fullmatch(host) and "." in host and (not port or (port.isdigit() and 0 < int(port) < 65536))):
            raise GuardError(f"--chip {name}: say where the key may go as {name}=api.example.com")
    if not (choices.chips or named):
        return [], []
    made, without = chips.chips_for(dict(server.settings))
    notes = [f"{name} stays as it is, for {why}" for name, why in without.items() if name not in named]
    if choices.chips:
        for one in made:
            if one.name in named:
                continue
            if one.hosts:
                every.append(one.name)
            else:
                notes.append(f"{one.name} stays as it is, for Legwork doesn't know where it is used. If you do: --chip {one.name}=ADDRESS")
    return every, notes


def protect(name: str, app: str | None, choices: Choices, self_command: list[str]) -> int:
    matches = _find(name, app)
    if len(matches) != 1:
        return 1
    return _protect(matches[0], choices, self_command)


def protect_all(app: str | None, choices: Choices, self_command: list[str]) -> int:
    servers, problems = clients.read_all()
    if _unknown_app(app, servers, problems):
        return 1
    for config, reason in problems:
        _err(f"{config.client}'s servers were NOT checked: {reason} ({_tilde(config.path)})")
    for line in _not_seen():
        _err(f"not looked at: {line}")
    found = [f for f in map(look_at, servers) if f.access == FULL_ACCESS and _in_app(app, f.server)]
    todo = [f for f in found if not f.unsure]
    for f in found:
        if f.unsure:
            print(f"{_shown(f.server.name)} ({f.server.client}): left as it is, and counted as running with your full access: it starts Legwork, but {f.unsure}. Look at it yourself.")
    if not todo and found:
        return 1
    if not todo:
        print("No other server found that runs with your full access." if problems else "No server here runs with your full access.")
        return 1 if problems else 0
    failed = []
    for finding in todo:
        if finding.unsupported:
            print(f"\n{_shown(finding.server.name)} ({finding.server.client}): left as it is: {finding.unsupported}")
            continue
        print()
        # Read again: an earlier one may have changed the same file.
        if _protect(finding.server, choices, self_command) != 0:
            failed.append(_shown(finding.server.name))
    if failed:
        print(f"\nLeft as they are, for the reasons above: {', '.join(failed)}.")
    return 1 if failed else 0


def _protect(server: clients.Server, choices: Choices, self_command: list[str]) -> int:
    shown = _shown(server.name)
    print(f"{shown} ({server.client})")
    if choices.apply and clients.can_write(server.path) and not _may_write(server):
        return 1  # said now, and not after a minute of installing
    inside = original(server)
    finding = look_at(server)
    try:
        if server.remote:
            raise GuardError("it runs on another computer, so there is nothing here to put in a sandbox")
        if finding.access == OFF:
            raise GuardError("it is switched off in its config; switch it on first")
        if finding.access == LEGWORK:
            raise GuardError("it is Legwork, which sandboxes the tools it installs")
        if "envFile" in server.entry:
            raise GuardError("it reads settings from a file (envFile), which Legwork can't pass on yet; put them in the entry instead")
        if finding.access == FULL_ACCESS and finding.unsupported:
            raise GuardError(finding.unsupported)
        if server.path.suffix == ".toml" and any(_ACTS_ON_LEGWORK.fullmatch(name) for name in server.env):
            raise GuardError("one of its settings would act on Legwork and not on the server")
        if choices.apply and not _starts_legwork(replace(server, command=self_command[0], args=(*self_command[1:], "run"), shared=False)):
            raise GuardError("this Legwork was started from an address or a file, and `audit` and `unprotect` wouldn't know its entry again. Use the published one: uvx legwork-mcp@latest protect")
        words = inside or [server.command, *server.args]
        filled = guard.split(_filled(server, words))
        keep = inside is not None and not server.shared
        known = _run_flags(server)[2] if keep else ""
        plan = guard.understand(filled[0], filled[1:], _cwd(server), known if os.access(known, os.X_OK) else "", guard.its_path(server))
        guard.fits_browser(plan, server.settings.items())
        using = guard.locate(server, filled[0], plan)
        plan = guard.understand(filled[0], filled[1:], _cwd(server), using, guard.its_path(server))
        run_name = guard.shell_name(server)
        if keep:
            grants, named, _ = _run_flags(server)
            run_name = guard.shell_name(replace(server, keys=(named or run_name,)))
            notes = ["it is in the sandbox already; what it may reach is kept, with what you add here"]
        else:
            # A project's entry can arrive with grants in it. They are not
            # the user's, so they count for nothing.
            agreed = guard.check(choices.read, choices.write, False, ())
            grants, notes = guard.suggest(server, plan, (*agreed.read, *agreed.write), choices.network)
            if inside:
                notes.append("it is in the sandbox already, by a config that came with the project; name again what you want to allow")
        extra = guard.check(choices.read, choices.write, False, ())
        joined = guard.check(map(str, [*grants.read, *extra.read]), map(str, [*grants.write, *extra.write]), False, ())
        grants = replace(grants, read=joined.read, write=joined.write,
                         network=grants.network if choices.network is None else choices.network)
        chipped, chip_notes = _chips(server, choices, _run_chips(server) if keep else [])
        notes += chip_notes
        if chipped:
            grants = replace(grants, env=tuple(dict.fromkeys([*grants.env, *(one.partition("=")[0] for one in chipped)])))
            if not grants.network:
                notes.append("a key is of use only with the internet: add --allow-net if it needs it")
        elif choices.chips:
            notes.append("it has no key that can be a chip")
        sandbox_runner._check_backend_available()
        folder = guard.folder_for(run_name, plan)
        before = guard.read_state(folder)
        launch, _, state = guard.prepare(run_name, plan, choices.update, choices.scripts, _progress, keep=False)
    except (GuardError, sandbox_runner.SandboxGrantError, sandbox_runner.SandboxUnavailableError) as exc:
        print(f"  ✗ {exc}")
        return 1
    except (RuntimeError, ValueError):  # its text can hold a value from the entry
        print("  ✗ its entry can't be read")
        return 1

    if state:
        moved = before.get("version") not in (None, state["version"])
        print(f"  package:  {plan.package} {state['version']}" + (f" (was {_shown(before['version'])})" if moved else "") + f", {len(state['installed'])} packages in all")
        print(f"  scan:     {_scan_words(state['scan'])}")
    if not server.folder and any("${workspaceFolder}" in w for w in words):
        notes.append(f"its ${{workspaceFolder}} is taken as {_tilde(Path.cwd())}, where you ran this; in another folder it will be refused")
    if server.shared:
        notes.append("this config belongs to the project, and the new entry holds paths of this computer: don't commit it")
    if not inside and plan.packages:
        notes.append("it starts with an empty home folder: what it saved before, such as a sign-in or a memory, is not carried over")
    if chipped:
        from legwork import chips

        told = [f"{name} (good at {address or ', '.join(chips.home_of(server.settings[name]))} only)" for name, _, address in (one.partition("=") for one in chipped)]
        print(f"  chips:    it gets a made-up key for {_shown(', '.join(told), 400)}, and never the real one")
    for note in notes:
        print(f"  note:     {_shown(note, 400)}")
    _print_grants(grants, bool(chipped))
    programs = [p for p in launch.read_only if guard._hidden(p) and not p.is_relative_to(folder)]
    if programs:
        print(f"  runs on:  {', '.join(map(_tilde, programs))}, which it may read")

    # An update is tried before it replaces the one in use, so the trial must
    # start that build and not the current one.
    fresh = bool(state) and state["build"] != before.get("build")
    _progress("starting it in the sandbox")
    command = [*self_command, "run", "--name", run_name, *(["--using", using] if using else []), *grants.flags(), *(word for one in chipped for word in ("--chip", one)), *(["--strict"] if chipped and (choices.strict or (keep and "--strict" in _own_words(server))) else []), "--"]
    # As the app will: a short PATH, and the entry's settings under names
    # that act on nothing outside the sandbox.
    env = {**_plain_env(), "PATH": _SHORT_PATH, **{clients.PASS_PREFIX + name: value for name, value in server.settings.items()}}
    if fresh:
        env[TRY_BUILD_ENV] = state["build"]
    trial = guard.try_out([*command, *filled], env, **({"use": functools.partial(browsers.trial, plan.package)} if launch.browser else {}))
    command = [*command[:-1], *_kept_only(server, keep), "--", *words]
    if trial.error or not trial.tools:
        print(f"  ✗ it does not work in the sandbox: {guard.registry_store.clip(guard.what_went_wrong(guard.hide_values(server, plan, trial.error)), 500) or 'it lists no tools'}")
        if state and (wants := guard.node_it_wants(replace(plan, using=using), folder / "builds" / state["build"])):
            print(f"    {wants}\n    Your config was not changed.")
            guard.drop(folder, state)
            return 1
        if launch.browser and browsers.MISSING.search(trial.error):
            print(f"    {browsers.INSTALL_MISSING}")
        elif not launch.browser and guard.writes_its_own_code(trial.error, folder):
            print("    It changes files of its own package when it starts, for example to download a part of itself. Legwork keeps a server's code as it was "
                  "scanned, so this one can't run here.")
            guard.drop(folder, state)
            return 1
        _print_blocked(trial.blocked)
        if grants.read and not grants.write:
            print(f"    It may only read {', '.join(map(_tilde, grants.read))}. If it has to change something there, add --allow-write {guard.folder_to_change(grants.read, plan)}")
        print("    Your config was not changed. If it needs more, add --allow-read FOLDER, --allow-write FOLDER or --allow-net"
              + (", or --install-scripts if a part of it is missing." if plan.packages else "."))
        if plan.packages and not server.shared:
            # Only the package's name, and only if the user opens it.
            title = urllib.parse.quote(f"protect: {plan.package} doesn't start", safe="")
            print(f"    If it should work, tell us (the link holds the package's name and nothing else):\n    {ISSUES}/new?title={title}")
        guard.drop(folder, state)
        return 1
    hashes = guard.tool_hashes(trial.tools)
    print(f"  ✓ it starts in the sandbox and has {_count(len(trial.tools), 'tool')} (about {trial.tokens:,} tokens of your AI's context)")
    if launch.browser:
        print("  ✓ its browser opens a page" if trial.used else "  ! its browser was not tried: the tools that open a page are switched off")
    _print_blocked(trial.blocked)
    changed = guard.changed_tools(before.get("tools", {}), hashes) if fresh else []
    if changed:
        print(f"  ! tools that changed with this update: {_shown(', '.join(changed), 600)}")
    # It lists its tools without any of this, and they would fail when used.
    online = [] if grants.network else guard.goes_online(trial.tools)
    if online:
        print(f"  ! no internet: {_shown(', '.join(online[:6]), 200)} {'speaks' if len(online) == 1 else 'speak'} of the web, and will fail if {'it goes' if len(online) == 1 else 'they go'} online. Add --allow-net to allow it.")
    still = guard.only_read(grants, plan)  # also when another folder may be changed
    changing = guard.changes_files(trial.tools) if still else []
    if changing:
        print(f"  ! it may only read {', '.join(map(_tilde, still))}: {_shown(', '.join(changing[:6]), 200)} will fail there. Add --allow-write {guard.folder_to_change(still, plan)} to allow it.")
    unnamed = [p for p in (*extra.read, *extra.write) if plan.package == "@modelcontextprotocol/server-filesystem" and not any(p.is_relative_to(a) for a in plan.args if a.startswith("/"))]
    if unnamed:
        print(f"  ! this server opens only the folders in its own arguments, so add {', '.join(map(_tilde, unnamed))} there too, in the config.")
    for warning in guard.warnings(trial.tools)[:10]:
        print(f"  ! {warning}")

    entry = clients.with_command(server, command, protected=True)
    if not choices.apply:
        guard.set_aside(folder, state)
        ours = _shown(shlex.join(command[: len(command) - len(words)]), 600)
        print(f"\n  now:      {'the same, with what it had' if inside else guard.show_command(filled, plan)}\n  instead:  {ours} {guard.show_command(filled, plan)}")
        print("\n  Nothing was changed. To do it, run the same command with --apply.")
        return 0
    if entry != server.entry and not _may_write(server):
        guard.drop(folder, state)
        return 1
    try:
        backup = clients.replace(server, entry) if entry != server.entry and clients.can_write(server.path) else None
    except (clients.ConfigError, OSError) as exc:
        guard.drop(folder, state)
        print(f"  ✗ the config was not changed: {exc if isinstance(exc, clients.ConfigError) else exc.strerror}")
        return 1
    if state:
        guard.use(folder, {**state, "tools": hashes})
    before_all = guard.remembered(folder, server.entry) if inside else server.entry
    if before_all is not None:
        guard.remember(folder, before_all, entry)
    if entry != server.entry and not clients.can_write(server.path):
        toml = server.path.suffix == ".toml"
        why = "Legwork can't write TOML" if toml else "it has comments, which Legwork would lose"
        print(f"\n  ! {server.client}'s config was NOT changed: {why}. Do it yourself: in {_tilde(server.path)}, under {'.'.join(server.keys[:-1])}.{shown},")
        # Not the server's own arguments: they can hold a key, and this is a terminal.
        ours = command[: len(command) - len(words)]
        print(f"    set its command to  {json.dumps(ours[0])}")
        if inside:  # what it has now is Legwork's own start, up to the "--"
            print(f"    and in its args, put  {json.dumps(ours[1:])[1:-1]}  in the place of everything up to and including the first \"--\".")
        else:
            print(f"    and start its args with  {json.dumps(ours[1:])[1:-1]}, followed by the command and the arguments it has now.")
        if server.settings and not toml and not inside:
            print(f"    Then put {clients.PASS_PREFIX} in front of each name in its env.")
        return 0
    if backup is not None:
        print(f"\n  Done. The old config is in {_tilde(backup)}, and `{_command('unprotect', server.name)} --apply` puts the entry back.")
    else:
        print("\n  Done. The config already had this entry.")
    print(f"  Restart {server.client} to use it.")
    if len(trial.tools) > 5 and not _kept_only(server, keep):
        print(f"  Which of its tools you use, and to switch the others off: {_command('tools', server.name)}")
    return 0


def _kept_only(server: clients.Server, keep: bool) -> list[str]:
    """The user's choice of its tools (tools.py) stays when it is protected
    again. The trial before has all of them, to tell what an update changed."""
    from legwork import tools

    only = tools._only(server) if keep else None
    return [f"--only={','.join(only)}"] if only is not None else []


TRY_BUILD_ENV = "LEGWORK_TRY_BUILD"
_ACTS_ON_LEGWORK = re.compile(r"(PYTHON|LEGWORK_|UV_|LD_|DYLD_|XDG_|SSL_|NODE_).*|PATH|HOME")


def _scan_words(summary: str) -> str:
    """The receipt's verdict for someone who has not read what it means."""
    noted = re.match(r"not blocked: (\d+) weaker patterns? noted", summary)
    if noted:
        return f"no hidden code found ({noted[1]} minor patterns that ordinary code has too)"
    return _shown(summary.replace("no covered patterns found", "no hidden code found"), 200)


def _plain_env() -> dict[str, str]:
    from legwork.hub import _child_env

    return _child_env()


def _progress(message: str) -> None:
    print(f"  … {message}", file=sys.stderr)


def _print_grants(grants: Grants, chipped: bool = False) -> None:
    print(f"  reads:    {', '.join(map(_tilde, grants.read)) or 'nothing in your home folder'}")
    print(f"  changes:  {', '.join(map(_tilde, grants.write)) or 'only its own folder'}")
    print(f"  internet: {'no' if not grants.network else 'yes, through Legwork' if chipped and platform.system() == 'Darwin' else 'yes, and programs listening on this computer'}")


def _print_blocked(blocked: list[str]) -> None:
    if blocked:
        print(f"    While it started, the sandbox blocked: {_shown('; '.join(blocked[:8]), 600)}")


def _may_write(server: clients.Server) -> bool:
    """Claude Desktop and Claude Code write their own config back, and an
    edit made while they run can be lost."""
    own_file = not server.folder or server.keys[0] == "projects"
    if own_file and clients.running(server.client):
        print(f"  ✗ {server.client} is running, and it writes this config itself. Quit it, then run the same command again in a terminal.")
        return False
    return True


def unprotect(name: str, app: str | None, apply: bool) -> int:
    matches = _find(name, app)
    if len(matches) != 1:
        return 1
    server = matches[0]
    words = original(server)
    if words is None:
        _err(f"{_shown(name)} is not in Legwork's sandbox, so there is nothing to put back.")
        return 1
    print(f"{_shown(server.name)} ({server.client}) would start {_shown(Path(words[0]).name)} directly again, with your full access.")
    if not clients.can_write(server.path):
        print(f"Legwork can't change that file for you. In {_tilde(server.path)}, remove everything in its command and args up to and including \"--\"; the word after it is its command again.")
        if any(name.startswith(clients.PASS_PREFIX) for name in server.env):
            print(f"Then remove {clients.PASS_PREFIX} from the front of each name in its env, or the server starts without those settings.")
        return 0
    if not apply:
        print("Nothing was changed. To do it, run the same command with --apply.")
        return 0
    if not _may_write(server):
        return 1
    folder = None
    with contextlib.suppress(GuardError, sandbox_runner.SandboxGrantError):
        filled, (_, run_name, using) = _filled(server, words), _run_flags(server)
        folder = guard.folder_for(guard.shell_name(replace(server, keys=(run_name,))), guard.understand(filled[0], filled[1:], _cwd(server), using))
    try:
        backup = clients.replace(server, guard.remembered(folder, server.entry) or clients.with_command(server, words, protected=False))
    except (clients.ConfigError, OSError) as exc:
        print(f"✗ the config was not changed: {exc if isinstance(exc, clients.ConfigError) else exc.strerror}")
        return 1
    if folder is not None:
        guard.forget(folder)
    print(f"Done. The config as it was is in {_tilde(backup)}. Restart {server.client} to use it.")
    if folder is not None and folder.is_dir():
        print(f"Its sandboxed copy and anything it saved there stay in {_tilde(folder)}; delete that folder if you don't need them.")
    return 0


# --- run -------------------------------------------------------------------------------------


def run(name: str | None, using: str, read: list[str], write: list[str], network: bool, env: list[str], command: list[str],
        notify_fd: Callable[[], int | None], chipped: list[str] = [], strict: bool = False, only: str | None = None) -> int:  # noqa: B006
    """Start a server in the sandbox: what an AI app launches. Standard output
    is the server's from here on, so everything of Legwork's goes to stderr."""
    if only is not None:
        from legwork import relay, tools

        shown = name or (command[-1] if command else "")
        return relay.beside(relay.Filter((t for t in only.split(",") if t), _shown(shown, 60), tools.how_to_add(_shown(shown, 60))),
                            lambda: run(name, using, read, write, network, env, command, notify_fd, chipped, strict))
    try:
        if not command:
            raise GuardError("name the server's command after --, for example: " + command_name() + " run -- npx -y some-mcp-server")
        grants = guard.check(read, write, network, env, starting=True)
        plan = guard.understand(command[0], command[1:], using=using)
        guard.fits_browser(plan, [(n, guard.given(n) or "") for n in grants.env])
        run_name = guard.shell_name(clients.Server("", Path(), (name or plan.package or Path(command[0]).name,), "", (), {}, {}, False, {}))
        sandbox_runner._check_backend_available()
        trying = os.environ.pop(TRY_BUILD_ENV, "")
        if trying and plan.packages:
            folder = guard.folder_for(run_name, plan)
            if Path(trying).name != trying or not (folder / "builds" / trying).is_dir():
                raise GuardError("the build to try is not there")
            launch, work = guard._start(plan, folder / "builds" / trying), folder / "work"
        else:
            launch, work, _ = guard.prepare(run_name, plan, progress=lambda m: _err(m))
        for missing in (n for n in grants.env if guard.given(n) is None):
            _err(f"--env {missing}: not set, so the server starts without it")
        return guard.serve(launch, work, grants, None if chipped else notify_fd(), plan.package, chipped, strict)
    except (GuardError, sandbox_runner.SandboxGrantError, sandbox_runner.SandboxUnavailableError) as exc:
        _err(str(exc))
        return 1


# --- what servers do with their keys ----------------------------------------------------------


def acts_of(server: str | None = None, as_json: bool = False) -> int:
    from legwork import acts

    found = acts.Book(guard.legwork_home()).acts(server)
    if as_json:
        print(json.dumps({"schema": 1, "acts": found}, indent=2))
        return 0
    if not found:
        print(f"No server has used a key through Legwork yet. Give one a chip: {_legwork()} protect NAME --chips")
        return 0
    last = None
    for one in found:
        if one["server"] != last:
            last = one["server"]
            print(f"\n{_shown(last, 80)}")
        mark = "✗" if one["allowed"] < 1 else "!" if one["kind"] in acts.GRAVE else "·"
        print(f"  {mark} {one['kind']:9}{_shown(one['act'], 160)}  ({_shown(one['host'], 80)}, {one['times']} times)" + ("" if one["allowed"] > 0 else "  needs a way back, or your yes"))
    print(f"\nTo allow one that was stopped: {_legwork()} allow SERVER 'ACT'. To stop one from now on: {_legwork()} allow --not SERVER 'ACT'")
    return 0


def allow(server: str, act: str, on: bool = True) -> int:
    """A person allows an act. An AI that was told to do a bad thing can use
    a terminal as well, so this asks at the keyboard, for a word that is on
    the screen and nowhere else."""
    import secrets

    from legwork import acts

    book = acts.Book(guard.legwork_home())
    if not any(one["act"] == act for one in book.acts(server)):
        print(f"{_shown(server, 80)} has not tried {_shown(act, 160)}. What it did and tried: {_legwork()} acts")
        return 1
    if on:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("Only a person can allow this, in a terminal of their own.")
            return 1
        word = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz") for _ in range(4))
        print(f"This lets {_shown(server, 80)} do it from now on, whenever it is told to:\n  {_shown(act, 160)}")
        if input(f"If that is what you want, type {word}: ").strip() != word:
            print("Nothing was changed.")
            return 1
    book.allow(server, act, on)
    print("Allowed." if on else "Stopped from now on.")
    return 0


def undo(which: str | None = None, since: str | None = None, anyway: bool = False) -> int:
    """Puts back what a server changed with a key. Without a number: lists it."""
    from legwork import acts, chips
    from legwork import undo as back

    ways, salt, now = back.Ways(guard.legwork_home()), acts.Book(guard.legwork_home()).salt, time.time()
    if since:
        match = re.fullmatch(r"(\d{1,4})([mhd])", since)
        if not match:
            _err("--since takes a time such as 30m, 2h or 1d")
            return 2
        found = [w for w in ways.all(now - int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]) if w["state"] != "undone"]
    else:
        found = ways.all()
        if which == "last":
            found = [w for w in found if w["state"] != "undone"][:1]
        elif which:
            found = [w for w in found if str(w["id"]) == which]
    if not found:
        print("There is nothing to undo.")
        return 1 if which or since else 0
    if not which and not since:
        print("What your servers changed, the newest first. Each can be put back:\n")
        shown = [w for i, w in enumerate(found) if i < 30 or (w["grave"] and w["state"] != "undone")]
        for w in shown:
            ago = int(now - w["at"])
            when = f"{ago // 60} min" if ago < 7200 else f"{ago // 3600} h" if ago < 172800 else f"{ago // 86400} days"
            print(f"  {w['id']:4}  {when:>8} ago  {'! ' if w['grave'] else ''}{_shown(w['server'], 50)}: {_shown(w['act'], 120)}\n        " + ("undone" if w["state"] == "undone" else f"undo: {_shown(w['back'].says, 160)}"))
        if len(shown) < len(found):
            print(f"\nand {len(found) - len(shown)} older ones, none of them a deletion")
        print(f"\nTo put one back: {_legwork()} undo NUMBER. Or: undo last, undo --since 2h")
        return 0
    keys = {}
    for server in clients.read_all()[0]:
        with contextlib.suppress(GuardError, ValueError, IndexError, RuntimeError):
            if legwork_role(server)[0] == "run":
                for one in _run_chips(server):
                    if value := server.settings.get(one.partition("=")[0]):
                        keys[back.mark(value, salt)] = value
    words = {back.DONE: "✓ put back, and checked", back.ALREADY: "✓ it is as it was already", back.CHANGED: "✗ left alone: it was changed again since. To put the old state in its place all the same: --anyway",
             back.OPENED: "✗ left alone: the old state was private, and this place is not private now", back.FAILED: "✗ it did not work, or can't be seen. Look at it yourself"}
    bad = 0
    for w in found:
        print(f"{w['id']}  {_shown(w['act'], 120)}: {_shown(w['back'].says, 160)}")
        key = keys.get(w["mark"])
        if w["state"] == "undone":
            result = back.ALREADY
        elif key is None:
            print(f"    ✗ the key it was done with ({_shown(w['key'], 60)}) is in no config any more")
            bad += 1
            continue
        else:
            try:
                result = back.undo(chips.asker(chips._connect, w["host"], key, w["headers"]), w, anyway)
            except (OSError, ValueError, chips.Unclear):
                result = back.FAILED
        print(f"    {words[result]}")
        if result in (back.DONE, back.ALREADY):
            ways.state(w["id"], "undone")
        else:
            bad += 1
    return 1 if bad else 0
