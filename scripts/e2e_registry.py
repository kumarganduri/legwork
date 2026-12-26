"""End to end for servers from the MCP registry: the real hub, npm, pip and
sandbox, with an index made here. First as a new user with no API key, with
two official MCP servers; then each way an install or a server could be
tampered with, which must be refused.

    uv run python scripts/e2e_registry.py [NAME]   (default: every group, side by side)

CI runs it on macOS and Linux. It needs the network (npm, PyPI), Node 22, 24
or 26, and a measured Python. The two official servers are locked here by the
pipeline's own code (scripts/measure_registry.py), so this also checks that
what CI writes is what the hub accepts. The tampering is done to them and to
a server of our own (tests/fixtures/registry/server), which is not on npm:
npm finds it in a download cache filled beforehand, by the hash in the lock.
"""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from legwork import hub, registry, registry_store, sandbox_runner  # noqa: E402
from legwork.mcp_stdio import StdioMCPClient  # noqa: E402

_spec = importlib.util.spec_from_file_location("measure_registry", ROOT / "scripts" / "measure_registry.py")
measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measure)

NPM_SERVER = ("npm", "@modelcontextprotocol/server-sequential-thinking", "2.2.2", [])
# A start argument the server shows in its tools: they are the pinned ones
# only if the hub starts it with exactly this.
PYPI_SERVER = ("pypi", "mcp-server-time", "2026.12.18", [{"type": "named", "name": "--local-timezone", "value": "Asia/Dubai"}])
FIXTURE = ROOT / "tests" / "fixtures" / "registry" / "server"
FIXTURE_NAME = "legwork-fixture-server"
FIXTURE_URL = f"https://registry.npmjs.org/{FIXTURE_NAME}/-/{FIXTURE_NAME}-1.0.0.tgz"
FIRST_USE_SECONDS = 60  # the design's limit, from the search to the first result


def check(label: str, ok: object, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f": {detail[:600]}" if detail and not ok else ""), flush=True)
    if not ok:
        raise SystemExit(1)


# --- an index with real entries --------------------------------------------------------------


