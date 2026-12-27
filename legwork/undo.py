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

from legwork import acts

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


def _changed(ask: Ask, target: str, asked: dict, github: bool, sure: bool = False) -> Back:
    if not asked or _NAMES_IT & set(asked):
        raise NoWay
    status, before = ask("GET", target, None)
    if status != 200:
        raise NoWay
    old = _old(before, asked, github)
    new = {k: v for k, v in asked.items()}
    return Back(f"set {', '.join(sorted(asked))[:80]} back", target, new, old, [("PATCH", target, old)], sure)


def _github(ask: Ask, method: str, path: str, query: str, asked: dict) -> Back | None:
    file = re.fullmatch(r"(/repos/[^/]+/[^/]+/contents/)(.+)", path)
    ref = re.fullmatch(r"(/repos/[^/]+/[^/]+/git/)refs/((?:heads|tags)/.+)", path)
    if file and method in ("PUT", "DELETE"):
        given = {**dict(urllib.parse.parse_qsl(query)), **asked}
        branch = given.get("branch")
        if branch is not None and not isinstance(branch, str):
            raise NoWay
        look = path + (f"?ref={urllib.parse.quote(branch, safe='')}" if branch else "")
        where = {"branch": branch} if branch else {}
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
                return Back(f"put the file {name} back", look, GONE, was, [("PUT", path, again)], True)
            new = _blob(base64.b64decode("".join(str(given["content"]).split())))
            return Back(f"put the old text of {name} back", look, {"sha": new}, was, [("PUT", path, {**again, "sha": new})], True)
        if status == 404 and method == "PUT":
            new = _blob(base64.b64decode("".join(str(given["content"]).split())))
            return Back(f"take the new file {name} away", look, {"sha": new}, GONE, [("DELETE", path, {"message": f"Undo: {name}"[:200], "sha": new, **where})], True)
        raise NoWay
    if ref and method in ("PATCH", "DELETE"):
        look = f"{ref[1]}ref/{ref[2]}"
        status, before = ask("GET", look, None)
        if status != 200 or not isinstance(before, dict) or not _A_HASH.fullmatch(str(before["object"]["sha"])):
            raise NoWay
        old, name = before["object"]["sha"], urllib.parse.unquote(ref[2]).partition("/")[2]
        if method == "DELETE":
            return Back(f"make {name} again, at {old[:7]}", look, GONE, {"object": {"sha": old}}, [("POST", f"{ref[1]}refs", {"ref": f"refs/{urllib.parse.unquote(ref[2])}", "sha": old})], True)
        return Back(f"set {name} back to {old[:7]}", look, {"object": {"sha": asked["sha"]}}, {"object": {"sha": old}}, [("PATCH", path, {"sha": old, "force": True})], True)
    if method == "PATCH" and re.fullmatch(r"/repos/[^/]+/[^/]+", path):
        return _changed(ask, path, asked, True, set(asked) <= {"archived", "description", "homepage", "has_issues", "has_wiki", "has_projects", "default_branch"})
    if method == "PATCH" and re.fullmatch(r"/repos/[^/]+/[^/]+/(?:issues|pulls)/(?:comments/)?\d+", path):
        return _changed(ask, path, asked, True, True)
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


def way_back(ask: Ask, act: acts.Act, target: str, body: bytes) -> Back | None:
    """How to undo a request that wasn't sent yet, or None."""
    if act.kind not in (acts.WRITE, acts.DESTROY) or act.method not in ("PATCH", "PUT", "DELETE") or len(body) > 2 * 1024 * 1024:
        return None
    path, _, query = target.partition("?")
    if re.search(r"%2f|%00|//|/\.", path, re.IGNORECASE) or "webhook" in path or "/hooks" in path:
        return None  # one address for us and another for the service
    try:
        asked = json.loads(body, object_pairs_hook=acts._once) if body.strip() else {}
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

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10)
        db.execute("PRAGMA secure_delete=ON")
        return db

    def keep(self, server: str, act: acts.Act, public: bool | None, key: str, mark: bytes, headers: dict[str, str], back: Back) -> int:
        """Written down before the request goes: `sent` says that it went."""
        text = json.dumps(vars(back))
        now = time.time()
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM ways WHERE at < ?", (now - self.KEEP_SECONDS,))
            over = (db.execute("SELECT total(size) FROM ways").fetchone()[0] or 0) + len(text) - self.MOST_BYTES
            if over > 0:
                raise OSError("there is no room for more ways back")  # an old one is not given up for a new one
            made = db.execute("INSERT INTO ways (at, server, host, act, place, public, key, mark, headers, back, size, grave, state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'waiting')",
                              (now, server, act.host, str(act), act.place, None if public is None else int(public), key, mark, json.dumps(headers), text, len(text), int(act.kind == acts.DESTROY)))
        return int(made.lastrowid or 0)

    def state(self, number: int, state: str) -> None:
        with closing(self._open()) as db, db:
            if state == "refused":  # nothing was changed
                db.execute("DELETE FROM ways WHERE id=?", (number,))
            else:
                db.execute("UPDATE ways SET state=? WHERE id=?", (state, number))

    def grave_lately(self, server: str) -> int:
        with closing(self._open()) as db:
            return db.execute("SELECT count(*) FROM ways WHERE server=? AND grave=1 AND at > ? AND state != 'undone'", (server, time.time() - 3600)).fetchone()[0]

    def all(self, since: float = 0) -> list[dict]:
        """The newest first: the way back is gone in that order."""
        names = ("id", "at", "server", "host", "act", "place", "public", "key", "mark", "headers", "back", "state")
        with closing(self._open()) as db:
            rows = db.execute(f"SELECT {', '.join(names)} FROM ways WHERE at > ? ORDER BY id DESC", (since,)).fetchall()
        found = [dict(zip(names, row)) for row in rows]
        for one in found:
            back = json.loads(one["back"])
            one["back"] = Back(**{**back, "steps": [tuple(s) for s in back["steps"]]})
            one["headers"] = json.loads(one["headers"])
        return found


# --- going it --------------------------------------------------------------------------------


def _is(ask: Ask, target: str, wanted: dict) -> bool:
    status, now = ask("GET", target, None)
    if wanted == GONE:
        return status == 404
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
        return sorted(map(str, one)) == sorted(map(str, other))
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
    if _is(ask, back.target, back.was):
        return ALREADY
    if not anyway and not _is(ask, back.target, back.left):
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
        if _is(ask, back.target, back.was):
            return DONE
    return FAILED
