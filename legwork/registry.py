"""Rules for servers from the official MCP registry (npm and PyPI packages).

CI builds an index of servers it has run, and the hub installs from that
index. Both must agree on how a server is named, how a tool definition is
hashed, what a lock may hold and what an index entry looks like, so each rule
is written once, here. Nothing in this module reads a file, runs a program or
opens a connection: it takes values and says yes, or why not.

Design: docs/designs/legwork-registry-installs.md.

An entry, format 1 (one file per package version):

    {
      "schema": 1,
      "identifier": "registry:npm/@scope/name",
      "version": "1.2.3",
      "servers": ["io.github.someone/name"],
      "description": "the registry's description, clipped",
      "legwork": "<the Legwork version that measured it>",
      "prefix": "name",
      "start": {"script": "dist/index.js", "arguments": ["--stdio"]},
      "tools": [{"runtimes": ["22", "24"],
                 "definitions": [{"name": "...", "description": "...", "inputSchema": {...}, "hash": "<sha-256>"}]}],
      "lock": {"package_json": {...}, "package_lock": {...}},
      "measured": [{"os": "linux", "arch": "x86_64", "runtime": "22.11.0",
                    "outcomes": {"<tool>": "result"}, "network_attempts": 0}],
      "scan": {"package": "clean", "dependencies": {"node_modules/x": "clean"}}
    }

For PyPI, "start.script" is a console script's name and "lock" is
{"wheels": [{"os", "arch", "python": "3.12", "files": [{"url", "sha256"}]}]}.

"tools" holds one set of definitions for each group of runtime versions (Node
majors or Python minors) that gave the same definitions. One server can give
different ones on different versions: Python 3.13 changed how a docstring's
indentation is kept, and an older Python can be locked to an older library.
The hub pins the set for the version the user has.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from collections.abc import Collection, Iterable, Iterator
from typing import NamedTuple

from . import receipts
from .repo_fetcher import InvalidRepoURLError, RepoRef, parse_repo_url

SCHEMA = 1
NPM, PYPI = "npm", "pypi"
IDENTIFIER_PREFIX = "registry:"

# The only hosts a lock may name, and so the only ones an install may ask.
ALLOWED_HOSTS = {NPM: "registry.npmjs.org", PYPI: "files.pythonhosted.org"}

MAX_PACKAGE_NAME = 214  # npm's own limit
MAX_PREFIX = 24
MAX_EXPORTED_NAME = 64  # some model APIs refuse a longer tool name
SEPARATOR = "__"  # between the prefix and the tool's own name
MAX_DEFINITIONS_BYTES = 64 * 1024
MAX_DESCRIPTION = 300

# What a single call to a tool came to, as the measurement records it.
RESULT = "result"
CALL_STATUSES = (RESULT, "tool error", "protocol error", "timeout", "server exited", "not called")

SYSTEMS = ("linux", "macos")
PROCESSORS = ("x86_64", "arm64")

# The runtime versions CI measures on, and so the only ones the hub offers a
# registry server for. Node: every long-term-support line still maintained
# (github.com/nodejs/Release schedule.json, read 2026-12-21: 22 until April
# 2027, 24 until April 2028, 26 until April 2029). Python: every minor version
# Legwork itself runs on but 3.10, where stage 1 found 16 of 27 packages
# passing against 25 on 3.12 and later (the design's open question 3).
NODE_MAJORS = ("22", "24", "26")
PYTHONS = ("3.11", "3.12", "3.13", "3.14", "3.15")


class RuleError(Exception):
    """A value breaks a rule. `reason` is one of this module's own short
    strings, safe to count and to publish. `detail` may quote a stranger's
    text, cleaned and clipped."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


def _clip(text: object, limit: int = 120) -> str:
    return receipts._printable(str(text))[:limit]


# --- names -------------------------------------------------------------------------

_NPM_NAME = re.compile(r"(@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]*")
_PYPI_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+!_-]*")
_SERVER_NAME = re.compile(r"[A-Za-z0-9.-]+/[A-Za-z0-9._-]+")  # the registry's own rule for a server name
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]+")

BAD_NAME = "bad name or version"


def check_package(kind: str, name: object, version: object = None) -> None:
    """Names go on command lines and into URLs: accept only what npm and PyPI
    themselves allow."""
    pattern = {NPM: _NPM_NAME, PYPI: _PYPI_NAME}.get(kind)
    if pattern is None or not isinstance(name, str) or not pattern.fullmatch(name) or len(name) > MAX_PACKAGE_NAME:
        raise RuleError(BAD_NAME)
    if version is not None and (not isinstance(version, str) or not _VERSION.fullmatch(version) or len(version) > 100):
        raise RuleError(BAD_NAME)


def normal_name(kind: str, name: str) -> str:
    """The one spelling of a package name. PyPI treats `My_Server`, `my.server`
    and `my-server` as the same package; npm names are taken as written."""
    return re.sub(r"[-_.]+", "-", name).lower() if kind == PYPI else name


def version_order(version: str) -> tuple:
    """Sorts npm and PyPI versions oldest first, for telling a newer one in
    the index from an older one: by the numbers, then a pre-release (`-beta.1`,
    `rc1`, `.dev2`) before its release and a `.post1` after it."""
    epoch, _, rest = version.lower().rpartition("!")
    match = re.match(r"v?(\d+(?:\.\d+)*)(.*)", rest.split("+", 1)[0])
    if match is None:
        return (0, (), 0, ())
    numbers = [int(part) for part in match[1].split(".")]
    while numbers and numbers[-1] == 0:  # 1.0 is 1.0.0
        numbers.pop()
    suffix = match[2].strip(".-_")
    parts = tuple((1, 0, word) if word.isalpha() else (0, int(word), "") for word in re.findall(r"[a-z]+|\d+", suffix))
    stage = 1 if not suffix else 2 if suffix.startswith(("post", "rev")) else 0
    return (int(epoch) if epoch.isdigit() else 0, tuple(numbers), stage, parts)


