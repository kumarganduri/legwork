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
import html
import json
import os
import re
import secrets
import shlex
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from legwork import github
from legwork.local_store import command_name

READ, WRITE, DESTROY, OPEN, UNKNOWN = "reads", "writes", "destroys", "opens", "unknown"
GRAVE = (DESTROY, OPEN, UNKNOWN)  # can't be taken back: gone, or seen by others; or nobody knows
LOOKED_AT = 2 * 1024 * 1024  # of an answer, before that part of it goes on
HELD = 32 * 1024 * 1024  # of a request, before any of it goes out

# --- acts ------------------------------------------------------------------------------


# Words by which a service says that something goes for good, in an address or
# in the name of an operation; and those by which it lets others in.
_GONE = re.compile(r"(?:delete|remove|destroy|purge|erase|wipe|revoke|drop|truncate|terminate|cancel|close|archive|transfer|uninstall|disable|refund|payout|trash|deactivate|kick)(?:s|d|r|ed|ped|led|ing|al|ation)?")
_GONE_ANYWHERE = re.compile(r"delete|destroy|purge|revoke|terminate|uninstall|truncate")  # batchdelete
_GONE_BY_GET = {"delete", "remove", "destroy", "purge", "erase", "wipe", "revoke", "drop", "truncate", "terminate", "uninstall"}
_LETS_IN = {"collaborator", "collaborators", "member", "members", "membership", "memberships", "invite", "invites", "invitation", "invitations", "hook", "hooks", "webhook", "webhooks", "deploy_keys",
            "permission", "permissions", "share", "shares", "shared"}
# What sounds grave and is taken back with a click.
_LIGHT = {"closeIssue", "closePullRequest", "closeDiscussion", "removeLabelsFromLabelable", "removeAssigneesFromAssignable", "removeReaction", "removeStar", "removeUpvote", "disablePullRequestAutoMerge",
          "unarchiveRepository", "reopenIssue", "removeSubIssue"}
_LIGHT_ADDRESS = re.compile(r"/repos/\{owner\}/\{repo\}/(?:issues/\{id\}/(?:labels|assignees|lock|sub_issue)\b.*|pulls/\{id\}/requested_reviewers|.*/reactions/\{id\}|subscription)|/user/starred/.*|/notifications/threads/\{id\}(?:/subscription)?|/gists/\{id\}/star")
# POST that only asks, on services where that is the usual way.
_ASKS = {
    "api.openai.com": r"/v1/(?:chat/completions|responses|completions|embeddings|moderations|audio/\w+|images/\w+)", "api.anthropic.com": r"/v1/(?:messages|messages/count_tokens|complete)",
    "openrouter.ai": r"/api/v1/(?:chat/completions|completions)", "api.groq.com": r"/openai/v1/(?:chat/completions|responses|embeddings|audio/\w+)", "api.tavily.com": r"/(?:search|extract)",
    "api.perplexity.ai": r"/chat/completions", "generativelanguage.googleapis.com": r"/v1\w*/models/[^/]+:(?:generateContent|streamGenerateContent|countTokens|embedContent)",
    "api.notion.com": r"/v1/(?:search|databases/[^/]+/query|data_sources/[^/]+/query)", "api.firecrawl.dev": r"/v\d/(?:scrape|search|map)", "huggingface.co": r"/api/(?:models|datasets|spaces)/.+/paths-info/.+",
    "router.huggingface.co": r"/v1/(?:chat/completions|embeddings)", "api.github.com": r"/markdown(?:/raw)?",
}
# On Slack the operation says what is done, whatever the method.
_SLACK_READS = re.compile(r"(?:.*\.)?(?:list|info|history|replies|members|test|get[A-Z]\w*|get|lookupByEmail|permalink|messages|files|all|count|conversations|identity|getPresence)")
# Parts of an address that name one thing among many, where that can't be seen
# from the part itself. A {name} in braces stands for one.
_ADDRESSES = {
    "api.github.com": ("/repos/{owner}/{repo}/contents/{path*}", "/repos/{owner}/{repo}/git/refs/{ref*}", "/repos/{owner}/{repo}/git/ref/{ref*}", "/repos/{owner}/{repo}/compare/{range*}",
                       "/repos/{owner}/{repo}/collaborators/{user*}", "/repos/{owner}/{repo}/{*}", "/repos/{owner}/{repo}", "/repositories/{repository}/{*}", "/repositories/{repository}", "/users/{user}/{*}", "/users/{user}", "/orgs/{org}/{*}", "/orgs/{org}"),
    "slack.com": ("/api/{method!}",),
    "gitlab.com": ("/api/v4/projects/{project}/repository/files/{path*}", "/api/v4/projects/{project}/{*}", "/api/v4/projects/{project}", "/api/v4/groups/{group}/{*}"),
}
_AN_ID = re.compile(r"\d+|[0-9a-fA-F]{7,}|[0-9a-fA-F-]{32,36}|(?=[^/]*\d)[A-Za-z0-9_-]{16,}|[^/]*@[^/]*|[a-z]{2,6}_(?=[A-Za-z]*\d)[A-Za-z0-9]{8,}")


