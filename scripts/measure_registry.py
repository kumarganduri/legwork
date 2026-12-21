"""Measure the MCP registry: how many of its local, key-free servers work in
Legwork's sandbox with no network (docs/designs/legwork-scan-receipts-watch-registry.md,
stage 4). This is tooling for one measurement, not part of Legwork.

    measure_registry.py list --sample 600 --out packages.json
    measure_registry.py run --packages packages.json --shard 0/16 --out results
    measure_registry.py report results --out summary

`list` reads the official registry and keeps every server whose npm or PyPI
stdio package declares no environment variables: about 14,800 packages in
December 2026. `--sample N` keeps a random N of them (the seed is recorded),
and the report then estimates the count across all of them. `run` takes each
package through five steps:

1. download and unpack the published package and run Legwork's pre-install
   scan on it; a package the scan blocks is not installed;
2. install it in the sandbox with network on;
3. start it in the sandbox with network off, under strace, and list its tools;
4. call each tool once with sample arguments built from its input schema;
5. count the `connect` calls strace saw to any address that is not this
   machine (a connect to port 53 counts too: that is a DNS lookup).

Steps 2 to 5 run strangers' code, so `run` refuses to do them anywhere but a
throwaway Linux CI machine. `--scan-only` stops after step 1, which runs none
of a package's code. A connect made through io_uring would not be counted.
"""

from __future__ import annotations

import argparse
import atexit
import collections
import configparser
import datetime
import ipaddress
import json
import os
import math
import platform
import random
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from legwork import denials, receipts, sandbox_runner
from legwork.mcp_stdio import MCPClientError, StdioMCPClient

REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
NPM_REGISTRY = "https://registry.npmjs.org"
PYPI = "https://pypi.org"
PYPI_FILES = "https://files.pythonhosted.org/"
USER_AGENT = "registry-measure (python-urllib)"

# The outcomes. The design names the first five; PARTLY is the case it left
# out (a call worked offline, but the server tried the network elsewhere) and
# is reported separately rather than folded into either neighbour.
SCAN_BLOCKED = "blocked by the scan"
NOT_STARTED = "failed to install or start"
NO_CALLS = "started, but no tool could be called with sample arguments"
NO_OFFLINE = "at least one tool was called, and every call failed or tried the network"
PARTLY = "a tool call worked offline, but the server tried the network at another point"
OFFLINE = "at least one tool call worked, with no network attempt at any point"
NOT_MEASURED = "not measured"
OUTCOMES = (SCAN_BLOCKED, NOT_STARTED, NO_CALLS, NO_OFFLINE, PARTLY, OFFLINE, NOT_MEASURED)

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MAX_UNPACKED_FILES = 20_000
INSTALL_TIMEOUT = 300
START_TIMEOUT = 60
LIST_TIMEOUT = 30
CALL_TIMEOUT = 20
CALLS_BUDGET = 300  # seconds of tool calls per server
MAX_RESTARTS = 5

_NPM_NAME = re.compile(r"^(@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]*$")
_PYPI_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]*$")
_BIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class Skip(Exception):
    """A package can't go further; `reason` is one of this script's own short
    strings, never text from the package."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def clip(text: object, limit: int = 300) -> str:
    """Text from a stranger's package, made safe to store and print."""
    return receipts._printable(str(text))[:limit]


# --- list: which packages to measure -------------------------------------------