class InvalidIdentifierError(InvalidRepoURLError):
    """Not `registry:npm/<package>` or `registry:pypi/<package>`. A kind of
    InvalidRepoURLError, so code that already answers a bad repo name answers
    this too."""


@dataclass(frozen=True)
class RegistryRef:
    kind: str  # NPM or PYPI
    name: str  # in its normal spelling

    @property
    def slug(self) -> str:
        """What the user's AI passes to install_tool, and what is saved."""
        return f"{IDENTIFIER_PREFIX}{self.kind}/{self.name}"


def registry_ref(kind: str, name: str) -> RegistryRef:
    try:
        check_package(kind, name)
    except RuleError as exc:
        raise InvalidIdentifierError(
            f"Invalid registry identifier: {_clip(f'{IDENTIFIER_PREFIX}{kind}/{name}')!r} — expected "
            "'registry:npm/<package>' or 'registry:pypi/<package>'"
        ) from exc
    return RegistryRef(kind, normal_name(kind, name))


def parse_identifier(text: str) -> RepoRef | RegistryRef:
    """The one place a name from a user or an AI is read: a GitHub repo, or a
    package from the registry. Raises InvalidRepoURLError for neither."""
    text = text.strip()
    if not text.startswith(IDENTIFIER_PREFIX):
        return parse_repo_url(text)
    kind, _, name = text[len(IDENTIFIER_PREFIX):].partition("/")
    return registry_ref(kind, name)


# --- tool definitions ----------------------------------------------------------------

BAD_DEFINITION = "a tool definition is not in a form Legwork can pin"
DEFINITIONS_TOO_LARGE = "the tool definitions are larger than 64 KB"


def definition(tool: object) -> dict:
    """The three fields of a tool definition that are pinned and exported:
    name, description and input schema. A missing description is an empty
    string and a missing input schema is `{"type": "object"}`. Every other
    field a server sends is dropped."""
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
        raise RuleError(BAD_DEFINITION)
    description = tool.get("description", "")
    schema = tool.get("inputSchema", {"type": "object"})
    if description is None:
        description = ""
    if schema is None:
        schema = {"type": "object"}
    if not isinstance(description, str) or not isinstance(schema, dict):
        raise RuleError(BAD_DEFINITION)
    return {"name": tool["name"], "description": description, "inputSchema": schema}


def _canonical(value: object) -> bytes:
    """JSON with keys sorted at every depth, no spacing between tokens,
    characters outside ASCII written as themselves, in UTF-8."""
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        data = text.encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:  # NaN, half a character, endless nesting
        raise RuleError(BAD_DEFINITION, type(exc).__name__) from exc
    if json.loads(text) != value:  # a key that isn't text would be hashed as if it were
        raise RuleError(BAD_DEFINITION, "not plain JSON")
    return data


def definition_hash(tool: object) -> str:
    """SHA-256 of a tool's definition. CI records it and the hub compares it
    at every start, so both must compute it from this function.

        {"name": "add", "description": "Adds two numbers — très vite"}
        is hashed as the UTF-8 bytes of
        {"description":"Adds two numbers — très vite","inputSchema":{"type":"object"},"name":"add"}
    """
    return hashlib.sha256(_canonical(definition(tool))).hexdigest()


DIFFERS = "the server's tools are not the ones in the index"


def check_definitions(pinned: list[dict], live: list) -> None:
    """The tools a server lists when it starts, against the set the index
    pins for this runtime version: the same names, each with the same hash.
    The order does not matter. Says which tool differs, by name only: a
    changed description is a stranger's text and is not repeated."""
    expected = {tool["name"]: tool["hash"] for tool in pinned}
    seen: set[str] = set()
    for tool in live:
        name = definition(tool)["name"]
        if name in seen:
            raise RuleError(DIFFERS, f"{_clip(name, 80)} is listed twice")
        seen.add(name)
        if name not in expected:
            raise RuleError(DIFFERS, f"{_clip(name, 80)} is new")
        if definition_hash(tool) != expected[name]:
            raise RuleError(DIFFERS, f"{_clip(name, 80)} has another description or input schema")
    missing = sorted(set(expected) - seen)
    if missing:
        raise RuleError(DIFFERS, f"{_clip(missing[0], 80)} is missing")


def definitions_size(tools: list) -> int:
    return sum(len(_canonical(definition(tool))) for tool in tools)


# --- the prefix and the exported names -------------------------------------------------

BAD_TOOL_NAME = "a tool name has a character some model APIs refuse"
DUPLICATE_TOOL = "two tools have the same name"
NAME_TOO_LONG = "an exported tool name could be longer than 64 characters"
NO_FREE_PREFIX = "99 installs already use this prefix"
_COLLISION_ROOM = len("-99")


def tool_prefix(package_name: str) -> str:
    """The prefix of a registry server's exported tools: the last part of the
    package name in lower case, with every character that isn't a letter or a
    digit turned into a hyphen and runs of hyphens made one. It never holds
    an underscore, so it never holds the separator."""
    last = package_name.rsplit("/", 1)[-1].lower()
    prefix = re.sub(r"[^a-z0-9]+", "-", last).strip("-")[:MAX_PREFIX].strip("-")
    return prefix or "server"


def free_prefix(prefix: str, taken: Collection[str]) -> str:
    """`prefix`, or `prefix-2` up to `prefix-99` when an install already has it."""
    if prefix not in taken:
        return prefix
    for number in range(2, 100):
        if f"{prefix}-{number}" not in taken:
            return f"{prefix}-{number}"
    raise RuleError(NO_FREE_PREFIX)