@dataclass(frozen=True)
class Act:
    host: str
    method: str
    address: str  # /repos/{owner}/{repo}/issues
    kind: str
    place: str = ""  # which one: owner/repo, or "" where that isn't known

    why: str = ""  # what makes it grave, if that is in the body

    def __str__(self) -> str:
        """Its name, by which it is allowed. What makes it grave is in it, or
        a harmless change would allow the grave one; and so is where."""
        return f"{self.method} {self.address}" + (f" {self.why}" if self.why else "") + (f" in {self.place}" if self.place and self.kind in GRAVE else "")


def _words(text: str) -> list[str]:
    """batchDelete, delete-all and DELETE_ALL are words as well."""
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", text)]


def _goes(text: str) -> bool:
    return any(_GONE.fullmatch(w) or _GONE_ANYWHERE.search(w) for w in _words(text))


def _lets_in(text: str) -> bool:
    return text in _LETS_IN or any(w in _LETS_IN for w in _words(text))


def _part(text: str) -> str:
    """A part of an address as it is shown: to a person in a terminal, and to
    an AI. A stranger can have written it."""
    if _AN_ID.fullmatch(text) and not _goes(text):
        return "{id}"
    return text if re.fullmatch(r"[A-Za-z0-9._~:+$!*-]{1,40}", text) else "{text}"


def _known_address(host: str, parts: list[str]) -> tuple[list[str], str] | None:
    for pattern in _ADDRESSES.get(host, ()):
        said, place = [], []
        wanted = pattern.strip("/").split("/")
        for number, want in enumerate(wanted):
            if want == "{*}":
                if len(parts) <= number:
                    break
                return said + [_part(p) for p in parts[number:]], "/".join(place)
            if number >= len(parts):
                break
            if want.endswith("*}"):
                return said + [f"{{{want[1:-2]}}}"], "/".join(place)
            if want.endswith("!}"):  # the operation itself: kept
                said.append(_part(parts[number]))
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


_TOKEN = re.compile(r'"""(?:[^"\\]|\\"""|\\|"(?!""))*"""|"(?:[^"\\\n]|\\.)*"|#[^\n\r]*|\.\.\.|[A-Za-z_]\w*|-?\d[\w.+-]*|[{}()\[\]:!=$@|&]|[\s,\ufeff]+')
_ENDS = {"(": ")", "[": "]", "{": "}"}


def _tokens(text: str) -> list[str]:
    found, at = [], 0
    while at < len(text):
        match = _TOKEN.match(text, at)
        if not match:
            raise ValueError("not GraphQL")
        at = match.end()
        if not (match[0][0] in "#," or match[0].isspace() or match[0].strip(" \t\r\n,\ufeff") == ""):
            found.append(match[0])
    return found


def _changes(text: str) -> list[str]:
    """The fields that a GraphQL document changes; [] when it only asks.
    ValueError when that can't be told."""
    tokens, at, found = _tokens(text), 0, []

    def over() -> None:  # from an opening one to behind its end
        nonlocal at
        waiting = []
        while True:
            if at >= len(tokens):
                raise ValueError("no end")
            one = tokens[at]
            at += 1
            if one in _ENDS:
                waiting.append(_ENDS[one])
            elif one in _ENDS.values() and (not waiting or waiting.pop() != one):
                raise ValueError("another end")
            if not waiting:
                return

    def now() -> str:
        return tokens[at] if at < len(tokens) else ""

    while at < len(tokens):
        kind = now()
        if kind == "{":
            over()
            continue
        if kind not in ("query", "mutation", "subscription", "fragment"):
            raise ValueError("another kind")
        at += 1
        while now() != "{":
            over()
        if kind != "mutation":
            over()
            continue
        at += 1
        while now() != "}":
            name = now()
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                raise ValueError("a fragment")  # what is in it stands elsewhere
            at += 1
            if now() == ":":
                at += 1
                name = now()
                at += 1
            found.append(name)
            while now() in ("(", "@", "{"):
                if now() == "@":
                    at += 2
                else:
                    over()
        at += 1
        if not found:
            raise ValueError("nothing")
    return found


def _asked(target: str, body: bytes, method: str) -> list[dict]:
    """The GraphQL requests in one of HTTP."""
    given = urllib.parse.parse_qs(target.partition("?")[2])
    if method == "GET":
        return [{"query": given["query"][0]}]
    if "query" in given:
        raise ValueError("two places")
    several = github.read(body)
    return several if isinstance(several, list) else [several]


