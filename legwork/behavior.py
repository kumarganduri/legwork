"""legwork.lock: what a project does, written down once and held to after.

A scanner asks "is this code bad?", and an attacker can rewrite code for ever.
This asks "does it do anything that it didn't do before?". The first runs are
recorded in the sandbox, with bait for secrets (tryout.py). What they did goes
into a file beside the code. From then on the sandbox allows that and nothing
else, so code that waited for its day finds the door shut on that day: it has
to show itself while it is recorded, where there is only bait, or never.

What can't be recorded, whoever asks: opening a secret, a real file of the
user's, the clipboard, the keychain, another app. There is no line for it in
the file, so no hurried yes, and no change to the file, can allow it.

The file holds names only: programs, addresses, ports. It is made to be read
in a pull request.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = 1
NEVER = {"bait": "opened", "home": "tried to open a real file:", "service": "tried to use", "write": "tried to write outside the project:", "odd": ""}
_NAME = re.compile(r"\[|[A-Za-z0-9_@+.<>/-]{1,200}")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,100}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}")


class LockError(Exception):
    pass


@dataclass
class Step:
    """One command of the project's, such as `npm install`."""

    starts: set[str] = field(default_factory=set)
    reaches: set[str] = field(default_factory=set)  # host:port, through Legwork's proxy only

    def lines(self) -> set[tuple[str, str]]:
        return {*(("starts", s) for s in self.starts), *(("reaches", r) for r in self.reaches)}


@dataclass
class Lock:
    steps: dict[str, Step] = field(default_factory=dict)
    keys: dict[str, set[str]] = field(default_factory=dict)  # a key's name -> where it may go; never a value

    def text(self) -> str:
        """In one order, a name on each line: a new one is a line in a diff."""
        steps = {name: {k: sorted(v) for k, v in (("starts", s.starts), ("reaches", s.reaches)) if v} for name, s in sorted(self.steps.items())}
        keys = {"keys": {name: sorted(hosts) for name, hosts in sorted(self.keys.items()) if hosts}} if any(self.keys.values()) else {}
        return json.dumps({"schema": SCHEMA, "steps": steps, **keys}, indent=2) + "\n"


def read(text: str) -> Lock:
    """The file, which can be a stranger's: anything unknown in it is an
    error, for a line that is passed over is a line nobody read."""
    try:
        data = json.loads(text)
        if not {"schema", "steps"} <= set(data) <= {"schema", "steps", "keys"} or data["schema"] != SCHEMA:
            raise LockError("it isn't a lock of this kind")
        lock = Lock()
        for name, step in data["steps"].items():
            if not isinstance(step, dict) or not set(step) <= {"starts", "reaches"} or not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in step.values()):
                raise LockError(f"the step {name!r} is in a form Legwork doesn't know")
            one = Step(set(step.get("starts", [])), set(step.get("reaches", [])))
            if not all(_NAME.fullmatch(s) and ".." not in s for s in one.starts) or not all(_HOST.fullmatch(r.rpartition(":")[0]) and r.rpartition(":")[2].isdigit() for r in one.reaches):
                raise LockError(f"the step {name!r} has a name that no recording writes")
            lock.steps[name] = one
        for name, hosts in data.get("keys", {}).items():
            if not _KEY.fullmatch(name) or not isinstance(hosts, list) or not all(isinstance(h, str) and _HOST.fullmatch(h.rpartition(":")[0]) and h.rpartition(":")[2].isdigit() for h in hosts):
                raise LockError("it has a key in a form Legwork doesn't know")
            lock.keys[name] = set(hosts)
        # As Legwork writes it, to the letter: a key given twice, a name
        # spelled with codes or pushed out of sight by spaces would show a
        # reader something else than what counts.
        if lock.text() != text.replace("\r\n", "\n"):
            raise LockError("it isn't written as Legwork writes it, so what you read in it may not be what counts")
        return lock
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise LockError("it can't be read") from exc


def place(program: str, project: Path, box: Path) -> str:
    """A program by a name that is the same on every computer: its place in
    the project, or its own name when it is the computer's."""
    for root, name in ((project, "<project>"), (box, "<temp>")):
        if program.startswith(f"{root}/"):
            return f"{name}/{program[len(str(root)) + 1:]}"
    return program.rsplit("/", 1)[-1]


def record(result, project: Path, box: Path) -> tuple[Lock, list[str], list[str]]:
    """(what may go in the file, what never can, what it tried and didn't
    get: addresses, which the sandbox refused). `result` is a tryout.Result."""
    lock, never, tried = Lock(), [], []
    for step, _ in result.stages:
        lock.steps.setdefault(step, Step())
    for e in result.events:
        step = lock.steps.setdefault(e.stage, Step())
        if e.kind == "start":
            name = place(e.about, project, box)
            if _NAME.fullmatch(name) and ".." not in name:
                step.starts.add(name)
            else:
                never.append(f"{e.program} started a program with a name that can't be written down: {name}")
        elif e.kind == "net":
            tried.append(f"{e.program} {e.about}")
        elif e.kind in NEVER:
            never.append(f"{e.program} {NEVER[e.kind]} {e.about}")
    never += [f"a program opened {about}" for about in result.unseen]
    # A chip on its way to an address nobody named: that is how a key's own
    # address is found, so it is said, and the user decides.
    for _, one in getattr(result, "sent", []):
        (tried if one.key else never).append(f"a program sent {one.name} to {one.host}:{one.port}")
    for h in result.hosts:
        if h["refused"]:
            tried.append(f"a program asked for {h['host']}:{h['port']}")
        if h["connections"]:
            lock.steps.setdefault(h["stage"], Step()).reaches.add(f"{h['host']}:{h['port']}")
    return lock, list(dict.fromkeys(never)), list(dict.fromkeys(tried))


def new_in(now: Lock, before: Lock) -> list[tuple[str, str, str]]:
    """(step, "starts" or "reaches", what) that `before` has not."""
    return [*((name, *line) for name, step in sorted(now.steps.items()) for line in sorted(step.lines() - before.steps.get(name, Step()).lines())),
            *((name, "goes to", host) for name, hosts in sorted(now.keys.items()) for host in sorted(hosts - before.keys.get(name, set())))]


def together(locks: list[Lock]) -> Lock:
    """Several recordings as one: some of what a project does, it does only
    the first time, or now and then."""
    whole = Lock()
    for lock in locks:
        for name, step in lock.steps.items():
            one = whole.steps.setdefault(name, Step())
            one.starts |= step.starts
            one.reaches |= step.reaches
        for name, hosts in lock.keys.items():
            whole.keys.setdefault(name, set()).update(hosts)
    return whole