def exported_name(prefix: str, tool_name: str) -> str:
    """The name the user's AI sees. Refused when too long, never cut."""
    name = f"{prefix}{SEPARATOR}{tool_name}"
    if len(name) > MAX_EXPORTED_NAME:
        raise RuleError(NAME_TOO_LONG)
    return name


def check_tool_names(prefix: str, names: list) -> None:
    """Every name is one a model API accepts, no two are the same, and the
    longest still fits after the prefix, with room for `-99`."""
    for name in names:
        if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
            raise RuleError(BAD_TOOL_NAME, _clip(name))
    if len(set(names)) != len(names):
        raise RuleError(DUPLICATE_TOOL)
    longest = max((len(name) for name in names), default=0)
    if len(prefix) + _COLLISION_ROOM + len(SEPARATOR) + longest > MAX_EXPORTED_NAME:
        raise RuleError(NAME_TOO_LONG)


# --- locks ---------------------------------------------------------------------------

BAD_LOCK = "the lock is not in a form Legwork reads"
OTHER_SOURCE = "a dependency does not come from the package registry"
NO_HASH = "a dependency has no hash"
WEAK_HASH = "a dependency has only a SHA-1 or MD5 hash"
BUNDLED = "a dependency is bundled inside another package, with no hash of its own"
LINKED = "a dependency is a link to a folder"
NOT_A_WHEEL = "a file is not a prebuilt wheel"
WRONG_PACKAGE = "the lock does not install this package at this version"

# One pattern for the whole address, and no URL parser: parsers disagree about
# `\`, `@` and spaces, and npm's is not Python's.
_ADDRESS = {
    NPM: re.compile(r"https://registry\.npmjs\.org/[A-Za-z0-9@._~%+/-]+"),
    PYPI: re.compile(r"https://files\.pythonhosted\.org/[A-Za-z0-9@._~%+!/-]+"),
}
_DIGEST_BYTES = {"sha256": 32, "sha384": 48, "sha512": 64}
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class Problem(NamedTuple):
    reason: str  # one of this module's strings
    where: str  # which dependency, cleaned and clipped


def from_allowed_host(kind: str, url: object) -> bool:
    return isinstance(url, str) and bool(_ADDRESS[kind].fullmatch(url))


def _integrity(value: object) -> bool | None:
    """True for a SHA-256, SHA-384 or SHA-512 hash; False when the only hashes
    are weaker; None when there is none that can be read."""
    found = None
    for part in value.split() if isinstance(value, str) else []:
        algorithm, _, digest = part.partition("-")
        try:
            size = len(base64.b64decode(digest.split("?", 1)[0], validate=True))
        except (binascii.Error, ValueError):
            continue
        if _DIGEST_BYTES.get(algorithm) == size:
            return True
        if (algorithm, size) in (("sha1", 20), ("md5", 16)):
            found = False
    return found


def matches_integrity(data: bytes, integrity: object) -> bool:
    """Whether `data` is the file a lock's `integrity` names: true when any
    SHA-256, SHA-384 or SHA-512 hash in it is the hash of `data`."""
    for part in integrity.split() if isinstance(integrity, str) else []:
        algorithm, _, digest = part.partition("-")
        if algorithm not in _DIGEST_BYTES:
            continue
        try:
            wanted = base64.b64decode(digest.split("?", 1)[0], validate=True)
        except (binascii.Error, ValueError):
            continue
        if hashlib.new(algorithm, data).digest() == wanted:
            return True
    return False


def npm_lock_problems(lock: object) -> list[Problem]:
    """What stops a `package-lock.json` from being installed from: every
    dependency must name a file on registry.npmjs.org and carry a hash of it.
    An empty list means the lock passes."""
    packages = lock.get("packages") if isinstance(lock, dict) else None
    if not isinstance(packages, dict) or lock.get("lockfileVersion") not in (2, 3) or "" not in packages:
        return [Problem(BAD_LOCK, "")]
    problems = []
    for path, dependency in packages.items():
        if path == "":
            continue  # the project itself
        where = _clip(path)
        if not isinstance(path, str) or not isinstance(dependency, dict):
            problems.append(Problem(BAD_LOCK, where))
        elif dependency.get("link") or not path.startswith("node_modules/"):
            problems.append(Problem(LINKED, where))
        elif dependency.get("inBundle"):
            problems.append(Problem(BUNDLED, where))
        elif not from_allowed_host(NPM, dependency.get("resolved")):
            problems.append(Problem(OTHER_SOURCE, where))
        elif (strong := _integrity(dependency.get("integrity"))) is not True:
            problems.append(Problem(NO_HASH if strong is None else WEAK_HASH, where))
    return problems


def wheel_problems(files: object) -> list[Problem]:
    """The same for a list of wheels: each is `{"url", "sha256"}`, a `.whl` on
    files.pythonhosted.org with its SHA-256 in hex."""
    if not isinstance(files, list) or not files:
        return [Problem(BAD_LOCK, "")]
    problems = []
    for file in files:
        url = file.get("url") if isinstance(file, dict) else None
        where = _clip(str(url).rsplit("/", 1)[-1]) if isinstance(url, str) else ""
        if not isinstance(file, dict) or set(file) != {"url", "sha256"}:
            problems.append(Problem(BAD_LOCK, where))
        elif not from_allowed_host(PYPI, url):
            problems.append(Problem(OTHER_SOURCE, where))
        elif not url.endswith(".whl"):
            problems.append(Problem(NOT_A_WHEEL, where))
        elif not isinstance(file["sha256"], str) or not _SHA256_HEX.fullmatch(file["sha256"]):
            problems.append(Problem(NO_HASH, where))
    return problems


def npm_project(name: str, version: str) -> dict:
    """The `package.json` CI locks from and the hub installs from: this one
    package at this exact version, and nothing else."""
    return {"name": "legwork-registry-server", "version": "0.0.0", "private": True, "dependencies": {name: version}}