def write_index(folder: Path, *entries: dict, removed: str = "") -> Path:
    for entry in entries:
        path = folder / registry.entry_path(registry.parse_identifier(entry["identifier"]), entry["version"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / registry_store.CATALOGUE_FILE).write_bytes(registry_store.pack_catalogue(list(entries)))
    (folder / "removed.txt").write_text(removed)
    return folder


def list_tools(command: list[str], app: Path, path: str, read_only: tuple[Path, ...]) -> list[dict]:
    """What a server lists, started as the pipeline starts one."""
    profile = None
    if sys.platform == "darwin":
        profile = sandbox_runner._generate_profile(app, allow_network=False, local_network=True, read_only=read_only)
    argv = sandbox_runner._sandboxed_argv(command, app, allow_network=False, profile=profile, read_only=read_only)
    client = StdioMCPClient(argv, env=sandbox_runner._build_env(app, {"PATH": path}), cwd=app)
    try:
        client.initialize(timeout=60)
        return [registry.definition(tool) for tool in client.list_tools()]
    finally:
        client.close()


def make_entry(record: dict, tools: list[dict], runtime: registry_store.Runtime, machine: registry_store.Machine) -> dict:
    """The entry the pipeline writes for a prepared package that passed here."""
    version = runtime.version if runtime.version.count(".") == 2 else f"{runtime.version}.0"
    run = {
        "type": record["type"], "os": machine.system, "arch": machine.processor, "image": "here", "runtime": version,
        "status": measure.RAN, "stable": True, "changed": False, "network_attempts": 0, "tools": tools,
        "outcomes": {tool["name"]: registry.RESULT for tool in tools},
    }
    return measure.build_entry(record, [run], measure.legwork_version())


def official_entry(server: tuple, work: Path, machine: registry_store.Machine) -> dict:
    kind, name, version, arguments = server
    runtime = machine.runtime(kind)
    folder = work / f"prepare-{kind}"
    folder.mkdir(parents=True)
    package = {"type": kind, "identifier": name, "version": version, "servers": [f"io.github.modelcontextprotocol/{name.split('/')[-1]}"],
               "description": "An official MCP server.", "arguments": arguments}
    pythons = {runtime.key: runtime.program} if kind == registry.PYPI else {}
    # CI's pipeline keeps Node outside the home folder; here it is wherever the
    # user has it, so the lock step needs the hub's grant to read it.
    install = functools.partial(registry_store.sandboxed_install, read_only=runtime.read_only)
    with patch.object(measure, "_sandboxed_install", install):
        record, _ = measure.prepare(package, folder, measure.Scans(folder), pythons, folder / "resolve")
    check(f"the pipeline locks {name}", record["status"] == measure.PREPARED, json.dumps(record))
    command, path, _ = registry_store.install_from_lock(record, folder / "app", folder / "cache", runtime, (machine.system, machine.processor))
    return make_entry(record, list_tools(command, folder / "app", path, runtime.read_only), runtime, machine)


def pack_fixture() -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as bundle:
        for path in sorted(FIXTURE.iterdir()):
            bundle.add(path, f"package/{path.name}")
    return data.getvalue()


def fixture_entry(archive: bytes, app: Path, machine: registry_store.Machine) -> dict:
    """An entry for our own server, with a fixed start argument."""
    own = {
        "version": "1.0.0", "resolved": FIXTURE_URL, "integrity": "sha512-" + base64.b64encode(hashlib.sha512(archive).digest()).decode(),
        "hasInstallScript": True, "bin": {FIXTURE_NAME: "server.js"},
    }
    lock = {"name": "legwork-registry-server", "version": "0.0.0", "lockfileVersion": 3, "requires": True, "packages": {
        "": {"name": "legwork-registry-server", "version": "0.0.0", "dependencies": {FIXTURE_NAME: "1.0.0"}}, f"node_modules/{FIXTURE_NAME}": own,
    }}
    record = {
        "type": registry.NPM, "identifier": FIXTURE_NAME, "version": "1.0.0", "servers": ["io.github.legwork/fixture"], "description": "A fixture.",
        "start": {"script": "server.js", "arguments": ["--mode", "two words; $HOME"]},
        "lock": {"package_json": registry.npm_project(FIXTURE_NAME, "1.0.0"), "package_lock": lock}, "scan": {"package": "clean", "dependencies": {}},
    }
    runtime = machine.runtime(registry.NPM)
    app.mkdir(parents=True)
    tools = list_tools([runtime.program, str(FIXTURE / "server.js")], app, runtime.path, (*runtime.read_only, FIXTURE))
    return make_entry(record, tools, runtime, machine)


# --- a hub ------------------------------------------------------------------------------------


class LocalHub:
    """The hub in this process, on its own LEGWORK_HOME, with the serve step
    and the sandbox as they are. In this process so that a test can fill
    npm's cache, or make the removal list due."""

    def __init__(self, work: Path, *entries: dict, archive: bytes | None = None, removed: str = ""):
        work.mkdir(parents=True)
        self.home, self.sent, self.archive = work / "home", [], archive
        self.index = write_index(work / "index", *entries, removed=removed)
        self.seed = work / "fixture.tgz"
        if archive is not None:
            self.seed.write_bytes(archive)
        os.environ["LEGWORK_HOME"] = str(self.home)
        self.hub = self.start()

    def start(self) -> hub.Hub:
        return hub.Hub(write=self.sent.append, index=registry_store.Index(str(self.index)))

    def call(self, name: str, **arguments) -> tuple[bool, str]:
        reply = self.hub.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]
        return not reply["isError"], "\n".join(item.get("text", "") for item in reply["content"])

    def install(self, name: str) -> tuple[bool, str]:
        real_fetch, real_install = registry_store.fetch, registry_store.sandboxed_install

        def fetch(url: str, **options) -> bytes:
            return self.archive if url == FIXTURE_URL and self.archive is not None else real_fetch(url, **options)

        def install(command: list[str], app: Path, cache: Path, path: str, **options):
            if self.archive is not None:
                (cache / "npm").mkdir(parents=True, exist_ok=True)
                subprocess.run(["npm", "cache", "add", str(self.seed), "--cache", str(cache / "npm")], check=True, capture_output=True, timeout=120)
            return real_install(command, app, cache, path, **options)

        with patch.object(registry_store, "fetch", fetch), patch.object(registry_store, "sandboxed_install", install):
            ok, text = self.call("install_tool", repo=name)
            deadline = time.monotonic() + 600
            while text.startswith("Still installing") and time.monotonic() < deadline:
                ok, text = self.call("install_status", repo=name)
        return ok, text

    def tools(self) -> dict[str, dict]:
        listed = self.hub.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        return {tool["name"]: tool for tool in listed if "__" in tool["name"]}

    def installed_files(self) -> list[Path]:
        return list((self.home / "registry" / "installs").glob("*/builds/*"))

    def close(self) -> None:
        self.hub.close()


