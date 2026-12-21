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
      "tools": [{"name": "...", "description": "...", "inputSchema": {...}, "hash": "<sha-256>"}],
      "lock": {"package_json": {...}, "package_lock": {...}},
      "measured": [{"os": "linux", "arch": "x86_64", "runtime": "22.11.0",
                    "outcomes": {"<tool>": "result"}, "network_attempts": 0}],
      "scan": {"package": "clean", "dependencies": {"node_modules/x": "clean"}}
    }

For PyPI, "start.script" is a console script's name and "lock" is
{"wheels": [{"os", "arch", "python": "3.12", "files": [{"url", "sha256"}]}]}.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from collections.abc import Collection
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


def _wheel_package(url: str) -> str:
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
        if sum(1 for file in group["files"] if _wheel_package(file["url"]) == ref.name) != 1:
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

    tools = entry["tools"]
    _need(isinstance(tools, list) and 0 < len(tools) <= 500, "tools")
    for tool in tools:
        _need(isinstance(tool, dict) and set(tool) == {"name", "description", "inputSchema", "hash"}, "tools")
        _need(definition(tool) == {key: tool[key] for key in ("name", "description", "inputSchema")}, "tools")
        _need(tool["hash"] == definition_hash(tool), "tool hash")
    names = [tool["name"] for tool in tools]
    _need(entry["prefix"] == tool_prefix(ref.name), "prefix")
    check_tool_names(entry["prefix"], names)
    if definitions_size(tools) > MAX_DEFINITIONS_BYTES:
        raise RuleError(DEFINITIONS_TOO_LARGE)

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
        _need(isinstance(outcomes, dict) and set(outcomes) == set(names), "outcomes")
        _need(all(isinstance(status, str) and status in CALL_STATUSES for status in outcomes.values()), "outcomes")
        attempts = run["network_attempts"]
        _need(isinstance(attempts, int) and not isinstance(attempts, bool), "network_attempts")
        if attempts != 0 or RESULT not in outcomes.values():
            raise RuleError(NOT_PASSED)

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


def catalogue_item(entry: dict) -> dict:
    """What `find_tools` searches for one entry, taken from a valid entry."""
    ref = validate_entry(entry)
    return {
        "identifier": entry["identifier"],
        "version": entry["version"],
        "servers": list(entry["servers"]),
        "description": entry["description"],
        "prefix": entry["prefix"],
        "tools": [tool["name"] for tool in entry["tools"]],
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
    operating system, processor and runtime version (a Node major or a Python
    minor version). 0 when it was not run there, so it is not offered."""
    for run in item["measured"]:
        if (run["os"], run["arch"], run["runtime"]) == (system, processor, runtime):
            return run["results"]
    return 0