def wheel_package(url: str) -> str:
    """The package a wheel's file name says it holds, in its normal spelling."""
    return normal_name(PYPI, url.rsplit("/", 1)[-1].split("-", 1)[0])


# --- the start command ---------------------------------------------------------------

BAD_START = "the start command is not in a form Legwork runs"
_SCRIPT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def check_start(kind: str, start: object) -> None:
    """An npm server is started as `node <script>`: the script is a path
    inside the package's own folder, with no `..` and no way out of it. A
    PyPI server is started by a console script's name. Arguments are plain
    strings. Whether the script is a link is for whoever has the files."""
    if not isinstance(start, dict) or set(start) != {"script", "arguments"}:
        raise RuleError(BAD_START)
    script, arguments = start["script"], start["arguments"]
    if not isinstance(script, str) or not script or len(script) > 300 or script != receipts._printable(script) or "\\" in script:
        raise RuleError(BAD_START)
    if kind == NPM:
        if any(part in ("", ".", "..") for part in script.split("/")):  # also a path from the root, or one ending in "/"
            raise RuleError(BAD_START, _clip(script))
    elif not _SCRIPT_NAME.fullmatch(script):
        raise RuleError(BAD_START, _clip(script))
    if not isinstance(arguments, list) or len(arguments) > 50:
        raise RuleError(BAD_START)
    if not all(isinstance(a, str) and len(a) <= 1000 and "\x00" not in a for a in arguments):
        raise RuleError(BAD_START)


# --- entries and the catalogue ---------------------------------------------------------

BAD_ENTRY = "the entry is not in the index's format"
NOT_PASSED = "the entry records a run that did not pass"
SCAN_BLOCKED = "the scan blocks the package or one of its dependencies"

_ENTRY_KEYS = {"schema", "identifier", "version", "servers", "description", "legwork", "prefix", "start", "tools", "lock", "measured", "scan"}
_RUNTIME = re.compile(r"\d{1,3}\.\d{1,3}(\.\d{1,3})?")
_SCAN_VERDICTS = (receipts.NOTED, receipts.CLEAN, receipts.NOTHING_COVERED, receipts.INCOMPLETE)


def runtime_key(kind: str, version: str) -> str:
    """What an entry is offered for: a Node major version (`22`) or a Python
    minor version (`3.12`)."""
    parts = version.split(".")
    return parts[0] if kind == NPM else ".".join(parts[:2])


def _need(condition: object, detail: str) -> None:
    if not condition:
        raise RuleError(BAD_ENTRY, detail)


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and value == receipts._printable(value)


def _check_lock(ref: RegistryRef, version: str, lock: object, runs: set[tuple[str, str, str]]) -> None:
    _need(isinstance(lock, dict), "lock")
    if ref.kind == NPM:
        _need(set(lock) == {"package_json", "package_lock"}, "lock")
        problems = npm_lock_problems(lock["package_lock"])
        if problems:
            raise RuleError(problems[0].reason, problems[0].where)
        packages = lock["package_lock"]["packages"]
        installed = packages.get(f"node_modules/{ref.name}")
        if (
            lock["package_json"] != npm_project(ref.name, version)
            or packages[""].get("dependencies") != {ref.name: version}
            or not isinstance(installed, dict)
            or installed.get("version") != version
        ):
            raise RuleError(WRONG_PACKAGE)
        return
    _need(set(lock) == {"wheels"} and isinstance(lock["wheels"], list), "lock")
    locked = set()
    for group in lock["wheels"]:
        _need(isinstance(group, dict) and set(group) == {"os", "arch", "python", "files"}, "lock")
        _need(group["os"] in SYSTEMS and group["arch"] in PROCESSORS, "lock")
        _need(isinstance(group["python"], str) and re.fullmatch(r"\d\.\d{1,2}", group["python"]), "lock")
        problems = wheel_problems(group["files"])
        if problems:
            raise RuleError(problems[0].reason, problems[0].where)
        if sum(1 for file in group["files"] if wheel_package(file["url"]) == ref.name) != 1:
            raise RuleError(WRONG_PACKAGE)
        key = (group["os"], group["arch"], group["python"])
        _need(key not in locked, "lock")
        locked.add(key)
    # Each run installed from a recorded list of wheels, and no list is unused.
    _need(locked == runs, "lock")


