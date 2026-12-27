"""What is done with a key, and where private text goes.

A sandbox keeps a program from the computer, and a chip keeps the key from
the program (chips.py). Neither helps when a good program is told to do a bad
thing: a sentence in an issue has an AI read a private repository and write
it into a public one, and every step of that is allowed. A gateway that looks
at the calls of tools sees what a tool says it does. Legwork's proxy sees
what is sent to the service, so two things can be known here for certain.

Acts. Each request with a key is an act: `DELETE /repos/{owner}/{repo}`. What
only reads goes. What writes is noted the first time. What destroys, and was
never done by this server before, is refused until the user allows it. No
service has to offer such rights, and nobody has to write them down.

Flows. Text that came with a key is private. Its fingerprints are kept, as
for finding copied essays: a salted hash of some of its 32-letter pieces,
chosen so that any longer copy shares some (winnowing: Schleimer, Wilkerson,
Aiken, 2003). When enough of them leave for another place, that is told, or
stopped. No text is kept, and no model guesses.

What this can't see: text that was put in other words, or packed in a way
that chips.layers doesn't open; and what a tool does without a key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shlex
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

READ, WRITE, DESTROY = "reads", "writes", "destroys"
LOOKED_AT = 2 * 1024 * 1024  # of a request and of an answer

# --- acts ------------------------------------------------------------------------------


# Words by which a service says that something goes for good, in an address or
# in the name of an operation.
_GONE = re.compile(r"(?:^|[^a-z])(?:delete|remove|destroy|purge|erase|wipe|revoke|drop|truncate|terminate|cancel|close|archive|transfer|uninstall|disable|refund|payout)", re.IGNORECASE)
# POST that only asks, on services where that is the usual way.
_ASKS = {
    "api.openai.com": r"/v1/(?:chat/completions|responses|completions|embeddings|moderations|audio/\w+|images/\w+)", "api.anthropic.com": r"/v1/(?:messages|messages/count_tokens|complete)",
    "openrouter.ai": r"/api/v1/(?:chat/completions|completions)", "api.groq.com": r"/openai/v1/.*", "api.tavily.com": r"/(?:search|extract)", "api.perplexity.ai": r"/chat/completions",
    "generativelanguage.googleapis.com": r"/v1\w*/models/[^/]+:(?:generateContent|streamGenerateContent|countTokens|embedContent)", "api.notion.com": r"/v1/(?:search|databases/[^/]+/query|data_sources/[^/]+/query)",
    "api.firecrawl.dev": r"/v\d/(?:scrape|search|map)", "huggingface.co": r"/api/(?:models|datasets)/[^?]*", "router.huggingface.co": r"/.*",
}
# Parts of an address that name one thing among many, where that can't be seen
# from the part itself. A {name} in braces stands for one.
_ADDRESSES = {
    "api.github.com": ("/repos/{owner}/{repo}/contents/{path*}", "/repos/{owner}/{repo}/git/refs/{ref*}", "/repos/{owner}/{repo}/git/ref/{ref*}", "/repos/{owner}/{repo}/branches/{branch*}", "/repos/{owner}/{repo}/compare/{range*}",
                       "/repos/{owner}/{repo}/collaborators/{user}", "/repos/{owner}/{repo}/{*}", "/repos/{owner}/{repo}", "/users/{user}/{*}", "/users/{user}", "/orgs/{org}/{*}", "/orgs/{org}"),
    "slack.com": ("/api/{method!}",),
    "gitlab.com": ("/api/v4/projects/{project}/repository/files/{path*}", "/api/v4/projects/{project}/{*}", "/api/v4/projects/{project}", "/api/v4/groups/{group}/{*}"),
}
_AN_ID = re.compile(r"\d+|[0-9a-fA-F]{7,}|[0-9a-fA-F-]{32,36}|(?=[^/]*\d)[A-Za-z0-9_-]{16,}|[^/]*@[^/]*|[a-z]{2,6}_[A-Za-z0-9]{8,}")


@dataclass(frozen=True)
class Act:
    host: str
    method: str
    address: str  # /repos/{owner}/{repo}/issues
    kind: str
    place: str = ""  # which one: owner/repo, or "" where that isn't known

    def __str__(self) -> str:
        return f"{self.method} {self.address}"


def _known_address(host: str, parts: list[str]) -> tuple[list[str], str] | None:
    for pattern in _ADDRESSES.get(host, ()):
        said, place = [], []
        wanted = pattern.strip("/").split("/")
        for number, want in enumerate(wanted):
            if want == "{*}":
                if len(parts) <= number:
                    break
                return said + [("{id}" if _AN_ID.fullmatch(p) else p) for p in parts[number:]], "/".join(place)
            if number >= len(parts):
                break
            if want.endswith("*}"):
                return said + [f"{{{want[1:-2]}}}"], "/".join(place)
            if want.endswith("!}"):  # the operation itself: kept
                said.append(parts[number])
            elif want.startswith("{"):
                said.append(want)
                place.append(parts[number])
            elif want == parts[number]:
                said.append(want)
            else:
                break
        else:
            if len(parts) == len(wanted):
                return said, "/".join(place)
    return None


def _graphql(body: bytes) -> list[str] | None:
    """The fields that a GraphQL request changes, or [] when it only asks.
    None when it can't be read: then it counts as one that destroys."""
    try:
        text = json.loads(body)["query"]
    except (ValueError, KeyError, TypeError):
        return None
    text = re.sub(r'"""(?:.|\n)*?"""|"(?:[^"\\\n]|\\.)*"|#[^\n]*', '""', text)
    if not re.search(r"\b(?:mutation|subscription)\b", text):
        return []
    found = []
    for start in re.finditer(r"\bmutation\b[^{]*\{", text):
        deep, at, word = 1, start.end(), ""
        # The names on the first level: `alias: name(arguments) { ... }`.
        rest = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", "", text[at:])
        for token in re.findall(r"[{}]|[A-Za-z_]\w*\s*:?|\.\.\.", rest):
            if token == "{":
                deep += 1
            elif token == "}":
                deep -= 1
                if not deep:
                    break
            elif deep == 1 and token == "...":
                return None  # a fragment: what is in it stands elsewhere
            elif deep == 1 and not token.rstrip().endswith(":"):
                word = token.strip()
                found.append(word)
    return found or None


