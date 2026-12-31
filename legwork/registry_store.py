"""Files and network for servers from the MCP registry: the index they are
read from, the removal list, and where they are installed.

The rules (names, locks, entries, definitions) are in registry.py, which
touches neither. This module fetches what they are applied to and runs the
installs. The pipeline that builds the index installs through
install_from_lock too, so what CI ran and what a user gets are put in place
by the same commands.

Layout under LEGWORK_HOME (default ~/.legwork):

    registry/
        index/<commit>/catalogue.json.gz   the catalogue at the pinned commit
        removed-<address>.txt              the last removal list read
        installs/<package>/
            current.json                   which build is in use
            removed.json                   why there is none: it was removed from the index
            builds/<UTC timestamp>/
                install.json               its version, runtime and the hosts it asked
                entry.json                 the index entry it was built from
                app/                       the only folder the server can write
        records/<package>.jsonl            what installs contacted and what was blocked

A new version is installed into its own folder, and becomes the current one
only when the caller says every check has passed (stage, then commit). Until
then, and if anything fails, the version in use is not touched.

Design: docs/designs/legwork-registry-installs.md.
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from legwork import netlog, receipts, registry, sandbox_runner
from legwork.local_store import legwork_home
from legwork.registry import NPM, PYPI, RegistryRef, Removal, RuleError


class StoreError(Exception):
    """Something could not be fetched, installed or started. `reason` is one
    of this module's own short strings, never text from a package; `detail`
    may quote one, cleaned and clipped. `contacted` is what an install had
    asked for when it failed."""

    def __init__(self, reason: str, detail: str = "", contacted: tuple[dict, ...] = ()):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail, self.contacted = reason, detail, contacted


DOWNLOAD_FAILED = "download failed"
TOO_LARGE = "too large to scan"
INSTALL_FAILED = "install failed"
INSTALL_TIMED_OUT = "install timed out"
OTHER_HOST = "the install asked a host other than the package registry"
NO_LOCK_HERE = "no lock for this platform and runtime"
NO_SCRIPT = "no script to start"
SCAN_BLOCKED = "blocked by the scan"

NOT_CONFIGURED = "this version of Legwork has no registry index"
INDEX_UNREACHABLE = "the registry index could not be loaded"
INDEX_BROKEN = "the registry index has a file Legwork can't use"
NOT_IN_INDEX = "not in Legwork's registry index"
REMOVED = "removed from Legwork's registry index"
WRONG_FILE = "the downloaded file is not the one in the index"
NOT_MEASURED = "not measured on this machine"
NO_NODE = "Node.js was not found"
NO_NPM = "npm was not found"
NODE_FAILED = "Node.js did not start"
NODE_HIDDEN = "Node.js is in a folder Legwork won't open to a sandboxed server"
NO_PYTHON = "no Python that registry servers are measured on"
NOT_INSTALLED = "not installed"
INCOMPLETE = "the install is incomplete"

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MAX_UNPACKED_FILES = 20_000
MAX_CATALOGUE_BYTES = 5 * 1024 * 1024  # compressed: the design's budget
MAX_CATALOGUE_TEXT = 100 * 1024 * 1024
MAX_ENTRY_BYTES = 10 * 1024 * 1024  # the largest in stage 1 is 0.3 MB
MAX_REMOVALS_BYTES = 1024 * 1024
INSTALL_TIMEOUT = 300

CATALOGUE_FILE = "catalogue.json.gz"
REMOVED_FILE = "removed.txt"


def clip(text: object, limit: int = 300) -> str:
    """Text from a stranger's package, made safe to store and print."""
    return receipts._printable(str(text))[:limit]


def this_platform() -> tuple[str, str]:
    """(operating system, processor) in the index's own words."""
    system = {"Linux": "linux", "Darwin": "macos"}.get(platform.system(), platform.system().lower())
    machine = platform.machine().lower()
    return system, {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)


# --- downloads -----------------------------------------------------------------------