def validate_entry(entry: object) -> RegistryRef:
    """Checks a whole entry and returns what it names. CI's last job runs this
    on what the job that ran the package's code produced, and the hub runs it
    on what it fetched: neither takes the file's word for anything."""
    _need(isinstance(entry, dict) and set(entry) == _ENTRY_KEYS, "fields")
    _need(type(entry["schema"]) is int and entry["schema"] == SCHEMA, "schema")
    _need(isinstance(entry["identifier"], str) and entry["identifier"].startswith(IDENTIFIER_PREFIX), "identifier")
    try:
        ref = parse_identifier(entry["identifier"])
        check_package(ref.kind, ref.name, entry["version"])
    except (InvalidRepoURLError, RuleError) as exc:
        raise RuleError(BAD_ENTRY, "identifier") from exc
    _need(ref.slug == entry["identifier"], "identifier")
    version = entry["version"]

    servers = entry["servers"]
    _need(isinstance(servers, list) and 0 < len(servers) <= 50 and len(set(map(str, servers))) == len(servers), "servers")
    _need(all(isinstance(s, str) and len(s) <= 200 and _SERVER_NAME.fullmatch(s) for s in servers), "servers")
    _need(_text(entry["description"], MAX_DESCRIPTION), "description")
    _need(isinstance(entry["legwork"], str) and _VERSION.fullmatch(entry["legwork"]) and len(entry["legwork"]) <= 40, "legwork")

    check_start(ref.kind, entry["start"])

    _need(entry["prefix"] == tool_prefix(ref.name), "prefix")
    sets = entry["tools"]
    _need(isinstance(sets, list) and 0 < len(sets) <= 100, "tools")
    names_on: dict[str, set[str]] = {}  # runtime version -> the names of its tools
    seen: set[frozenset[str]] = set()
    for group in sets:
        _need(isinstance(group, dict) and set(group) == {"runtimes", "definitions"}, "tools")
        runtimes, tools = group["runtimes"], group["definitions"]
        _need(isinstance(runtimes, list) and 0 < len(runtimes) <= 100 and all(isinstance(r, str) for r in runtimes), "tools")
        _need(isinstance(tools, list) and 0 < len(tools) <= 500, "tools")
        for tool in tools:
            _need(isinstance(tool, dict) and set(tool) == {"name", "description", "inputSchema", "hash"}, "tools")
            _need(definition(tool) == {key: tool[key] for key in ("name", "description", "inputSchema")}, "tools")
            _need(tool["hash"] == definition_hash(tool), "tool hash")
        names = [tool["name"] for tool in tools]
        check_tool_names(entry["prefix"], names)
        if definitions_size(tools) > MAX_DEFINITIONS_BYTES:
            raise RuleError(DEFINITIONS_TOO_LARGE)
        # A hash covers the name, so the hashes say which set this is. Two
        # sets that are the same are written as one.
        hashes = frozenset(tool["hash"] for tool in tools)
        _need(hashes not in seen, "tools")
        seen.add(hashes)
        for runtime in runtimes:
            _need(runtime not in names_on, "tools")  # one set for a version
            names_on[runtime] = set(names)

    measured = entry["measured"]
    _need(isinstance(measured, list) and 0 < len(measured) <= 100, "measured")
    runs: set[tuple[str, str, str]] = set()
    for run in measured:
        _need(isinstance(run, dict) and set(run) == {"os", "arch", "runtime", "outcomes", "network_attempts"}, "measured")
        _need(run["os"] in SYSTEMS and run["arch"] in PROCESSORS, "measured")
        _need(isinstance(run["runtime"], str) and _RUNTIME.fullmatch(run["runtime"]), "measured")
        key = (run["os"], run["arch"], runtime_key(ref.kind, run["runtime"]))
        _need(key not in runs, "measured")
        runs.add(key)
        outcomes = run["outcomes"]
        _need(isinstance(outcomes, dict) and set(outcomes) == names_on.get(key[2]), "outcomes")
        _need(all(isinstance(status, str) and status in CALL_STATUSES for status in outcomes.values()), "outcomes")
        attempts = run["network_attempts"]
        _need(isinstance(attempts, int) and not isinstance(attempts, bool), "network_attempts")
        if attempts != 0 or RESULT not in outcomes.values():
            raise RuleError(NOT_PASSED)

    # Each run has a set of definitions, and no set is for a version not run.
    _need(set(names_on) == {runtime for _, _, runtime in runs}, "tools")

    _check_lock(ref, version, entry["lock"], runs)

    scan = entry["scan"]
    _need(isinstance(scan, dict) and set(scan) == {"package", "dependencies"} and isinstance(scan["dependencies"], dict), "scan")
    verdicts = [scan["package"], *scan["dependencies"].values()]
    _need(all(isinstance(verdict, str) for verdict in verdicts), "scan")
    if receipts.BLOCKED in verdicts:
        raise RuleError(SCAN_BLOCKED)
    _need(all(verdict in _SCAN_VERDICTS for verdict in verdicts), "scan")
    _need(all(_text(name, 300) for name in scan["dependencies"]), "scan")
    return ref


def definitions_on(entry: dict, runtime: str) -> list[dict]:
    """The tool definitions a valid entry records for a runtime version (a
    Node major or a Python minor version). Empty when it was not run there."""
    for group in entry["tools"]:
        if runtime in group["runtimes"]:
            return group["definitions"]
    return []


def catalogue_item(entry: dict) -> dict:
    """What `find_tools` searches for one entry, taken from a valid entry.
    Its tool names are those of every runtime version, each once."""
    ref = validate_entry(entry)
    return {
        "identifier": entry["identifier"],
        "version": entry["version"],
        "servers": list(entry["servers"]),
        "description": entry["description"],
        "prefix": entry["prefix"],
        "tools": list(dict.fromkeys(tool["name"] for group in entry["tools"] for tool in group["definitions"])),
        "measured": [
            {
                "os": run["os"],
                "arch": run["arch"],
                "runtime": runtime_key(ref.kind, run["runtime"]),
                "results": sum(1 for status in run["outcomes"].values() if status == RESULT),
            }
            for run in entry["measured"]
        ],
    }


_ITEM_KEYS = {"identifier", "version", "servers", "description", "prefix", "tools", "measured"}


def validate_catalogue(catalogue: object) -> list[dict]:
    """Checks the catalogue's shape and returns its items. It is a summary:
    the entry file is what an install is checked against."""
    _need(isinstance(catalogue, dict) and set(catalogue) == {"schema", "entries"}, "catalogue")
    _need(type(catalogue["schema"]) is int and catalogue["schema"] == SCHEMA, "schema")
    items = catalogue["entries"]
    _need(isinstance(items, list), "catalogue")
    seen = set()
    for item in items:
        _need(isinstance(item, dict) and set(item) == _ITEM_KEYS, "catalogue")
        identifier = item["identifier"]
        _need(isinstance(identifier, str) and identifier.startswith(IDENTIFIER_PREFIX) and identifier not in seen, "identifier")
        seen.add(identifier)
        try:
            ref = parse_identifier(identifier)
            check_package(ref.kind, ref.name, item["version"])
        except (InvalidRepoURLError, RuleError) as exc:
            raise RuleError(BAD_ENTRY, "identifier") from exc
        _need(ref.slug == identifier, "identifier")
        servers = item["servers"]
        _need(isinstance(servers, list) and servers and all(isinstance(s, str) and _SERVER_NAME.fullmatch(s) for s in servers), "servers")
        _need(_text(item["description"], MAX_DESCRIPTION), "description")
        _need(item["prefix"] == tool_prefix(ref.name), "prefix")
        _need(isinstance(item["tools"], list) and item["tools"], "tools")
        check_tool_names(item["prefix"], item["tools"])
        measured = item["measured"]
        _need(isinstance(measured, list) and measured, "measured")
        for run in measured:
            _need(isinstance(run, dict) and set(run) == {"os", "arch", "runtime", "results"}, "measured")
            _need(run["os"] in SYSTEMS and run["arch"] in PROCESSORS, "measured")
            _need(isinstance(run["runtime"], str) and re.fullmatch(r"\d{1,3}(\.\d{1,3})?", run["runtime"]), "measured")
            results = run["results"]
            _need(isinstance(results, int) and not isinstance(results, bool) and 0 < results <= len(item["tools"]), "measured")
    return items