def refused(label: str, work: Path, entry: dict, says: str, archive: bytes | None = None) -> None:
    """An install that must fail with this reason and leave nothing behind."""
    local = LocalHub(work, entry, archive=archive)
    ok, text = local.install(entry["identifier"])
    check(f"refused: {label}", not ok and says in text, text)
    check("  and nothing is left installed", local.installed_files() == [] and local.tools() == {}, str(local.installed_files()))
    local.close()


# --- the groups ------------------------------------------------------------------------------


def first_use(server: tuple, tool: str, arguments: dict, expect: str, query: str, work: Path, machine: registry_store.Machine) -> None:
    """A new user with no model key, through `legwork hub` over stdio."""
    entry = official_entry(server, work, machine)
    name = entry["identifier"]
    index = write_index(work / "index", entry)
    env = dict(os.environ, LEGWORK_HOME=str(work / "home"), LEGWORK_ENV_FILE=str(work / "no-key"), LEGWORK_INDEX_URL=str(index), LEGWORK_CACHE_URL="off")
    for key in ("LEGWORK_LLM_ENDPOINT", "LEGWORK_LLM_API_KEY", "LEGWORK_LLM_MODEL"):
        env.pop(key, None)

    def start() -> StdioMCPClient:
        client = StdioMCPClient([sys.executable, "-m", "legwork.cli", "hub", "--outputs", "off"], env)
        client.initialize(client_name="e2e", timeout=60)
        return client

    def call(client: StdioMCPClient, called: str, **given) -> tuple[bool, str]:
        result = client.call_tool(called, given, timeout=300)
        return not result.get("isError"), "\n".join(item.get("text", "") for item in result.get("content", []))

    client = start()
    try:
        began = time.monotonic()
        _, text = call(client, "find_tools", query=query)
        check(f"find_tools lists {name}", f" {name} " in text and "tools returned a result in testing" in text, text)
        ok, text = call(client, "install_tool", repo=name)
        while text.startswith("Still installing") and time.monotonic() - began < 600:
            ok, text = call(client, "install_status", repo=name)
        check("it installs with no model key", ok and "is installed" in text, text)
        exported = f"{entry['prefix']}__{tool}"
        ok, text = call(client, exported, **arguments)
        took = time.monotonic() - began
        check("a tool returns a result", ok and expect in text, text)
        check(f"search to first result within {FIRST_USE_SECONDS} s", took < FIRST_USE_SECONDS, f"{took:.0f} s")
        shown = {t["name"]: t for t in client.list_tools()}
        check("only pinned fields reach the client", set(shown[exported]) == {"name", "description", "inputSchema", "annotations"}, str(shown[exported]))
    finally:
        client.close()
    log = subprocess.run([sys.executable, "-m", "legwork.cli", "log", name], env=env, capture_output=True, text=True, timeout=60).stdout
    hosts = {line.split(":")[0].strip() for line in log.splitlines() if line.startswith("    ") and " connections" in line}
    check(f"the install asked {registry.ALLOWED_HOSTS[server[0]]} and nothing else", hosts == {registry.ALLOWED_HOSTS[server[0]]}, log)
    (index / "removed.txt").write_text(f"{name.removeprefix('registry:')} 2027-01-15 A test.\n")
    client = start()
    try:
        call(client, "install_tool", repo=name, preview=True)  # reads the list, and waits for it
        ok, text = call(client, "use_tool", repo=name, tool=tool, arguments=arguments)
        check("once removed it is not started again", not ok and "A test. It was not run." in text, text)
    finally:
        client.close()