def _graphql(host: str, method: str, target: str, body: bytes) -> Act:
    try:
        asked = _asked(target, body, method)
        names = sorted({n for one in asked for n in _changes(one["query"])})
    except (ValueError, KeyError, TypeError, RecursionError):
        return Act(host, "MUTATION", "something that can't be read", DESTROY)
    ours = host == github.HOST
    if ours and (len(asked) != 1 or not set(asked[0]) <= {"query", "variables", "operationName"} or not isinstance(asked[0].get("variables") or {}, dict)):
        return Act(host, "MUTATION", "something that can't be read", DESTROY)
    if not names:
        # Which repository it is about is said by the answer, and not by the
        # question: that can name one and ask for another. With names of its
        # own for the fields, the answer doesn't say it either.
        return Act(host, "QUERY", "/graphql", READ, github.asked_of(asked[0], _tokens(asked[0]["query"])) if ours else "", OTHER_NAMES if any(map(_renames, (one["query"] for one in asked))) else "")
    given = _fields(body, "")
    kind, why = _graver(given + [pair for one in asked for pair in _written(one)])
    heavy = [n for n in names if n not in _LIGHT]
    try:
        texts = [t for one in asked for t in github.strings(one.get("variables")) + [github.written(t) for t in _tokens(one["query"]) if t[0] == '"']]
    except ValueError:
        return Act(host, "MUTATION", "something that can't be read", DESTROY)
    if ("createCommitOnBranch" in names or not ours) and any(map(_runs, texts)):  # which of them is a path isn't always to be seen
        kind, why = OPEN, RUNS_IT
    if set(names) & _BRINGS:
        kind, why = OPEN, "that can run someone's code"
    if any(n == "deletions" for n, _ in given) or any("deletions" in _tokens(one["query"]) for one in asked):
        kind = DESTROY if kind not in GRAVE else kind
    kind = DESTROY if any(map(_goes, heavy)) else kind if kind in GRAVE else OPEN if any(map(_lets_in, heavy)) else WRITE
    if ours and kind == WRITE and "APPROVE" in _tokens(" ".join(one["query"] for one in asked)) + texts:
        kind, why = OPEN, "that approves it"
    if ours and kind == WRITE and not set(names) <= github.DAILY:
        kind = UNKNOWN
    return Act(host, "MUTATION", _short(", ".join(names)), kind, "", why)


OTHER_NAMES = "with other names"
_BRINGS = {"mergePullRequest", "enablePullRequestAutoMerge", "enqueuePullRequest", "mergeBranch", "updateRef", "updateRefs", "createRef", "createLinkedBranch", "updatePullRequestBranch", "approveDeployments"}


def _renames(text: str) -> bool:
    """Whether a question gives a field another name: `url: body`."""
    deep = 0
    for one in _tokens(text):
        deep += (one == "(") - (one == ")")
        if one == ":" and not deep:
            return True
    return False


def _written(asked: dict) -> list[tuple[str, str]]:
    """What a GraphQL document sets itself, or by a variable of its own."""
    tokens, found = _tokens(asked["query"]), []
    given = asked.get("variables") if isinstance(asked.get("variables"), dict) else {}
    for i, one in enumerate(tokens[:-2]):
        if one in ("visibility", "force", "private", "archived") and tokens[i + 1] == ":":
            value = tokens[i + 2]
            if value == "$":
                name = "".join(tokens[i + 3:i + 4])
                value = str(given[name]) if name in given else {"visibility": "public", "private": "false"}.get(one, "true")  # its default isn't looked for
            found.append((one, value))
    return found


_REPOSITORY = re.compile(r"[\w.-]{1,100}/[\w.-]{1,100}", re.ASCII)


def _short(text: str) -> str:
    return text if len(text) <= 120 else f"{text[:90]}... {hashlib.sha256(text.encode()).hexdigest()[:8]}"


def looks_like_json(body: bytes) -> bool:
    return body.lstrip(b" \t\r\n\x0b\x0c\0\xef\xbb\xbf\xfe\xff")[:1] in (b"{", b"[", b"")


def _fields(body: bytes, query: str) -> list[tuple[str, str]]:
    """Each name and its value, at any depth, in any of the forms in which
    services take them. A name that stands twice is there twice: which one
    counts is up to the service. ValueError for JSON that can't be read."""
    found = urllib.parse.parse_qsl(query)
    if body and looks_like_json(body):
        def keep(pairs: list) -> dict:
            found.extend((n, "null" if v is None else str(v).lower()) for n, v in pairs if v is None or isinstance(v, (str, bool, int)) and len(str(v)) < 20_000)
            found.extend((n, "") for n, v in pairs if isinstance(v, (list, dict)) and v)
            return dict(pairs)

        try:
            json.loads(body, object_pairs_hook=keep)
        except RecursionError:
            raise ValueError("too deep") from None
    elif re.match(rb"\s*(?:/[*/]|\x1f\x8b)", body):  # a remark before JSON, which some readers skip; or packed
        raise ValueError("another form")
    elif re.search(rb"content-disposition", body, re.IGNORECASE):
        # By the names and not by the line between the parts: which line that
        # is stands elsewhere, and another can be there as a blind.
        for part in re.finditer(rb'content-disposition:[^\r\n]{0,300}?\bname="?([^";\r\n]{1,100})[^\r\n]{0,500}((?:\r?\n[^\r\n]{1,500}){0,5})\r?\n\r?\n([^\r\n]{0,1000})', body, re.IGNORECASE):
            found.append((part[1].decode("latin-1").strip(), part[3].strip().decode("latin-1").lower()))
    elif b"=" in body:
        for piece in body.split(b"&"):
            name, _, value = piece.partition(b"=")
            if len(name) < 300:
                found.append((urllib.parse.unquote_plus(name.decode("latin-1")).strip(), urllib.parse.unquote_plus(value[:20_000].decode("latin-1")).strip().lower()))
    return found