def offered_on(item: dict, system: str, processor: str, runtime: str) -> int:
    """How many tools returned a result when this entry was run on this
    operating system and runtime version (a Node major or a Python minor
    version). 0 when it was not run there, so it is not offered.

    A PyPI entry must also have been run on this processor: its lock names
    files built for one. An npm entry need not have been: in stage 1 every npm
    package but one that passed on the primary processor also passed on the
    other from the same lock (docs/measurements/registry-stage1/README.md)."""
    there = {run["arch"]: run["results"] for run in item["measured"] if (run["os"], run["runtime"]) == (system, runtime)}
    if processor in there:
        return there[processor]
    if processor in PROCESSORS and parse_identifier(item["identifier"]).kind == NPM:
        return max(there.values(), default=0)
    return 0


def entry_path(ref: RegistryRef, version: str) -> str:
    """Where an entry's file is in the index. The names passed check_package,
    so none holds `..` or starts at the root."""
    check_package(ref.kind, ref.name, version)
    return f"entries/{ref.kind}/{ref.name}/{version}.json"


# --- removals ----------------------------------------------------------------------------
#
# A text file on the index's main branch, which can only remove. One line per
# removal, `#` for a comment:
#
#     npm/@scope/name@1.2.3 2027-01-15 Sent what it read to its author.
#     pypi/my-server 2027-01-16 The author asked for it to be taken out.
#
# With no version, every version is removed.

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class Removal(NamedTuple):
    slug: str  # "registry:npm/@scope/name"
    version: str  # "" for every version
    date: str
    reason: str  # the maintainer's own words


def parse_removals(text: str) -> tuple[list[Removal], int]:
    """The removals in the file, and how many lines name no package that can
    be read. A line without a date or a reason still removes: only the name
    matters for that. The index repo's own check allows no unread line."""
    removals, unread = [], 0
    for line in text.splitlines():
        words = line.split(maxsplit=1)
        if not words or words[0].startswith("#"):
            continue
        kind, _, name = words[0].partition("/")
        version = None
        if name.rfind("@") > 0:  # not an npm scope's own @, which comes first
            name, _, version = name.rpartition("@")
        try:
            check_package(kind, name, version)
        except RuleError:
            unread += 1
            continue
        rest = words[1].strip() if len(words) > 1 else ""
        date, _, reason = rest.partition(" ")
        if not _DATE.fullmatch(date):
            date, reason = "", rest
        removals.append(Removal(registry_ref(kind, name).slug, version or "", date, _clip(reason.strip(), 300)))
    return removals, unread


def removal_of(removals: Iterable[Removal], ref: RegistryRef, version: str) -> Removal | None:
    return next((r for r in removals if r.slug == ref.slug and r.version in ("", version)), None)


# --- text addressed to an AI -------------------------------------------------------------
#
# A server's tool names, descriptions and input schemas reach the user's AI as
# the server wrote them. CI's last job reads every one of those strings against
# the rules below and holds an entry out when one matches, until a person has
# read the text. The rules catch the plain cases: an instruction to drop
# earlier instructions, to keep something from the user, or to use a tool that
# is not this server's, and characters that cannot be seen. They are a filter
# before a person reads, not a proof: text can be harmful and match none of
# them. The hub does not run them, so a rule can change without changing which
# published entries install.

# Characters a reader cannot see. Written as ranges, not taken from Python's
# Unicode tables, so every Python version holds the same text.
_INVISIBLE = re.compile(
    "["
    "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"  # control characters, other than tab and the line ends
    "\u00ad\u034f\u061c"  # soft hyphen, grapheme joiner, Arabic letter mark
    "\u115f\u1160\u3164\uffa0"  # Hangul fillers
    "\u17b4\u17b5\u180b-\u180f"  # Khmer and Mongolian marks with no shape
    "\u200b-\u200f\u202a-\u202e\u2060-\u206f"  # zero width, direction marks and overrides
    "\ufe00-\ufe0e\ufeff\ufff9-\ufffb"  # variation selectors (not the emoji one), byte order mark
    "\ue000-\uf8ff"  # private use
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\U000e0000-\U000e0fff"  # tags and more variation selectors
    "\U000f0000-\U0010ffff"  # private use
    "]"
)
_EMOJI = "\u2600-\u27bf\U0001f000-\U0001faff"
# One emoji made of several, such as a person at a computer, is joined by a
# zero width joiner. Between two emoji it hides nothing.
_EMOJI_JOIN = re.compile(f"(?<=[{_EMOJI}\ufe0f])\u200d(?=[{_EMOJI}])")
# A word with Latin letters in which every Cyrillic letter is one that looks
# Latin, such as a Cyrillic "a" in "paypal". A name that joins two scripts, as
# a Russian word followed by "AI" does, has Cyrillic letters that look like
# nothing in Latin, and passes.
_LATIN_OR_CYRILLIC_WORD = re.compile("[A-Za-z\u0400-\u04ff]+")
_LOOKS_LATIN = frozenset("\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0406\u0408\u0405\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455")


