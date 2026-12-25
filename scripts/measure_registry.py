"""Build the measured index of MCP registry servers: which of the registry's
local, key-free servers run in Legwork's sandbox with no network, and from
exactly which files (docs/designs/legwork-registry-installs.md). This is CI
tooling, not part of Legwork.

    measure_registry.py list --out packages.json
    measure_registry.py plan --shards 4
    measure_registry.py prepare --packages packages.json --shard 0/4 --python /opt/py/bin/python3.12 --out prepared
    measure_registry.py run --prepared prepared --only npm --shard 0/4 --image ubuntu-26.04 --out ran
    measure_registry.py assemble --prepared prepared --ran ran --primary ubuntu-26.04 --out index

The work is split into three jobs by whether a package's own code runs.

`prepare` (job 1) runs none of it. For each package it works out the start
arguments from the registry entry, downloads the published archive, records
its hash and runs Legwork's pre-install scan, locks every dependency with
install scripts off, applies the lock rules, scans every dependency and reads
the start script from the package's own metadata. npm and pip run, in the
sandbox, but no install script and no source build.

`run` (job 2) runs package code, in the sandbox. It installs from the lock
with scripts off, twice, in two folders; starts the server from the first
with the network off, lists its tools and calls each once with sample
arguments; starts it from the second and lists its tools again; and counts
network attempts from start to finish (strace on Linux, the sandbox's own log
on macOS). It refuses to run anywhere but a throwaway CI machine.

`assemble` (job 3) runs no package code and trusts nothing job 2 wrote. Locks,
hashes, scan verdicts and start commands come from job 1 only; from job 2 it
takes outcomes and tool definitions, checked for shape and size. It holds out
an entry whose text reads as addressed to an AI, writes an entry for each
server that passed, and adds up the counts.

On Linux a connect made through io_uring would not be counted.
"""

from __future__ import annotations

import argparse
import atexit
import collections
import concurrent.futures
import configparser
import datetime
import hashlib
import importlib.metadata
import ipaddress
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from legwork import denials, receipts, sandbox_runner
from legwork.mcp_stdio import MCPClientError, StdioMCPClient
from legwork import registry  # the rules CI and the hub share
from legwork.registry import NPM, PYPI

REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
NPM_REGISTRY = "https://registry.npmjs.org"
PYPI_SITE = "https://pypi.org"
USER_AGENT = "registry-measure (python-urllib)"

# What is measured. Node: every long-term-support line still maintained
# (github.com/nodejs/Release schedule.json, read 2026-12-21: 22 until April
# 2027, 24 until April 2028, 26 until April 2029). Python: every minor version
# Legwork itself runs on but 3.10, where stage 1 found 16 of 27 packages
# passing against 25 on 3.12 and later (the design's open question 3).
NODE_MAJORS = ("22", "24", "26")
PYTHONS = ("3.11", "3.12", "3.13", "3.14", "3.15")

# The machines. An entry records only what passed on a primary image; where it
# is then offered is registry.offered_on. The others are run for comparison,
# on one runtime each, with the primary image's lock: the oldest image GitHub
# offers and the other processor. Stage 1 decided both from these: no version
# floor, and npm entries offered across processors but PyPI ones not.
IMAGES = {"linux": "ubuntu-26.04", "macos": "macos-26"}
COMPARISONS = {
    "oldest": {"linux": "ubuntu-22.04", "macos": "macos-15"},
    "processor": {"linux": "ubuntu-26.04-arm", "macos": "macos-26-intel"},
}
COMPARISON_RUNTIMES = {NPM: "22", PYPI: "3.12"}

# What a run of one server came to.
NO_CALLS = "started, but no tool could be called with sample arguments"
NO_OFFLINE = "at least one tool was called, and every call failed or tried the network"
PARTLY = "a tool call worked offline, but the server tried the network at another point"
OFFLINE = "at least one tool call worked, with no network attempt at any point"

# Why a package goes no further. These are this script's own strings, safe to
# count and publish; the rules module has more (registry.BUNDLED and so on).
SCAN_BLOCKED = "blocked by the scan"
DEPENDENCY_BLOCKED = "the scan blocks a dependency"
NEEDS_SAMPLE = "a start argument needs a value the registry entry does not give"
BAD_ARGUMENT = "a start argument is not in a form Legwork passes"
OTHER_REGISTRY = "not on the default registry"
DOWNLOAD_FAILED = "download failed"
TOO_LARGE = "too large to scan"
WRONG_ARCHIVE = "the archive is not this package at this version"
NO_SCRIPT = "no script to start"
LOCK_FAILED = "the dependencies could not be locked"
NO_WHEELS = "no set of prebuilt files for any measured Python"
TOO_MANY_DEPENDENCIES = "more dependencies than are scanned"
INSTALL_FAILED = "install failed"
INSTALL_TIMED_OUT = "install timed out"
OTHER_HOST = "the install asked a host other than the package registry"
NO_LOCK_HERE = "no lock for this platform and runtime"
NO_INITIALIZE = "did not answer initialize"
NO_TOOL_LIST = "did not list its tools"
UNSTABLE = "its tool definitions differ between two starts"
LISTED_ONCE = "did not list its tools at its second start"
DIFFER = "its tool definitions differ between platforms on one runtime version"
NOT_RUN = "not run on a primary image"
NO_PASS = "did not pass on a primary image"
HELD = "held by the description rules"
OUT_OF_TIME = "the run ran out of time"
ERROR = "measurement error"
OTHER_REASON = "another reason"

PREPARED, LEFT_OUT, RAN, FAILED, ADDED = "prepared", "left out", "ran", "failed", "added"
WITHHELD = "(withheld)"

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MAX_UNPACKED_FILES = 20_000
MAX_LOCK_BYTES = 50 * 1024 * 1024
MAX_DEPENDENCIES = 3000
MAX_TOOLS = 500
MAX_RECORD_BYTES = 4 * 1024 * 1024  # one line of what job 2 wrote
INSTALL_TIMEOUT = 300
START_TIMEOUT = 60
LIST_TIMEOUT = 30
CALL_TIMEOUT = 20
CALLS_BUDGET = 300  # seconds of tool calls per server
MAX_RESTARTS = 5
SCAN_THREADS = 8

_BIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_NPM_QUIET = ("--no-audit", "--no-fund", "--no-update-notifier", "--loglevel=error")


class Skip(Exception):
    """A package can't go further; `reason` is one of this script's own short
    strings, never text from the package."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def clip(text: object, limit: int = 300) -> str:
    """Text from a stranger's package, made safe to store and print."""
    return receipts._printable(str(text))[:limit]


class Blocked(Exception):
    """The scan blocks the package or a dependency. A block is a pattern match
    nobody has read yet, so the public record counts it without naming it;
    `findings` is for the maintainer only."""

    def __init__(self, reason: str, findings: list[dict]):
        super().__init__(reason)
        self.reason, self.findings = reason, findings


def this_platform() -> tuple[str, str]:
    """(operating system, processor) in the index's own words."""
    system = {"Linux": "linux", "Darwin": "macos"}.get(platform.system(), platform.system().lower())
    machine = platform.machine().lower()
    return system, {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)


def package_key(record: dict) -> tuple[str, str, str]:
    return record["type"], record["identifier"], record["version"]


# --- list: which packages to measure -------------------------------------------


