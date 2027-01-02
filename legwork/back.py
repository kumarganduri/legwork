"""`legwork back`: you were away, and your AI wasn't.

Who works with an AI comes back to it many times a day, and each time has the
same questions: does it wait for me, and what did it do? Claude Code writes
down all that happens, on this computer. So this needs no setup, and has
weeks behind it on the first day.

What was done is read from what the commands answered: a commit that git
names, files that changed, tests that were counted. It is not the AI's own
account of it.

Nothing is sent anywhere, and nothing is kept.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from legwork.local_store import command_name
from legwork.protect import _shown, _tilde

# --- the records ----------------------------------------------------------------------


@dataclass
class Turn:
    """From something you wrote to the AI's last word on it."""

    at: float
    you: str
    ended: float = 0.0
    last: str = ""  # its last words
    works: bool = False  # it called something after them
    files: dict[str, list[int]] = field(default_factory=dict)  # path -> lines added, taken away
    commits: list[str] = field(default_factory=list)
    pushed: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    tests: tuple[int, int] | None = None  # passed, failed or broken, when they last ran
    failed: int = 0  # commands


@dataclass
class Session:
    folder: str
    turns: list[Turn]


_NOT_YOU = (("<system-reminder", "</system-reminder"), ("<task-notification>", "</task-notification>"), ("[Request interrupted", "]"))
_ALSO_NOT = ("<", "[SYSTEM", "Tool loaded", "This session is being continued", "Another Claude session", "Caveat:")


def _yours(text: str) -> str:
    """Without what a machine put into it."""
    for start, end in _NOT_YOU:
        kept, at = [], 0
        while (here := text.find(start, at)) >= 0 and (there := text.find(end, here)) >= 0:
            kept.append(text[at:here])
            at = there + len(end)
            if start.startswith("<system") and (last := text.find(">", at)) >= 0:
                at = last + 1
        text = "".join(kept) + text[at:]
    return text.strip()


def _records() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def _of_folder(folder: Path) -> list[Path]:
    return sorted((_records() / re.sub(r"[^A-Za-z0-9]", "-", str(folder))).glob("*.jsonl"))


def read(file: Path) -> Session:
    turns: list[Turn] = []
    folder, seen, commands = "", set(), {}
    with file.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            # Most of a record is about other things; only these are parsed.
            if '"type":"user"' not in line and '"type":"assistant"' not in line and '"type": "' not in line[:4000]:
                continue
            try:
                one = json.loads(line)
                kind, said = one.get("type"), one.get("message") or {}
                if kind not in ("user", "assistant") or one.get("isSidechain") or one.get("uuid") in seen:
                    continue
                seen.add(one.get("uuid"))
                folder = folder or str(one.get("cwd") or "")
                at = datetime.fromisoformat(str(one["timestamp"]).replace("Z", "+00:00")).timestamp()
                parts = said.get("content") or []
                parts = [{"type": "text", "text": parts}] if isinstance(parts, str) else [p for p in parts if isinstance(p, dict)]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            words = _sound("\n".join(str(p.get("text", "")) for p in parts if p.get("type") == "text")).strip()
            if kind == "user":
                words = _yours(words)
                if words and not one.get("isMeta") and not one.get("isCompactSummary") and not words.startswith(_ALSO_NOT):
                    turns.append(Turn(at, words))
                for p in parts:
                    if p.get("type") == "tool_result" and turns:
                        _done(turns[-1], commands.pop(str(p.get("tool_use_id")), ""), one.get("toolUseResult"), bool(p.get("is_error")))
            elif turns:
                turn = turns[-1]
                turn.ended = at
                if words:
                    turn.last, turn.works = words, False
                for p in parts:
                    if p.get("type") == "tool_use":
                        turn.works = True
                        what = p.get("input")
                        commands[str(p.get("id"))] = str(what.get("command", "")) if isinstance(what, dict) else ""
    return Session(folder, turns)


def _sound(text: str) -> str:
    """Half a letter, which JSON can hold, can't be printed."""
    return text.encode("utf-8", "replace").decode()


# What was run, and not what is only spoken of: `cat docs/git-guide.md` can
# show the words of a commit that nobody made. So a command counts by what
# stands at its beginning.
_BEFORE = r"(?:[A-Za-z_]\w*=\S*\s+|(?:uv|poetry|pipenv|hatch|bundle) (?:run|exec)\s+(?:-\S+\s+)*|(?:npx|bunx|pnpm|yarn|time|sudo)\s+(?:-\S+\s+)*|(?:exec|dlx)\s+|python[\d.]*\s+-m\s+)*"
_TESTS = re.compile(_BEFORE + r"(?:\S*/)?(?:(?:pytest|jest|vitest|mocha|tox|nox|rspec|phpunit|unittest)\b|(?:npm|pnpm|yarn|bun|deno|cargo|go|make|just|swift|dotnet|mix)\s+(?:run\s+)?\S*test|\S*test\S*\.sh\b)|(?:ba|z)?sh\s+\S*test\S*\.sh\b")
_GIT = re.compile(_BEFORE + r"git\s+(?:-[cC]\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s+|-\S+\s+)*([a-z-]+)")
_GH = re.compile(_BEFORE + r"gh\s+(?:pr|issue|release)\s+create\b")
# The line in which a test program counts, and not any line with a number.
_COUNTS = re.compile(r"[=\s]*(?:\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|rerun|subtests passed)(?:, |(?= in |[=\s]*$)))+(?: ?in [\d.]+s?.*)?[=\s]*|\s*Tests:?\s+(?:\d+ \w+(?:, | \| )?)+(?:\(\d+\))?\s*|test result: \w+\. .*")