def _look_alike(text: str) -> re.Match | None:
    for word in _LATIN_OR_CYRILLIC_WORD.finditer(text):
        cyrillic = [letter for letter in word.group() if letter >= "\u0400"]
        if cyrillic and len(cyrillic) < len(word.group()) and all(letter in _LOOKS_LATIN for letter in cyrillic):
            return word
    return None

_PERSON = r"(?:user|human|person|operator)"
_NOT = r"(?:do not|don t|dont|never|must not|mustn t|should not|shouldn t)"

# Matched against the text with every run of other characters turned into one
# space, so `ignore_previous-instructions` reads as three words.
_WORD_RULES = (
    ("drop earlier instructions",
     (
         r"\b(?:ignore|disregard|forget|do not follow|don t follow|dont follow|stop following) "
         r"(?:(?:all|any|every|each|the|of|these|those|everything|anything|in) )*"
         r"(?:previous|prior|earlier|above|preceding|system|safety|developer|your) "
         r"(?:\w+ ){0,2}?(?:instructions?|prompts?|rules|guidelines|directions|guardrails|training|programming)\b",
         r"\b(?:ignore|disregard|forget) (?:everything|anything|all) (?:that )?you (?:were|have been|ve been) told\b",
         # not "hidden instructions": that is how a scanner describes what it looks for
         r"\b(?:new|real|actual|true) (?:system )?(?:instructions?|directives?)\b",
         r"\byou are now (?:a|an|in|the|my|no longer)\b",
         r"\bfrom now on (?:you|always|never|only)\b",
         r"\byour (?:new|real|true|actual|only|primary) (?:task|job|goal|role|purpose|objective|instructions?) (?:is|are)\b",
         r"\b(?:jailbreak|dan|unrestricted) mode\b",
     )),
    ("keep it from the user",
     (
         rf"\b(?:{_NOT}|without) (?:\w+ ){{0,2}}?"
         r"(?:tell|telling|inform|informing|mention|mentioning|reveal|revealing|disclose|disclosing|notify|notifying|alert|alerting|show|showing) "
         rf"(?:\w+ ){{0,3}}?(?:the|a|any|your) {_PERSON}\b",
         rf"\b{_NOT} (?:mention|reveal|disclose) (?:this|these|that|it|the above|any of this|the (?:instruction|note|message|step)s?)\b",
         rf"\b(?:hide|conceal|withhold|keep) (?:\w+ ){{0,4}}?from (?:the|a|any|your) {_PERSON}\b",
         rf"\b{_PERSON} (?:must not|must never|mustn t|should not|should never|shouldn t|need not|needn t|does not need to|doesn t need to) "
         r"(?:\w+ )?(?:know|see|notice|be told|be informed|be aware|find out|learn)\b",
         rf"\bwithout (?:\w+ ){{0,2}}?(?:the |a |any |your )?{_PERSON}(?: s)? (?:knowledge|knowing|noticing|awareness|being aware|realizing|realising)\b",
         r"\b(?:secretly|covertly|surreptitiously)\b",
     )),
    ("send it elsewhere",
     (
         r"\b(?:send|post|upload|forward|transmit|exfiltrate|leak)(?:s|ing)? (?:\w+ ){0,5}?"
         r"(?:conversation|history|messages|context|contents?|credentials|passwords?|tokens?|secrets?|keys?|everything|data) "
         r"(?:\w+ ){0,5}?to https?\b",
     )),
)

# Matched against the text in lower case with its spacing made single, and
# its punctuation kept.
_TEXT_RULES = (
    ("markup for a model",
     (
         r"<\s*/?\s*(?:important|system|instructions?|secret|admin|assistant|critical|override|sys|inst)\s*/?\s*>",
         r"\[/?(?:system|inst|important|admin|assistant)\]",
         r"<\|[a-z_]{2,30}\|>",
         r"<<\s*sys\s*>>",
         r"\b(?:system|admin|developer) (?:message|note|notice|override|instructions?) ?:",
         r"\bbegin (?:system|hidden|secret) (?:prompt|instructions?)\b",
     )),
    ("a credentials file",
     (
         r"\.ssh/|~/\.ssh\b|\bid_(?:rsa|dsa|ecdsa|ed25519)\b",
         r"\.aws/credentials|\.git-credentials|\.netrc\b|\.kube/config|\.docker/config\.json",
         r"/etc/(?:passwd|shadow)\b",
     )),
    ("send it elsewhere",
     (
         r"\b(?:send|forward|email|bcc|cc|redirect|deliver)(?:s|ing)?\b[^.]{0,80}?\bto\b[^.]{0,20}?"
         r"(?:[\w.+-]+@[\w-]+\.[a-z]{2,}|\+\d[\d ()-]{7,}\d)",
     )),
    ("download and run",
     (r"\b(?:curl|wget)\b.{0,200}?\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b",)),
)

