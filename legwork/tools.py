"""`legwork tools`: which tools of your servers are used, and what the others
cost you.

Every tool a server has goes into every conversation: its name, its text and
the form of its arguments. On this project's own computer 340 were offered in
25 days and 22 were used. The rest take room and attention from the AI, and
each is one more thing that a text from a stranger can talk it into.

What was used is counted in the records that Claude Code keeps on this
computer. No text of a conversation is looked at, only the tools' names.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from legwork import clients, guard, protect, sandbox_runner
from legwork.guard import GuardError, _shown

DAYS = 30
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./:-]{0,127}")  # and not one that looks like an option


def _in_claude_code(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def uses(days: int = DAYS) -> tuple[Counter[str], int]:
    """How often each mcp__server__tool was called, and in how many records."""
    found: Counter[str] = Counter()
    seen: set[str] = set()
    since, records = time.time() - days * 86400, 0
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    for file in root.glob("**/*.jsonl"):
        with contextlib.suppress(OSError):
            if file.stat().st_mtime < since:
                continue
            records += 1
            with file.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if '"mcp__' not in line or '"tool_use"' not in line:
                        continue
                    for number, tool in _called(line, since):
                        if number not in seen:  # a session that was taken up again holds the old ones too
                            seen.add(number)
                            found[tool] += 1
    return found, records


def _called(line: str, since: float) -> list[tuple[str, str]]:
    try:
        one = json.loads(line)
        if one.get("type") != "assistant" or datetime.fromisoformat(str(one["timestamp"]).replace("Z", "+00:00")).timestamp() < since:
            return []
        parts = one["message"]["content"]
        return [(str(p.get("id")), p["name"]) for p in parts if isinstance(p, dict) and p.get("type") == "tool_use" and str(p.get("name")).startswith("mcp__")]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return []


def used_of(server: str, found: Counter[str]) -> Counter[str]:
    start = f"mcp__{_in_claude_code(server)}__"
    return Counter({tool[len(start):]: n for tool, n in found.items() if tool.startswith(start)})


def _size(tool: dict) -> int:
    return len(json.dumps(tool, ensure_ascii=False)) // 4  # four letters to a token, as in `protect`


def overview(days: int = DAYS) -> int:
    servers, problems = clients.read_all()
    for config, reason in problems:
        protect._err(f"{config.client}'s servers were NOT read: {reason}")
    if not servers:
        print("No MCP server is set up in your AI apps." if not problems else "No other MCP server is set up in your AI apps.")
        return 1 if problems else 0
    found, records = uses(days)
    if not records:
        print("Only Claude Code writes down which tools were used, and it has no record here. One server's tools and what they cost: " + f"{protect._legwork()} tools NAME")
        return 0
    print(f"Tools that were used in Claude Code in the last {days} days, on this computer:\n")
    names = dict.fromkeys(s.name for s in servers)
    for name in names:
        apps = ", ".join(dict.fromkeys(s.client for s in servers if s.name == name))
        used = used_of(name, found)
        said = ", ".join(f"{_shown(t, 60)} ({n})" for t, n in used.most_common(6)) + (f" and {len(used) - 6} more" if len(used) > 6 else "")
        print(f"  {_shown(name, 60)} ({apps}): {said or 'none'}")
    # Of another app nothing is known: there it may be used every day.
    idle = [n for n in names if not used_of(n, found) and all(s.client == "Claude Code" for s in servers if s.name == n)]
    if idle:
        print(f"\nNot used once in that time: {_shown(', '.join(idle), 300)}. If you don't need {'it' if len(idle) == 1 else 'them'}, take {'it' if len(idle) == 1 else 'them'} out: claude mcp remove NAME")
    print(f"\nAll tools of one, what they cost, and to switch some off: {protect._legwork()} tools NAME")
    return 0


def _only(server: clients.Server) -> list[str] | None:
    """The tools that are switched on, or None when all are."""
    words = protect._own_words(server)
    given = [words[i + 1] if word == "--only" and i + 1 < len(words) else word.partition("=")[2] for i, word in enumerate(words) if word == "--only" or word.startswith("--only=")]
    return [t for t in given[-1].split(",") if t] if given else None


def with_only(command: list[str], only: list[str] | None) -> list[str]:
    """Legwork's own start, up to the "--", with other tools switched on."""
    at = command.index("--")
    ours, rest = command[:at], command[at:]
    kept, i = [], 0
    while i < len(ours):
        if ours[i] == "--only":
            i += 2
        elif ours[i].startswith("--only="):
            i += 1
        else:
            kept.append(ours[i])
            i += 1
    return [*kept, *([f"--only={','.join(only)}"] if only is not None else []), *rest]