def _graver(fields: list[tuple[str, str]]) -> tuple[str, str]:
    """A change by which something goes, or is opened to all."""
    for name, value in fields:
        name, value = name.lower(), value.lower()
        if name == "private" and value in ("false", "0", "null", "", "no", "off") or name == "visibility" and value not in ("private", ""):
            return OPEN, "making it public"
        if name == "_method" and value not in ("get", "post", "put", "patch"):
            return DESTROY, "as DELETE"
        if value in ("true", "1") and name in ("force", "archived", "in_trash", "deleted", "erase_content"):
            return DESTROY, "by force" if name == "force" else "putting it away"
    return WRITE, ""


# Files that a service runs as soon as they are there, with the secrets of the
# project: to write one is to run a program. No undoing brings that back.
_RUNS = re.compile(r"(?:^|/)(?:\.(?:github|gitea|forgejo)/(?:workflows|actions)(?:/|$)|action\.ya?ml$|\.gitlab-ci\.ya?ml$|\.circleci(?:/|$)|\.travis\.ya?ml$|azure-pipelines\.ya?ml$|jenkinsfile$|\.buildkite(?:/|$)|bitbucket-pipelines\.ya?ml$|\.drone\.ya?ml$|\.woodpecker(?:/|\.ya?ml$)|\.cirrus\.(?:ya?ml|star)$|\.?appveyor\.ya?ml$|cloudbuild\.ya?ml$|\.semaphore(?:/|$)|netlify\.toml$|vercel\.json$)", re.IGNORECASE)
RUNS_IT = "a file that runs by itself"
# In a tree a folder can be made first and given its place later: then what is
# in it isn't seen.
_IN_A_TREE = re.compile(r"(?:^|/)\.(?:github|gitea|forgejo)/?", re.IGNORECASE)


def _runs(path: str) -> bool:
    return bool(_RUNS.search(re.sub(r"/(?:\./)+|/{2,}", "/", path)))


_SQL = re.compile(r"\b(?:drop|truncate|delete|alter|grant|revoke|do|execute|call|copy)\b", re.IGNORECASE)


def act_of(host: str, method: str, target: str, body: bytes = b"", whole: bool = True) -> Act:
    """What a request does. When in doubt it is the graver of two; and on
    GitHub all that isn't known as an everyday change is in doubt."""
    act = _by_its_form(host, method, target, body, whole)
    if host != github.HOST or act.kind != WRITE or act.method == "MUTATION":
        return act
    why = github.not_daily(act.method, target, body) if whole else github.UNREAD
    return act if why is None else replace(act, kind=UNKNOWN, why=why)


def _by_its_form(host: str, method: str, target: str, body: bytes, whole: bool) -> Act:
    raw, _, query = target.partition("?")
    parts = [p for p in urllib.parse.unquote(raw).split("/") if p not in ("", ".")]
    if ".." in parts:  # a service may read it one way and we another
        return Act(host, "ANY" if method.upper() not in _METHODS else method.upper(), "/…/", DESTROY)
    method = method.upper()
    if method not in _METHODS:
        return Act(host, "ANY", "/", DESTROY)
    if raw == "/graphql" if host == github.HOST else parts and parts[-1].lower() == "graphql" and (method == "POST" or (method == "GET" and "query=" in query)):
        return _graphql(host, method, target, body)
    known = _known_address(host, parts)
    said, place = known if known else ([_part(p) for p in parts], "")
    address = _short("/" + "/".join(said))
    if host == "api.github.com":  # me/Secret is me/secret
        place = place.lower() if _REPOSITORY.fullmatch(place) or place.isdigit() else ""
    elif not re.fullmatch(r"[\w./-]{0,100}", place, re.ASCII):
        place = ""
    # The parts that say what is done, as they came: not which one it is done to.
    telling = _telling(parts, said)
    if host == "slack.com":
        name = telling[-1] if telling else ""
        kind = READ if _SLACK_READS.fullmatch(name) and not _goes(name) else DESTROY if _goes(name) else OPEN if _lets_in(name) or "Public" in name else WRITE
        return Act(host, method, address, kind, place)
    if method in ("GET", "HEAD", "OPTIONS"):
        last = _words(telling[-1]) if telling else []
        grave = any(n == "_method" for n, _ in urllib.parse.parse_qsl(query)) or bool(host != github.HOST and last and last[0] in _GONE_BY_GET)
        return Act(host, method, address, DESTROY if grave else READ, place)
    if method == "POST" and (asks := _ASKS.get(host)) and re.fullmatch(asks, "/" + "/".join(parts)):
        return Act(host, method, address, READ, place)
    try:
        fields = _fields(body, query) if whole or not looks_like_json(body) else None
    except ValueError:
        fields = None
    if fields is None:
        return Act(host, method, address, DESTROY, place, "with a text that can't be read")
    kind, why = _graver(fields)
    if kind == OPEN and method == "POST" and telling and telling[-1] in ("repos", "projects"):
        kind, why = WRITE, ""  # a new one, with nothing in it
    if kind in GRAVE and not (kind == DESTROY and any(map(_runs, ["/".join(parts)]))):
        return Act(host, method, address, kind, place, why)
    if telling and re.fullmatch(r"sql|query|queries|statements?|execute", telling[-1], re.IGNORECASE) and any(_SQL.search(v) for _, v in fields):
        return Act(host, method, address, DESTROY, place, "with SQL that can delete")
    its_files = host != github.HOST or "/contents/" in raw or raw.endswith("/git/trees")  # and not a comment on one
    if its_files and any(map(_runs, ["/".join(parts), *(v for n, v in fields if n.lower() in ("path", "file_path", "filename", "previous_path"))])):
        return Act(host, method, address, OPEN, place, RUNS_IT)
    if telling and telling[-1] == "trees" and any(_IN_A_TREE.fullmatch(v) for n, v in fields if n == "path"):
        return Act(host, method, address, OPEN, place, RUNS_IT)
    if host == "api.github.com" and telling and (telling[-1] == "pages" or telling[-1] in ("approve", "pending_deployments", "deployment_protection_rule") and "runs" in telling):
        return Act(host, method, address, OPEN, place, "that shows it to all" if telling[-1] == "pages" else "that runs something")
    if host == "gitlab.com" and method == "PUT" and telling and telling[-1] == "merge":
        return Act(host, method, address, OPEN, place, "that can run someone's code")
    if telling and telling[-1] in ("dispatches", "rerun", "rerun-failed-jobs", "deployments", "deploy", "trigger"):
        return Act(host, method, address, OPEN, place, "that runs something")
    if _LIGHT_ADDRESS.fullmatch(address) and host == "api.github.com":
        return Act(host, method, address, WRITE, place)
    if method == "DELETE" or any(map(_goes, telling)):
        return Act(host, method, address, DESTROY, place)
    if any(map(_lets_in, telling)) or (host == "api.github.com" and telling and telling[-1] in ("keys", "gpg_keys", "ssh_signing_keys")):
        return Act(host, method, address, OPEN, place)
    return Act(host, method, address, WRITE, place)