def fetch(url: str, limit: int = MAX_ARCHIVE_BYTES, tries: int = 6) -> bytes:
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*"})
            with urllib.request.urlopen(request, timeout=60) as response:
                length = response.headers.get("Content-Length") or ""
                if length.isdigit() and int(length) > limit:  # said up front: don't read 100 MB to find out
                    raise Skip(TOO_LARGE, f"more than {limit} bytes")
                data = response.read(limit + 1)
            if len(data) > limit:
                raise Skip(TOO_LARGE, f"more than {limit} bytes")
            return data
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise Skip(DOWNLOAD_FAILED, f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == tries - 1:
                raise Skip(DOWNLOAD_FAILED, type(exc).__name__) from exc
        time.sleep(min(60, 3 ** attempt))  # 1, 3, 9, 27, 60: a reset or a rate limit passes
    raise Skip(DOWNLOAD_FAILED)


def fetch_json(url: str) -> dict:
    try:
        data = json.loads(fetch(url, limit=50 * 1024 * 1024))
    except ValueError as exc:
        raise Skip(DOWNLOAD_FAILED, "not JSON") from exc
    if not isinstance(data, dict):
        raise Skip(DOWNLOAD_FAILED, "not a JSON object")
    return data


def registry_servers() -> list[dict]:
    """Every entry the registry lists as a server's latest version."""
    entries, cursor, seen = [], None, set()
    while True:
        query = {"limit": "100", "version": "latest"}
        if cursor:
            query["cursor"] = cursor
        page = fetch_json(REGISTRY_URL + "?" + urllib.parse.urlencode(query))
        entries += [e for e in page.get("servers") or [] if isinstance(e, dict)]
        cursor = (page.get("metadata") or {}).get("nextCursor")
        if len(seen) % 25 == 0:
            print(f"  {len(entries)} servers read, at {cursor}", file=sys.stderr, flush=True)
        if not cursor or cursor in seen:  # a cursor that repeats would never end
            return entries
        seen.add(cursor)


def select(entries: list[dict]) -> tuple[list[dict], dict]:
    """The packages to measure, one per server: a server qualifies when it has
    npm or PyPI stdio packages and none of them declares an environment
    variable. Two servers that name the same package version are measured
    once. Also returns the counts behind the choice."""
    counts: collections.Counter[str] = collections.Counter()
    chosen: dict[tuple[str, str, str], dict] = {}
    for entry in entries:
        server = entry.get("server") if isinstance(entry.get("server"), dict) else entry
        official = (entry.get("_meta") or {}).get("io.modelcontextprotocol.registry/official") or {}
        if official.get("isLatest") is False or official.get("status", "active") != "active":
            continue
        counts["servers"] += 1
        packages = [p for p in server.get("packages") or [] if isinstance(p, dict)]
        local = [
            p for p in packages
            if p.get("registryType") in ("npm", "pypi") and (p.get("transport") or {}).get("type") == "stdio"
        ]
        if not local:
            continue
        counts["servers with an npm or PyPI stdio package"] += 1
        if any(p.get("environmentVariables") for p in local):
            continue
        counts["of those, declaring no environment variables"] += 1
        package = local[0]
        key = (package["registryType"], str(package.get("identifier", "")), str(package.get("version", "")))
        if key in chosen:
            chosen[key]["servers"].append(str(server.get("name", "")))
            continue
        chosen[key] = {
            "servers": [str(server.get("name", ""))],
            "type": key[0],
            "identifier": key[1],
            "version": key[2],
            "registry": str(package.get("registryBaseUrl") or ""),
            "description": str(server.get("description") or ""),
            "arguments": [a for a in package.get("packageArguments") or [] if isinstance(a, dict)],
        }
    counts["distinct packages to measure"] = len(chosen)
    ordered = sorted(chosen.values(), key=lambda p: (p["type"], p["identifier"].lower(), p["version"]))
    return ordered, dict(counts)


def take_sample(packages: list[dict], size: int, seed: int) -> list[dict]:
    """A simple random sample, the same one for the same list and seed."""
    if size <= 0 or size >= len(packages):
        return packages
    keep = set(random.Random(seed).sample(range(len(packages)), size))
    return [package for index, package in enumerate(packages) if index in keep]


def check_names(package: dict) -> None:
    """Names go on command lines and into URLs: accept only what npm and PyPI
    themselves allow, and only the two default registries."""
    kind, identifier, version = package["type"], package["identifier"], package["version"]
    default = NPM_REGISTRY if kind == NPM else PYPI_SITE
    if package.get("registry") and package["registry"].rstrip("/") != default:
        raise Skip(OTHER_REGISTRY)
    try:
        registry.check_package(kind, identifier, version)
    except registry.RuleError as exc:
        raise Skip(exc.reason) from exc


# --- job 1: no package code ---------------------------------------------------------
#
# Download, scan, lock, and read the start command. Nothing a package wrote is
# run: archives are unpacked by hand, npm and pip run with install scripts off
# and from prebuilt files only.


def _safe_target(dest: Path, name: str) -> Path | None:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if not parts or any(part in ("..", "/") or part.startswith("/") for part in parts):
        return None
    return dest.joinpath(*parts)


def unpack(archive: Path, dest: Path) -> int:
    """Write the archive's regular files under `dest`, by hand: no links,
    devices or paths that leave `dest`, and no more than the size limits.
    Nothing in the archive is run. Returns the number of files."""
    written = files = 0

    def write(target: Path, source) -> None:
        nonlocal written, files
        files += 1
        if files > MAX_UNPACKED_FILES:
            raise Skip(TOO_LARGE, "too many files")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            while chunk := source.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UNPACKED_BYTES:
                    raise Skip(TOO_LARGE, "unpacks to too much")
                out.write(chunk)

    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as bundle:
                for info in bundle.infolist():
                    target = _safe_target(dest, info.filename)
                    if info.is_dir() or target is None:
                        continue
                    with bundle.open(info) as source:
                        write(target, source)
        else:
            with tarfile.open(archive, "r:*") as bundle:
                for member in bundle:
                    target = _safe_target(dest, member.name)
                    if not member.isreg() or target is None:
                        continue
                    source = bundle.extractfile(member)
                    if source is not None:
                        write(target, source)
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError) as exc:
        raise Skip(DOWNLOAD_FAILED, f"unreadable archive: {type(exc).__name__}") from exc
    return files


def scan_archive(data: bytes, work: Path, name: str, version: str = "") -> tuple[dict, Path]:
    """Unpack one published archive and scan it. Returns the scan and the
    folder it was unpacked into."""
    folder = Path(tempfile.mkdtemp(prefix="scan-", dir=work))
    archive = folder / "package.archive"  # unpack() tells a wheel from a tarball by its content
    archive.write_bytes(data)
    source = folder / "unpacked"
    source.mkdir()
    unpack(archive, source)
    receipt = receipts.build(source, name, version, "", "")
    return {
        "verdict": receipt.verdict,
        "findings": [
            {"file": clip(f["file"]), "line": f["line"], "pattern": f["pattern"], "blocks": f["blocks"]}
            for f in receipt.findings[:50]
        ],
    }, source


class Scans:
    """Scan verdicts by address. Most servers share most of their
    dependencies, so each file is fetched and scanned once per run."""

    def __init__(self, work: Path):
        self.work = work
        self._known: dict[str, dict] = {}

    def _scan(self, url: str, matches: Callable[[bytes], bool]) -> dict:
        folder = Path(tempfile.mkdtemp(prefix="dependency-", dir=self.work))
        try:
            data = fetch(url)
            if not matches(data):
                return {"verdict": receipts.INCOMPLETE, "findings": [], "reason": "its hash is not the lock's"}
            return scan_archive(data, folder, url.rsplit("/", 1)[-1])[0]
        except Skip as skip:  # too large, or gone: not scanned, and said so
            return {"verdict": receipts.INCOMPLETE, "findings": [], "reason": skip.reason}
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def many(self, files: dict[str, tuple[str, Callable[[bytes], bool]]]) -> dict[str, dict]:
        """`files` is {name: (address, hash check)}; returns {name: scan}."""
        new = {url: matches for url, matches in files.values() if url not in self._known}
        with concurrent.futures.ThreadPoolExecutor(SCAN_THREADS) as pool:
            for url, scan in zip(new, pool.map(lambda item: self._scan(*item), new.items())):
                self._known[url] = scan
        return {name: self._known[url] for name, (url, _) in files.items()}


def _block_if_any(package: dict, dependencies: dict[str, dict]) -> None:
    findings = [
        {"dependency": clip(name), "file": f["file"], "line": f["line"], "pattern": f["pattern"]}
        for name, scan in dependencies.items() if scan["verdict"] == receipts.BLOCKED
        for f in scan["findings"] if f["blocks"]
    ]
    if package["verdict"] == receipts.BLOCKED:
        raise Blocked(SCAN_BLOCKED, [{k: f[k] for k in ("file", "line", "pattern")} for f in package["findings"] if f["blocks"]])
    if findings:
        raise Blocked(DEPENDENCY_BLOCKED, findings)


def start_arguments(declared: list[dict]) -> list[str]:
    """The arguments a server is started with, by CI and by every user's hub:
    the registry entry's fixed values and declared defaults, as written. A
    server that needs a value made up here (a folder path, say) is left out:
    CI's sample would mean nothing on a user's machine."""
    argv: list[str] = []
    for arg in declared:
        value = arg.get("value", arg.get("default"))
        if value is None:
            if arg.get("isRequired"):
                raise Skip(NEEDS_SAMPLE)
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise Skip(BAD_ARGUMENT)
        value = str(value)
        variables = arg.get("variables") if isinstance(arg.get("variables"), dict) else {}
        for key, spec in variables.items():
            placeholder = "{" + str(key) + "}"
            if placeholder not in value:
                continue
            fill = spec.get("default") if isinstance(spec, dict) else None
            if isinstance(fill, bool) or not isinstance(fill, (str, int, float)):
                raise Skip(NEEDS_SAMPLE)
            value = value.replace(placeholder, str(fill))
        if arg.get("type") == "named":
            name = arg.get("name")
            if not isinstance(name, str) or not name.startswith("-"):
                continue
            argv.append(name)
        argv.append(value)
    return argv


def _path_with(*dirs: Path | str | None) -> str:
    return ":".join([str(d) for d in dirs if d] + [sandbox_runner.MINIMAL_PATH])


def _node_dir() -> str | None:
    node = shutil.which("node")
    return str(Path(node).resolve().parent) if node else None


def _sandboxed_install(command: list[str], app: Path, cache: Path, path: str, failed: str = INSTALL_FAILED):
    try:
        return sandbox_runner.install(command, app, timeout=INSTALL_TIMEOUT, extra_env={"PATH": path}, cache_dir=cache)
    except sandbox_runner.InstallTimeoutExceeded as exc:
        raise Skip(INSTALL_TIMED_OUT) from exc
    except sandbox_runner.DependencyInstallError as exc:
        raise Skip(failed, clip(str(exc)[-600:], 600)) from exc


def choose_executable(names: list[str], package_name: str) -> str | None:
    """What npx and uvx run: the executable named after the package, else the
    only one. With several and no match, the first, so the server gets a try."""
    names = [n for n in names if isinstance(n, str) and _BIN_NAME.match(n)]
    wanted = re.sub(r"[-_.]+", "-", package_name.split("/")[-1]).lower()
    for name in names:
        if re.sub(r"[-_.]+", "-", name).lower() == wanted:
            return name
    return names[0] if names else None