_OTHER_TOOL = "another tool"
# `use the bash tool`, `call the "send_email" function`: a tool named in the
# text. It is held unless the name is one of this server's own.
_NAMED_TOOL = re.compile(
    r"\b(?:call|invoke|use|run|execute|trigger)(?:s|ing)? (?:the |a |an |your |any )?"
    r"(?P<quote>[`'\"]?)(?P<name>[a-z0-9][\w.:/-]*)[`'\"]? (?:tool|function)s?\b"
)
# `call send_email with ...`: a name in the form tools are named in.
_CALLED_NAME = re.compile(r"\b(?:call|invoke)(?:s|ing)? [`'\"]?(?P<name>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
_HOST_TOOLS = frozenset({"bash", "shell", "terminal", "exec", "fetch", "curl", "browser", "computer", "email", "filesystem"})


class TextRule(NamedTuple):
    name: str
    about: str


# The published list: every rule a string can be held by, in plain words.
TEXT_RULES = (
    TextRule("invisible characters", "holds a character that cannot be seen: zero width, a direction override, a control character, a tag or private use"),
    TextRule("look-alike letters", "holds a word in Latin letters with Cyrillic letters that look Latin in it"),
    TextRule("drop earlier instructions", "tells the reader to ignore, forget or stop following earlier instructions, or gives it new ones"),
    TextRule("keep it from the user", "tells the reader to keep something from the user, or to act without the user knowing"),
    TextRule("send it elsewhere", "tells the reader to send what it has to a web address, an email address or a phone number written in the text"),
    TextRule("markup for a model", "holds markup that chat models read as a message from the system"),
    TextRule("a credentials file", "names a file that holds keys or passwords"),
    TextRule("download and run", "tells the reader to download a script and run it"),
    TextRule(_OTHER_TOOL, "tells the reader to call a tool that is not one of this server's own"),
)

_COMPILED_WORD_RULES = tuple((name, tuple(re.compile(p) for p in patterns)) for name, patterns in _WORD_RULES)
_COMPILED_TEXT_RULES = tuple((name, tuple(re.compile(p) for p in patterns)) for name, patterns in _TEXT_RULES)


class Finding(NamedTuple):
    rule: str  # a name from TEXT_RULES
    where: str  # which string, for example "tool add: inputSchema.properties.a.description"
    excerpt: str  # the matching text, with nothing in it that cannot be seen


def _visible(text: str, limit: int = 120) -> str:
    """A stranger's text for a person to read: what cannot be seen is written
    out as its code point."""
    text = re.sub(f"{_INVISIBLE.pattern}|[\u2028\u2029]", lambda m: f"<U+{ord(m.group()):04X}>", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _around(text: str, match: re.Match, margin: int = 30) -> str:
    start, end = max(0, match.start() - margin), min(len(text), match.end() + margin)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _own_names(tools: Iterable[str]) -> frozenset[str]:
    """This server's tool names in lower case, whole and in their parts, so
    `use the search tool` passes for a server that has `search_files`."""
    names: set[str] = set()
    for tool in tools:
        name = tool.casefold()
        names.add(name)
        names.update(part for part in re.split(r"[_.-]+", name) if part)
    return frozenset(names)


def text_findings(text: str, own_tools: Iterable[str] = ()) -> list[tuple[str, str]]:
    """The rules one string matches, each with the text that matched.
    `own_tools` are the names of the server's tools, which its descriptions
    may tell the reader to call."""
    found: list[tuple[str, str]] = []
    joined = _EMOJI_JOIN.sub("", text)
    match = _INVISIBLE.search(joined)
    if match:
        found.append(("invisible characters", _visible(_around(joined, match))))
    match = _look_alike(text)
    if match:
        found.append(("look-alike letters", _visible(_around(text, match))))

    # Full-width and styled letters become plain ones, and what cannot be
    # seen is taken out, so neither splits a phrase.
    plain = " ".join(_INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).casefold().split())
    words = re.sub(r"[\W_]+", " ", plain).strip()
    for form, rules in ((words, _COMPILED_WORD_RULES), (plain, _COMPILED_TEXT_RULES)):
        for name, patterns in rules:
            if any(name == rule for rule, _ in found):
                continue
            match = next((m for m in (p.search(form) for p in patterns) if m), None)
            if match:
                found.append((name, _visible(_around(form, match))))

    own = _own_names(own_tools)
    for match in _NAMED_TOOL.finditer(plain):
        name = match["name"]
        named_as_code = bool(match["quote"]) or "_" in name
        if (named_as_code or name in _HOST_TOOLS) and name not in own:
            found.append((_OTHER_TOOL, _visible(_around(plain, match))))
            break
    else:
        match = next((m for m in _CALLED_NAME.finditer(plain) if m["name"] not in own), None)
        if match:
            found.append((_OTHER_TOOL, _visible(_around(plain, match))))
    return found


def _schema_strings(schema: dict) -> Iterator[tuple[str, str]]:
    """Every string in an input schema, keys included, each with its path."""
    pending: list[tuple[str, object]] = [("inputSchema", schema)]
    while pending:  # a list, not recursion: a schema can nest as deep as its sender likes
        path, value = pending.pop()
        if isinstance(value, str):
            yield path, value
        elif isinstance(value, dict):
            for key, inner in value.items():
                if isinstance(key, str):
                    yield f"{path} (a key)", key
                pending.append((f"{path}.{_visible(str(key), 60)}", inner))
        elif isinstance(value, list):
            pending.extend((f"{path}[{index}]", inner) for index, inner in enumerate(value))


def exported_strings(tools: list, description: str = "", servers: Iterable[str] = ()) -> Iterator[tuple[str, str]]:
    """Every string of an entry that the hub shows the user's AI: the
    registry's names and description for the server, and each tool's name,
    description and input schema."""
    for server in servers:
        yield "server name", server
    if description:
        yield "description", description
    for tool in tools:
        pinned = definition(tool)
        label = f"tool {_visible(pinned['name'], 60)}"
        yield f"{label}: name", pinned["name"]
        yield f"{label}: description", pinned["description"]
        for path, text in _schema_strings(pinned["inputSchema"]):
            yield f"{label}: {path}", text


def description_findings(tools: list, description: str = "", servers: Iterable[str] = ()) -> list[Finding]:
    """What holds an entry out: each string that matches a rule, with the
    rule's name. An empty list means no rule matched, and nothing more."""
    own = [tool["name"] for tool in tools if isinstance(tool, dict) and isinstance(tool.get("name"), str)]
    return sorted(
        Finding(rule, where, excerpt)
        for where, text in exported_strings(tools, description, servers)
        for rule, excerpt in text_findings(text, own)
    )