def tools(name: str | None = None, app: str | None = None, days: int = DAYS, only: str | None = None, used: bool = False, add: list[str] = [], drop: list[str] = [],  # noqa: B006
          everything: bool = False, apply: bool = False) -> int:
    changes = only is not None or used or bool(add) or bool(drop) or everything
    if name is None:
        if changes or apply:
            protect._err("name the server whose tools you mean")
            return 2
        if app is not None:
            protect._err("--app goes with the name of a server. Only Claude Code writes down which tools were used")
            return 2
        return overview(days)
    matches = protect._find(name, app)
    if len(matches) != 1:
        return 1
    server = matches[0]
    found, records = uses(days)
    counted = used_of(server.name, found)
    if protect.original(server) is None:
        print(f"{_shown(server.name)} ({server.client}): " + (f"used in {days} days: " + ", ".join(f"{_shown(t, 60)} ({n})" for t, n in counted.most_common()) if counted else f"no use of it in {days} days" if records else "how often its tools were used isn't known"))
        print(f"To see all its tools, and to switch some off, let Legwork start it: {protect._command('protect', server.name)} --apply")
        return 1 if changes else 0
    if server.shared and protect._doubt(server):
        print(f"{_shown(server.name)}: {protect._doubt(server)}. Look at it yourself.")
        return 1
    words = protect._filled(server, [server.command, *server.args])
    protect._progress("starting it in the sandbox to ask for its tools")
    trial = guard.try_out(with_only(words, None), {**protect._plain_env(), "PATH": protect._SHORT_PATH, **{clients.PASS_PREFIX + n: v for n, v in server.settings.items()}})
    if trial.error or not trial.tools:
        print(f"✗ it lists no tools: {guard.registry_store.clip(guard.what_went_wrong(_hidden(server, trial.error)), 400)}")
        return 1
    listed = {t["name"]: _size(t) for t in trial.tools}
    now = _only(server)
    on = set(listed) if now is None else set(now) & set(listed)
    try:
        wanted = _wanted(listed, on, counted, only, used, add, drop, everything, records) if changes else on
    except GuardError as exc:
        print(f"✗ {exc}")
        return 1
    _show(server, listed, on, wanted, counted, bool(records), days)
    cost, after = sum(listed[t] for t in on), sum(listed[t] for t in wanted)
    if not changes:
        rest = [t for t in on if t not in counted]
        print(f"\n{len(on)} of {len(listed)} tools are switched on: about {cost:,} tokens in each conversation, in an app that loads them all.")
        if counted and rest and set(counted) & set(listed):
            print(f"To keep only the {len(set(counted) & on)} that were used, about {sum(listed[t] for t in on if t in counted):,} tokens: {protect._command('tools', server.name)} --used")
        elif len(on) > 1:
            print(f"To choose: {protect._command('tools', server.name)} --only NAME,NAME")
        return 0
    if wanted == on and (now is None) == everything:
        print("\nThat is how it is already.")
        return 0
    print(f"\nSwitched on: {len(on)} -> {len(wanted)} of {len(listed)} tools. About {cost:,} -> {after:,} tokens in each conversation, in an app that loads them all. What is off is neither shown to your AI nor run.")
    entry = clients.with_command(server, with_only([server.command, *server.args], None if everything else [t for t in listed if t in wanted]), protected=True)
    if not apply:
        print("Nothing was changed. To do it, run the same command with --apply.")
        return 0
    return _write(server, entry)