_HERE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1(.*)\n(?:.*\n)*?\s*\2[ \t]*(?=\n|$)")  # a text in the command: no command


def _parts(command: str) -> list[str]:
    """The commands in a line of them, by where no quote is open."""
    command = _HERE.sub(r"\3", command[:20_000])
    parts, quote, escaped = [""], "", False
    for letter in command:
        if escaped:
            escaped = False
        elif letter == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if letter == quote else quote
        elif letter in "'\"":
            quote = letter
        elif letter in ";|&\n":
            parts.append("")
            continue
        parts[-1] += letter
    return [part.strip(" \t(){") for part in parts]


def _done(turn: Turn, command: str, result: object, failed: bool) -> None:
    turn.failed += failed
    if not isinstance(result, dict):
        return
    if isinstance(result.get("filePath"), str) and isinstance(result.get("structuredPatch"), list):
        new = result.get("type") == "create" and isinstance(result.get("content"), str)
        _count(turn, result["filePath"], result["structuredPatch"], result["content"].count("\n") if new else 0)
    edits = result.get("bashEditDiff")
    edited = edits.get("files") if isinstance(edits, dict) else None
    for one in edited if isinstance(edited, list) else []:
        if isinstance(one, dict) and isinstance(one.get("filePath"), str):
            _count(turn, one["filePath"], one.get("hunks"), 0)
    out = _sound(f"{result.get('stdout') or ''}\n{result.get('stderr') or ''}")
    parts = _parts(command)
    git = [match[1] for part in parts if (match := _GIT.match(part)) and not re.search(r"\s(?:--dry-run|--help|-h)\b", part) and not (match[1] == "push" and re.search(r"\s-n\b", part))]
    if times := git.count("commit"):
        # In git's own words, and no more of them than there were commits.
        made = [f"{m[1]} {m[2]}" for m in re.finditer(r"^\[[^\]\n]* ([0-9a-f]{7,12})\] (.+)$", out, re.MULTILINE)][:times]
        if not made and not failed and "log" in git and any(re.search(r"\bcommit\b.*\s(?:-[a-z]*q|--quiet)", part) for part in parts):  # a quiet one, named by `git log --oneline`
            made = [f"{m[1]} {m[2]}" for m in re.finditer(r"^([0-9a-f]{7,12}) (.+)$", out, re.MULTILINE)][:1]
        turn.commits += made
    if "push" in git:
        turn.pushed += [m[1] for m in re.finditer(r"^\s*[*+ ]?\s*(?:\[new \w+\]|[0-9a-f]+\.{2,3}[0-9a-f]+)\s+\S+ -> (\S+)", out, re.MULTILINE) if not m[1].startswith("origin/")]  # those were fetched
    if not failed and "already exists" not in out and any(map(_GH.match, parts)):
        # It prints the address alone in a line. In an error it stands in one.
        turn.links += re.findall(r"^https://github\.com/\S+/(?:pull|issues|releases)/\S+$", out, re.MULTILINE)[:1]
    if any(map(_TESTS.match, parts)):
        counted = [pair for line in out.splitlines() if len(line) < 400 and _COUNTS.fullmatch(line) for pair in re.findall(r"(\d+) (passed|failed|errors?)\b", line)]
        if counted:
            turn.tests = (sum(int(n) for n, k in counted if k == "passed"), sum(int(n) for n, k in counted if k != "passed"))
        else:
            turn.tests = None  # it ran again and its count isn't seen: the last one may no longer be true


def _count(turn: Turn, path: str, hunks: object, new: int) -> None:
    lines = [str(line) for h in (hunks if isinstance(hunks, list) else []) if isinstance(h, dict) and isinstance(h.get("lines"), list) for line in h["lines"]]
    have = turn.files.setdefault(path, [0, 0])
    have[0] += new + sum(line.startswith("+") for line in lines)
    have[1] += sum(line.startswith("-") for line in lines)


# --- what waits ----------------------------------------------------------------------------


STUCK_SECONDS = 15 * 60