def fetch(url: str, limit: int = MAX_ARCHIVE_BYTES, tries: int = 6) -> bytes:
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*"})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise Skip("too large to scan", f"more than {limit} bytes")
            return data
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise Skip("download failed", f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == tries - 1:
                raise Skip("download failed", type(exc).__name__) from exc
        time.sleep(min(60, 3 ** attempt))  # 1, 3, 9, 27, 60: a reset or a rate limit passes
    raise Skip("download failed")


def fetch_json(url: str) -> dict:
    try:
        data = json.loads(fetch(url, limit=50 * 1024 * 1024))
    except ValueError as exc:
        raise Skip("download failed", "not JSON") from exc
    if not isinstance(data, dict):
        raise Skip("download failed", "not a JSON object")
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
    default = NPM_REGISTRY if kind == "npm" else PYPI
    if package.get("registry") and package["registry"].rstrip("/") != default:
        raise Skip("not on the default registry")
    pattern = _NPM_NAME if kind == "npm" else _PYPI_NAME
    if not pattern.match(identifier) or not _VERSION.match(version) or len(identifier) > 214:
        raise Skip("bad name or version")


# --- step 1: download, unpack, scan --------------------------------------------


def archive_url(package: dict) -> tuple[str, str]:
    """(url, file name) of the published archive for this exact version."""
    identifier, version = package["identifier"], package["version"]
    if package["type"] == "npm":
        meta = fetch_json(f"{NPM_REGISTRY}/{urllib.parse.quote(identifier, safe='@')}/{urllib.parse.quote(version)}")
        url = str((meta.get("dist") or {}).get("tarball") or "")
        if not url.startswith(NPM_REGISTRY + "/"):
            raise Skip("download failed", "no tarball on the default registry")
        return url, "package.archive"
    meta = fetch_json(f"{PYPI}/pypi/{urllib.parse.quote(identifier)}/{urllib.parse.quote(version)}/json")
    files = [f for f in meta.get("urls") or [] if isinstance(f, dict) and str(f.get("url", "")).startswith(PYPI_FILES)]
    # What pip would install: a pure wheel if there is one, else the source.
    ranked = (
        [f for f in files if str(f.get("filename", "")).endswith("-none-any.whl")]
        + [f for f in files if f.get("packagetype") == "sdist"]
        + [f for f in files if f.get("packagetype") == "bdist_wheel"]
    )
    if not ranked:
        raise Skip("download failed", "no files for this version")
    return str(ranked[0]["url"]), "package.archive"  # unpack() tells a wheel from a tarball by its content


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
            raise Skip("too large to scan", "too many files")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            while chunk := source.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UNPACKED_BYTES:
                    raise Skip("too large to scan", "unpacks to too much")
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
        raise Skip("download failed", f"unreadable archive: {type(exc).__name__}") from exc
    return files


def scan_package(package: dict, work: Path) -> dict:
    """Step 1. Returns the scan's verdict and findings."""
    url, name = archive_url(package)
    archive = work / name
    archive.write_bytes(fetch(url))
    source = work / "unpacked"
    source.mkdir()
    unpack(archive, source)
    receipt = receipts.build(source, f"{package['type']}:{package['identifier']}", package["version"], "", "")
    return {
        "verdict": receipt.verdict,
        "analysed": dict(receipt.analysed),
        "skipped": len(receipt.skipped),
        "findings": [
            {"file": clip(f["file"]), "line": f["line"], "pattern": f["pattern"], "blocks": f["blocks"]}
            for f in receipt.findings[:50]
        ],
    }


# --- step 2: install in the sandbox, network on --------------------------------


def _path_with(*dirs: Path | str | None) -> str:
    return ":".join([str(d) for d in dirs if d] + [sandbox_runner.MINIMAL_PATH])


def _node_dir() -> str | None:
    node = shutil.which("node")
    return str(Path(node).resolve().parent) if node else None


def _sandboxed_install(command: list[str], app: Path, cache: Path, path: str) -> None:
    try:
        sandbox_runner.install(command, app, timeout=INSTALL_TIMEOUT, extra_env={"PATH": path}, cache_dir=cache)
    except sandbox_runner.InstallTimeoutExceeded as exc:
        raise Skip("install timed out") from exc
    except sandbox_runner.DependencyInstallError as exc:
        raise Skip("install failed", clip(str(exc)[-600:], 600)) from exc


def install(package: dict, work: Path) -> tuple[list[str], str]:
    """Step 2. Returns (the command that starts the server, its PATH)."""
    from legwork.retry_loop import _find_system_python

    app, cache = work / "app", work / "cache"  # a cache of its own: nothing shared between packages
    app.mkdir()
    identifier, version = package["identifier"], package["version"]
    if package["type"] == "npm":
        path = _path_with(_node_dir())
        (app / "package.json").write_text('{"name": "measure", "private": true}\n')  # so npm installs here, not in a parent
        _sandboxed_install(
            ["npm", "install", "--no-audit", "--no-fund", "--no-update-notifier", "--loglevel=error", f"{identifier}@{version}"],
            app, cache, path,
        )
        executable = npm_executable(app, identifier)
    else:
        path = _path_with(app / ".venv" / "bin", _node_dir())
        _sandboxed_install([_find_system_python(), "-m", "venv", str(app / ".venv")], app, cache, path)
        _sandboxed_install(
            [str(app / ".venv" / "bin" / "python"), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
             f"{identifier}=={version}"],
            app, cache, path,
        )
        executable = pypi_executable(app, identifier)
    return [str(executable), *package_arguments(package.get("arguments") or [], app)], path


def choose_executable(names: list[str], package_name: str) -> str | None:
    """What npx and uvx run: the executable named after the package, else the
    only one. With several and no match, the first, so the server gets a try."""
    names = [n for n in names if isinstance(n, str) and _BIN_NAME.match(n)]
    wanted = re.sub(r"[-_.]+", "-", package_name.split("/")[-1]).lower()
    for name in names:
        if re.sub(r"[-_.]+", "-", name).lower() == wanted:
            return name
    return names[0] if names else None


def _read_small(path: Path, limit: int = 2 * 1024 * 1024) -> str:
    """A file the install wrote, read as data: not through a link, and capped."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise Skip("no executable", f"can't read {path.name}")
    return path.read_text(errors="replace")


def npm_executable(app: Path, identifier: str) -> Path:
    try:
        meta = json.loads(_read_small(app / "node_modules" / identifier / "package.json"))
    except ValueError as exc:
        raise Skip("no executable", "package.json is not JSON") from exc
    declared = meta.get("bin") if isinstance(meta, dict) else None
    names = [identifier.split("/")[-1]] if isinstance(declared, str) else list(declared) if isinstance(declared, dict) else []
    name = choose_executable(names, identifier)
    if name is None or not (app / "node_modules" / ".bin" / name).exists():
        raise Skip("no executable")
    return app / "node_modules" / ".bin" / name


def pypi_executable(app: Path, identifier: str) -> Path:
    wanted = re.sub(r"[-_.]+", "-", identifier).lower()
    for info in sorted((app / ".venv" / "lib").glob("python*/site-packages/*.dist-info")):
        name = info.name[: -len(".dist-info")].rsplit("-", 1)[0]  # "my_server-1.0.dist-info" -> "my_server"
        if re.sub(r"[-_.]+", "-", name).lower() != wanted or not (info / "entry_points.txt").exists():
            continue
        parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        parser.optionxform = str  # script names keep their case
        try:
            parser.read_string(_read_small(info / "entry_points.txt"))
        except configparser.Error as exc:
            raise Skip("no executable", "entry_points.txt is unreadable") from exc
        names = list(parser["console_scripts"]) if parser.has_section("console_scripts") else []
        name = choose_executable(names, identifier)
        if name is not None and (app / ".venv" / "bin" / name).exists():
            return app / ".venv" / "bin" / name
    raise Skip("no executable")


def make_fixtures(app: Path) -> dict[str, str]:
    folder = app / "sample-files"
    folder.mkdir(exist_ok=True)
    (folder / "sample.txt").write_text("A small sample file.\nSecond line.\n")
    return {"file": str(folder / "sample.txt"), "dir": str(folder)}


def package_arguments(declared: list[dict], app: Path) -> list[str]:
    """The arguments the registry entry says the server needs: its fixed
    values and defaults, and a sample for each required one that has neither."""
    fixtures = make_fixtures(app)
    argv: list[str] = []
    for arg in declared:
        value = arg.get("value", arg.get("default"))
        if isinstance(value, str) and isinstance(arg.get("variables"), dict):
            for key, spec in arg["variables"].items():
                fill = spec.get("default", fixtures["dir"] if spec.get("format") == "filepath" else "test") if isinstance(spec, dict) else "test"
                value = value.replace("{" + str(key) + "}", str(fill))
        named = arg.get("type") == "named" and isinstance(arg.get("name"), str) and arg["name"].startswith("-")
        if value is None:
            if not arg.get("isRequired"):
                continue
            kind = arg.get("format")
            if kind == "boolean" and named:
                argv.append(arg["name"])
                continue
            choices = arg.get("choices")
            value = (
                choices[0] if isinstance(choices, list) and choices
                else fixtures["dir"] if kind == "filepath"
                else "1" if kind == "number"
                else "true" if kind == "boolean"
                else "test"
            )
        if arg.get("type") == "named":
            if not named:
                continue
            argv.append(arg["name"])
        argv.append(str(value))
    return argv


# --- steps 3 to 5: start with network off, call each tool, count connects ------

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


def exercise(command: list[str], app: Path, path: str, traces: Path) -> dict:
    """Steps 3 to 5 for one installed server."""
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
        raise gave_up("did not answer initialize", exc) from exc
    calls: list[dict] = []
    try:
        try:
            tools = server.client.list_tools(timeout=LIST_TIMEOUT)
        except MCPClientError as exc:
            server.close()
            raise gave_up("did not list its tools", exc) from exc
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
    attempts = attempts_seen(traces, pids)
    for call in calls:
        call["network"] = sum(1 for when, _ in attempts if call["start"] <= when <= call["end"])
        del call["start"], call["end"]
    return {
        "tools": len(calls),
        "calls": calls,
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


# --- run ---------------------------------------------------------------------


def measure(package: dict, work: Path, scan_only: bool) -> dict:
    record = {key: package[key] for key in ("servers", "type", "identifier", "version")}
    started = time.monotonic()
    try:
        check_names(package)
        record["scan"] = scan_package(package, work)
        if record["scan"]["verdict"] == receipts.BLOCKED:
            record["outcome"] = SCAN_BLOCKED
            if not scan_only:
                # A CI run's results are public, and "blocked" is a pattern
                # match nobody has read yet (the first one found was a
                # security scanner's own comments). The count is published;
                # which package it was is for `--scan-only`, run privately.
                record.update(servers=[], identifier="(withheld)", version="")
                record["scan"]["findings"] = [{"pattern": f["pattern"], "blocks": f["blocks"]} for f in record["scan"]["findings"]]
        elif scan_only:
            record["outcome"] = NOT_MEASURED
            record["reason"] = "scan only"
        else:
            shutil.rmtree(work / "unpacked", ignore_errors=True)
            command, path = install(package, work)
            record.update(exercise(command, work / "app", path, work / "traces"))
            record["outcome"] = classify(record)
    except Skip as skip:
        record["outcome"] = NOT_STARTED
        record["reason"], record["detail"] = skip.reason, skip.detail
        if hasattr(skip, "network_attempts"):  # it was started and gave up
            record["network_attempts"] = skip.network_attempts
    except Exception as exc:  # one package must never end the run
        record["outcome"] = NOT_STARTED
        record["reason"], record["detail"] = "measurement error", clip(f"{type(exc).__name__}: {exc}", 600)
    record["seconds"] = round(time.monotonic() - started, 1)
    return record


def throwaway_machine() -> bool:
    return platform.system() == "Linux" and os.environ.get("GITHUB_ACTIONS") == "true"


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


def cmd_run(args: argparse.Namespace) -> int:
    if not args.scan_only and not throwaway_machine():
        print("refusing: installing and running these packages is for a throwaway Linux CI machine only "
              "(--scan-only runs none of their code)", file=sys.stderr)
        return 2
    if not args.scan_only:
        # A missing tool would look like 500 servers that don't work.
        sandbox_runner._check_backend_available()
        missing = [tool for tool in ("strace", "node", "npm") if shutil.which(tool) is None]
        if missing:
            print(f"refusing: not installed: {', '.join(missing)}", file=sys.stderr)
            return 2
    packages = json.loads(Path(args.packages).read_text())["packages"]
    index, count = (int(n) for n in args.shard.split("/"))
    mine = packages[index::count]
    if args.limit and args.limit < len(mine):
        # A trial. The list is in name order, so take it from across the
        # list: the first few are all scoped npm packages.
        mine = mine[:: len(mine) // args.limit][: args.limit]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.minutes * 60
    tally: collections.Counter[str] = collections.Counter()
    verdicts: collections.Counter[str] = collections.Counter()
    with open(out / f"results-{index}.jsonl", "w") as results:
        for n, package in enumerate(mine, 1):
            if time.monotonic() > deadline:
                record = {key: package[key] for key in ("servers", "type", "identifier", "version")}
                record.update(outcome=NOT_MEASURED, reason="the run ran out of time")
            else:
                work = Path(tempfile.mkdtemp(prefix="measure-", dir=args.work))
                try:
                    record = measure(package, work, args.scan_only)
                finally:
                    shutil.rmtree(work, ignore_errors=True)
            results.write(json.dumps(record) + "\n")
            results.flush()
            tally[record["outcome"]] += 1
            verdicts[(record.get("scan") or {}).get("verdict", "not scanned")] += 1
            # Progress without names: the log of a public run is public.
            print(f"[{n}/{len(mine)}] {record['outcome']} ({record.get('seconds', 0)}s)", flush=True)
    for outcome, n in tally.items():
        print(f"{n:5d}  {outcome}")
    for verdict, n in verdicts.items():
        print(f"{n:5d}  scan: {verdict}")
    return 0


# --- report ------------------------------------------------------------------


def load_results(folder: Path) -> list[dict]:
    records = []
    for path in sorted(folder.rglob("results-*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def summarise(records: list[dict], selection: dict | None = None) -> dict:
    by_outcome = collections.Counter(r["outcome"] for r in records)
    by_type = {
        kind: dict(collections.Counter(r["outcome"] for r in records if r["type"] == kind))
        for kind in ("npm", "pypi")
    }
    reasons = collections.Counter(r.get("reason", "") for r in records if r["outcome"] == NOT_STARTED)
    no_calls = [r for r in records if r["outcome"] == NO_CALLS]
    return {
        "packages": len(records),
        "selection": selection or {},
        "outcomes": {outcome: by_outcome.get(outcome, 0) for outcome in OUTCOMES},
        "by_type": by_type,
        "not_started_reasons": dict(reasons.most_common()),
        "not_started_tried_network": sum(1 for r in records if r["outcome"] == NOT_STARTED and r.get("network_attempts")),
        "no_calls": {
            "listed no tools": sum(1 for r in no_calls if not r.get("calls")),
            "every call was refused, timed out or ended the server": sum(1 for r in no_calls if r.get("calls")),
        },
        "tools_called": sum(1 for r in records for c in r.get("calls", []) if c["status"] != "not called"),
        "tools_not_reached": sum(1 for r in records for c in r.get("calls", []) if c["status"] == "not called"),
    }


def _is_trial(summary: dict) -> bool:
    """Fewer packages than the sample holds: a few picked at even steps in
    name order, which is not a random choice, so nothing can be estimated."""
    return summary["packages"] < summary["selection"].get("random sample measured", 0)


def _population_line(summary: dict) -> str:
    what = "npm or PyPI stdio packages in the official MCP registry whose entry declares no environment variables"
    population = summary["selection"].get("distinct packages to measure")
    sampled = summary["selection"].get("random sample measured")
    if _is_trial(summary):
        return f"a trial on part of a random sample of {sampled} drawn from the {population} {what}"
    if sampled:
        return f"a random sample of the {population} {what}"
    return f"every one of the {what}"


def estimate(hits: int, sample: int, population: int) -> tuple[int, int, int]:
    """(best estimate, low, high) for how many of `population` would give the
    outcome that `hits` of a random `sample` gave: a 95% Wilson interval."""
    z = 1.96
    share = hits / sample
    centre = (share + z * z / (2 * sample)) / (1 + z * z / sample)
    spread = z * math.sqrt(share * (1 - share) / sample + z * z / (4 * sample * sample)) / (1 + z * z / sample)
    return round(share * population), math.floor(max(0.0, centre - spread) * population), math.ceil(min(1.0, centre + spread) * population)


def render(summary: dict) -> str:
    lines = [
        "# MCP registry measurement",
        "",
        f"{summary['packages']} packages, {_population_line(summary)}. Each was scanned, installed in "
        "Legwork's sandbox with network on, then started with network off and had every tool called once "
        "with sample arguments.",
        "",
        "| Outcome | Packages | npm | PyPI |",
        "|---|---:|---:|---:|",
    ]
    for outcome in OUTCOMES:
        n = summary["outcomes"][outcome]
        if n or outcome != NOT_MEASURED:
            npm, pypi = (summary["by_type"].get(kind, {}).get(outcome, 0) for kind in ("npm", "pypi"))
            lines.append(f"| {outcome[0].upper()}{outcome[1:]} | {n} | {npm} | {pypi} |")
    lines += ["", f"Only the row \"{OFFLINE[0].upper()}{OFFLINE[1:]}\" counts as working offline.", ""]
    population = summary["selection"].get("distinct packages to measure", 0)
    measured = summary["packages"] - summary["outcomes"][NOT_MEASURED]
    if _is_trial(summary):
        lines += ["A trial covers too few packages, and not randomly chosen ones, to estimate the whole registry from.", ""]
    elif summary["selection"].get("random sample measured") and measured:
        best, low, high = estimate(summary["outcomes"][OFFLINE], measured, population)
        lines += [
            f"Estimated across all {population} packages: about {best} work offline "
            f"(95% interval {low} to {high}), from the {measured} measured.",
            "",
        ]
    if summary["not_started_reasons"]:
        lines += ["Why packages failed to install or start:", ""]
        lines += [f"- {reason or 'unknown'}: {n}" for reason, n in summary["not_started_reasons"].items()]
        lines += ["", f"Of these, {summary['not_started_tried_network']} tried the network before they stopped.", ""]
    if any(summary["no_calls"].values()):
        lines += ["Servers that started but had no tool to call:", ""]
        lines += [f"- {label}: {n}" for label, n in summary["no_calls"].items()]
        lines.append("")
    lines.append(f"Tool calls made: {summary['tools_called']}. Tools not reached within the time allowed: {summary['tools_not_reached']}.")
    if summary["selection"]:
        lines += ["", "How the packages were chosen:", ""]
        lines += [f"- {label}: {n}" for label, n in summary["selection"].items()]
    return "\n".join(lines) + "\n"


def cmd_report(args: argparse.Namespace) -> int:
    records = load_results(Path(args.results))
    selection = json.loads(Path(args.packages).read_text())["counts"] if args.packages else None
    summary = summarise(records, selection)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "summary.md").write_text(render(summary))
    (out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    print(render(summary))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    lister = commands.add_parser("list", help="read the registry and write the packages to measure")
    lister.add_argument("--out", required=True)
    lister.add_argument("--sample", type=int, default=0, help="measure a random N of the packages (0 for all)")
    lister.add_argument("--seed", type=int, default=20261213)
    runner = commands.add_parser("run", help="measure one shard of the packages")
    runner.add_argument("--packages", required=True)
    runner.add_argument("--shard", default="0/1", help="INDEX/COUNT: every COUNTth package starting at INDEX")
    runner.add_argument("--out", required=True)
    runner.add_argument("--work", default=None, help="where to make each package's throwaway folder")
    runner.add_argument("--limit", type=int, default=0, help="measure only the first N of the shard")
    runner.add_argument("--minutes", type=float, default=150, help="stop starting new packages after this long")
    runner.add_argument("--scan-only", action="store_true", help="download, unpack and scan; install and run nothing")
    reporter = commands.add_parser("report", help="add up the results")
    reporter.add_argument("results")
    reporter.add_argument("--packages", default=None)
    reporter.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    return {"list": cmd_list, "run": cmd_run, "report": cmd_report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