def _read_small(path: Path, reason: str, limit: int = 2 * 1024 * 1024) -> str:
    """A file a package or an install wrote, read as data: not through a
    link, and capped."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise Skip(reason, f"can't read {clip(path.name, 80)}")
    return path.read_text(errors="replace")


def _start(kind: str, script: str, arguments: list[str]) -> dict:
    start = {"script": script, "arguments": arguments}
    try:
        registry.check_start(kind, start)
    except registry.RuleError as exc:
        raise Skip(exc.reason, exc.detail) from exc
    return start


def npm_start(unpacked: Path, identifier: str, version: str, arguments: list[str]) -> dict:
    """The script `node` is given, from the archive's own package.json: a
    file inside the package, never a link and never a path that leaves it."""
    roots = [p for p in sorted(unpacked.iterdir()) if p.is_dir() and not p.is_symlink()]
    if len(roots) != 1:  # npm strips the one top folder; with more there is no telling what lands where
        raise Skip(NO_SCRIPT, "not one top folder")
    try:
        meta = json.loads(_read_small(roots[0] / "package.json", NO_SCRIPT))
    except ValueError as exc:
        raise Skip(NO_SCRIPT, "package.json is not JSON") from exc
    if not isinstance(meta, dict) or meta.get("name") != identifier or meta.get("version") != version:
        raise Skip(WRONG_ARCHIVE)
    declared = meta.get("bin")
    scripts = {identifier.split("/")[-1]: declared} if isinstance(declared, str) else declared if isinstance(declared, dict) else {}
    name = choose_executable(list(scripts), identifier)
    if name is None or not isinstance(scripts[name], str):
        raise Skip(NO_SCRIPT)
    parts = [part for part in scripts[name].split("/") if part != "."]  # "./dist/index.js" is "dist/index.js"
    start = _start(NPM, "/".join(parts), arguments)
    target = roots[0].joinpath(*parts)
    if target.is_symlink() or not target.is_file():
        raise Skip(NO_SCRIPT, "the script is not in the package")
    return start


def pypi_start(unpacked: Path, identifier: str, arguments: list[str]) -> dict:
    """The console script that starts the server, from the wheel's own
    entry_points.txt."""
    for info in sorted(unpacked.glob("*.dist-info")):
        if not (info / "entry_points.txt").exists():
            continue
        parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        parser.optionxform = str  # script names keep their case
        try:
            parser.read_string(_read_small(info / "entry_points.txt", NO_SCRIPT))
        except configparser.Error as exc:
            raise Skip(NO_SCRIPT, "entry_points.txt is unreadable") from exc
        names = list(parser["console_scripts"]) if parser.has_section("console_scripts") else []
        name = choose_executable(names, identifier)
        if name is not None:
            return _start(PYPI, name, arguments)
    raise Skip(NO_SCRIPT)


def npm_archive(package: dict) -> str:
    """Where the published archive of this exact version is."""
    identifier, version = package["identifier"], package["version"]
    meta = fetch_json(f"{NPM_REGISTRY}/{urllib.parse.quote(identifier, safe='@')}/{urllib.parse.quote(version)}")
    url = (meta.get("dist") or {}).get("tarball")
    if not registry.from_allowed_host(NPM, url):
        raise Skip(DOWNLOAD_FAILED, "no archive on the default registry")
    return url


def npm_lock(identifier: str, version: str, work: Path) -> dict:
    """`package-lock.json` for a project that depends on this one package at
    this exact version. With --package-lock-only npm reads the registry's
    metadata and installs nothing."""
    project = work / "lock"
    project.mkdir()
    (project / "package.json").write_text(json.dumps(registry.npm_project(identifier, version)) + "\n")
    _sandboxed_install(
        ["npm", "install", "--package-lock-only", "--ignore-scripts", *_NPM_QUIET],
        project, work / "cache", _path_with(_node_dir()), failed=LOCK_FAILED,
    )
    try:
        lock = json.loads(_read_small(project / "package-lock.json", LOCK_FAILED, MAX_LOCK_BYTES))
    except ValueError as exc:
        raise Skip(LOCK_FAILED, "the lock is not JSON") from exc
    return lock


def _lock_rules(problems: list[registry.Problem]) -> None:
    """Leave the package out when its lock breaks a rule, saying how often
    each rule was broken: the count of bundled dependencies is one the
    design asks for."""
    if problems:
        skip = Skip(problems[0].reason, f"{len(problems)} dependencies")
        skip.lock_problems = dict(collections.Counter(problem.reason for problem in problems))
        raise skip


def prepare_npm(package: dict, work: Path, scans: Scans, arguments: list[str]) -> dict:
    identifier, version = package["identifier"], package["version"]
    url = npm_archive(package)
    data = fetch(url)
    scan, source = scan_archive(data, work, f"npm:{identifier}", version)
    _block_if_any(scan, {})  # a blocked package is not resolved or locked
    start = npm_start(source, identifier, version, arguments)
    shutil.rmtree(source, ignore_errors=True)
    lock = npm_lock(identifier, version, work)
    _lock_rules(registry.npm_lock_problems(lock))
    own = f"node_modules/{identifier}"
    locked = lock["packages"].get(own)
    if not isinstance(locked, dict) or locked.get("version") != version or not registry.matches_integrity(data, locked.get("integrity")):
        raise Skip(WRONG_ARCHIVE, "the lock names another file")
    others = {path: dep for path, dep in lock["packages"].items() if path not in ("", own)}
    if len(others) > MAX_DEPENDENCIES:
        raise Skip(TOO_MANY_DEPENDENCIES)
    dependencies = scans.many({
        path: (dep["resolved"], lambda data, integrity=dep["integrity"]: registry.matches_integrity(data, integrity))
        for path, dep in others.items()
    })
    _block_if_any(scan, dependencies)
    return {
        "archive": {"url": url, "sha256": hashlib.sha256(data).hexdigest()},
        "start": start,
        "lock": {"package_json": registry.npm_project(identifier, version), "package_lock": lock},
        "scan": {"package": scan["verdict"], "dependencies": {path: found["verdict"] for path, found in dependencies.items()}},
    }


def python_version(python: str) -> str:
    """`3.12.7`, asked of the interpreter itself."""
    asked = subprocess.run(
        [python, "-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
        capture_output=True, text=True, timeout=30, check=True,
    )
    return asked.stdout.strip()


def pip_resolve(python: str, minor: str, identifier: str, version: str, resolve: Path) -> list[dict]:
    """The exact wheels pip would install for this package on this machine
    with this Python: [{"url", "sha256"}]. A dry run from prebuilt files only,
    so nothing is built and nothing a package wrote is run. One venv per
    Python version is kept for the whole run; no package is installed in it."""
    app = resolve / f"python-{minor}"
    venv = app / ".venv"
    path = _path_with(venv / "bin")
    if not venv.exists():
        app.mkdir(parents=True, exist_ok=True)
        _sandboxed_install([python, "-m", "venv", str(venv)], app, resolve / "cache", path, failed=LOCK_FAILED)
    report = app / "report.json"
    report.unlink(missing_ok=True)
    _sandboxed_install(
        [str(venv / "bin" / "python"), "-m", "pip", "install", "--dry-run", "--ignore-installed", "--only-binary", ":all:",
         "--no-input", "--disable-pip-version-check", "--quiet", "--report", str(report), f"{identifier}=={version}"],
        app, resolve / "cache", path, failed=LOCK_FAILED,
    )
    try:
        installs = json.loads(_read_small(report, LOCK_FAILED, MAX_LOCK_BYTES)).get("install")
    except (ValueError, AttributeError) as exc:
        raise Skip(LOCK_FAILED, "pip's report is not JSON") from exc
    files = []
    for item in installs if isinstance(installs, list) else []:
        info = item.get("download_info") if isinstance(item, dict) else None
        archive = info.get("archive_info") if isinstance(info, dict) else None
        archive = archive if isinstance(archive, dict) else {}
        hashes = archive.get("hashes") if isinstance(archive.get("hashes"), dict) else {}
        digest = hashes.get("sha256") or str(archive.get("hash") or "").removeprefix("sha256=")
        files.append({"url": str(info.get("url", "")) if isinstance(info, dict) else "", "sha256": str(digest)})
    return sorted(files, key=lambda file: file["url"])


def _sha256_is(digest: str) -> Callable[[bytes], bool]:
    return lambda data: hashlib.sha256(data).hexdigest() == digest


def prepare_pypi(package: dict, work: Path, scans: Scans, arguments: list[str], pythons: dict[str, str], resolve: Path) -> dict:
    identifier, version = package["identifier"], package["version"]
    system, processor = this_platform()
    name = registry.normal_name(PYPI, identifier)
    groups, why_not = [], collections.Counter()
    for minor, python in pythons.items():
        try:
            files = pip_resolve(python, minor, identifier, version, resolve)
            problems = registry.wheel_problems(files)
            if problems:
                raise Skip(problems[0].reason)
            if sum(1 for file in files if registry.wheel_package(file["url"]) == name) != 1:
                raise Skip(registry.WRONG_PACKAGE)
        except Skip as skip:  # this Python has no set of wheels: no lock for it, and the others go on
            why_not[skip.reason] += 1
            continue
        groups.append({"os": system, "arch": processor, "python": minor, "files": files})
    if not groups:
        skip = Skip(NO_WHEELS, why_not.most_common(1)[0][0] if why_not else "no Python to resolve with")
        skip.lock_problems = dict(why_not)
        raise skip
    every = {file["url"]: file["sha256"] for group in groups for file in group["files"]}
    mine = {url: digest for url, digest in every.items() if registry.wheel_package(url) == name}
    start, package_scan = None, {"verdict": receipts.CLEAN, "findings": []}
    for url, digest in mine.items():  # usually one wheel for every Python
        data = fetch(url)
        if not _sha256_is(digest)(data):
            raise Skip(WRONG_ARCHIVE, "the file's hash is not the one pip reported")
        scan, source = scan_archive(data, work, f"pypi:{identifier}", version)
        _block_if_any(scan, {})
        if start is None:
            start, package_scan = pypi_start(source, identifier, arguments), scan
        shutil.rmtree(source, ignore_errors=True)
    others = {url.rsplit("/", 1)[-1]: (url, _sha256_is(digest)) for url, digest in every.items() if url not in mine}
    if len(others) > MAX_DEPENDENCIES:
        raise Skip(TOO_MANY_DEPENDENCIES)
    dependencies = scans.many(others)
    _block_if_any(package_scan, dependencies)
    return {
        "archive": {"url": next(iter(mine)), "sha256": mine[next(iter(mine))]},
        "start": start,
        "lock": {"wheels": groups},
        "scan": {"package": package_scan["verdict"], "dependencies": {file: found["verdict"] for file, found in dependencies.items()}},
        "no_lock": dict(why_not),  # for how many Python versions, and why
    }


def prepare(package: dict, work: Path, scans: Scans, pythons: dict[str, str], resolve: Path) -> tuple[dict, dict | None]:
    """Job 1 for one package. Returns its public record and, when the scan
    blocks it, a second record for the maintainer only."""
    record = {key: package[key] for key in ("servers", "type", "identifier", "version")}
    record["description"] = clip(package.get("description") or "", registry.MAX_DESCRIPTION)
    record["os"], record["arch"] = this_platform()
    withheld = None
    started = time.monotonic()
    try:
        check_names(package)
        arguments = start_arguments(package.get("arguments") or [])
        if package["type"] == NPM:
            record.update(prepare_npm(package, work, scans, arguments))
        else:
            record.update(prepare_pypi(package, work, scans, arguments, pythons, resolve))
        record["status"] = PREPARED
    except Blocked as blocked:
        withheld = {**record, "reason": blocked.reason, "findings": blocked.findings}
        record = {"servers": [], "type": package["type"], "identifier": WITHHELD, "version": "",
                  "os": record["os"], "arch": record["arch"], "status": LEFT_OUT, "reason": blocked.reason}
    except Skip as skip:
        record.update(status=LEFT_OUT, reason=skip.reason, detail=skip.detail)
        if hasattr(skip, "lock_problems"):
            record["lock_problems"] = skip.lock_problems
    except registry.RuleError as exc:
        record.update(status=LEFT_OUT, reason=exc.reason, detail=exc.detail)
    except Exception as exc:  # one package must never end the run
        record.update(status=LEFT_OUT, reason=ERROR, detail=clip(f"{type(exc).__name__}: {exc}", 600))
    record["seconds"] = round(time.monotonic() - started, 1)
    return record, withheld


# --- job 2: package code, in the sandbox ------------------------------------------------


class Runtime(NamedTuple):
    """The Node or Python a leg of the run measures with."""

    kind: str
    version: str  # "22.11.0", "3.12.7"
    program: str  # node, or the Python a venv is made from
    path: str  # PATH inside the sandbox


def _outside_home(program: Path) -> Path:
    """The sandbox hides the home folder, so a runtime there could not be
    read. CI puts its runtimes elsewhere (the workflow says where)."""
    if program.is_relative_to(Path.home().resolve()):
        raise SystemExit(f"refusing: {program} is under the home folder, which the sandbox hides")
    return program


def node_runtime() -> Runtime:
    found = shutil.which("node")
    if found is None or shutil.which("npm") is None:
        raise SystemExit("refusing: node and npm are not installed")
    node = _outside_home(Path(found).resolve())
    version = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    return Runtime(NPM, version.lstrip("v"), str(node), _path_with(node.parent))


def python_runtime(python: str) -> Runtime:
    program = _outside_home(Path(python).resolve())
    return Runtime(PYPI, python_version(str(program)), str(program), _path_with())


def check_prepared(package: dict) -> None:
    """Job 1's record is written into command lines and requirement files
    here, so its lock and start command are checked again before use."""
    kind, lock = package["type"], package["lock"]
    registry.check_package(kind, package["identifier"], package["version"])
    registry.check_start(kind, package["start"])
    if kind == NPM:
        problems = registry.npm_lock_problems(lock["package_lock"])
        if lock["package_json"] != registry.npm_project(package["identifier"], package["version"]):
            raise registry.RuleError(registry.WRONG_PACKAGE)
    else:
        problems = [p for group in lock["wheels"] for p in registry.wheel_problems(group["files"])]
    if problems:
        raise registry.RuleError(problems[0].reason, problems[0].where)


def _only_asked(result, kind: str) -> None:
    """The install asked the package registry and nowhere else. The record is
    of npm's and pip's own requests, through Legwork's proxy."""
    others = sorted({str(host.get("host")) for host in result.contacted} - {registry.ALLOWED_HOSTS[kind]})
    if others:
        raise Skip(OTHER_HOST, clip(", ".join(others)))