def fetch(url: str, limit: int = MAX_ARCHIVE_BYTES, tries: int = 2, timeout: float = 60, agent: str = "legwork") -> bytes:
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": agent, "Accept": "application/json, */*"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                length = response.headers.get("Content-Length") or ""
                if length.isdigit() and int(length) > limit:  # said up front: don't read 100 MB to find out
                    raise StoreError(TOO_LARGE, f"more than {limit} bytes")
                data = response.read(limit + 1)
            if len(data) > limit:
                raise StoreError(TOO_LARGE, f"more than {limit} bytes")
            return data
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise StoreError(DOWNLOAD_FAILED, f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == tries - 1:
                raise StoreError(DOWNLOAD_FAILED, type(exc).__name__) from exc
        time.sleep(min(60, 3 ** attempt))  # 1, 3, 9, 27, 60: a reset or a rate limit passes
    raise StoreError(DOWNLOAD_FAILED)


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
            raise StoreError(TOO_LARGE, "too many files")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            while chunk := source.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UNPACKED_BYTES:
                    raise StoreError(TOO_LARGE, "unpacks to too much")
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
        raise StoreError(DOWNLOAD_FAILED, f"unreadable archive: {type(exc).__name__}") from exc
    return files


def scan_archive(data: bytes, work: Path, name: str, version: str = "") -> tuple[receipts.Receipt, Path]:
    """Unpack one published archive and run the pre-install scan on it.
    Returns the scan and the folder it was unpacked into."""
    folder = Path(tempfile.mkdtemp(prefix="scan-", dir=work))
    archive = folder / "package.archive"  # unpack() tells a wheel from a tarball by its content
    archive.write_bytes(data)
    source = folder / "unpacked"
    source.mkdir()
    unpack(archive, source)
    return receipts.build(source, name, version, "", ""), source


# --- the Node or Python a server runs on ----------------------------------------------


class Runtime(NamedTuple):
    kind: str
    version: str  # "22.11.0", "3.12.7" or "3.12"
    program: str  # node, or the Python a venv is made from
    path: str  # PATH inside the sandbox
    read_only: tuple[Path, ...] = ()  # folders under $HOME the sandbox may read, to run it

    @property
    def key(self) -> str:
        return registry.runtime_key(self.kind, self.version)


def path_with(*dirs: Path | str | None) -> str:
    return ":".join([str(d) for d in dirs if d] + [sandbox_runner.MINIMAL_PATH])


_NODE_MAJORS_TEXT = f"{', '.join(registry.NODE_MAJORS[:-1])} or {registry.NODE_MAJORS[-1]}"
_ADD_NODE = (
    f"install Node {_NODE_MAJORS_TEXT}, or add the folder that holds `node` to PATH in your AI client's "
    "configuration for Legwork (its PATH can differ from your terminal's)"
)
_NODE_VERSION = re.compile(r"v?(\d{1,3}\.\d{1,3}\.\d{1,3})")


def find_node(program: str = "") -> Runtime:
    """The user's own Node: `program` if it is there, else the PATH's. A version manager can put a small launcher on the
    PATH, so the `node` found there is asked where the real program is. When
    that is under the home folder, which the sandbox hides, the sandbox is
    given read-only access to that installation's folder and nothing else."""
    found = program if program and os.access(program, os.X_OK) else shutil.which("node")
    if found is None:
        raise StoreError(NO_NODE, _ADD_NODE)
    # Asked outside the sandbox: it is the user's own program. From /, so no
    # project's .nvmrc picks the version; without keys it has no use for.
    env = {k: v for k, v in os.environ.items() if k not in ("NODE_OPTIONS", "LEGWORK_LLM_API_KEY", "GITHUB_TOKEN")}
    try:
        asked = subprocess.run(
            [found, "-p", "JSON.stringify([process.execPath, process.version])"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, cwd="/", env=env, check=True,
        )
        program, version = json.loads(asked.stdout.strip().splitlines()[-1])
        node, match = Path(program).resolve(strict=True), _NODE_VERSION.match(version)
        if match is None:
            raise ValueError(version)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, IndexError) as exc:
        last = str(getattr(exc, "stderr", "") or "").strip().splitlines()[-1:]
        raise StoreError(NODE_FAILED, clip(f"{found}: {last[0] if last else type(exc).__name__}")) from exc
    return node_at(node, match[1])


def node_at(node: Path, version: str) -> Runtime:
    """The Node whose program is `node`, a real path. Starts nothing."""
    read_only: tuple[Path, ...] = ()
    if any(node.is_relative_to(d) for d in {Path.home().resolve(), *sandbox_runner._hidden_dirs()}):
        root = node.parent.parent
        # <root>/bin/node beside <root>/lib/node_modules/npm is a Node
        # installation; anything else is some other folder with a node in it.
        if node.parent.name != "bin" or not (root / "lib" / "node_modules" / "npm").is_dir():
            raise StoreError(NODE_HIDDEN, f"{node} is not in a folder of its own; {_ADD_NODE}")
        try:
            read_only = sandbox_runner.check_read_grants([str(root)])
        except sandbox_runner.SandboxGrantError as exc:
            raise StoreError(NODE_HIDDEN, f"{root}; {_ADD_NODE}") from exc
    path = path_with(node.parent)
    if shutil.which("npm", path=path) is None:
        raise StoreError(NO_NPM, f"Node {version} is at {node}, without npm; install npm".replace("  ", " "))
    return Runtime(NPM, version, str(node), path, read_only)


def find_python() -> Runtime:
    """The first Python, in the order Legwork tries them for other tools, of
    a version that registry servers are measured on."""
    from legwork import retry_loop

    for program, version in retry_loop.usable_pythons():
        minor = ".".join(map(str, version))
        if minor in registry.PYTHONS:
            return Runtime(PYPI, minor, program, path_with())
    raise StoreError(NO_PYTHON, f"install Python {registry.PYTHONS[0]} to {registry.PYTHONS[-1]}, or run Legwork with `uvx legwork-mcp`")


class Machine:
    """What this computer can run: its system, processor, Node and Python.
    Each answer is kept for a minute, so a search does not start Node once
    per result, and a Node installed meanwhile is found."""

    KEEP_SECONDS = 60

    def __init__(self) -> None:
        self.system, self.processor = this_platform()
        self._known: dict[str, tuple[float, Runtime | StoreError]] = {}
        self._lock = threading.Lock()

    def runtime(self, kind: str) -> Runtime:
        with self._lock:
            when, answer = self._known.get(kind, (0.0, None))
            if answer is None or time.monotonic() - when > self.KEEP_SECONDS:
                try:
                    answer = find_node() if kind == NPM else find_python()
                except StoreError as exc:
                    answer = exc
                self._known[kind] = (time.monotonic(), answer)
        if isinstance(answer, StoreError):
            raise StoreError(answer.reason, answer.detail)
        return answer

    def results(self, item: dict) -> int:
        """How many of a catalogue item's tools returned a result in testing
        on a machine like this one. 0 when it is not offered here."""
        try:
            runtime = self.runtime(registry.parse_identifier(item["identifier"]).kind)
        except StoreError:
            return 0
        return registry.offered_on(item, self.system, self.processor, runtime.key)

    def need(self, item: dict) -> Runtime:
        """The runtime to install or start this entry with, or why not."""
        ref = registry.parse_identifier(item["identifier"])
        runtime = self.runtime(ref.kind)
        if registry.offered_on(item, self.system, self.processor, runtime.key):
            return runtime
        language = "Node" if ref.kind == NPM else "Python"
        here = sorted(
            {run["runtime"] for run in item["measured"] if registry.offered_on(item, self.system, self.processor, run["runtime"])},
            key=lambda key: [int(part) for part in key.split(".")],
        )
        if here:
            raise StoreError(NOT_MEASURED, f"{ref.slug} works with {language} {', '.join(here)} here, and this machine has {language} {runtime.key}")
        raise StoreError(NOT_MEASURED, f"{ref.slug} did not pass Legwork's test on {self.system} {self.processor}")


# --- the index -------------------------------------------------------------------------

# The index is its own public repo. A release names one commit of it, and
# reads only that commit; the removal list alone is read from its main branch.
INDEX_REPO = "kumarganduri/legwork-index"
INDEX_COMMIT = ""  # set by a release (T12). Empty: registry servers are off.
INDEX_URL_ENV = "LEGWORK_INDEX_URL"  # another index: an https base, a folder, or "off"
_RAW = "https://raw.githubusercontent.com"


def _read(base: str, relpath: str, limit: int, tries: int = 2) -> bytes:
    if base.startswith(("https://", "http://")):
        return fetch(f"{base.rstrip('/')}/{urllib.parse.quote(relpath, safe='/@')}", limit=limit, tries=tries, timeout=15)
    path = Path(base).expanduser() / relpath
    try:
        with open(path, "rb") as file:
            data = file.read(limit + 1)
    except OSError as exc:
        raise StoreError(DOWNLOAD_FAILED, f"{path.name}: {type(exc).__name__}") from exc
    if len(data) > limit:
        raise StoreError(TOO_LARGE, path.name)
    return data


def _write_whole(path: Path, data: bytes) -> None:
    """Another Legwork reading `path` sees the old file or the new one, never
    half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _write_json(path: Path, value: object) -> None:
    _write_whole(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


def pack_catalogue(entries: list[dict]) -> bytes:
    """The catalogue file for these entries: what CI writes and _catalogue
    reads. The same entries give the same bytes on one machine."""
    items = sorted((registry.catalogue_item(entry) for entry in entries), key=lambda item: item["identifier"])
    catalogue = {"schema": registry.SCHEMA, "entries": items}
    registry.validate_catalogue(catalogue)
    data = gzip.compress(json.dumps(catalogue, sort_keys=True, ensure_ascii=False).encode(), mtime=0)
    if len(data) > MAX_CATALOGUE_BYTES:
        raise StoreError(TOO_LARGE, f"{CATALOGUE_FILE} is {len(data)} bytes")
    return data


def _catalogue(data: bytes) -> list[dict]:
    """The catalogue's entries, from its compressed file. Unpacked to a limit:
    a small file can unpack to more than there is memory for."""
    unpacker = zlib.decompressobj(wbits=31)
    try:
        text = unpacker.decompress(data, MAX_CATALOGUE_TEXT)
        if not unpacker.eof:
            raise StoreError(INDEX_BROKEN, f"{CATALOGUE_FILE} is cut short or too large")
        return registry.validate_catalogue(json.loads(text))
    except (zlib.error, ValueError, RecursionError) as exc:
        raise StoreError(INDEX_BROKEN, f"{CATALOGUE_FILE}: {type(exc).__name__}") from exc
    except RuleError as exc:
        raise StoreError(INDEX_BROKEN, f"{CATALOGUE_FILE}: {exc}") from exc


class Index:
    """The registry index a release names, read at one commit."""

    RETRY_SECONDS = 60  # after a failure: offline, a search must not wait for it each time

    def __init__(self, base: str, commit: str = "", live: str = ""):
        self.base = base
        self.commit = commit  # "" for an index that can change, which is not kept on disk
        self.removals = Removals(functools.partial(_read, live or base, REMOVED_FILE, MAX_REMOVALS_BYTES, 1), of=live or base)
        self._items: dict[str, dict] | None = None
        self._failed: tuple[float, StoreError] | None = None
        self._lock = threading.Lock()

    def _load(self) -> list[dict]:
        kept = legwork_home() / "registry" / "index" / self.commit / CATALOGUE_FILE if self.commit else None
        if kept is not None and kept.is_file():
            try:
                return _catalogue(_read(str(kept.parent), kept.name, MAX_CATALOGUE_BYTES))
            except StoreError:
                pass  # damaged on disk: read it again
        try:
            data = _read(self.base, CATALOGUE_FILE, MAX_CATALOGUE_BYTES)
        except StoreError as exc:
            raise StoreError(INDEX_UNREACHABLE, exc.detail or exc.reason) from exc
        items = _catalogue(data)
        if kept is not None:
            try:
                _write_whole(kept, data)
            except OSError:
                pass  # a full disk costs a download next time, not the search
        return items

    def catalogue(self) -> list[dict]:
        """Every entry's summary. Read once, then kept in memory."""
        with self._lock:
            if self._items is None:
                if self._failed is not None and time.monotonic() - self._failed[0] < self.RETRY_SECONDS:
                    raise StoreError(self._failed[1].reason, self._failed[1].detail)
                try:
                    self._items = {item["identifier"]: item for item in self._load()}
                except StoreError as exc:
                    self._failed = (time.monotonic(), exc)
                    raise
            return list(self._items.values())

    def item(self, ref: RegistryRef) -> dict:
        self.catalogue()
        found = self._items.get(ref.slug)
        if found is None:
            raise StoreError(NOT_IN_INDEX, ref.slug)
        return found

    def entry(self, ref: RegistryRef) -> dict:
        """The whole entry, checked: it is what the install is made from."""
        item = self.item(ref)
        relpath = registry.entry_path(ref, item["version"])
        try:
            data = _read(self.base, relpath, MAX_ENTRY_BYTES)
        except StoreError as exc:
            raise StoreError(INDEX_UNREACHABLE, f"{relpath}: {exc.detail or exc.reason}") from exc
        entry = _entry(data, relpath)
        if registry.catalogue_item(entry) != item:
            raise StoreError(INDEX_BROKEN, f"{relpath} is not what the catalogue says")
        return entry


def _entry(data: bytes, where: str) -> dict:
    try:
        entry = json.loads(data)
        registry.validate_entry(entry)
    except (ValueError, RecursionError) as exc:
        raise StoreError(INDEX_BROKEN, f"{where}: {type(exc).__name__}") from exc
    except RuleError as exc:
        raise StoreError(INDEX_BROKEN, f"{where}: {exc}") from exc
    return entry


def read_entry(path: Path) -> dict:
    """An entry file, checked as the hub checks one it fetched."""
    return _entry(_read(str(path.parent), path.name, MAX_ENTRY_BYTES), path.name)


def open_index() -> Index | None:
    """The index this Legwork reads, or None when registry servers are off."""
    other = os.environ.get(INDEX_URL_ENV, "").strip()
    if other.lower() == "off":
        return None
    if other:
        return Index(other)
    if not INDEX_COMMIT:
        return None
    return Index(f"{_RAW}/{INDEX_REPO}/{INDEX_COMMIT}", INDEX_COMMIT, live=f"{_RAW}/{INDEX_REPO}/main")


class Removals:
    """The removal list. `of` answers from the copy at hand and never waits:
    a tool call must not hang on the network. When that copy is older than
    ten minutes it is fetched again behind the caller's back. `refresh` is
    for a search or an install, which may wait. When the list can't be
    reached the last copy counts: these servers are meant to work offline."""

    REFRESH_SECONDS = 600
    RETRY_SECONDS = 60  # after a failure

    def __init__(self, read: Callable[[], bytes], of: str):
        self._read = read
        # A copy per address: another index's list must not stand in for this one's.
        self._kept_name = f"removed-{hashlib.sha256(of.encode()).hexdigest()[:8]}.txt"
        self._removals: dict[str, list[Removal]] | None = None
        self._next = 0.0  # when the next fetch is due; at once in a new process
        self._lock = threading.Lock()  # held to look at the two above, never while fetching
        self._fetching = threading.Lock()

    def _kept(self) -> Path:
        return legwork_home() / "registry" / self._kept_name

    def _use(self, data: bytes) -> None:
        removals, unread = registry.parse_removals(data.decode("utf-8", errors="replace"))
        if unread and not removals:
            raise StoreError(INDEX_BROKEN, REMOVED_FILE)  # not a removal list: it must not replace one
        by_package: dict[str, list[Removal]] = {}
        for removal in removals:
            by_package.setdefault(removal.slug, []).append(removal)
        with self._lock:
            self._removals = by_package

    def _due(self) -> bool:
        with self._lock:
            return time.monotonic() >= self._next

    def _fetch(self) -> None:
        """Fetch if it is due. One at a time; a second caller waits for the
        first and then finds nothing due."""
        with self._fetching:
            if not self._due():
                return
            wait = self.RETRY_SECONDS
            try:
                data = self._read()
                self._use(data)
                wait = self.REFRESH_SECONDS
                _write_whole(self._kept(), data)
            except (StoreError, OSError):
                pass  # the last copy counts
            finally:
                with self._lock:
                    self._next = time.monotonic() + wait

    def refresh(self) -> None:
        if self._due():
            self._fetch()

    def of(self, ref: RegistryRef, version: str) -> Removal | None:
        with self._lock:
            loaded = self._removals is not None
        if not loaded:
            try:
                self._use(_read(str(self._kept().parent), self._kept_name, MAX_REMOVALS_BYTES))
            except StoreError:
                with self._lock:
                    if self._removals is None:
                        self._removals = {}
        if self._due() and not self._fetching.locked():
            threading.Thread(target=self._fetch, daemon=True).start()
        with self._lock:
            return registry.removal_of(self._removals.get(ref.slug, ()), ref, version)


def removed_error(ref: RegistryRef, removal: Removal) -> StoreError:
    return StoreError(REMOVED, f"{ref.slug}{' on ' + removal.date if removal.date else ''}: {removal.reason.rstrip('.') or 'no reason given'}. It was not run.")


# --- installing from a lock --------------------------------------------------------------

# The registry is named, not left to a npmrc on this machine: with another
# one set, npm rewrites the lock's registry.npmjs.org addresses to it.
NPM_INSTALL = ("npm", "ci", "--ignore-scripts", f"--registry=https://{registry.ALLOWED_HOSTS[NPM]}/",
               "--no-audit", "--no-fund", "--no-update-notifier", "--loglevel=error")
# With the index and the version check off, pip asks pypi.org nothing.
PIP_INSTALL = ("-m", "pip", "install", "--no-index", "--require-hashes", "--only-binary", ":all:",
               "--no-deps", "--disable-pip-version-check", "--no-input", "-r", "requirements.txt")


def sandboxed_install(command: list[str], app: Path, cache: Path, path: str, failed: str = INSTALL_FAILED,
                      read_only: tuple[Path, ...] = ()) -> sandbox_runner.ExecutionResult:
    try:
        return sandbox_runner.install(command, app, timeout=INSTALL_TIMEOUT, extra_env={"PATH": path}, cache_dir=cache, read_only=read_only)
    except sandbox_runner.InstallTimeoutExceeded as exc:
        raise StoreError(INSTALL_TIMED_OUT, contacted=getattr(exc, "contacted", ())) from exc
    except sandbox_runner.DependencyInstallError as exc:
        raise StoreError(failed, clip(str(exc)[-600:], 600), getattr(exc, "contacted", ())) from exc


def _only_asked(result, kind: str) -> tuple[dict, ...]:
    """The install asked the package registry and nowhere else. The record is
    of npm's and pip's own requests, through Legwork's proxy."""
    others = sorted({str(host.get("host")) for host in result.contacted} - {registry.ALLOWED_HOSTS[kind]})
    if others:
        raise StoreError(OTHER_HOST, clip(", ".join(others)), tuple(result.contacted))
    return tuple(result.contacted)


def wheels_for(lock: dict, system: str, processor: str, minor: str, any_processor: bool = False) -> list[dict]:
    """The wheel files the lock records for a machine and Python version.
    `any_processor` is for CI's comparison runs, which install the measured
    processor's files on the other one to see what happens."""
    groups = [group for group in lock["wheels"] if (group["os"], group["python"]) == (system, minor)]
    group = next((g for g in groups if g["arch"] == processor), groups[0] if groups and any_processor else None)
    if group is None:
        raise StoreError(NO_LOCK_HERE)
    return group["files"]


def start_command(kind: str, name: str, start: dict, app: Path, runtime: Runtime) -> tuple[list[str], str]:
    """(the command that starts an installed server, its PATH). The script
    must be a file the package itself put there, not a link."""
    if kind == NPM:
        folder = app / "node_modules" / name
        script = folder.joinpath(*start["script"].split("/"))
        if script.is_symlink() or not script.is_file() or not script.resolve().is_relative_to(folder.resolve()):
            raise StoreError(NO_SCRIPT, "the script is not a file in the package")
        return [runtime.program, str(script), *start["arguments"]], runtime.path
    bin_dir = app / ".venv" / "bin"
    script = bin_dir / start["script"]
    if script.is_symlink() or not script.is_file():
        raise StoreError(NO_SCRIPT, "the console script was not installed")
    return [str(script), *start["arguments"]], path_with(bin_dir)


def install_from_lock(package: dict, app: Path, cache: Path, runtime: Runtime, machine: tuple[str, str],
                      any_processor: bool = False) -> tuple[list[str], str, tuple[dict, ...]]:
    """Install exactly the files the lock names, with install scripts off and
    from prebuilt files only. `package` holds type, identifier, lock and
    start. Returns (the command that starts the server, its PATH, the hosts
    the install asked)."""
    app.mkdir(parents=True)
    kind, lock = package["type"], package["lock"]
    if kind == NPM:
        (app / "package.json").write_text(json.dumps(lock["package_json"]) + "\n")
        (app / "package-lock.json").write_text(json.dumps(lock["package_lock"]) + "\n")
        hosts = _only_asked(sandboxed_install([*NPM_INSTALL], app, cache, runtime.path, read_only=runtime.read_only), NPM)
    else:
        files = wheels_for(lock, *machine, runtime.key, any_processor)
        venv = app / ".venv"
        path = path_with(venv / "bin")
        sandboxed_install([runtime.program, "-m", "venv", str(venv)], app, cache, path)
        (app / "requirements.txt").write_text("".join(f"{file['url']} --hash=sha256:{file['sha256']}\n" for file in files))
        hosts = _only_asked(sandboxed_install([str(venv / "bin" / "python"), *PIP_INSTALL], app, cache, path), PYPI)
    return (*start_command(kind, package["identifier"], package["start"], app, runtime), hosts)


# --- installs on this machine --------------------------------------------------------------


@dataclass(frozen=True)
class Install:
    ref: RegistryRef
    version: str
    build: Path
    runtime: str  # the version it was installed with: "22.11.0", "3.12"
    hosts: tuple[str, ...]  # "host:port" the install asked
    installed_at: str

    @property
    def app(self) -> Path:
        return self.build / "app"

    def entry(self) -> dict:
        """The index entry it was made from, kept beside `app`, where the
        server can't write: every start is checked against it."""
        entry = _entry(_read(str(self.build), "entry.json", MAX_ENTRY_BYTES), "the saved entry")
        if (entry["identifier"], entry["version"]) != (self.ref.slug, self.version):
            raise StoreError(INCOMPLETE, self.ref.slug)
        return entry


class Launch(NamedTuple):
    """How to start an installed server, and the tools it must then list."""

    command: list[str]
    app: Path
    path: str
    read_only: tuple[Path, ...]
    definitions: list[dict]


def _folder_name(ref: RegistryRef) -> str:
    """One folder per package. The hash keeps apart two names that differ
    only in case, which macOS would put in the same folder."""
    return f"{ref.kind}-{ref.name.replace('/', '+')}-{hashlib.sha256(ref.slug.encode()).hexdigest()[:8]}".lower()


def _package_dir(ref: RegistryRef) -> Path:
    return legwork_home() / "registry" / "installs" / _folder_name(ref)


def records_path(ref: RegistryRef) -> Path:
    """The server's append-only record (netlog.record), outside every folder
    its own code can write."""
    return legwork_home() / "registry" / "records" / f"{_folder_name(ref)}.jsonl"


def _archive(ref: RegistryRef, entry: dict, runtime: Runtime, machine: Machine) -> tuple[str, Callable[[bytes], bool]]:
    """(the package's own file, whether some bytes are that file)."""
    if ref.kind == NPM:
        locked = entry["lock"]["package_lock"]["packages"][f"node_modules/{ref.name}"]
        return locked["resolved"], lambda data: registry.matches_integrity(data, locked["integrity"])
    files = wheels_for(entry["lock"], machine.system, machine.processor, runtime.key)
    own = next(file for file in files if registry.wheel_package(file["url"]) == ref.name)
    return own["url"], lambda data: hashlib.sha256(data).hexdigest() == own["sha256"]


def _scan(ref: RegistryRef, entry: dict, url: str, is_it: Callable[[bytes], bool], work: Path) -> None:
    try:
        data = fetch(url)
    except StoreError as exc:
        raise StoreError(exc.reason, f"{ref.slug} {entry['version']}: {exc.detail}") from exc
    if not is_it(data):
        raise StoreError(WRONG_FILE, f"{ref.slug} {entry['version']}")
    receipt, _ = scan_archive(data, work, ref.slug, entry["version"])
    if receipt.verdict == receipts.BLOCKED:
        found = next(finding for finding in receipt.findings if finding["blocks"])
        where = f"{found['file']}:{found['line']}" if found["line"] else found["file"]
        raise StoreError(SCAN_BLOCKED, clip(f"{ref.slug} {entry['version']}: {found['pattern']} in {where}"))


def stage(ref: RegistryRef, index: Index, machine: Machine, progress: Callable[[str], None] = lambda _: None) -> Install:
    """Install the index's version of a server into a new folder. It is not
    yet the one in use: the caller starts it, checks its tools, and then
    calls commit or discard. A version already in use is not touched, and
    nothing is left behind when this fails."""
    progress(f"Reading the index entry for {ref.slug}")
    index.removals.refresh()
    item = index.item(ref)
    removal = index.removals.of(ref, item["version"])
    if removal is not None:
        raise removed_error(ref, removal)
    runtime = machine.need(item)
    entry = index.entry(ref)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    build = _package_dir(ref) / "builds" / stamp
    work = build / "work"  # the archive, its scan and the download cache: gone once installed
    work.mkdir(parents=True)
    contacted: tuple[dict, ...] = ()
    success = False
    try:
        progress(f"Downloading and scanning {ref.name} {entry['version']}")
        _scan(ref, entry, *_archive(ref, entry, runtime, machine), work)
        progress(f"Installing {ref.name} {entry['version']} from its lock")
        package = {"type": ref.kind, "identifier": ref.name, "lock": entry["lock"], "start": entry["start"]}
        _, _, contacted = install_from_lock(package, build / "app", work / "cache", runtime, (machine.system, machine.processor))
        shutil.rmtree(work, ignore_errors=True)
        install = Install(
            ref, entry["version"], build, runtime.version,
            tuple(sorted({f"{h['host']}:{h['port']}" for h in contacted if h.get("connections")})),
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        _write_whole(build / "entry.json", json.dumps(entry, ensure_ascii=False).encode())
        _write_json(build / "install.json", {
            "identifier": ref.slug, "version": install.version, "runtime": install.runtime,
            "hosts": list(install.hosts), "installed_at": install.installed_at,
        })
        success = True
        return install
    except StoreError as exc:
        contacted = exc.contacted
        raise
    finally:
        if not success:
            shutil.rmtree(build, ignore_errors=True)
        try:
            netlog.record(records_path(ref), {
                "event": "install", "repo": ref.slug, "source": "registry", "version": entry["version"], "success": success,
                "complete": sandbox_runner.install_network_is_complete(), "hosts": list(contacted),
            })
        except OSError:
            pass  # a failed record never fails an install


def commit(install: Install) -> None:
    """Make a staged install the one in use."""
    _write_json(_package_dir(install.ref) / "current.json", {"build": install.build.name})
    (_package_dir(install.ref) / "removed.json").unlink(missing_ok=True)


def discard(install: Install) -> None:
    """Delete one build. The version in use stays when that is another one."""
    shutil.rmtree(install.build, ignore_errors=True)


def load(ref: RegistryRef, stamp: object) -> Install:
    """One build, in use or not yet."""
    damaged = StoreError(INCOMPLETE, f"{ref.slug}; install it again")
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9TZ]+", stamp):
        raise damaged
    build = _package_dir(ref) / "builds" / stamp
    try:
        saved = json.loads(_read(str(build), "install.json", 1024 * 1024))
        version, runtime = saved["version"], saved["runtime"]
        if saved["identifier"] != ref.slug or not isinstance(version, str) or not isinstance(runtime, str):
            raise ValueError("not this package's record")
        install = Install(ref, version, build, runtime, tuple(map(str, saved.get("hosts") or ())), str(saved.get("installed_at") or ""))
    except (StoreError, ValueError, KeyError, TypeError) as exc:
        raise damaged from exc
    if not install.app.is_dir() or not (build / "entry.json").is_file():
        raise damaged
    return install


def current(ref: RegistryRef) -> Install:
    """The version in use."""
    try:
        saved = json.loads(_read(str(_package_dir(ref)), "current.json", 1024 * 1024))
    except StoreError as exc:
        raise StoreError(NOT_INSTALLED, ref.slug) from exc
    except ValueError as exc:
        raise StoreError(INCOMPLETE, f"{ref.slug}; install it again") from exc
    return load(ref, saved.get("build") if isinstance(saved, dict) else None)


def prune(ref: RegistryRef) -> None:
    """Delete every build but the one in use, once its server is stopped."""
    keep = current(ref).build
    for build in (_package_dir(ref) / "builds").iterdir():
        if build != keep:
            shutil.rmtree(build, ignore_errors=True)


def remove(ref: RegistryRef, removal: Removal) -> None:
    """Delete the files of a server that the index's removal list names, and
    keep why, so the user can be told until they clear it."""
    folder = _package_dir(ref)
    _write_json(folder / "removed.json", removal._asdict())
    (folder / "current.json").unlink(missing_ok=True)
    shutil.rmtree(folder / "builds", ignore_errors=True)


def removed(ref: RegistryRef) -> Removal | None:
    """Why a server that was installed here is not any more."""
    try:
        saved = json.loads(_read(str(_package_dir(ref)), "removed.json", 1024 * 1024))
        return Removal(**{field: str(saved[field]) for field in Removal._fields})
    except (StoreError, ValueError, KeyError, TypeError):
        return None


def cleanup_targets(ref: RegistryRef | None = None, everything: bool = False) -> list[Path]:
    """What `legwork clean` removes: builds that are not in use. The whole
    folder of a package goes with `everything`, when nothing in it works, or
    when it was named and only the note of its removal is left."""
    root = legwork_home() / "registry" / "installs"
    folders = [_package_dir(ref)] if ref is not None else sorted(root.glob("*"))
    targets: list[Path] = []
    for folder in folders:
        if not folder.is_dir() or folder.is_symlink():
            continue
        builds = sorted((folder / "builds").glob("*"))
        try:
            stamp = json.loads(_read(str(folder), "current.json", 1024 * 1024)).get("build")
        except (StoreError, ValueError, AttributeError):
            stamp = None
        in_use = next((build for build in builds if build.name == stamp), None)
        if everything or (in_use is None and (ref is not None or not (folder / "removed.json").exists())):
            targets.append(folder)
        else:
            targets += [build for build in builds if build != in_use]
    return targets


def launch(install: Install, machine: Machine) -> Launch:
    """How to start an install on this machine as it is now. An npm server
    starts on the Node found today, which can be another version than it was
    installed with; it must be one the entry was measured on, and the tools
    pinned for that version are the ones checked. A PyPI server's environment
    belongs to the Python it was made with."""
    entry = install.entry()
    if install.ref.kind == NPM:
        runtime = machine.need(registry.catalogue_item(entry))
    else:
        if not (install.app / ".venv" / "bin" / "python").exists():  # a link: false when the Python it was made from has gone
            raise StoreError(INCOMPLETE, f"the Python {install.runtime} that {install.ref.slug} was installed with is gone; install it again")
        runtime = Runtime(PYPI, install.runtime, "", "")
    command, path = start_command(install.ref.kind, install.ref.name, entry["start"], install.app, runtime)
    return Launch(command, install.app, path, runtime.read_only, registry.definitions_on(entry, runtime.key))