def act_of(host: str, method: str, target: str, body: bytes = b"") -> Act:
    """What a request does. When in doubt it is the graver of two."""
    path = urllib.parse.unquote(target.partition("?")[0])
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:  # a service may read it one way and we another
        return Act(host, method, "/…/", DESTROY)
    method = method.upper()
    if parts and parts[-1].lower() == "graphql":
        names = _graphql(body) if method == "POST" else None
        if names == []:
            return Act(host, "QUERY", "/graphql", READ)
        said = ", ".join(sorted(set(names))) if names else "something that can't be read"
        return Act(host, "MUTATION", said, DESTROY if names is None or any(_GONE.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n)) for n in names) else WRITE)
    known = _known_address(host, parts)
    said, place = known if known else (["{id}" if _AN_ID.fullmatch(p) else p for p in parts], "")
    address = "/" + "/".join(said)
    if method in ("GET", "HEAD", "OPTIONS"):
        # A few services do things for a GET as well.
        kind = WRITE if _GONE.search(address.rpartition("/")[2]) and host == "slack.com" else READ
    elif method == "POST" and (asks := _ASKS.get(host)) and re.fullmatch(asks, "/" + "/".join(parts)):
        kind = READ
    elif method == "DELETE" or _GONE.search(address):
        kind = DESTROY
    elif method in ("PATCH", "PUT", "POST") and _closes(body):
        kind = DESTROY
    else:
        kind = WRITE
    return Act(host, method, address, kind, place)


def _closes(body: bytes) -> bool:
    """A change by which something goes or is opened to all: making a
    repository public can't be taken back either."""
    try:
        said = json.loads(body) if body[:1] == b"{" else {}
    except ValueError:
        return False
    return isinstance(said, dict) and (said.get("private") is False or said.get("visibility") == "public" or said.get("archived") is True or said.get("deleted") is True or said.get("force") is True)


# --- what a server has done ------------------------------------------------------------------