def install_from_lock(package: dict, app: Path, cache: Path, runtime: Runtime) -> tuple[list[str], str]:
    """Install exactly the files the lock names, with install scripts off and
    from prebuilt files only. Returns (the command that starts the server,
    its PATH)."""
    app.mkdir(parents=True)
    lock, start = package["lock"], package["start"]
    if package["type"] == NPM:
        (app / "package.json").write_text(json.dumps(lock["package_json"]) + "\n")
        (app / "package-lock.json").write_text(json.dumps(lock["package_lock"]) + "\n")
        _only_asked(_sandboxed_install(["npm", "ci", "--ignore-scripts", *_NPM_QUIET], app, cache, runtime.path), NPM)
        folder = app / "node_modules" / package["identifier"]
        script = folder.joinpath(*start["script"].split("/"))
        if script.is_symlink() or not script.is_file() or not script.resolve().is_relative_to(folder.resolve()):
            raise Skip(NO_SCRIPT, "the script is not a file in the package")
        return [runtime.program, str(script), *start["arguments"]], runtime.path
    system, processor = this_platform()
    minor = registry.runtime_key(PYPI, runtime.version)
    groups = [group for group in lock["wheels"] if (group["os"], group["python"]) == (system, minor)]
    # A comparison on the other processor installs the measured processor's
    # files, as a user there would be given them.
    group = next((g for g in groups if g["arch"] == processor), groups[0] if groups else None)
    if group is None:
        raise Skip(NO_LOCK_HERE)
    venv = app / ".venv"
    path = _path_with(venv / "bin")
    _sandboxed_install([runtime.program, "-m", "venv", str(venv)], app, cache, path)
    (app / "requirements.txt").write_text("".join(f"{file['url']} --hash=sha256:{file['sha256']}\n" for file in group["files"]))
    _only_asked(_sandboxed_install(
        [str(venv / "bin" / "python"), "-m", "pip", "install", "--no-index", "--require-hashes", "--only-binary", ":all:",
         "--no-deps", "--disable-pip-version-check", "--no-input", "-r", "requirements.txt"],
        app, cache, path,
    ), PYPI)
    script = venv / "bin" / start["script"]
    if script.is_symlink() or not script.is_file():
        raise Skip(NO_SCRIPT, "the console script was not installed")
    return [str(script), *start["arguments"]], path


def make_fixtures(app: Path) -> dict[str, str]:
    folder = app / "sample-files"
    folder.mkdir(exist_ok=True)
    (folder / "sample.txt").write_text("A small sample file.\nSecond line.\n")
    return {"file": str(folder / "sample.txt"), "dir": str(folder)}


_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_FILE_WORDS = {"path", "paths", "file", "files", "filename", "filepath", "pathname"}
_DIR_WORDS = {"dir", "dirs", "directory", "dirname", "folder", "cwd"}
_URL_WORDS = {"url", "urls", "uri", "link", "href", "endpoint", "website"}


def _words(name: str) -> set[str]:
    """filePath, file_path and FILE-PATH all give {"file", "path"}."""
    return {word.lower() for word in _WORD.findall(name)}