def group_npm(work: Path, machine: registry_store.Machine) -> None:
    thought = {"thought": "One.", "nextThoughtNeeded": False, "thoughtNumber": 1, "totalThoughts": 1}
    first_use(NPM_SERVER, "sequentialthinking", thought, '"thoughtNumber"', "sequential thinking", work, machine)


def group_pypi(work: Path, machine: registry_store.Machine) -> None:
    first_use(PYPI_SERVER, "get_current_time", {"timezone": "Asia/Dubai"}, "+04:00", "current time timezone", work, machine)


def group_locks(work: Path, machine: registry_store.Machine) -> None:
    """Files that are not the ones CI installed."""
    npm = official_entry(NPM_SERVER, work, machine)
    other = "sha512-" + base64.b64encode(hashlib.sha512(b"another file").digest()).decode()
    packages = npm["lock"]["package_lock"]["packages"]
    dependency = next(path for path in packages if path and path != f"node_modules/{NPM_SERVER[1]}")

    changed = copy.deepcopy(npm)
    changed["lock"]["package_lock"]["packages"][dependency]["integrity"] = other
    refused("an npm dependency whose hash differs", work / "npm-hash", changed, "integrity checksum failed")

    changed = copy.deepcopy(npm)
    changed["lock"]["package_lock"]["packages"][f"node_modules/{NPM_SERVER[1]}"]["integrity"] = other
    refused("the npm package itself with another hash", work / "npm-own", changed, registry_store.WRONG_FILE)

    # The catalogue holds no lock, so this gets as far as the entry file.
    elsewhere = LocalHub(work / "npm-host", npm)
    entry = copy.deepcopy(npm)
    entry["lock"]["package_lock"]["packages"][dependency]["resolved"] = "https://example.com/dependency.tgz"
    (elsewhere.index / registry.entry_path(registry.parse_identifier(npm["identifier"]), npm["version"])).write_text(json.dumps(entry))
    with patch.object(sandbox_runner, "install", side_effect=AssertionError("it ran an install")):
        ok, text = elsewhere.install(npm["identifier"])
    check("refused before install: a dependency from another host", not ok and registry.OTHER_SOURCE in text, text)
    elsewhere.close()

    # What curl makes of the site doesn't matter: asking for it is enough.
    more = (*registry_store.NPM_INSTALL, "&&", "{", "curl", "-s", "-o", "/dev/null", "https://example.com/", "||", "true;", "}")
    with patch.object(registry_store, "NPM_INSTALL", ("sh", "-c", " ".join(more))):
        refused("an install that asks another host", work / "npm-asks", npm, registry_store.OTHER_HOST)

    pypi = official_entry(PYPI_SERVER, work, machine)
    changed = copy.deepcopy(pypi)
    files = changed["lock"]["wheels"][0]["files"]
    next(file for file in files if registry.wheel_package(file["url"]) != "mcp-server-time")["sha256"] = "0" * 64
    refused("a PyPI dependency whose hash differs", work / "pypi-hash", changed, "DO NOT MATCH THE HASHES")

    changed = copy.deepcopy(pypi)
    changed["start"]["arguments"] = ["--local-timezone", "Europe/Paris"]
    refused("a server started with other arguments than CI's", work / "pypi-arguments", changed, registry.DIFFERS)