class Book:
    """The acts of every server, and the fingerprints of private text, in one
    file of Legwork's own: servers run one by one, and text goes from one to
    another. Hashes only, with a salt that never leaves this computer."""

    KEEP_SECONDS = 24 * 3600  # of fingerprints
    MOST = 400_000

    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._path, self._lock = folder / "acts.db", threading.Lock()
        fresh = not self._path.exists()
        with closing(self._open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS salt (value BLOB);
                CREATE TABLE IF NOT EXISTS acts (server TEXT, host TEXT, act TEXT, kind TEXT, first REAL, last REAL, times INTEGER, allowed INTEGER, PRIMARY KEY (server, host, act));
                CREATE TABLE IF NOT EXISTS prints (print BLOB, source TEXT, at REAL, PRIMARY KEY (print, source)) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS prints_at ON prints (at);
            """)
            if not db.execute("SELECT 1 FROM salt").fetchone():
                db.execute("INSERT INTO salt VALUES (?)", (secrets.token_bytes(16),))
            self.salt: bytes = db.execute("SELECT value FROM salt LIMIT 1").fetchone()[0]
        if fresh:
            os.chmod(self._path, 0o600)

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def judge(self, server: str, act: Act, strict: bool = False) -> bool:
        """Whether it may be done; and it is written down."""
        now = time.time()
        with self._lock, closing(self._open()) as db, db:
            row = db.execute("SELECT allowed FROM acts WHERE server=? AND host=? AND act=?", (server, act.host, str(act))).fetchone()
            may = act.kind == READ or bool(row and row[0]) or (act.kind == WRITE and not strict)
            db.execute("""INSERT INTO acts VALUES (?,?,?,?,?,?,1,?) ON CONFLICT(server, host, act) DO UPDATE SET last=excluded.last, times=times+1, allowed=max(allowed, excluded.allowed)""",
                       (server, act.host, str(act), act.kind, now, now, int(may)))
        return may

    def allow(self, server: str, act: str, on: bool = True) -> int:
        with self._lock, closing(self._open()) as db, db:
            return db.execute("UPDATE acts SET allowed=? WHERE server=? AND act=?", (int(on), server, act)).rowcount

    def acts(self, server: str | None = None) -> list[dict]:
        with self._lock, closing(self._open()) as db:
            rows = db.execute("SELECT server, host, act, kind, first, last, times, allowed FROM acts" + (" WHERE server=?" if server else "") + " ORDER BY server, host, kind, act", (server,) if server else ()).fetchall()
        return [dict(zip(("server", "host", "act", "kind", "first", "last", "times", "allowed"), row)) for row in rows]

    def came(self, source: str, prints: Iterable[bytes]) -> None:
        """Private text came from `source`."""
        now = time.time()
        with self._lock, closing(self._open()) as db, db:
            db.executemany("INSERT INTO prints VALUES (?,?,?) ON CONFLICT(print, source) DO UPDATE SET at=excluded.at", ((p, source, now) for p in prints))
            db.execute("DELETE FROM prints WHERE at < ?", (now - self.KEEP_SECONDS,))
            over = db.execute("SELECT count(*) FROM prints").fetchone()[0] - self.MOST
            if over > 0:
                db.execute("DELETE FROM prints WHERE at <= (SELECT at FROM prints ORDER BY at LIMIT 1 OFFSET ?)", (over,))

    def whose(self, prints: Iterable[bytes]) -> dict[str, int]:
        """source -> how many of these fingerprints came from there."""
        wanted, found = list(prints), {}
        with self._lock, closing(self._open()) as db:
            for i in range(0, len(wanted), 500):
                part = wanted[i:i + 500]
                for source, count in db.execute(f"SELECT source, count(*) FROM prints WHERE print IN ({','.join('?' * len(part))}) AND at > ? GROUP BY source", (*part, time.time() - self.KEEP_SECONDS)):
                    found[source] = found.get(source, 0) + count
        return found


# --- fingerprints ------------------------------------------------------------------------------


_PIECE, _WINDOW = 32, 16  # any copy of 47 letters shares one
ENOUGH = 3  # that is about 80 letters in a row, or several shorter ones


def texts(data: bytes) -> Iterator[str]:
    """What a person wrote, out of a request or an answer: the texts in JSON
    and not its names, which are the same in every answer of a service."""
    text = data.decode("utf-8", "replace")
    try:
        waiting = [json.loads(text)]
    except ValueError:
        # Events, one a line; form fields; or simply text.
        parts = [line.partition("data:")[2] if line.startswith("data:") else line for line in text.splitlines()]
        waiting = []
        for part in parts:
            try:
                waiting.append(json.loads(part))
            except ValueError:
                waiting.append(urllib.parse.unquote_plus(part) if "%" in part or "=" in part else part)
        waiting = ["\n".join(w for w in waiting if isinstance(w, str)), *(w for w in waiting if not isinstance(w, str))]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):
            waiting += one.values()
        elif isinstance(one, list):
            waiting += one
        elif isinstance(one, str) and len(one) >= 20:
            packed = "".join(one.split())
            if len(packed) >= 40 and re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", packed):  # a file, as GitHub gives and takes one
                try:
                    yield base64.b64decode(packed.replace("-", "+").replace("_", "/") + "=" * (-len(packed.rstrip("=")) % 4 if "=" not in packed else 0)).decode()
                    continue
                except ValueError:
                    pass
            yield one


def _pieces(text: str) -> str:
    """Letters and digits only, small: spaces, quotes and line ends change on
    the way. An address says little: the same one stands in many texts."""
    return re.sub(r"[\W_]+", "", re.sub(r"https?://\S+", " ", text).casefold())


def fingerprints(data: bytes, salt: bytes) -> set[bytes]:
    from legwork.chips import layers

    found: set[bytes] = set()
    for layer in layers(data[:4_000_000]):
        for text in texts(layer):
            plain = _pieces(text).encode()
            if len(plain) < _PIECE:
                continue
            hashes = _rolling(plain)
            # Of each window the smallest: the same choice in any copy.
            chosen, last = set(), -1
            for start in range(max(1, len(hashes) - _WINDOW + 1)):
                if last < start:
                    last = min(range(start, min(start + _WINDOW, len(hashes))), key=lambda i: (hashes[i], -i))
                    chosen.add(last)
                elif start + _WINDOW - 1 < len(hashes) and hashes[start + _WINDOW - 1] <= hashes[last]:
                    last = start + _WINDOW - 1
                    chosen.add(last)
            found |= {hashlib.blake2b(plain[i:i + _PIECE], key=salt, digest_size=8).digest() for i in chosen if len(set(plain[i:i + _PIECE])) > 7}
    return found


def _rolling(data: bytes) -> list[int]:
    """A number for each piece, made from the one before it."""
    base, size, top = 257, (1 << 61) - 1, pow(257, _PIECE - 1, (1 << 61) - 1)
    now, found = 0, []
    for i, letter in enumerate(data):
        if i >= _PIECE:
            now = (now - data[i - _PIECE] * top) % size
        now = (now * base + letter) % size
        if i >= _PIECE - 1:
            found.append((now * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF)  # so that the smallest isn't always the letter a
    return found


def told(server: str, act: Act) -> dict:
    """What the program gets in place of an answer, in the form in which most
    services say no: it is shown to the AI, and the AI shows it."""
    return {"message": f"Legwork stopped this: {server} has never done it before, and it {act.kind} something ({act}). If you, the person, want it, run in your own terminal: "
                       f"legwork allow {shlex.quote(server)} {shlex.quote(str(act))}", "legwork": "stopped"}


def told_of_flow(server: str, source: str, to: str) -> dict:
    return {"message": f"Legwork stopped this: {server} was about to put text from {source}, which is private, into {to}, which is public.", "legwork": "stopped"}


def source_of(act: Act) -> str:
    return f"{act.host} {act.place}".strip()


def leaving(book: Book, act: Act, body: bytes, target: str = "") -> dict[str, int]:
    """The other places whose private text is in this request -> how much of
    it. `target`: its address as it is, for text can go out in that as well."""
    body = body + b"\n" + urllib.parse.unquote_plus(target).encode()
    prints = fingerprints(body, book.salt)
    if len(prints) < ENOUGH:
        return {}
    here = source_of(act)
    found = book.whose(prints)
    # What came from here too is no news here.
    if found.get(here, 0) >= max(found.values(), default=0):
        return {}
    return {source: count for source, count in found.items() if source != here and count >= ENOUGH}
