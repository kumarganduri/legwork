"""The way back from what was done with a key.

To stop what is bad, something has to know what is bad: a list, a model, or a
person who is asked too often. This needs none of them. HTTP says how a thing
is read and how it is changed, at one address. So before a request changes
something, Legwork reads it there, with the same key, and writes down which
requests put it back. What has a sure way back may go, and `legwork undo`
goes it. What has none, such as a text that others have read, waits for the
user (acts.py).

A way back is sure where the service's own rules make it so: see _github and
_notion. For another service it is written down as well, and doesn't let
anything go that would have been stopped.

It brings back what was there, and not what happened meanwhile: a text that
was read, a program that ran. So what is read by others or runs by itself is
no change with a way back, whatever its form (acts._RUNS).

Undoing never writes over what came later. It looks first whether all is as
the request left it, and afterwards whether all is as it was before.

Of files only the number is kept by which git knows them. The old text of an
issue is private, and lies in a file of the user's own for thirty days.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from legwork import acts, github

# (method, target, what to send) -> (status, the JSON that came, or None)
Ask = Callable[[str, str, "dict | None"], "tuple[int, object]"]

GONE = {"gone": True}
OF_GIT = "the text that git has at"
_A_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
AT_ONCE = 20  # sure ways back that are let go in an hour: a hundred deletions are no slip


@dataclass
class Back:
    says: str  # what undoing does, in words
    target: str  # where to look whether it is as it was left
    left: dict  # what is there after the request: the fields and their values, or GONE
    was: dict  # and before it
    steps: list[tuple[str, str, dict | None]] = field(default_factory=list)
    sure: bool = False
    near: str = ""  # what has to be readable for "it is gone" to be true


class NoWay(Exception):
    pass


# --- finding it ------------------------------------------------------------------------


_NAMES_IT = {"name", "new_name", "path", "id", "slug", "key", "owner", "new_owner"}  # with another one it stands at another address


def _old(before: object, asked: dict, github: bool) -> dict:
    """The values that the asked-for ones will take the place of."""
    if not isinstance(before, dict):
        raise NoWay
    found = {}
    for name, value in asked.items():
        if name not in before:
            raise NoWay
        old = before[name]
        if github and name == "labels" and isinstance(old, list):
            old = [one["name"] if isinstance(one, dict) else one for one in old]
        elif github and name == "assignees" and isinstance(old, list):
            old = [one["login"] if isinstance(one, dict) else one for one in old]
        elif github and name == "milestone" and isinstance(old, dict):
            old = old["number"]
        if isinstance(value, dict):
            old = _old(old, value, False)
        elif isinstance(old, dict) or (isinstance(old, list) and any(isinstance(one, (dict, list)) for one in old)):
            raise NoWay  # what is read has another form than what is written
        elif isinstance(old, str) and re.fullmatch(r"[*•]{3,}", old):
            raise NoWay  # a secret that the service doesn't show
        found[name] = old
    return found


def _whole(before: object) -> None:
    """A service can show the start of a long text, and say so."""
    waiting = [before]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):
            if one.get("truncated") or one.get("incomplete_results"):
                raise NoWay
            waiting += one.values()
        elif isinstance(one, list):
            waiting += one


def _changed(ask: Ask, target: str, asked: dict, github: bool, sure: bool = False) -> Back:
    if not asked or _NAMES_IT & set(asked):
        raise NoWay
    status, before = ask("GET", target, None)
    if status != 200:
        raise NoWay
    _whole(before)
    old = _old(before, asked, github)
    new = {k: v for k, v in asked.items()}
    return Back(f"set {', '.join(sorted(asked))[:80]} back", target, new, old, [("PATCH", target, old)], sure)


def _github(ask: Ask, method: str, path: str, query: str, asked: dict) -> Back | None:
    if "/contents/" in path:
        path = re.sub("%2f", "/", path, flags=re.IGNORECASE)  # the same to GitHub
    if re.search("%2f", path, re.IGNORECASE):
        raise NoWay
    file = re.fullmatch(r"(/repos/[^/]+/[^/]+/contents/)(.+)", path)
    ref = re.fullmatch(r"(/repos/[^/]+/[^/]+/git/)refs/((?:heads|tags)/.+)", path)
    if file and method in ("PUT", "DELETE"):
        if query and asked:
            raise NoWay  # which of them counts?
        given = asked or dict(urllib.parse.parse_qsl(query))
        home, branch = file[1].removesuffix("/contents/"), given.get("branch")
        if branch is None:  # by its name, for another can be the first one later
            status, now = ask("GET", home, None)
            branch = now["default_branch"] if status == 200 else None
        if not branch or not isinstance(branch, str):
            raise NoWay
        # In full, for a tag can have the same name.
        look = f"{path}?ref={urllib.parse.quote(f'refs/heads/{branch}', safe='')}"
        near, where = f"{home}/git/ref/heads/{urllib.parse.quote(branch)}", {"branch": branch}
        status, before = ask("GET", look, None)
        name = urllib.parse.unquote(file[2])
        if status == 200:
            if not isinstance(before, dict) or before.get("type") != "file" or given.get("sha") != before.get("sha") or not _A_HASH.fullmatch(str(before["sha"])) or before.get("size", 0) > 5_000_000:
                raise NoWay  # a folder or a link, or one that is too large; or it will be refused
            # Git has the old text for as long as it has the commit, so only
            # its number is kept here.
            again = {"message": f"Undo: {name}"[:200], "content": {OF_GIT: f"{file[1].removesuffix('contents/')}git/blobs/{before['sha']}"}, **where}
            was = {"sha": before["sha"]}
            if method == "DELETE":
                return Back(f"put the file {name} back", look, GONE, was, [("PUT", path, again)], True, near)
            new = _blob(base64.b64decode("".join(str(given["content"]).split())))
            return Back(f"put the old text of {name} back", look, {"sha": new}, was, [("PUT", path, {**again, "sha": new})], True)
        if status == 404 and method == "PUT" and not given.get("sha") and ask("GET", near, None)[0] == 200:
            new = _blob(base64.b64decode("".join(str(given["content"]).split())))
            return Back(f"take the new file {name} away", look, {"sha": new}, GONE, [("DELETE", path, {"message": f"Undo: {name}"[:200], "sha": new, **where})], True, near)
        raise NoWay
    if ref and method in ("PATCH", "DELETE"):
        look = f"{ref[1]}ref/{ref[2]}"
        status, before = ask("GET", look, None)
        if status != 200 or not isinstance(before, dict) or not _A_HASH.fullmatch(str(before["object"]["sha"])):
            raise NoWay
        old, name = before["object"]["sha"], urllib.parse.unquote(ref[2]).partition("/")[2]
        # A release whose tag goes becomes a draft, and stays one.
        branch, near = ref[2].startswith("heads/"), ref[1].removesuffix("/git/")
        if method == "DELETE":
            return Back(f"make {name} again, at {old[:7]}", look, GONE, {"object": {"sha": old}}, [("POST", f"{ref[1]}refs", {"ref": f"refs/{urllib.parse.unquote(ref[2])}", "sha": old})], branch, near)
        return Back(f"set {name} back to {old[:7]}", look, {"object": {"sha": asked["sha"]}}, {"object": {"sha": old}}, [("PATCH", path, {"sha": old, "force": True})], branch)
    if method == "PATCH" and re.fullmatch(r"/repos/[^/]+/[^/]+", path):
        return _changed(ask, path, asked, True, set(asked) <= {"archived", "description", "homepage", "has_issues", "has_wiki", "has_projects"})
    if method == "PATCH" and re.fullmatch(r"/repos/[^/]+/[^/]+/(?:issues|pulls)/(?:comments/)?\d+", path):
        back = _changed(ask, path, asked, True, True)
        if back.was.get("state") == "open":
            # Of one that was opened again GitHub says that it was, and there
            # is no way to have it say nothing.
            back.was.pop("state_reason", None)
        elif "state" in back.was and "/issues/" in path and "state_reason" not in back.was:
            status, before = ask("GET", path, None)
            if status != 200:
                raise NoWay
            if before.get("state_reason"):  # or it would be closed as done
                back.was["state_reason"] = before["state_reason"]
        return back
    return None


def _notion(ask: Ask, method: str, path: str) -> Back | None:
    """Deleting puts it in the trash there."""
    if method != "DELETE" or not re.fullmatch(r"/v1/blocks/[0-9a-f-]{32,36}", path):
        return None
    status, before = ask("GET", path, None)
    word = next((w for w in ("in_trash", "archived") if isinstance(before, dict) and before.get(w) is False), None)
    if status != 200 or word is None:
        raise NoWay
    return Back("take it out of the trash", path, {word: True}, {word: False}, [("PATCH", path, {word: False})], True)


def mark(key: str, salt: bytes) -> bytes:
    """By which `legwork undo` knows the key again, and nobody else does."""
    return hashlib.blake2b(key.encode(), key=salt, digest_size=16).digest()


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def wanted(act: acts.Act) -> bool:
    """Whether the user counts on a way back from it: docs/undo.md says so."""
    return act.host == "api.github.com" and act.method in ("PUT", "PATCH", "DELETE") and bool(re.search(r"/contents/|/git/refs/|/(?:issues|pulls)/(?:comments/)?\{id\}$|^/repos/\{owner\}/\{repo\}$|^/repositories/\{repository\}$", act.address))


def way_back(ask: Ask, act: acts.Act, target: str, body: bytes) -> Back | None:
    """How to undo a request that wasn't sent yet, or None."""
    if act.kind not in (acts.WRITE, acts.DESTROY, acts.UNKNOWN) or act.method not in ("PATCH", "PUT", "DELETE") or len(body) > 2 * 1024 * 1024:
        return None
    path, _, query = target.partition("?")
    if re.search(r"%00|//|/$|/\.{1,2}(?:/|$)|%2e", path, re.IGNORECASE) or (act.host != "api.github.com" and "%2f" in path.lower()) or "webhook" in path or "/hooks" in path:
        return None  # one address for us and another for the service
    if act.host == github.HOST and act.kind == acts.DESTROY and github.not_daily(act.method, target, body) is not None:
        return None  # there is more in it than is known
    try:
        asked = json.loads(body, object_pairs_hook=github.once) if body.strip() else {}
        if not isinstance(asked, dict):
            return None
        found = _github(ask, act.method, path, query, asked) if act.host == "api.github.com" else _notion(ask, act.method, path) if act.host == "api.notion.com" else None
        if found is None and act.method == "PATCH" and not query:
            sure = act.host == "api.notion.com" and set(asked) <= {"in_trash", "archived"}
            found = _changed(ask, target, asked, act.host == "api.github.com", sure)
        return found
    except (NoWay, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


# --- keeping it --------------------------------------------------------------------------


class Ways:
    KEEP_SECONDS = 30 * 24 * 3600
    MOST_BYTES = 200 * 1024 * 1024

    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._path = folder / "undo.db"
        if not self._path.exists():
            os.close(os.open(self._path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
        with closing(self._open()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS ways (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, server TEXT, host TEXT, act TEXT, place TEXT, public INTEGER, key TEXT, mark BLOB, headers TEXT, back TEXT,
                          size INTEGER, grave INTEGER, state TEXT)""")
            db.execute("DELETE FROM ways WHERE at < ?", (time.time() - self.KEEP_SECONDS,))  # and not only when a new one comes

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10)
        db.execute("PRAGMA secure_delete=ON")
        return db

    def keep(self, server: str, act: acts.Act, public: bool | None, key: str, mark: bytes, headers: dict[str, str], back: Back, limit: int = 0) -> int:
        """Written down before the request goes: `sent` says that it went."""
        text = json.dumps(vars(back))
        now = time.time()
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")  # many at once are counted one by one
            db.execute("DELETE FROM ways WHERE at < ?", (now - self.KEEP_SECONDS,))
            over = (db.execute("SELECT total(size) FROM ways").fetchone()[0] or 0) + len(text) - self.MOST_BYTES
            if over > 0:
                raise OSError("there is no room for more ways back")  # an old one is not given up for a new one
            if limit and act.kind == acts.DESTROY and db.execute("SELECT count(*) FROM ways WHERE server=? AND grave=1 AND at > ? AND state != 'undone'", (server, now - 3600)).fetchone()[0] >= limit:
                raise OSError(f"it was the {limit + 1}th deletion in an hour")
            made = db.execute("INSERT INTO ways (at, server, host, act, place, public, key, mark, headers, back, size, grave, state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'waiting')",
                              (now, server, act.host, str(act), act.place, None if public is None else int(public), key, mark, json.dumps(headers), text, len(text), int(act.kind == acts.DESTROY)))
        return int(made.lastrowid or 0)

    def state(self, number: int, state: str) -> None:
        with closing(self._open()) as db, db:
            if state == "refused":  # nothing was changed
                db.execute("DELETE FROM ways WHERE id=?", (number,))
            else:
                db.execute("UPDATE ways SET state=? WHERE id=?", (state, number))

    def gone(self, branch: str) -> str:
        """The last commit of a branch that was deleted through Legwork, or "".
        `branch`: its address."""
        for one in self.all():
            if one["host"] == github.HOST and one["state"] != "undone" and one["back"].left == GONE and urllib.parse.unquote(one["back"].target).lower() == branch.lower():
                return str(one["back"].was.get("object", {}).get("sha", ""))
        return ""

    def all(self, since: float = 0) -> list[dict]:
        """The newest first: the way back is gone in that order."""
        names = ("id", "at", "server", "host", "act", "place", "public", "key", "mark", "headers", "back", "grave", "state")
        with closing(self._open()) as db:
            rows = db.execute(f"SELECT {', '.join(names)} FROM ways WHERE at > ? ORDER BY id DESC", (since,)).fetchall()
        found = [dict(zip(names, row)) for row in rows]
        for one in found:
            back = json.loads(one["back"])
            one["back"] = Back(**{**back, "steps": [tuple(s) for s in back["steps"]]})
            one["headers"] = json.loads(one["headers"])
        return found


# --- going it --------------------------------------------------------------------------------


def _is(ask: Ask, back: Back, wanted: dict) -> bool:
    status, now = ask("GET", back.target, None)
    if wanted == GONE:  # and not only out of sight
        return status == 404 and (not back.near or ask("GET", back.near, None)[0] == 200)
    if status != 200:
        return False
    try:
        return _same(_old(now, wanted, True), wanted)
    except (NoWay, KeyError, TypeError):
        return False


def _same(one: object, other: object) -> bool:
    if isinstance(one, dict) and isinstance(other, dict):
        return one.keys() == other.keys() and all(_same(one[k], other[k]) for k in one)
    if isinstance(one, list) and isinstance(other, list):
        return sorted(str(o).casefold() for o in one) == sorted(str(o).casefold() for o in other)
    if isinstance(one, str) and isinstance(other, str):
        return one.replace("\r\n", "\n") == other.replace("\r\n", "\n")
    return one == other or (one in (None, "") and other in (None, ""))


DONE, ALREADY, CHANGED, OPENED, FAILED = "undone", "already", "changed", "opened", "failed"


def undo(ask: Ask, way: dict, anyway: bool = False) -> str:
    back: Back = way["back"]
    if way["host"] == "api.github.com" and way["public"] == 0 and way["place"]:
        status, now = ask("GET", f"/{'repositories' if way['place'].isdigit() else 'repos'}/{way['place']}", None)
        if status != 200 or not isinstance(now, dict) or now.get("private") is not True:
            return OPENED  # the old text was private, and would now be read by all
    if _is(ask, back, back.was):
        return ALREADY
    if not anyway and not _is(ask, back, back.left):
        return CHANGED
    for method, target, what in back.steps:
        if what and isinstance(what.get("content"), dict):
            status, blob = ask("GET", what["content"][OF_GIT], None)
            if status != 200 or not isinstance(blob, dict) or blob.get("encoding") != "base64":
                return FAILED
            what = {**what, "content": "".join(blob["content"].split())}
        status, _ = ask(method, target, what)
        if not 200 <= status < 300:
            return FAILED
    for wait in (0, 1, 2):  # a service can take a moment to show it
        time.sleep(wait)
        if _is(ask, back, back.was):
            return DONE
    return FAILED


# --- what a change brings along ------------------------------------------------------------------


STRANGER, NOT_READ, NOT_KNOWN = "that brings in a stranger's code", "that brings in what can't be looked through", "that brings in commits that are on no branch"


def brings(ask: Ask, act: acts.Act, target: str, body: bytes, made: Callable[[str], bool] = lambda commit: False, gone: Callable[[str], str] = lambda branch: "") -> str:
    """Merging, or moving a branch, is one small request, and can bring in a
    program that runs at once with the project's secrets. What it is that it
    brings, or "" for nothing of that kind.

    On GitHub a commit of a stranger's fork can be named in the repository it
    was forked from, as if it were there; and its writer's name can be made
    up. So a commit that is named by its number has to be on a branch here,
    or be one that was made through Legwork (`made`)."""
    path = urllib.parse.unquote(target.partition("?")[0])
    merge = re.fullmatch(r"(/repos/[^/]+/[^/]+)/pulls/(\d+)/(merge|update-branch)", path)
    ref = re.fullmatch(r"(/repos/[^/]+/[^/]+)/git/refs(?:/(.+))?", path)
    branches = re.fullmatch(r"(/repos/[^/]+/[^/]+)/merges", path)
    try:
        asked = json.loads(body) if body.strip() else {}
        if merge and act.method == "PUT":
            status, one = ask("GET", f"{merge[1]}/pulls/{merge[2]}", None)
            if status != 200:
                return NOT_READ
            if merge[3] == "update-branch":
                # It brings the other branch into this one. What is on the
                # first branch of the project runs there already.
                return "" if one["base"]["ref"] == one["base"]["repo"]["default_branch"] else _look(ask, merge[1], one["head"]["sha"], _end_of(ask, merge[1], one["base"]["ref"]))
            if not one["head"]["repo"] or one["head"]["repo"]["full_name"] != one["base"]["repo"]["full_name"]:
                return STRANGER
            return _look(ask, merge[1], _end_of(ask, merge[1], one["base"]["ref"]), one["head"]["sha"])
        if branches and act.method == "POST":
            home, base, head = branches[1], str(asked["base"]), str(asked["head"])
            on_a_branch = not _A_HASH.fullmatch(head)
            if on_a_branch:  # and not another name, such as that of a pull request
                status, now = ask("GET", f"{home}/git/ref/heads/{urllib.parse.quote(head)}", None)
                if status != 200:
                    return NOT_READ
                head = now["object"]["sha"]
            return _look(ask, home, base, head, None if on_a_branch else made)
        if ref and act.method in ("POST", "PATCH"):
            home, new = ref[1], str(asked["sha"])
            if not _A_HASH.fullmatch(new):
                return NOT_READ
            if ref[2]:
                status, now = ask("GET", f"{home}/git/ref/{urllib.parse.quote(ref[2])}", None)
                return _look(ask, home, now["object"]["sha"], new, made, True) if status == 200 else NOT_READ
            status, now = ask("GET", home, None)
            if status != 200:
                return NOT_READ
            # Deleted and made again is moved.
            if before := gone(f"{home}/git/ref/{str(asked['ref']).removeprefix('refs/')}"):
                return _look(ask, home, before, new, made, True)
            if _on_a_branch(ask, home, new):
                return ""  # a second name for what is there
            return _look(ask, home, now["default_branch"], new, made)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return NOT_READ
    return ""


def _end_of(ask: Ask, home: str, branch: str) -> str:
    """The last commit of a branch now. Not by its name, which a tag can have too."""
    status, now = ask("GET", f"{home}/git/ref/heads/{urllib.parse.quote(branch)}", None)
    if status != 200:
        raise ValueError("no such branch")
    return now["object"]["sha"]


def _on_a_branch(ask: Ask, home: str, commit: str) -> bool:
    status, said = ask("GET", f"{home}/commits/{commit}/branches-where-head", None)
    return status == 200 and isinstance(said, list) and bool(said)


def _look(ask: Ask, home: str, old: str, new: str, made: Callable[[str], bool] | None = None, moved: bool = False) -> str:
    """What comes to `old` with `new`. With `made`, each commit has to be a
    known one. `moved`: and it takes the place of the old one, so that what
    was taken away since can come back."""
    said = _compared(ask, home, old, new)
    if said is None:
        return NOT_READ
    if made and said["commits"] and not all(made(str(one["sha"])) for one in said["commits"]) and not _on_a_branch(ask, home, new):
        return NOT_KNOWN
    every = [said]
    if moved and said["status"] not in ("ahead", "identical"):
        every.append(_compared(ask, home, new, old))
    for one in every:
        if one is None:
            return NOT_READ
        if any(acts._runs(str(f["filename"])) or acts._runs(str(f.get("previous_filename") or "")) for f in one["files"]):
            return acts.RUNS_IT
    return ""


def _compared(ask: Ask, home: str, one: str, other: str) -> dict | None:
    status, said = ask("GET", f"{home}/compare/{urllib.parse.quote(one, safe='')}...{urllib.parse.quote(other, safe='')}", None)
    if status != 200 or not isinstance(said["files"], list) or len(said["files"]) >= 300 or said["total_commits"] != len(said["commits"]):  # it shows no more
        return None
    return said