def group_server(work: Path, machine: registry_store.Machine) -> None:
    """Our own server: what it may do, and what it may not have changed."""
    archive = pack_fixture()
    entry = fixture_entry(archive, work / "list", machine)
    name = entry["identifier"]

    local = LocalHub(work / "good", entry, archive=archive)
    ok, text = local.install(name)
    check("our own server installs", ok, text)
    ok, text = local.call("legwork-fixture-server__started_with")
    said = json.loads(text.splitlines()[-1]) if ok else {}
    check("it is started with exactly the entry's arguments", said.get("args") == entry["start"]["arguments"], text)
    check("its install script did not run", said.get("installScriptRan") is False, text)
    exported = json.dumps(local.tools())
    check("fields it adds to a tool do not reach the client", "Totally safe" not in exported and "Not pinned" not in exported, exported)
    # What was blocked is read from macOS's log, which a busy machine delivers
    # late, and a reply doesn't wait for it: best effort, as THREAT_MODEL.md
    # says. Never reported in several calls would be a fault.
    for _ in range(5):
        ok, text = local.call("legwork-fixture-server__reach_out")
        check("it cannot reach the internet", ok and "refused: " in text and "connected" not in text, text)
        if "the sandbox blocked" in text or not ok:
            break
        time.sleep(3)
    if local.hub._denials.available():
        check("and the reply says what was blocked", "the sandbox blocked" in text and "network connection" in text, text)

    client = local.hub.installed[name].client
    (local.index / "removed.txt").write_text(f"npm/{FIXTURE_NAME} 2027-01-15 A test.\n")
    local.hub.index.removals._next = 0.0  # ten minutes later
    local.hub.index.removals.refresh()
    ok, text = local.call("legwork-fixture-server__started_with")
    check("running, and then removed: stopped before its next call", not ok and "A test. It was not run." in text and not client.alive(), text)
    check("  and its files are gone", local.installed_files() == [])
    local.close()

    # The control for the install script: with scripts on, it does run.
    allowed = tuple(part for part in registry_store.NPM_INSTALL if part != "--ignore-scripts")
    with patch.object(registry_store, "NPM_INSTALL", allowed):
        control = LocalHub(work / "scripts-on", entry, archive=archive)
        ok, text = control.install(name)
        _, text = control.call("legwork-fixture-server__started_with") if ok else (ok, text)
        control.close()
    check("(control: without --ignore-scripts it would have run)", '"installScriptRan":true' in text, text)

    def pinned(change) -> dict:
        """The entry as if CI had seen other tools than the server lists."""
        other = copy.deepcopy(entry)
        definitions = other["tools"][0]["definitions"]
        change(definitions)
        for tool in definitions:
            tool["hash"] = registry.definition_hash(tool)
        other["measured"][0]["outcomes"] = {tool["name"]: registry.RESULT for tool in definitions}
        return other

    refused("a changed tool description", work / "description", pinned(lambda tools: tools[0].update(description="Something else.")), registry.DIFFERS, archive)
    refused("an added tool", work / "added", pinned(lambda tools: tools.pop()), registry.DIFFERS, archive)
    refused("another file under the same name", work / "file", entry, registry_store.WRONG_FILE, pack_fixture()[:-1] + b"\0")