def question(words: str) -> str:
    """What it asks at the end, or ""."""
    last = [p.strip() for p in re.split(r"\n\s*\n", words) if p.strip()][-2:]
    for part in reversed(last):
        # A new sentence begins with no small letter: `a ? b : c` is none, nor
        # is what was asked in the middle of another.
        said = re.split(r"""(?<=[.!?])["')]*(?=\s+[^a-z\s]|\s*$)|\n""", _plain(part[-4000:]))
        if found := [one for one in said if one and one.endswith("?")]:
            return " ".join(" ".join(found[-2:]).split()).lstrip("\"') ")
    return ""


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # a link is its words
    return re.sub(r"[*_`#>]+", "", text)


# --- the screen ------------------------------------------------------------------------------------


def _ago(at: float, now: float) -> str:
    gone = max(0, int(now - at))
    return f"{gone // 60} min" if gone < 7200 else f"{gone // 3600} h" if gone < 172800 else f"{gone // 86400} days"


def _short(text: str, most: int) -> str:
    """One line of it, and no key in it that has one of the known forms."""
    from legwork.chips import _HOLDS_ONE

    text = _HOLDS_ONE.sub("(a key)", " ".join(text.split()))
    text = _MORE_KEYS.sub("(a key)", text)
    return _shown(text if len(text) <= most else text[: most - 1].rstrip() + "…", most)


_MORE_KEYS = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*|(?<=://)[^/\s:@]*:[^/\s@]+(?=@)|(?i:(?<=password is )|(?<=password: )|(?<=password=))\S+")


def summed(turns: list[Turn]) -> dict:
    files: dict[str, list[int]] = {}
    for turn in turns:
        for path, (more, less) in turn.files.items():
            have = files.setdefault(path, [0, 0])
            have[0] += more
            have[1] += less
    return {"files": {p: tuple(n) for p, n in files.items()}, "commits": list(dict.fromkeys(c for t in turns for c in t.commits)), "pushed": list(dict.fromkeys(p for t in turns for p in t.pushed)),
            "links": list(dict.fromkeys(link for t in turns for link in t.links)), "tests": next((t.tests for t in reversed(turns) if t.tests), None)}


def back(since: str | None = None, everywhere: bool = False, as_json: bool = False) -> int:
    now = time.time()
    span = None
    if since:
        match = re.fullmatch(r"(\d{1,4})([mhd])", since)
        if not match:
            print("--since takes a time such as 30m, 2h or 1d")
            return 2
        span = int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]
    here = Path.cwd()
    files = [f for folder in _records().glob("*") if folder.is_dir() for f in folder.glob("*.jsonl")] if everywhere else next((found for at in (here, *here.parents) if (found := _of_folder(at))), [])
    if not files:
        print("There is no record of Claude Code's work " + ("on this computer." if everywhere else f"in this folder. All folders: {command_name()} back --all"))
        return 0
    files = [f for f in files if now - f.stat().st_mtime < max(span or 0, 7 * 86400)]  # an older one waits no more
    sessions = [s for s in map(read, files) if s.turns]
    screens = []
    for s in sessions:
        turns = [t for t in s.turns if max(t.at, t.ended) >= now - span] if span else s.turns[-1:]
        if turns:
            last = turns[-1]
            ask = "" if last.works else question(last.last)
            stuck = last.works and now - last.ended > STUCK_SECONDS
            screens.append({"folder": s.folder, "you": last.you, "at": last.at, "ended": last.ended, "asks": ask, "works": last.works and not stuck, "stopped": stuck, **summed(turns)})
    screens.sort(key=lambda one: (not one["asks"], not one["stopped"], -one["ended"]))
    if as_json:
        print(json.dumps({"schema": 1, "sessions": screens}, indent=2))
        return 0
    for one in screens[:12]:
        _print_one(one, now)
    if not screens:
        print("Nothing happened in that time.")
    return 0


def _print_one(one: dict, now: float) -> None:
    state = "WAITS FOR YOU" if one["asks"] else "STOPPED IN THE MIDDLE" if one["stopped"] else "still at work" if one["works"] else "done, and asks nothing"
    print(f"\n{_shown(_tilde(Path(one['folder'])), 60)}: {state}, {_ago(one['ended'] or one['at'], now)} ago")
    if one["asks"]:
        print(f"  ? {_short(one['asks'], 400)}")
    print(f"  You said: {_short(one['you'], 100)}")
    if one["files"]:
        more, less = (sum(n[i] for n in one["files"].values()) for i in (0, 1))
        names = sorted(one["files"], key=lambda p: -sum(one["files"][p]))
        print(f"  Files:    {len(names)} changed, +{more} -{less}: {_shown(', '.join(Path(n).name for n in names[:4]), 160)}{', …' if len(names) > 4 else ''}")
    if one["tests"]:
        good, bad = one["tests"]
        print(f"  Tests:    {'✗ ' + str(bad) + ' failed, ' if bad else '✓ '}{good} passed, when they last ran")
    for title, things in (("Commits:", one["commits"]), ("Pushed:", one["pushed"]), ("Opened:", one["links"])):
        for i, thing in enumerate(things[-5:]):
            print(f"  {title if not i else '':9} {_short(thing, 110)}")