_METHODS = {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}


def _telling(parts: list[str], said: list[str]) -> list[str]:
    """The parts of the address that say what is done. {owner} and the like
    don't: a repository can be called delete-me."""
    return [raw for raw, shown in zip(parts, said) if not (shown.startswith("{") and shown not in ("{id}", "{text}"))]


# --- what a server has done ------------------------------------------------------------------


class Book:
    """The acts of every server, and the fingerprints of private text, in one
    file of Legwork's own: servers run one by one, and text goes from one to
    another. Hashes only, with a salt that never leaves this computer."""

    KEEP_SECONDS = 24 * 3600  # of fingerprints
    MOST_OF_ONE = 120_000
    MOST = 1_000_000
    MOST_ACTS = 2000  # of one server, that only read

    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder = folder
        self._path, self._lock = folder / "acts.db", threading.Lock()
        fresh = not self._path.exists()
        with closing(self._open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS salt (value BLOB);
                CREATE TABLE IF NOT EXISTS acts (server TEXT, host TEXT, act TEXT, kind TEXT, first REAL, last REAL, times INTEGER, allowed INTEGER, PRIMARY KEY (server, host, act));
                CREATE TABLE IF NOT EXISTS prints (print BLOB, source TEXT, at REAL, PRIMARY KEY (print, source)) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS prints_at ON prints (at);
                CREATE TABLE IF NOT EXISTS commits (sha TEXT PRIMARY KEY, at REAL);
            """)
            if not db.execute("SELECT 1 FROM salt").fetchone():
                db.execute("INSERT INTO salt VALUES (?)", (secrets.token_bytes(16),))
            db.execute("DELETE FROM prints WHERE at < ?", (time.time() - self.KEEP_SECONDS,))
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
            may = act.kind == READ or (act.kind == WRITE and not strict and not (row and row[0] == -1)) or bool(row and row[0] == 1)
            db.execute("""INSERT INTO acts VALUES (?,?,?,?,?,?,1,?) ON CONFLICT(server, host, act) DO UPDATE SET last=excluded.last, times=times+1""",
                       (server, act.host, str(act), act.kind, now, now, int(may)))
            if not row and act.kind == READ:
                db.execute("DELETE FROM acts WHERE server=? AND kind=? AND act NOT IN (SELECT act FROM acts WHERE server=? AND kind=? ORDER BY last DESC LIMIT ?)", (server, READ, server, READ, self.MOST_ACTS))
        return may

    def _said(self, server: str, act: Act) -> int:
        with self._lock, closing(self._open()) as db:
            row = db.execute("SELECT allowed FROM acts WHERE server=? AND host=? AND act=?", (server, act.host, str(act))).fetchone()
        return row[0] if row else 0

    def is_allowed(self, server: str, act: Act) -> bool:
        return self._said(server, act) == 1

    def is_refused(self, server: str, act: Act) -> bool:
        """The user said no, with `legwork allow --not`."""
        return self._said(server, act) == -1

    def allow(self, server: str, act: str, on: bool = True) -> int:
        with self._lock, closing(self._open()) as db, db:
            return db.execute("UPDATE acts SET allowed=? WHERE server=? AND act=?", (1 if on else -1, server, act)).rowcount

    def acts(self, server: str | None = None) -> list[dict]:
        with self._lock, closing(self._open()) as db:
            rows = db.execute("SELECT server, host, act, kind, first, last, times, allowed FROM acts" + (" WHERE server=?" if server else "") + " ORDER BY server, host, kind, act", (server,) if server else ()).fetchall()
        return [dict(zip(("server", "host", "act", "kind", "first", "last", "times", "allowed"), row)) for row in rows]

    def made(self, commit: str) -> None:
        """A commit was made on GitHub through Legwork."""
        with self._lock, closing(self._open()) as db, db:
            db.execute("INSERT OR REPLACE INTO commits VALUES (?,?)", (commit, time.time()))
            db.execute("DELETE FROM commits WHERE at < ?", (time.time() - 30 * 24 * 3600,))

    def is_made(self, commit: str) -> bool:
        with self._lock, closing(self._open()) as db:
            return db.execute("SELECT 1 FROM commits WHERE sha=?", (commit,)).fetchone() is not None

    def came(self, source: str, prints: Iterable[bytes]) -> None:
        """Private text came from `source`. Of a large one a part is kept,
        and when there are too many every second one goes, by chance: so long
        copies are found all the same, and no file pushes out another."""
        now, prints = time.time(), list(prints)
        prints = prints[:: len(prints) // 30_000 + 1]
        with self._lock, closing(self._open()) as db, db:
            db.executemany("INSERT INTO prints VALUES (?,?,?) ON CONFLICT(print, source) DO UPDATE SET at=excluded.at", ((p, source, now) for p in prints))
            db.execute("DELETE FROM prints WHERE at < ?", (now - self.KEEP_SECONDS,))
            if db.execute("SELECT count(*) FROM prints WHERE source=?", (source,)).fetchone()[0] > self.MOST_OF_ONE:
                db.execute("DELETE FROM prints WHERE source=? AND random() % 2 = 0", (source,))
            if db.execute("SELECT count(*) FROM prints").fetchone()[0] > self.MOST:
                db.execute("DELETE FROM prints WHERE random() % 2 = 0")

    def has_any(self) -> bool:
        with self._lock, closing(self._open()) as db:
            return db.execute("SELECT 1 FROM prints WHERE at > ? LIMIT 1", (time.time() - self.KEEP_SECONDS,)).fetchone() is not None

    def whose(self, prints: Iterable[bytes]) -> dict[str, set[bytes]]:
        """source -> which of these fingerprints came from there."""
        wanted, found = list(prints), {}
        with self._lock, closing(self._open()) as db:
            for i in range(0, len(wanted), 500):
                part = wanted[i:i + 500]
                for source, one in db.execute(f"SELECT source, print FROM prints WHERE print IN ({','.join('?' * len(part))}) AND at > ?", (*part, time.time() - self.KEEP_SECONDS)):
                    found.setdefault(source, set()).add(one)
        return found


# --- fingerprints ------------------------------------------------------------------------------


_PIECE, _WINDOW = 32, 16  # any copy of 47 letters shares one
ENOUGH = 3  # that is about 80 letters in a row, or several shorter ones
ENOUGH_IN_PARTS = 8  # over several requests to one place
MOST_LETTERS, MOST_SECONDS = 4_000_000, 8.0  # looked through at once; of work, so that a busy computer sees as much. An old Mac needs most of it
_STREAMS = ("text/event-stream", "ndjson", "jsonl", "stream+json", "json-seq")


def texts(data: bytes) -> Iterator[str]:
    """What a person wrote, out of a request or an answer: the texts in JSON
    and not its names, which are the same in every answer of a service."""
    text = data.decode("utf-8", "replace")
    try:
        waiting = [json.loads(text, object_pairs_hook=_every)]
    except (ValueError, RecursionError):
        # Events, one a line; form fields; or simply text.
        parts = [line.partition("data:")[2] if line.startswith("data:") else line for line in text.splitlines()]
        waiting = []
        for part in parts:
            try:
                waiting.append(json.loads(part, object_pairs_hook=_every))
            except (ValueError, RecursionError):
                waiting.append(urllib.parse.unquote_plus(part) if "%" in part or "=" in part else part)
        waiting = ["\n".join(w for w in waiting if isinstance(w, str)), *(w for w in waiting if not isinstance(w, str))]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):
            waiting += one.values()
            waiting += [name for name in one if len(name) >= 40]  # no service has such names
        elif isinstance(one, list):
            waiting += one
        elif isinstance(one, str) and len(one) >= 20:
            yield from _unpacked(one)


def _every(pairs: list[tuple[str, object]]) -> dict:
    """A name that stands twice has two values, and a service takes one."""
    found = dict(pairs)
    return found if len(found) == len(pairs) else {**found, "": [value for _, value in pairs]}


def _is_text(data: bytes) -> bool:
    """And not a picture: looked at in a few places."""
    return any(sum(32 <= c < 127 or c in b"\r\n\t" or c > 191 for c in part) > len(part) * 0.85 for at in range(4) if (part := data[len(data) * at // 4:][:1024]))


def _unpacked(text: str) -> Iterator[str]:
    """A file, as GitHub gives and takes one, is in base64."""
    lines = text.split()  # it is one word, or lines of the same length; else it is a text without a full stop
    packed = "".join(lines)
    if len(packed) >= 40 and all(len(line) == len(lines[0]) >= 40 for line in lines[:-1]) and re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", packed):
        bare = packed.rstrip("=").replace("-", "+").replace("_", "/")
        try:
            data = base64.b64decode(bare + "=" * (-len(bare) % 4))
        except ValueError:
            data = b""
        if _is_text(data):
            yield data.decode("utf-8", "replace")
            return
        if len(packed) > 2000:
            return  # a picture
    yield text


def by_place(data: bytes, place: str = "", goes_down: bool = True) -> dict[str, list[str]]:
    """The texts in an answer of GitHub's, by the repository each came from:
    in what is said of one there can be a piece of another. `place` is where
    it is from if it doesn't say, or "". `goes_down`: what stands in a thing
    is from where that is."""
    found: dict[str, list[str]] = {}
    try:
        waiting = [(json.loads(data), place)]
    except (ValueError, RecursionError):
        return {place if goes_down else "": list(texts(data))}
    while waiting:
        one, place = waiting.pop()
        if isinstance(one, dict):
            here = _says_where(one) or place
            waiting += [(value, here if goes_down or isinstance(value, str) else place) for value in one.values()]
        elif isinstance(one, list):
            waiting += [(value, place) for value in one]
        elif isinstance(one, str) and len(one) >= 20:
            found.setdefault(place, []).extend(_unpacked(one))
    return found


def _says_where(one: dict) -> str:
    inner = one.get("repository")
    for name in (one.get("full_name"), one.get("nameWithOwner"), *((inner.get("full_name"), inner.get("nameWithOwner")) if isinstance(inner, dict) else ())):
        if isinstance(name, str) and _REPOSITORY.fullmatch(name):
            return name.lower()
    for link in (one.get("repository_url"), one.get("html_url"), one.get("url")):
        if isinstance(link, str) and (match := re.match(r"https://(?:api\.github\.com/repos|github\.com)/([\w.-]+/[\w.-]+)(?:/|$)", link)):
            return match[1].lower()
    return ""


# Everybody has these, and they stand in private places too.
_IN_ALL = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at http://www.apache.org/licenses/LICENSE-2.0 Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.
Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met: 1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer. 2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution. 3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission. THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""


def _pieces(text: str) -> str:
    """Letters and digits only, small: spaces, quotes and line ends change on
    the way. A short address says little: the same one stands in many texts.
    In a long one something can be written."""
    def link(match: re.Match) -> str:
        rest = urllib.parse.unquote_plus(match[1])
        return rest if len(rest) > 60 or many else " "

    many = sum(len(one) for one in re.findall(r"https?://[^\s/?#]*(\S*)", text)) > 200  # and in many short ones
    text = unicodedata.normalize("NFKC", html.unescape(text))  # wide letters, and &#84; for T
    return re.sub(r"[\W_]+", "", re.sub(r"https?://[^\s/?#]*(\S*)", link, text).casefold())


def fingerprints(data: bytes, salt: bytes) -> set[bytes]:
    return looked_through(data, salt)[0]


def looked_through(data: bytes, salt: bytes) -> tuple[set[bytes], bool]:
    """The fingerprints of all texts in it, also packed ones; and whether
    that is all of it. A small package can hold very much."""
    from legwork.chips import layers

    left_out: list[str] = []
    found, whole = _prints_of((text for layer in layers(data, left_out) if _is_text(layer) for text in texts(layer)), salt)
    return found, whole and not left_out


def _prints_of(every: Iterable[str], salt: bytes) -> tuple[set[bytes], bool]:
    found: set[bytes] = set()
    left, end = MOST_LETTERS, time.thread_time() + MOST_SECONDS
    for text in every:
        for start in range(0, len(text), 200_000 - 100):  # in parts, to look at the clock
            if left <= 0 or time.thread_time() > end:
                return found, False
            plain = _pieces(text[start:start + 200_000]).encode()
            left -= len(plain)
            if len(plain) >= _PIECE:
                found |= _chosen(plain, salt)
    return found, True


def _chosen(plain: bytes, salt: bytes) -> set[bytes]:
    """Of each window the smallest: the same choice in any copy."""
    hashes = _rolling(plain)
    chosen: set[int] = set()
    last, end = -1, len(hashes)
    for start in range(max(1, end - _WINDOW + 1)):
        if last < start:
            window = hashes[start:start + _WINDOW]
            last = start + len(window) - 1 - window[::-1].index(min(window))  # the last one of the smallest
            chosen.add(last)
        elif start + _WINDOW <= end and hashes[start + _WINDOW - 1] <= hashes[last]:
            last = start + _WINDOW - 1
            chosen.add(last)
    return {hashlib.blake2b(plain[i:i + _PIECE], key=salt, digest_size=8).digest() for i in chosen if len(set(plain[i:i + _PIECE])) > 7}


_BASE, _SIZE, _MIX, _ALL = 257, (1 << 61) - 1, 0x9E3779B97F4A7C15, 0xFFFFFFFFFFFFFFFF
_LEAVES = [letter * pow(_BASE, _PIECE, _SIZE) % _SIZE for letter in range(256)]  # what goes with the letter that falls out


def _rolling(data: bytes) -> list[int]:
    """A number for each piece, made from the one before it."""
    now = 0
    for letter in data[:_PIECE]:
        now = (now * _BASE + letter) % _SIZE
    found = [now * _MIX & _ALL]  # mixed, so that the smallest isn't always the letter a
    add, leaves = found.append, _LEAVES
    for out, letter in zip(data, data[_PIECE:]):
        now = (now * 257 - leaves[out] + letter) % 2305843009213693951
        add(now * _MIX & _ALL)
    return found


_HOW = {DESTROY: "it destroys something", OPEN: "it opens something to others", UNKNOWN: "Legwork doesn't know what it does", WRITE: "it writes something", READ: "it reads something"}


def _to_allow(server: str, act: Act) -> str:
    return f"If you, the person, want it, run in your own terminal: {command_name()} allow {shlex.quote(server)} {shlex.quote(str(act))}"


def told(server: str, act: Act) -> dict:
    """What the program gets in place of an answer, in the form in which most
    services say no: it is shown to the AI, and the AI shows it."""
    return {"message": f"Legwork stopped this: {server} was never allowed to do it, and {_HOW[act.kind]} ({act}). {_to_allow(server, act)}", "legwork": "stopped"}


def told_of_flow(server: str, source: str, to: str, act: Act) -> dict:
    return {"message": f"Legwork stopped this: {server} was about to put text from {source}, which is private, into {to}. {_to_allow(server, act)}", "legwork": "stopped"}


def source_of(act: Act) -> str:
    return f"{act.host} {act.place}".strip()


# Services that hold what is private. Text from another, such as a search in
# the web, can come with a key too, and is no secret.
_PRIVATE = ("api.github.com", "gitlab.com", "slack.com", "api.notion.com", "api.linear.app", "api.figma.com", "sentry.io")
_PUBLIC = ("api.search.brave.com", "api.tavily.com", "api.firecrawl.dev", "context7.com", "api.perplexity.ai", "huggingface.co")


def holds_private(host: str) -> bool:
    return host in _PRIVATE or host.endswith(".atlassian.net")


def is_text_kept(act: Act) -> bool:
    """Whether what comes for it is private. The answer of a model isn't."""
    return act.kind == READ and act.host not in _PUBLIC and (act.method in ("GET", "HEAD", "QUERY") or holds_private(act.host))


# What only some may see, in a repository that all can read.
_NOT_FOR_ALL = re.compile(r"/(?:security-advisories|secret-scanning|code-scanning|dependabot|vulnerability-alerts)(?:/|$)")
# Where GitHub has files for who was given an address with a pass in it.
_ITS_FILES = re.compile(r"(?:.+\.)?githubusercontent\.com|(?:codeload\.)?github\.com|productionresults\w*\.blob\.core\.windows\.net")


def file_of_github(host: str, method: str, target: str) -> Act | None:
    """A download without the key: it has its pass in the address."""
    if method.upper() != "GET" or not _ITS_FILES.fullmatch(host):
        return None
    place = re.match(r"/([\w.-]+/[\w.-]+)/", target, re.ASCII) if host in ("raw.githubusercontent.com", "codeload.github.com", "github.com") else None
    return Act(github.HOST, "GET", "/repos/{owner}/{repo}/contents/{path}", READ, place[1].lower() if place else "")


def keep(book: Book, act: Act, data: bytes, part: bool = False) -> list[str]:
    """Remembers the text of an answer, and says from which places it was.
    `part`: a piece of JSON, which doesn't say any more where it was."""
    if act.host == github.HOST and _NOT_FOR_ALL.search(act.address):
        book.came(act.host, fingerprints(data, book.salt))
        return []
    # A file is what its writer wrote: it says nothing about where it is.
    if act.host == "api.github.com" and not re.search(r"/contents/|/blobs/|/readme|/tarball|/zipball", act.address) and act.why != OTHER_NAMES:
        found = by_place(data, act.place, not part and (act.method != "QUERY" or bool(act.place)))
        for place, several in found.items():
            book.came(f"{act.host} {place}".strip(), _prints_of(several, book.salt)[0])
        return [p for p in found if p]
    book.came(source_of(act), fingerprints(data, book.salt))
    return [act.place] if act.place else []


_everybody: dict[bytes, set[bytes]] = {}


def in_all(salt: bytes) -> set[bytes]:
    if salt not in _everybody:
        _everybody[salt] = {p for text in _IN_ALL.split("\n") for p in _prints_of([text], salt)[0]}
    return _everybody[salt]


def leaving(book: Book, here: str, body: bytes, target: str = "") -> tuple[dict[str, set[bytes]], bool]:
    """The other places whose private text is in this request -> its
    fingerprints; and whether all of the request was looked through.
    `target`: its address as it is, for text can go out in that as well."""
    prints, whole = looked_through(body, book.salt)
    prints |= fingerprints(urllib.parse.unquote_plus(target).encode(), book.salt)
    found = book.whose(prints - in_all(book.salt)) if prints else {}
    ours = found.pop(here, set())  # what came from here too is no news here
    return {source: left for source, several in found.items() if (left := several - ours)}, whole


def nodes(body: bytes) -> tuple[list[str], list[str]]:
    """The things that a change by GraphQL names on GitHub: by number, and
    repositories by name."""
    try:
        asked = github.read(body)
        return github.named_in(asked, _tokens(asked["query"]))
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return [], []