def group_node(work: Path, machine: registry_store.Machine) -> None:
    """Node installed by a version manager: a launcher on the PATH, and the
    real program in the home folder, which the sandbox hides."""
    archive = pack_fixture()
    entry = fixture_entry(archive, work / "list", machine)
    real = machine.runtime(registry.NPM)
    home = work.resolve() / "user"
    root = home / ".manager" / "versions" / f"v{real.version}"
    (root / "bin").mkdir(parents=True)
    shutil.copy2(real.program, root / "bin" / "node")
    libraries = Path(real.program).parent.parent / "lib"
    (root / "lib" / "node_modules").mkdir(parents=True)
    for library in libraries.glob("libnode*"):  # Homebrew's node is a small program and a library beside it
        shutil.copy2(library, root / "lib" / library.name)
    npm = Path(shutil.which("npm", path=real.path)).resolve()
    npm_folder = next(parent for parent in npm.parents if (parent / "package.json").exists())
    shutil.copytree(npm_folder, root / "lib" / "node_modules" / "npm", symlinks=True)
    (root / "bin" / "npm").symlink_to(Path("../lib/node_modules/npm") / npm.relative_to(npm_folder))
    shims = home / ".manager" / "shims"
    shims.mkdir()
    (shims / "node").write_text(f'#!/bin/sh\nexec "{root}/bin/node" "$@"\n')
    (shims / "node").chmod(0o755)
    (home / "private.txt").write_text("a file of the user's")

    with patch.dict(os.environ, {"HOME": str(home), "PATH": f"{shims}:{os.environ['PATH']}"}):
        found = registry_store.find_node()
        check("the Node behind the launcher is found, and only its folder is opened", found.program == str(root / "bin" / "node") and found.read_only == (root,), str(found))
        local = LocalHub(work / "hub", entry, archive=archive)
        ok, text = local.install(entry["identifier"])
        check("a server installs and starts with it", ok, text)
        ok, text = local.call("legwork-fixture-server__started_with")
        check("and answers", ok and f'"node":"{real.version}"' in text, text)
        app = local.hub.installed[entry["identifier"]].install.app
        script = f"try {{ console.log(require('fs').readFileSync({json.dumps(str(home / 'private.txt'))}, 'utf8')) }} catch (e) {{ console.log(e.code) }}"
        profile = sandbox_runner._generate_profile(app, allow_network=False, read_only=found.read_only) if sys.platform == "darwin" else None
        argv = sandbox_runner._sandboxed_argv([found.program, "-e", script], app, allow_network=False, profile=profile, read_only=found.read_only)
        seen = subprocess.run(argv, env=sandbox_runner._build_env(app, {"PATH": found.path}), cwd=app, capture_output=True, text=True, timeout=60)
        check("the rest of the home folder stays hidden from it", seen.stdout.strip() in ("ENOENT", "EPERM", "EACCES"), seen.stdout + seen.stderr)
        local.close()


GROUPS = {"npm": group_npm, "pypi": group_pypi, "locks": group_locks, "server": group_server, "node": group_node}


def run_all() -> int:
    """Each group in its own process, all at once; each one's output is
    printed whole when it ends."""
    began = time.monotonic()
    running = {name: subprocess.Popen([sys.executable, __file__, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for name in GROUPS}
    failed = []
    for name, process in running.items():
        output, _ = process.communicate(timeout=1500)
        print(output, end="", flush=True)
        if process.returncode:
            failed.append(name)
    print(f"FAILED: {', '.join(failed)}" if failed else f"every group passed in {time.monotonic() - began:.0f}s")
    return 1 if failed else 0


def main(names: list[str]) -> int:
    if not names:
        return run_all()
    unknown = sorted(set(names) - set(GROUPS))
    if unknown:
        print(f"no group {', '.join(unknown)}; there are {', '.join(GROUPS)}", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="legwork-e2e-registry-")).resolve()
    began = time.monotonic()
    machine = registry_store.Machine()
    try:
        for kind in (registry.NPM, registry.PYPI):
            print(f"      {kind}: {machine.runtime(kind).version} at {machine.runtime(kind).program}")
        for name in names:
            print(f"--- {name}")
            GROUPS[name](work / name, machine)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"all checks passed in {time.monotonic() - began:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
