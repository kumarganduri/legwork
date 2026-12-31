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
    tests: tuple[int, int] | None = None  # passed, failed, when they last ran
    failed: int = 0  # commands


@dataclass
class Session:
    folder: str
    turns: list[Turn]


_NOT_YOU = re.compile(r"<system-reminder.*?</system-reminder[^>]*>|<task-notification>.*?</task-notification>|\[Request interrupted[^\]]*\]", re.DOTALL)
_ALSO_NOT = ("<", "[SYSTEM", "Tool loaded", "This session is being continued", "Another Claude session", "Caveat:")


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
            words = "\n".join(str(p.get("text", "")) for p in parts if p.get("type") == "text").strip()
            if kind == "user":
                words = _NOT_YOU.sub("", words).strip()
                if words and not one.get("isMeta") and not one.get("isCompactSummary") and not words.startswith(_ALSO_NOT):
                    turns.append(Turn(at, words))
                for p in parts:
                    if p.get("type") == "tool_result" and turns:
                        _done(turns[-1], commands.pop(p.get("tool_use_id"), ""), one.get("toolUseResult"), bool(p.get("is_error")))
            elif turns:
                turn = turns[-1]
                turn.ended = at
                if words:
                    turn.last, turn.works = words, False
                for p in parts:
                    if p.get("type") == "tool_use":
                        turn.works = True
                        what = p.get("input")
                        commands[p.get("id")] = str(what.get("command", "")) if isinstance(what, dict) else ""
    return Session(folder, turns)


def _done(turn: Turn, command: str, result: object, failed: bool) -> None:
    turn.failed += failed
    if not isinstance(result, dict):
        return
    if isinstance(result.get("filePath"), str) and isinstance(result.get("structuredPatch"), list):
        new = result.get("type") == "create" and isinstance(result.get("content"), str)
        _count(turn, result["filePath"], result["structuredPatch"], result["content"].count("\n") if new else 0)
    edits = result.get("bashEditDiff")
    for one in edits.get("files", []) if isinstance(edits, dict) else []:
        if isinstance(one, dict) and isinstance(one.get("filePath"), str):
            _count(turn, one["filePath"], one.get("hunks") or [], 0)
    out = f"{result.get('stdout') or ''}\n{result.get('stderr') or ''}"
    if "git" in command:
        turn.commits += [f"{m[1]} {m[2]}" for m in re.finditer(r"^\[[^\]\n]* ([0-9a-f]{7,12})\] (.+)$", out, re.MULTILINE)]
        if "commit" in command and not turn.commits:  # a quiet one, named by `git log --oneline`
            turn.commits += [f"{m[1]} {m[2]}" for m in re.finditer(r"^([0-9a-f]{7,12}) (.+)$", out, re.MULTILINE)][:1]
        if "push" in command:
            turn.pushed += [m[1] for m in re.finditer(r"^\s*[*+ ]?\s*(?:\[new \w+\]|[0-9a-f]+\.{2,3}[0-9a-f]+)\s+\S+ -> (\S+)", out, re.MULTILINE)]
    if re.search(r"\bgh (?:pr|issue|release) create\b", command):
        turn.links += re.findall(r"https://github\.com/\S+/(?:pull|issues|releases)/\S+", out)[:1]
    counted = re.findall(r"(\d+) (passed|failed)\b", out)
    if counted and re.search(r"test|full\.sh|vitest|jest", command):
        turn.tests = (sum(int(n) for n, k in counted if k == "passed"), sum(int(n) for n, k in counted if k == "failed"))


def _count(turn: Turn, path: str, hunks: list, new: int) -> None:
    lines = [str(line) for h in hunks if isinstance(h, dict) for line in h.get("lines") or []]
    have = turn.files.setdefault(path, [0, 0])
    have[0] += new + sum(line.startswith("+") for line in lines)
    have[1] += sum(line.startswith("-") for line in lines)


# --- what waits ----------------------------------------------------------------------------


STUCK_SECONDS = 15 * 60


def question(words: str) -> str:
    """What it asks at the end, or ""."""
    last = [p.strip() for p in re.split(r"\n\s*\n", words) if p.strip()][-2:]
    for part in reversed(last):
        if found := re.findall(r"""[^.!?\n]*(?:[.!?][^\s"')][^.!?\n]*)*\?(?=[\s"')]|$)""", _plain(part)):
            return " ".join(" ".join(found[-2:]).split())
    return ""


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # a link is its words
    return re.sub(r"[*_`#>]+", "", text)


# --- the screen ------------------------------------------------------------------------------------


def _ago(at: float, now: float) -> str:
    gone = max(0, int(now - at))
    return f"{gone // 60} min" if gone < 7200 else f"{gone // 3600} h" if gone < 172800 else f"{gone // 86400} days"


def _short(text: str, most: int) -> str:
    """One line of it, and no key in it."""
    from legwork.chips import _HOLDS_ONE

    text = _HOLDS_ONE.sub("(a key)", " ".join(text.split()))
    return _shown(text if len(text) <= most else text[: most - 1].rstrip() + "…", most)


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
        print("There is no record of Claude Code's work " + ("on this computer." if everywhere else "in this folder. All folders: legwork back --all"))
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