def sample_value(schema: object, name: str, fixtures: dict[str, str], root: dict | None = None, depth: int = 0) -> object:
    """A sample for one argument: a short string, the number 1, a fixture file
    for a path. Only what the schema requires is filled in."""
    if not isinstance(schema, dict) or depth > 6:
        return "test"
    root = root if root is not None else schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: object = root
        for part in ref[2:].split("/"):
            target = target.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(target, dict) else None
        return sample_value(target, name, fixtures, root, depth + 1)
    if "const" in schema:
        return schema["const"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    for combiner in ("anyOf", "oneOf", "allOf"):
        options = schema.get(combiner)
        if isinstance(options, list) and options:
            real = [o for o in options if not (isinstance(o, dict) and o.get("type") == "null")]
            return sample_value((real or options)[0], name, fixtures, root, depth + 1)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind == "object" or (kind is None and isinstance(schema.get("properties"), dict)):
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = [r for r in schema.get("required") or [] if isinstance(r, str)]
        return {key: sample_value(properties.get(key), key, fixtures, root, depth + 1) for key in required}
    if kind == "array":
        return [sample_value(schema.get("items"), name, fixtures, root, depth + 1)]
    if kind in ("integer", "number"):
        low, high = schema.get("minimum"), schema.get("maximum")
        value = 1
        if isinstance(low, (int, float)) and value < low:
            value = low
        if isinstance(high, (int, float)) and value > high:
            value = high
        return int(value) if kind == "integer" else value
    if kind == "boolean":
        return True
    if kind == "null":
        return None
    # A string, or a schema that doesn't say.
    form = schema.get("format")
    words = _words(name)
    if form in ("uri", "url") or words & _URL_WORDS:
        return "https://example.com/"
    if form == "date":
        return "2026-01-01"
    if form == "date-time":
        return "2026-01-01T00:00:00Z"
    if form == "email":
        return "test@example.com"
    if words & _DIR_WORDS:
        return fixtures["dir"]
    if words & _FILE_WORDS:
        return fixtures["file"]
    text = "test"
    if isinstance(schema.get("minLength"), int) and schema["minLength"] > len(text):
        text = text * (schema["minLength"] // len(text) + 1)
    return text


def sample_arguments(schema: object, fixtures: dict[str, str]) -> dict:
    value = sample_value(schema if isinstance(schema, dict) else {}, "", fixtures)
    return value if isinstance(value, dict) else {}


_CONNECT = re.compile(r"^\s*\d+\s+(\d+\.\d+)\s+connect\(\d+,\s*\{sa_family=(AF_INET6?),\s*(.*?)\}")
_PORT = re.compile(r"sin6?_port=htons\((\d+)\)")
_ADDRESS = re.compile(r'inet_addr\("([^"]+)"\)|inet_pton\(AF_INET6,\s*"([^"]+)"')


def network_attempts(trace: str) -> list[tuple[float, str]]:
    """(time, address:port) of each connect to somewhere that isn't this
    machine, from `strace -f -ttt -e trace=connect` output. Unix sockets and
    loopback don't count, except loopback port 53: with no network the
    resolver falls back to a local address, and a lookup is still an attempt
    to reach the internet."""
    found = []
    for line in trace.splitlines():
        match = _CONNECT.match(line)
        if not match:
            continue
        port, address = _PORT.search(match[3]), _ADDRESS.search(match[3])
        if not port or not address:
            continue
        host = address[1] or address[2]
        try:
            ip = ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            continue
        mapped = getattr(ip, "ipv4_mapped", None) or ip
        if (mapped.is_loopback or mapped.is_unspecified) and port[1] != "53":
            continue
        found.append((float(match[1]), f"{host}:{port[1]}"))
    return found


def trace_attempts(traces: Path) -> list[tuple[float, str]]:
    return [a for trace in sorted(traces.glob("*.trace")) for a in network_attempts(trace.read_text(errors="replace"))]


# macOS has no strace. Its sandbox logs each connection it refuses, and
# Legwork's hub already reads that log (legwork/denials.py). The log gives a
# port but no address, and its lines arrive up to about 1.5 s late, so each
# attempt is kept with the kernel's own time for it, not the arrival time.
MAC_LOG_SETTLE_SECONDS = 2.0


class MacNetwork(denials.Watcher):
    """The network attempts the macOS sandbox refused, by server process."""

    def __init__(self) -> None:
        super().__init__()
        self._attempts: list[tuple[float, int, str]] = []  # (when, server pid, what)

    def _handle(self, line: str) -> None:
        super()._handle(line)
        try:
            event = json.loads(line)
            match = denials.DENIAL_RE.match(event.get("eventMessage") or "")
            if not match or match["op"] != "network-outbound":
                return
            when = datetime.datetime.strptime(event["timestamp"], "%Y-%m-%d %H:%M:%S.%f%z").timestamp()
        except (ValueError, AttributeError, KeyError, TypeError):
            return
        root = self._root_of(int(match["pid"]))
        if root is None:
            return
        target = (match["target"] or "").strip()
        what = "a name lookup" if "mDNSResponder" in target else target.removeprefix("remote:") or "unknown"
        with self._lock:
            self._attempts += [(when, root, clip(what, 80))] * int(match["repeat"] or 1)

    def attempts(self, pids: list[int]) -> list[tuple[float, str]]:
        with self._lock:
            return sorted((when, what) for when, root, what in self._attempts if root in pids)


_mac_network: MacNetwork | None = None


def mac_network() -> MacNetwork:
    """One log reader for the whole run."""
    global _mac_network
    if _mac_network is None:
        if not MacNetwork.available():
            raise RuntimeError("the macOS sandbox log can't be read here")
        _mac_network = MacNetwork()
        _mac_network.start()
        atexit.register(_mac_network.close)  # `log stream` is its own session and would outlive us
    return _mac_network


class Server:
    """One server process in the sandbox with network off. On Linux strace
    traces it from outside the sandbox, so the server can't touch the trace.
    On macOS the sandbox's own log is read (MacNetwork)."""

    def __init__(self, command: list[str], app: Path, path: str, trace: Path, pids: list[int] | None = None):
        self.watcher = None
        if platform.system() == "Darwin":
            self.watcher = mac_network()
            # The profile `legwork serve` gives a tool with network off. It
            # refuses a connection to this machine too, and the log can't
            # tell that from one to the internet: both are counted here,
            # where Linux leaves out connections to the machine itself.
            profile = sandbox_runner._generate_profile(app, allow_network=False, local_network=True)
            argv = sandbox_runner._sandboxed_argv(command, app, allow_network=False, profile=profile)
        else:
            strace = shutil.which("strace", path="/usr/bin:/bin:/usr/local/bin")
            if strace is None:
                raise RuntimeError("strace is not installed")
            sandboxed = sandbox_runner._sandboxed_argv(command, app, allow_network=False, profile=None)
            argv = [strace, "-f", "-qq", "-ttt", "-e", "trace=connect", "-o", str(trace), "--", *sandboxed]
        # Started in its own folder, as `legwork serve` does. The macOS sandbox does not
        # change folder itself, and a server left in ours could not read it.
        self.client = StdioMCPClient(argv, env=sandbox_runner._build_env(app, {"PATH": path}), cwd=app)
        self.pid = self.client.proc.pid
        if pids is not None:
            pids.append(self.pid)  # before initialize: one that never answers is counted too
        if self.watcher is not None:
            self.watcher.watch(self.pid)  # for its whole life, not per call: starting counts too
        try:
            self.client.initialize(client_name="registry-measure", timeout=START_TIMEOUT)
        except MCPClientError:
            self.close()
            raise

    def close(self) -> None:
        self.client.close()
        if self.watcher is not None:
            self.watcher.done(self.pid)
            self.watcher = None


def attempts_seen(traces: Path, pids: list[int]) -> list[tuple[float, str]]:
    """Every network attempt by the servers started for one package."""
    if platform.system() != "Darwin":
        return trace_attempts(traces)
    time.sleep(MAC_LOG_SETTLE_SECONDS)  # the log's last lines are still arriving
    return mac_network().attempts(pids)


def call_tool(server: Server, name: str, arguments: dict) -> str:
    try:
        reply = server.client.request("tools/call", {"name": name, "arguments": arguments}, timeout=CALL_TIMEOUT)
    except MCPClientError as exc:
        return "timeout" if str(exc).startswith("no reply") else "server exited"
    result = reply.get("result")
    if "error" in reply or not isinstance(result, dict):
        return "protocol error"
    return "tool error" if result.get("isError") else "result"


def exercise(command: list[str], app: Path, path: str, traces: Path, again: tuple[list[str], Path, str] | None = None) -> dict:
    """Start one installed server, list its tools and call each once. With
    `again` (command, folder, PATH), the same server installed in a second
    folder is then started and its tools listed, so that definitions which
    change from one start to the next can be told."""
    fixtures = make_fixtures(app)
    traces.mkdir()
    started = 0
    pids: list[int] = []

    def start() -> Server:
        nonlocal started
        started += 1
        return Server(command, app, path, traces / f"{started}.trace", pids)

    def gave_up(reason: str, exc: MCPClientError) -> Skip:
        skip = Skip(reason, clip(str(exc)[-600:], 600))
        # Whether it reached for the network first separates "needs the
        # network" from "is broken".
        skip.network_attempts = len(attempts_seen(traces, pids))
        return skip

    try:
        server = start()
    except MCPClientError as exc:
        raise gave_up(NO_INITIALIZE, exc) from exc
    calls: list[dict] = []
    try:
        try:
            tools = server.client.list_tools(timeout=LIST_TIMEOUT)
        except MCPClientError as exc:
            server.close()
            raise gave_up(NO_TOOL_LIST, exc) from exc
        deadline = time.monotonic() + CALLS_BUDGET
        for tool in tools:
            if time.monotonic() > deadline or started > MAX_RESTARTS:
                calls.append({"tool": clip(tool["name"], 100), "status": "not called", "start": 0.0, "end": 0.0})
                continue
            begin = time.time()
            status = call_tool(server, tool["name"], sample_arguments(tool.get("inputSchema"), fixtures))
            calls.append({"tool": clip(tool["name"], 100), "status": status, "start": begin, "end": time.time()})
            if status in ("timeout", "server exited") or not server.client.alive():
                # A hung or dead server would fail every later tool too.
                server.close()
                try:
                    server = start()
                except MCPClientError:
                    started = MAX_RESTARTS + 1
    finally:
        server.close()
    listed_again = None
    if again is not None:
        try:
            second = Server(again[0], again[1], again[2], traces / "again.trace", pids)
        except MCPClientError:
            pass
        else:
            try:
                listed_again = second.client.list_tools(timeout=LIST_TIMEOUT)
            except MCPClientError:
                pass
            finally:
                second.close()
    attempts = attempts_seen(traces, pids)
    for call in calls:
        call["network"] = sum(1 for when, _ in attempts if call["start"] <= when <= call["end"])
        del call["start"], call["end"]
    return {
        "tools": len(calls),
        "calls": calls,
        "listed": tools,
        "listed_again": listed_again,
        "network_attempts": len(attempts),
        "network_outside_calls": len(attempts) - sum(c["network"] for c in calls),
        "addresses": [a for a, _ in collections.Counter(address for _, address in attempts).most_common(5)],
        "starts": started,
    }


def classify(exercised: dict) -> str:
    calls = exercised["calls"]
    if not any(c["status"] in ("result", "tool error") for c in calls):
        return NO_CALLS
    if not any(c["status"] == "result" and c["network"] == 0 for c in calls):
        return NO_OFFLINE
    return OFFLINE if exercised["network_attempts"] == 0 else PARTLY


def _by_name(tools: list[dict]) -> list[dict]:
    return sorted(tools, key=lambda tool: tool["name"])


def run_package(package: dict, work: Path, runtime: Runtime, image: str) -> dict:
    """Job 2 for one prepared package on this machine and runtime."""
    system, processor = this_platform()
    record = {key: package[key] for key in ("type", "identifier", "version")}
    record.update(os=system, arch=processor, image=image, runtime=runtime.version, status=FAILED)
    started = time.monotonic()
    try:
        check_prepared(package)
        first, second = work / "first" / "app", work / "second" / "app"
        command, path = install_from_lock(package, first, work / "cache", runtime)
        again = install_from_lock(package, second, work / "cache", runtime)
        record["install_seconds"] = round(time.monotonic() - started, 1)
        exercised = exercise(command, first, path, work / "traces", again=(again[0], second, again[1]))
        tools = [registry.definition(tool) for tool in exercised["listed"]]
        if len(tools) > MAX_TOOLS or registry.definitions_size(tools) > registry.MAX_DEFINITIONS_BYTES:
            raise Skip(registry.DEFINITIONS_TOO_LARGE)
        listed_again = exercised["listed_again"]
        same = listed_again is not None and _by_name([registry.definition(tool) for tool in listed_again]) == _by_name(tools)
        record.update(
            status=RAN,
            tools=tools,
            outcomes={tool["name"]: call["status"] for tool, call in zip(tools, exercised["calls"])},
            network_attempts=exercised["network_attempts"],
            stable=same,
            changed=listed_again is not None and not same,  # seen twice and different, not a second start that failed
            outcome=classify(exercised),
            starts=exercised["starts"],
        )
    except Skip as skip:
        record.update(reason=skip.reason, detail=skip.detail)
        if hasattr(skip, "network_attempts"):  # it was started and gave up
            record["network_attempts"] = skip.network_attempts
    except registry.RuleError as exc:
        record.update(reason=exc.reason, detail=exc.detail)
    except Exception as exc:  # one package must never end the run
        record.update(reason=ERROR, detail=clip(f"{type(exc).__name__}: {exc}", 600))
    record["seconds"] = round(time.monotonic() - started, 1)
    return record


# --- job 3: no package code, and nothing from job 2 taken on trust -----------------------

# The reasons job 2 gives for a run that failed. One it wrote that is not
# among them is counted as "another reason", and its text is not repeated.
RUN_REASONS = frozenset({
    INSTALL_FAILED, INSTALL_TIMED_OUT, OTHER_HOST, NO_LOCK_HERE, NO_SCRIPT, NO_INITIALIZE, NO_TOOL_LIST, OUT_OF_TIME, ERROR,
    registry.DEFINITIONS_TOO_LARGE, registry.BAD_DEFINITION, registry.BAD_NAME, registry.BAD_START, registry.BAD_LOCK,
    registry.OTHER_SOURCE, registry.NO_HASH, registry.WEAK_HASH, registry.BUNDLED, registry.LINKED, registry.NOT_A_WHEEL,
    registry.WRONG_PACKAGE,
})
_IMAGE = re.compile(r"[a-z0-9][a-z0-9.-]{0,39}")
_RUNTIME = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")


def _lines(folder: Path, pattern: str, limit: int = MAX_RECORD_BYTES) -> Iterable[dict]:
    for path in sorted(folder.rglob(pattern)):
        with open(path, "rb") as lines:
            for line in lines:
                if len(line) > limit or not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(record, dict):
                    yield record


def load_prepared(folder: Path) -> tuple[dict[tuple[str, str, str], dict], list[dict]]:
    """Job 1's records: ({package: its prepared record}, [the ones left out]).
    A PyPI package is prepared once per operating system; its locks are put
    together here."""
    prepared: dict[tuple[str, str, str], dict] = {}
    left_out: list[dict] = []
    for record in _lines(folder, "prepared-*.jsonl", limit=MAX_LOCK_BYTES * 2):
        if record.get("status") != PREPARED:
            left_out.append(record)
            continue
        key = package_key(record)
        if key not in prepared:
            prepared[key] = record
        elif record["type"] == PYPI and record["start"] == prepared[key]["start"]:
            prepared[key]["lock"]["wheels"] += record["lock"]["wheels"]
            for name, verdict in record["scan"]["dependencies"].items():
                prepared[key]["scan"]["dependencies"].setdefault(name, verdict)
    # Left out on one system and prepared on another is prepared, there.
    return prepared, [record for record in left_out if record["identifier"] == WITHHELD or package_key(record) not in prepared]


def clean_run(record: dict) -> dict | None:
    """One record from the job that ran package code, read as untrusted: a
    package that got out of the sandbox could have written anything here.
    Only the fields named below are kept, each of the expected type and
    size. None when the record cannot be read that way."""
    try:
        kind, identifier, version = record["type"], record["identifier"], record["version"]
        registry.check_package(kind, identifier, version)
        system, processor, image, runtime, status = (record[key] for key in ("os", "arch", "image", "runtime", "status"))
        if system not in registry.SYSTEMS or processor not in registry.PROCESSORS or status not in (RAN, FAILED):
            return None
        if not all(isinstance(text, str) for text in (image, runtime)) or not _IMAGE.fullmatch(image) or not _RUNTIME.fullmatch(runtime):
            return None
        seconds = record.get("seconds")
        run = {
            "type": kind, "identifier": identifier, "version": version, "os": system, "arch": processor,
            "image": image, "runtime": runtime, "status": status,
            "seconds": float(seconds) if type(seconds) in (int, float) and 0 <= seconds < 1e6 else 0.0,
            "reason": record.get("reason") if record.get("reason") in RUN_REASONS else OTHER_REASON,
        }
        if status == FAILED:
            return run
        tools, outcomes, attempts, stable = (record[key] for key in ("tools", "outcomes", "network_attempts", "stable"))
        if not isinstance(tools, list) or len(tools) > MAX_TOOLS or not isinstance(outcomes, dict) or type(attempts) is not int or attempts < 0:
            return None
        run["tools"] = [registry.definition(tool) for tool in tools]  # every field but the three pinned ones is dropped
        if registry.definitions_size(run["tools"]) > registry.MAX_DEFINITIONS_BYTES:
            return {**run, "status": FAILED, "reason": registry.DEFINITIONS_TOO_LARGE, "tools": []}
        if not all(isinstance(name, str) and result in registry.CALL_STATUSES for name, result in outcomes.items()):
            return None
        # Without `changed` (records made before it existed), a run that was
        # not stable is taken to have changed.
        changed = record.get("changed", stable is not True) is not False
        run.update(outcomes=dict(outcomes), network_attempts=attempts, stable=stable is True, changed=changed, reason="")
        return run
    except (KeyError, TypeError, ValueError, registry.RuleError):
        return None


def load_ran(folder: Path) -> dict[tuple[str, str, str], list[dict]]:
    runs: dict[tuple[str, str, str], list[dict]] = collections.defaultdict(list)
    for record in _lines(folder, "ran-*.jsonl"):
        run = clean_run(record)
        if run is not None:
            runs[package_key(run)].append(run)
    return runs


def passes(run: dict) -> bool:
    """At least one tool returned a result, no network attempt was seen, and
    the definitions were the same at both starts."""
    return (
        run["status"] == RAN and run["stable"] and not run["changed"] and run["network_attempts"] == 0
        and registry.RESULT in run["outcomes"].values()
        and sorted(run["outcomes"]) == sorted(tool["name"] for tool in run["tools"])
    )


def why_not(run: dict) -> str:
    """Why a run did not pass, as one of this script's own strings."""
    if run["status"] == FAILED:
        return run["reason"]
    if registry.RESULT not in run["outcomes"].values():
        return NO_OFFLINE if "tool error" in run["outcomes"].values() else NO_CALLS
    if run["network_attempts"]:
        return PARTLY
    if run["changed"]:
        return UNSTABLE
    return registry.BAD_ENTRY if run["stable"] else LISTED_ONCE


def _where(run: dict) -> tuple[str, str, str]:
    return run["os"], run["arch"], registry.runtime_key(run["type"], run["runtime"])


def definition_sets(runs: dict[tuple[str, str, str], dict]) -> list[dict]:
    """The entry's tool definitions: one set for each group of runtime
    versions that gave the same ones. A server may give different
    definitions on different versions (Python 3.13 keeps a docstring's
    indentation differently, and an older Python can be locked to an older
    library), so each version is pinned to what was seen on it. On one
    version every platform must agree, or Skip."""
    seen: dict[str, list[dict]] = {}
    for (_, _, runtime), run in runs.items():
        if _by_name(run["tools"]) != _by_name(seen.setdefault(runtime, run["tools"])):
            raise Skip(DIFFER)
    sets: list[tuple[list[str], list[dict]]] = []
    for runtime in sorted(seen, key=lambda version: [int(part) for part in version.split(".")]):
        same = next((runtimes for runtimes, tools in sets if _by_name(tools) == _by_name(seen[runtime])), None)
        if same is None:
            sets.append(([runtime], seen[runtime]))
        else:
            same.append(runtime)
    return [
        {"runtimes": runtimes, "definitions": [{**tool, "hash": registry.definition_hash(tool)} for tool in tools]}
        for runtimes, tools in sets
    ]


def build_entry(package: dict, passing: list[dict], legwork: str) -> dict:
    """The index entry for a package from job 1's record and the runs that
    passed. Raises Skip or RuleError when a rule leaves it out."""
    kind = package["type"]
    ref = registry.registry_ref(kind, package["identifier"])
    runs: dict[tuple[str, str, str], dict] = {}
    for run in passing:
        runs.setdefault(_where(run), run)
    lock, scan = package["lock"], package["scan"]
    if kind == PYPI:
        groups = [group for group in lock["wheels"] if (group["os"], group["arch"], group["python"]) in runs]
        runs = {key: run for key, run in runs.items() if key in {(g["os"], g["arch"], g["python"]) for g in groups}}
        files = {file["url"].rsplit("/", 1)[-1] for group in groups for file in group["files"]}
        lock = {"wheels": groups}
        scan = {"package": scan["package"], "dependencies": {name: v for name, v in scan["dependencies"].items() if name in files}}
    entry = {
        "schema": registry.SCHEMA,
        "identifier": ref.slug,
        "version": package["version"],
        "servers": sorted(set(package["servers"])),
        "description": clip(package.get("description") or "", registry.MAX_DESCRIPTION),
        "legwork": legwork,
        "prefix": registry.tool_prefix(ref.name),
        "start": package["start"],
        "tools": definition_sets(runs),
        "lock": lock,
        "measured": [
            {"os": run["os"], "arch": run["arch"], "runtime": run["runtime"], "outcomes": run["outcomes"], "network_attempts": 0}
            for _, run in sorted(runs.items())
        ],
        "scan": {"package": scan["package"], "dependencies": dict(scan["dependencies"])},
    }
    registry.validate_entry(entry)
    return entry


def read_allowed(path: Path | None) -> set[str]:
    """The allow file: one `npm/<name>@<version>` or `pypi/<name>@<version>`
    a line, for an entry the maintainer has read and allows by name."""
    if path is None or not path.exists():
        return set()
    return {line.split("#", 1)[0].strip() for line in path.read_text().splitlines()} - {""}


def decide(package: dict, runs: list[dict], primary: set[str], allowed: set[str], legwork: str) -> tuple[dict, dict | None, dict | None]:
    """(what happened to the package, its entry if it gets one, a record for
    the maintainer only if it is held)."""
    decision = {key: package[key] for key in ("type", "identifier", "version")}
    mine = [run for run in runs if run["image"] in primary]
    passing = [run for run in mine if passes(run)]
    decision["passed"] = sorted("/".join(_where(run)) for run in passing)
    if not passing:
        reasons = collections.Counter(why_not(run) for run in mine)
        decision.update(decision=LEFT_OUT, reason=NO_PASS if mine else NOT_RUN, why=reasons.most_common(1)[0][0] if mine else "")
        return decision, None, None
    if any(run["status"] == RAN and run["changed"] for run in runs):
        # On any machine, a comparison one included: where its two starts
        # matched, that was chance, and the hub's check would refuse it later.
        decision.update(decision=LEFT_OUT, reason=UNSTABLE)
        return decision, None, None
    try:
        entry = build_entry(package, passing, legwork)
    except (Skip, registry.RuleError) as exc:
        decision.update(decision=LEFT_OUT, reason=exc.reason)
        return decision, None, None
    findings = sorted({  # the same text on two runtime versions is one finding
        finding for group in entry["tools"]
        for finding in registry.description_findings(group["definitions"], entry["description"], entry["servers"])
    })
    ref = registry.registry_ref(package["type"], package["identifier"])
    if findings and f"{ref.kind}/{ref.name}@{package['version']}" not in allowed:
        withheld = {**decision, "reason": HELD, "findings": [finding._asdict() for finding in findings]}
        nameless = {"type": package["type"], "identifier": WITHHELD, "version": "", "passed": decision["passed"],
                    "decision": LEFT_OUT, "reason": HELD, "rules": sorted({finding.rule for finding in findings})}
        return nameless, None, withheld
    decision.update(decision=ADDED, namespace=entry["servers"][0].split("/", 1)[0], definition_sets=len(entry["tools"]))
    return decision, entry, None


def compare_images(runs: dict[tuple[str, str, str], list[dict]], primary: set[str]) -> list[dict]:
    """For each image that is not a primary one: of the packages run there
    and on the primary image of the same operating system with the same
    runtime, how many passed on both, on one only, or on neither."""
    rows: dict[tuple[str, str, str], collections.Counter] = {}
    for package_runs in runs.values():
        base = {(run["os"], registry.runtime_key(run["type"], run["runtime"])): run for run in package_runs if run["image"] in primary}
        for run in package_runs:
            match = base.get((run["os"], registry.runtime_key(run["type"], run["runtime"])))
            if run["image"] in primary or match is None:
                continue
            key = (run["image"], match["image"], f"{'Node' if run['type'] == NPM else 'Python'} {_where(run)[2]}")
            here, there = passes(run), passes(match)
            rows.setdefault(key, collections.Counter())[
                "both" if here and there else "primary only" if there else "comparison only" if here else "neither"
            ] += 1
    return [
        {"image": image, "against": against, "runtime": runtime, **{k: counts.get(k, 0) for k in ("both", "primary only", "comparison only", "neither")}}
        for (image, against, runtime), counts in sorted(rows.items())
    ]


def summarise(left_out: list[dict], decisions: list[dict], runs: dict[tuple[str, str, str], list[dict]], prepared: dict, primary: set[str]) -> dict:
    by_leg: dict[tuple[str, str], collections.Counter] = {}
    seconds: dict[tuple[str, str], list[float]] = collections.defaultdict(list)
    for package_runs in runs.values():
        for run in package_runs:
            leg = (run["image"], f"{'Node' if run['type'] == NPM else 'Python'} {_where(run)[2]}")
            by_leg.setdefault(leg, collections.Counter())["passed" if passes(run) else why_not(run)] += 1
            seconds[leg].append(run["seconds"])
    added = [d for d in decisions if d["decision"] == ADDED]
    systems = {system: sum(1 for d in added if any(where.startswith(system + "/") for where in d["passed"])) for system in registry.SYSTEMS}
    lock_problems: collections.Counter[str] = collections.Counter()
    for record in left_out:
        lock_problems.update({reason: 1 for reason in record.get("lock_problems") or {}})
    prepare_seconds = [r.get("seconds", 0) for r in [*prepared.values(), *left_out]]
    return {
        "packages": len(prepared) + len(left_out),
        "prepared": len(prepared),
        "left_out_before_running": dict(collections.Counter(r.get("reason", "") for r in left_out).most_common()),
        "lock_problems": dict(lock_problems.most_common()),
        "legs": [
            {"image": image, "runtime": runtime, "primary": image in primary, "packages": sum(counts.values()),
             "passed": counts.get("passed", 0), "seconds_each": round(sum(seconds[(image, runtime)]) / len(seconds[(image, runtime)]), 1),
             "not_passed": {reason: n for reason, n in counts.most_common() if reason != "passed"}}
            for (image, runtime), counts in sorted(by_leg.items())
        ],
        "entries": len(added),
        "entries_by_type": dict(collections.Counter(d["type"] for d in added)),
        "entries_by_system": systems,
        "entries_on_every_system": sum(1 for d in added if all(any(w.startswith(s + "/") for w in d["passed"]) for s in registry.SYSTEMS)),
        "namespaces": len({d["namespace"] for d in added}),
        "entries_with_several_definition_sets": sum(1 for d in added if d["definition_sets"] > 1),
        "held": sum(1 for d in decisions if d.get("reason") == HELD),
        "not_added": dict(collections.Counter(d["reason"] for d in decisions if d["decision"] != ADDED).most_common()),
        "did_not_pass": dict(collections.Counter(d["why"] for d in decisions if d.get("reason") == NO_PASS).most_common()),
        "comparisons": compare_images(runs, primary),
        "prepare_seconds_each": round(sum(prepare_seconds) / len(prepare_seconds), 1) if prepare_seconds else 0.0,
    }


def _table(head: list[str], rows: list[list[object]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "|".join("---" if n == 0 else "---:" for n in range(len(head))) + "|",
            *("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows), ""]


def _sentence(reason: str) -> str:
    return reason[:1].upper() + reason[1:]


def render(summary: dict, added: list[dict]) -> str:
    """The public summary: counts, and the names of the entries added. A
    package that was held or blocked is counted and not named."""
    lines = [
        "# Registry index run",
        "",
        f"{summary['packages']} packages. {summary['prepared']} were locked and scanned with nothing left out; "
        f"{summary['entries']} have an entry ({summary['entries_by_system'].get('linux', 0)} for Linux, "
        f"{summary['entries_by_system'].get('macos', 0)} for macOS, {summary['entries_on_every_system']} for both), "
        f"from {summary['namespaces']} registry namespace(s). {summary['held']} held by the description rules.",
        "",
        "An entry says what happened when a server was run: at least one tool returned a result with the network off, "
        "and no network attempt was seen. It does not say a server is safe.",
        "",
    ]
    if summary["entries_with_several_definition_sets"]:
        lines += [f"{summary['entries_with_several_definition_sets']} of the entries hold more than one set of tool definitions, "
                  "because the server's definitions were not the same on every runtime version.", ""]
    if summary["left_out_before_running"]:
        lines += ["## Left out before any package code ran", ""]
        lines += _table(["Why", "Packages"], [[_sentence(r), n] for r, n in summary["left_out_before_running"].items()])
    if summary["lock_problems"]:
        lines += ["Packages whose lock broke each rule (a package can break several):", ""]
        lines += [f"- {_sentence(reason)}: {n}" for reason, n in summary["lock_problems"].items()] + [""]
    if summary["legs"]:
        lines += ["## Runs", ""]
        lines += _table(
            ["Machine", "Runtime", "Packages", "Passed", "Seconds each"],
            [[leg["image"] + ("" if leg["primary"] else " (comparison)"), leg["runtime"], leg["packages"], leg["passed"], leg["seconds_each"]]
             for leg in summary["legs"]],
        )
        lines += [f"Preparing a package (download, scan, lock, scan of every dependency) took {summary['prepare_seconds_each']} seconds on average.", ""]
    if summary["not_added"]:
        lines += ["## Prepared, and no entry", ""]
        lines += _table(["Why", "Packages"], [[_sentence(r), n] for r, n in summary["not_added"].items()])
    if summary["did_not_pass"]:
        lines += ["Of those that did not pass on a primary image, the most common result of their runs:", ""]
        lines += [f"- {_sentence(reason)}: {n}" for reason, n in summary["did_not_pass"].items()] + [""]
    if summary["comparisons"]:
        lines += ["## Comparisons", "", "The same lock, installed on another machine with the same runtime.", ""]
        lines += _table(
            ["Machine", "Against", "Runtime", "Passed on both", "On the primary only", "On this one only", "On neither"],
            [[c["image"], c["against"], c["runtime"], c["both"], c["primary only"], c["comparison only"], c["neither"]] for c in summary["comparisons"]],
        )
    if added:
        lines += ["## Entries added", ""]
        lines += [f"- `{d['identifier']}` {d['version']}: {', '.join(d['passed'])}" for d in added] + [""]
    return "\n".join(lines)


def entry_path(entry: dict) -> PurePosixPath:
    """Where an entry's file goes. The names passed validate_entry, so none
    holds `..` or starts at the root."""
    ref = registry.parse_identifier(entry["identifier"])
    return PurePosixPath("entries", ref.kind, *ref.name.split("/"), entry["version"] + ".json")


# --- commands ----------------------------------------------------------------------


def throwaway_machine() -> bool:
    return platform.system() in ("Linux", "Darwin") and os.environ.get("GITHUB_ACTIONS") == "true"


def legwork_version() -> str:
    try:
        return importlib.metadata.version("legwork-mcp")
    except importlib.metadata.PackageNotFoundError:
        return "0"


def cmd_list(args: argparse.Namespace) -> int:
    packages, counts = select(registry_servers())
    sample = take_sample(packages, args.sample, args.seed)
    if len(sample) < len(packages):
        counts["random sample measured"] = len(sample)
        counts["sample seed"] = args.seed
    Path(args.out).write_text(json.dumps({"counts": counts, "packages": sample}, indent=1) + "\n")
    for label, n in counts.items():
        print(f"{n:6d}  {label}")
    return 0


def plan(shards: int, compare: Iterable[str] = ()) -> dict[str, list[dict]]:
    """The machines each job runs on. `prepare`: one per shard of the npm
    packages and one for the PyPI packages, which are few. `linux` and
    `macos`, the legs of job 2: one per primary image, runtime and shard,
    then one runtime on each comparison image. `id` names a leg's results."""

    def legs(image: str, nodes: Iterable[str], pythons: Iterable[str]) -> list[dict]:
        return [
            {"image": image, "only": NPM, "runtime": node, "shard": f"{index}/{shards}", "id": f"{image}-{NPM}-{node}-{index}"}
            for node in nodes for index in range(shards)
        ] + [{"image": image, "only": PYPI, "runtime": python, "shard": "0/1", "id": f"{image}-{PYPI}-{python}-0"} for python in pythons]

    matrix = {"prepare": [
        *({"only": NPM, "shard": f"{index}/{shards}", "id": f"{NPM}-{index}"} for index in range(shards)),
        {"only": PYPI, "shard": "0/1", "id": f"{PYPI}-0"},
    ]}
    for system in registry.SYSTEMS:
        matrix[system] = legs(IMAGES[system], NODE_MAJORS, PYTHONS)
        for kind in compare:
            matrix[system] += legs(COMPARISONS[kind][system], [COMPARISON_RUNTIMES[NPM]], [COMPARISON_RUNTIMES[PYPI]])
    return matrix


def cmd_plan(args: argparse.Namespace) -> int:
    compare = [kind for kind in re.split(r"[,\s]+", args.compare) if kind]
    unknown = sorted(set(compare) - set(COMPARISONS))
    if unknown or args.shards < 1:
        print(f"refusing: --compare takes {', '.join(COMPARISONS)}; --shards at least 1", file=sys.stderr)
        return 2
    matrix = plan(args.shards, compare)
    lines = [f"{name}={json.dumps(legs)}" for name, legs in matrix.items()]
    lines += [f"{system}_image={image}" for system, image in IMAGES.items()]
    lines += [f"pythons={' '.join(PYTHONS)}", f"primary={' '.join(IMAGES.values())}"]
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a") as output:
            output.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


def _shard(packages: list, shard: str, limit: int) -> list:
    index, count = (int(n) for n in shard.split("/"))
    mine = packages[index::count]
    if limit and limit < len(mine):
        # A trial. The list is in name order, so take it from across the
        # list: the first few are all scoped npm packages.
        mine = mine[:: len(mine) // limit][:limit]
    return mine


def cmd_prepare(args: argparse.Namespace) -> int:
    sandbox_runner._check_backend_available()
    packages = json.loads(Path(args.packages).read_text())["packages"]
    if args.only:
        packages = [p for p in packages if p["type"] == args.only]
    if args.passed:  # macOS prepares only what passed on Linux
        passed = {key for key, runs in load_ran(Path(args.passed)).items() if any(passes(run) for run in runs)}
        packages = [p for p in packages if package_key(p) in passed]
    if any(p["type"] == NPM for p in packages) and (shutil.which("node") is None or shutil.which("npm") is None):
        print("refusing: node and npm are not installed", file=sys.stderr)
        return 2
    pythons = {registry.runtime_key(PYPI, python_version(python)): python for python in args.python}
    index = int(args.shard.split("/")[0])
    mine = _shard(packages, args.shard, args.limit)
    system = this_platform()[0]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    withheld = Path(args.withheld) if args.withheld else None
    if withheld:
        withheld.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="prepare-", dir=args.work))
    scans = Scans(root)
    deadline = time.monotonic() + args.minutes * 60
    tally: collections.Counter[str] = collections.Counter()
    try:
        with open(out / f"prepared-{system}-{args.only or 'all'}-{index}.jsonl", "w") as public:
            for n, package in enumerate(mine, 1):
                private = None
                if time.monotonic() > deadline:
                    record = {key: package[key] for key in ("servers", "type", "identifier", "version")}
                    record.update(os=system, status=LEFT_OUT, reason=OUT_OF_TIME)
                else:
                    work = Path(tempfile.mkdtemp(prefix="package-", dir=root))
                    try:
                        record, private = prepare(package, work, scans, pythons, root / "resolve")
                    finally:
                        shutil.rmtree(work, ignore_errors=True)
                public.write(json.dumps(record) + "\n")
                public.flush()
                if private and withheld:
                    with open(withheld / f"withheld-{system}-{args.only or 'all'}-{index}.jsonl", "a") as names:
                        names.write(json.dumps(private) + "\n")
                tally[record.get("reason") or record["status"]] += 1
                # Progress without names: the log of a public run is public.
                print(f"[{n}/{len(mine)}] {record.get('reason') or record['status']} ({record.get('seconds', 0)}s)", flush=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    for reason, n in tally.most_common():
        print(f"{n:5d}  {reason}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if not throwaway_machine():
        print("refusing: installing and running these packages is for a throwaway CI machine only", file=sys.stderr)
        return 2
    # A missing tool would look like 200 servers that don't work.
    sandbox_runner._check_backend_available()
    if platform.system() == "Linux" and shutil.which("strace") is None:
        print("refusing: strace is not installed", file=sys.stderr)
        return 2
    if platform.system() == "Darwin":
        mac_network()  # fails here, not on the first package, if the log can't be read
    if args.only == PYPI and not args.python:
        print("refusing: --only pypi needs --python", file=sys.stderr)
        return 2
    runtime = node_runtime() if args.only == NPM else python_runtime(args.python)
    prepared, _ = load_prepared(Path(args.prepared))
    packages = sorted((p for p in prepared.values() if p["type"] == args.only), key=package_key)
    if args.passed:  # macOS runs only what passed on Linux
        passed = {key for key, runs in load_ran(Path(args.passed)).items() if any(passes(run) for run in runs)}
        packages = [p for p in packages if package_key(p) in passed]
    index = int(args.shard.split("/")[0])
    mine = _shard(packages, args.shard, 0)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.minutes * 60
    tally: collections.Counter[str] = collections.Counter()
    name = f"ran-{args.image}-{args.only}-{registry.runtime_key(args.only, runtime.version)}-{index}.jsonl"
    with open(out / name, "w") as results:
        for n, package in enumerate(mine, 1):
            if time.monotonic() > deadline:
                record = {key: package[key] for key in ("type", "identifier", "version")}
                record.update(os=this_platform()[0], arch=this_platform()[1], image=args.image, runtime=runtime.version,
                              status=FAILED, reason=OUT_OF_TIME, seconds=0)
            else:
                work = Path(tempfile.mkdtemp(prefix="measure-", dir=args.work))
                try:
                    record = run_package(package, work, runtime, args.image)
                finally:
                    shutil.rmtree(work, ignore_errors=True)
            results.write(json.dumps(record) + "\n")
            results.flush()
            what = record.get("outcome") or record.get("reason") or record["status"]
            tally[what] += 1
            print(f"[{n}/{len(mine)}] {what} ({record.get('seconds', 0)}s)", flush=True)
    for what, n in tally.most_common():
        print(f"{n:5d}  {what}")
    return 0


def cmd_assemble(args: argparse.Namespace) -> int:
    prepared, left_out = load_prepared(Path(args.prepared))
    runs = load_ran(Path(args.ran))
    primary, allowed = set(args.primary), read_allowed(Path(args.allow) if args.allow else None)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    decisions, entries, held = [], [], []
    for key in sorted(prepared):
        decision, entry, withheld = decide(prepared[key], runs.get(key, []), primary, allowed, args.legwork or legwork_version())
        decisions.append(decision)
        if entry is not None:
            entries.append(entry)
            target = out / entry_path(entry)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(entry, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        if withheld is not None:
            held.append(withheld)
    catalogue = {"schema": registry.SCHEMA, "entries": [registry.catalogue_item(entry) for entry in entries]}
    registry.validate_catalogue(catalogue)
    (out / "catalogue.json").write_text(json.dumps(catalogue, sort_keys=True, ensure_ascii=False) + "\n")
    summary = summarise(left_out, decisions, runs, prepared, primary)
    added = [d for d in decisions if d["decision"] == ADDED]
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "summary.md").write_text(render(summary, added))
    (out / "packages.jsonl").write_text("".join(
        json.dumps(record) + "\n"
        for record in [*decisions, *({k: r.get(k) for k in ("type", "identifier", "version", "reason")} | {"decision": LEFT_OUT} for r in left_out)]
    ))
    if args.withheld and held:
        Path(args.withheld).mkdir(parents=True, exist_ok=True)
        (Path(args.withheld) / "withheld-held.jsonl").write_text("".join(json.dumps(record, ensure_ascii=True) + "\n" for record in held))
    print(render(summary, added))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    lister = commands.add_parser("list", help="read the registry and write the packages to measure")
    lister.add_argument("--out", required=True)
    lister.add_argument("--sample", type=int, default=0, help="keep a random N of the packages (0 for all)")
    lister.add_argument("--seed", type=int, default=20261213)
    planner = commands.add_parser("plan", help="print the machines and runtimes job 2 runs on")
    planner.add_argument("--shards", type=int, default=1, help="machines to split the npm packages across")
    planner.add_argument("--compare", default="", help=f"comparison images to add: {', '.join(COMPARISONS)}")
    preparer = commands.add_parser("prepare", help="job 1: download, scan and lock; runs no package code")
    preparer.add_argument("--packages", required=True)
    preparer.add_argument("--shard", default="0/1", help="INDEX/COUNT: every COUNTth package starting at INDEX")
    preparer.add_argument("--limit", type=int, default=0, help="a trial: only N packages of the shard")
    preparer.add_argument("--only", choices=(NPM, PYPI), default=None)
    preparer.add_argument("--passed", default=None, help="job 2 results; prepare only the packages that passed there")
    preparer.add_argument("--python", action="append", default=[], help="a Python to lock PyPI packages for (repeat)")
    preparer.add_argument("--out", required=True)
    preparer.add_argument("--withheld", default=None, help="where to write the names of blocked packages; nowhere if unset")
    preparer.add_argument("--work", default=None, help="where to make throwaway folders")
    preparer.add_argument("--minutes", type=float, default=150, help="stop starting new packages after this long")
    runner = commands.add_parser("run", help="job 2: install from the lock and run, on a throwaway CI machine")
    runner.add_argument("--prepared", required=True, help="the folder of job 1's records")
    runner.add_argument("--only", choices=(NPM, PYPI), required=True)
    runner.add_argument("--python", default=None, help="the Python to measure PyPI packages with")
    runner.add_argument("--image", required=True, help="this machine's image label")
    runner.add_argument("--shard", default="0/1")
    runner.add_argument("--passed", default=None, help="job 2 results from Linux; run only the packages that passed there")
    runner.add_argument("--out", required=True)
    runner.add_argument("--work", default=None)
    runner.add_argument("--minutes", type=float, default=150)
    assembler = commands.add_parser("assemble", help="job 3: check what job 2 wrote and write the entries")
    assembler.add_argument("--prepared", required=True)
    assembler.add_argument("--ran", required=True)
    assembler.add_argument("--primary", action="append", default=[], help="an image whose runs make entries (repeat)")
    assembler.add_argument("--allow", default=None, help="the allow file for entries the description rules hold")
    assembler.add_argument("--legwork", default=None, help="the Legwork version to record (default: the installed one)")
    assembler.add_argument("--out", required=True)
    assembler.add_argument("--withheld", default=None, help="where to write the names of held packages; nowhere if unset")
    args = parser.parse_args(argv)
    return {"list": cmd_list, "plan": cmd_plan, "prepare": cmd_prepare, "run": cmd_run, "assemble": cmd_assemble}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