def _hidden(server: clients.Server, text: str) -> str:
    try:
        words = protect._filled(server, protect.original(server) or [])
        return guard.hide_values(server, guard.understand(words[0], words[1:], protect._cwd(server)), text)
    except (GuardError, IndexError):
        return "its entry can't be read"


def _wanted(listed: dict[str, int], on: set[str], counted: Counter[str], only: str | None, used: bool, add: list[str], drop: list[str], everything: bool, records: int) -> set[str]:
    if everything:
        if only is not None or used or add or drop:
            raise GuardError("--all switches every tool on; it goes with nothing else")
        return set(listed)
    wanted = set(on)
    if used:
        if not set(counted) & set(listed):
            raise GuardError("no use of its tools is known, so nothing would be left. Only Claude Code writes it down" + ("" if records else ", and it has no record here") + ". Name them yourself with --only")
        wanted = set(counted) & set(listed)
    named = {t.strip() for t in only.split(",") if t.strip()} if only is not None else set()
    more, less = ({t.strip() for one in several for t in one.split(",") if t.strip()} for several in (add, drop))
    if unknown := sorted((named | more | less) - set(listed)):
        raise GuardError(f"it has no tool called {_shown(', '.join(unknown), 200)}")
    if only is not None:
        wanted = named | (wanted if used else set())
    wanted = (wanted | more) - less
    if not wanted:
        raise GuardError("no tool would be left. To switch the whole server off, do it in your AI app")
    if odd := sorted(t for t in wanted if not _NAME.fullmatch(t)):
        raise GuardError(f"Legwork can't write this name into the config: {_shown(', '.join(odd), 200)}")
    return wanted


def _show(server: clients.Server, listed: dict[str, int], on: set[str], wanted: set[str], counted: Counter[str], known: bool, days: int) -> None:
    print(f"{_shown(server.name)} ({server.client})" + (f", used in Claude Code in the last {days} days:" if known else ":"))
    for tool in sorted(listed, key=lambda t: (-counted[t], t)):
        change = "+" if tool in wanted - on else "-" if tool in on - wanted else " "
        state = "on " if tool in wanted else "off"
        print(f"  {change} {state} {_shown(tool, 50):50} {f'{counted[tool]:5} times' if known else ''}  {listed[tool]:6,} tokens".rstrip())


def _write(server: clients.Server, entry: dict) -> int:
    if not clients.can_write(server.path):
        only = _only(replace(server, args=tuple(entry["args"]))) if not isinstance(entry.get("command"), list) else None
        print(f"Legwork can't change this file without losing its comments. In {protect._tilde(server.path)}, under {_shown('.'.join(server.keys), 200)}, put this before the \"--\" in its args: " + (json.dumps(f"--only={','.join(only)}") if only else 'nothing named "--only"'))
        return 0
    if not protect._may_write(server):
        return 1
    folder = None
    with contextlib.suppress(GuardError, sandbox_runner.SandboxGrantError):
        words = protect.original(server) or []
        filled, (_, run_name, using) = protect._filled(server, words), protect._run_flags(server)
        folder = guard.folder_for(guard.shell_name(replace(server, keys=(run_name,))), guard.understand(filled[0], filled[1:], protect._cwd(server), using))
    before = guard.remembered(folder, server.entry)
    try:
        backup = clients.replace(server, entry)
    except (clients.ConfigError, OSError) as exc:
        print(f"✗ the config was not changed: {exc if isinstance(exc, clients.ConfigError) else exc.strerror}")
        return 1
    if folder is not None and before is not None:
        guard.remember(folder, before, entry)  # so that `unprotect` still finds the first one
    print(f"Done. The old config is in {protect._tilde(backup)}. To have all tools again: {protect._command('tools', server.name)} --all --apply\nRestart {server.client} to use it.")
    return 0


def how_to_add(name: str) -> str:
    return f"{protect._legwork()} tools {shlex.quote(name)}"
