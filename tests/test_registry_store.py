"""legwork/registry_store.py: the index, the removal list, and installs of
registry servers. The index is a folder made here, and npm, PyPI and the
sandboxed installs are replaced: nothing is downloaded and no package code
runs. scripts/e2e_hub.py covers the real thing."""

from __future__ import annotations

import base64
import copy
import gzip
import hashlib
import io
import json
import os
import sys
import tarfile
import threading
import time
import types
import zipfile
from pathlib import Path

import pytest

from legwork import netlog, registry, registry_store, retry_loop, sandbox_runner
from legwork.registry import RegistryRef, Removal
from legwork.registry_store import Index, Machine, Removals, Runtime, StoreError

NPM_REF, PYPI_REF = RegistryRef("npm", "@demo/server"), RegistryRef("pypi", "demo-server")
ARCHIVE = "https://registry.npmjs.org/@demo/server/-/server-1.0.0.tgz"
WHEEL = "https://files.pythonhosted.org/packages/aa/bb/cc/demo_server-1.0.0-py3-none-any.whl"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Nothing here may read or write the developer's own ~/.legwork."""
    folder = tmp_path / "legwork-home"
    monkeypatch.setenv("LEGWORK_HOME", str(folder))
    monkeypatch.delenv(registry_store.INDEX_URL_ENV, raising=False)
    return folder


def _tar(files: dict[str, bytes | None]) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as bundle:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            if content is None:
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                bundle.addfile(info)
            else:
                info.size = len(content)
                bundle.addfile(info, io.BytesIO(content))
    return data.getvalue()


def _wheel(files: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return data.getvalue()


SERVER_JS = b"// a server\n"
FILES = {
    ARCHIVE: _tar({"package/package.json": b'{"name": "@demo/server", "version": "1.0.0"}', "package/dist/index.js": SERVER_JS}),
    WHEEL: _wheel({"demo_server/__init__.py": b"def main(): pass\n"}),
}


def _sri(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def _tool(name="check", description="Checks a value."):
    pinned = {"name": name, "description": description, "inputSchema": {"type": "object"}}
    return {**pinned, "hash": registry.definition_hash(pinned)}


def _run(system, processor, runtime):
    return {"os": system, "arch": processor, "runtime": runtime, "outcomes": {"check": "result"}, "network_attempts": 0}


def npm_entry(version="1.0.0", archive=None):
    return {
        "schema": 1, "identifier": NPM_REF.slug, "version": version, "servers": ["io.github.demo/server"], "description": "A demo.",
        "legwork": "0.7.23", "prefix": "server", "start": {"script": "dist/index.js", "arguments": ["--stdio"]},
        "tools": [{"runtimes": ["22"], "definitions": [_tool()]}, {"runtimes": ["24"], "definitions": [_tool(description="On Node 24.")]}],
        "lock": {
            "package_json": registry.npm_project(NPM_REF.name, version),
            "package_lock": {"name": "legwork-registry-server", "version": "0.0.0", "lockfileVersion": 3, "packages": {
                "": {"name": "legwork-registry-server", "version": "0.0.0", "dependencies": {NPM_REF.name: version}},
                f"node_modules/{NPM_REF.name}": {"version": version, "resolved": ARCHIVE, "integrity": _sri(archive or FILES[ARCHIVE])},
            }},
        },
        "measured": [_run("linux", "x86_64", "22.11.0"), _run("linux", "x86_64", "24.1.0")],
        "scan": {"package": "clean", "dependencies": {}},
    }


def pypi_entry():
    files = [{"url": WHEEL, "sha256": hashlib.sha256(FILES[WHEEL]).hexdigest()}]
    return {
        "schema": 1, "identifier": PYPI_REF.slug, "version": "1.0.0", "servers": ["io.github.demo/py"], "description": "",
        "legwork": "0.7.23", "prefix": "demo-server", "start": {"script": "demo-server", "arguments": []},
        "tools": [{"runtimes": ["3.12"], "definitions": [_tool()]}],
        "lock": {"wheels": [{"os": "linux", "arch": "x86_64", "python": "3.12", "files": files}]},
        "measured": [_run("linux", "x86_64", "3.12.7")],
        "scan": {"package": "clean", "dependencies": {}},
    }


def write_index(folder: Path, *entries: dict, removed: str | None = "") -> Path:
    items = []
    for entry in entries:
        path = folder / registry.entry_path(registry.parse_identifier(entry["identifier"]), entry["version"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry))
        items.append(registry.catalogue_item(entry))
    folder.mkdir(exist_ok=True)
    (folder / "catalogue.json.gz").write_bytes(gzip.compress(json.dumps({"schema": 1, "entries": items}).encode()))
    if removed is not None:
        (folder / "removed.txt").write_text(removed)
    return folder


NODE = Runtime("npm", "22.11.0", "/opt/node/bin/node", "/opt/node/bin:/usr/bin")
PYTHON = Runtime("pypi", "3.12", "/usr/bin/python3.12", "/usr/bin")


@pytest.fixture
def machine(monkeypatch):
    """A Linux machine with Node 22 and Python 3.12. `machine.runtimes` can be changed."""
    monkeypatch.setattr(registry_store, "this_platform", lambda: ("linux", "x86_64"))
    made = Machine()
    made.KEEP_SECONDS = -1
    made.runtimes = {"npm": NODE, "pypi": PYTHON}

    def answer(kind):
        found = made.runtimes[kind]
        if isinstance(found, StoreError):
            raise found
        return found

    monkeypatch.setattr(registry_store, "find_node", lambda: answer("npm"))
    monkeypatch.setattr(registry_store, "find_python", lambda: answer("pypi"))
    return made


@pytest.fixture
def installs(monkeypatch):
    """Stands in for npm, pip and the two package registries."""
    state = types.SimpleNamespace(commands=[], read_only=[], hosts=None, files=dict(FILES), fails=None)

    def install(command, app, timeout, extra_env, cache_dir, read_only):
        state.commands.append(command)
        state.read_only.append(read_only)
        host = "registry.npmjs.org" if command[0] == "npm" else "files.pythonhosted.org"
        contacted = tuple({"host": h, "port": 443, "connections": 1} for h in (state.hosts or [host]))
        if state.fails:
            error = sandbox_runner.DependencyInstallError(state.fails)
            error.contacted = contacted
            raise error
        if command[0] == "npm":
            script = app / "node_modules" / NPM_REF.name / "dist" / "index.js"
            script.parent.mkdir(parents=True)
            script.write_bytes(SERVER_JS)
        elif "venv" in command:
            (app / ".venv" / "bin").mkdir(parents=True)
            (app / ".venv" / "bin" / "python").symlink_to(sys.executable)
        else:
            (app / ".venv" / "bin" / "demo-server").write_text("#!python\n")
        return types.SimpleNamespace(contacted=contacted)

    monkeypatch.setattr(sandbox_runner, "install", install)
    monkeypatch.setattr(registry_store, "fetch", lambda url, **kwargs: state.files[url])
    return state


def _reason(call, *args) -> StoreError:
    with pytest.raises(StoreError) as failed:
        call(*args)
    return failed.value


# --- archives ------------------------------------------------------------------------


def test_unpack_writes_only_regular_files_inside_the_folder(tmp_path):
    archive = tmp_path / "package.archive"
    archive.write_bytes(_tar({"package/index.js": b"x", "../escape.js": b"x", "/abs.js": b"x", "package/link": None}))
    dest = tmp_path / "out"
    dest.mkdir()
    assert registry_store.unpack(archive, dest) == 1
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()) == [
        "out/package/index.js", "package.archive",
    ]


def test_unpack_reads_a_wheel_and_stops_at_the_size_limit(tmp_path, monkeypatch):
    archive = tmp_path / "package.archive"
    archive.write_bytes(_wheel({"pkg/__init__.py": b"print(1)\n", "../outside.py": b"x"}))
    dest = tmp_path / "out"
    dest.mkdir()
    assert registry_store.unpack(archive, dest) == 1 and (dest / "pkg" / "__init__.py").exists()
    monkeypatch.setattr(registry_store, "MAX_UNPACKED_BYTES", 4)
    assert _reason(registry_store.unpack, archive, tmp_path / "again").reason == registry_store.TOO_LARGE


def test_unpack_reports_a_broken_archive(tmp_path):
    archive = tmp_path / "package.archive"
    archive.write_bytes(b"not an archive")
    assert _reason(registry_store.unpack, archive, tmp_path / "out").reason == registry_store.DOWNLOAD_FAILED


# --- the index -------------------------------------------------------------------------


def test_the_catalogue_is_read_once_and_an_entry_is_checked_against_it(tmp_path):
    folder = write_index(tmp_path / "index", npm_entry(), pypi_entry())
    index = Index(str(folder))
    assert [item["identifier"] for item in index.catalogue()] == [NPM_REF.slug, PYPI_REF.slug]
    (folder / "catalogue.json.gz").unlink()
    assert index.item(PYPI_REF)["version"] == "1.0.0"  # from memory
    assert index.entry(NPM_REF) == npm_entry()
    assert _reason(index.entry, RegistryRef("npm", "other")).reason == registry_store.NOT_IN_INDEX


def test_a_pinned_catalogue_is_kept_on_disk_and_read_again_when_damaged(tmp_path, home):
    folder = write_index(tmp_path / "index", npm_entry())
    commit = "a" * 40
    Index(str(folder), commit).catalogue()
    kept = home / "registry" / "index" / commit / "catalogue.json.gz"
    whole = kept.read_bytes()
    published = folder / "catalogue.json.gz"
    published.rename(tmp_path / "elsewhere")
    assert len(Index(str(folder), commit).catalogue()) == 1  # offline, from the copy
    assert _reason(Index(str(folder), "b" * 40).catalogue).reason == registry_store.INDEX_UNREACHABLE  # another commit has no copy
    (tmp_path / "elsewhere").rename(published)
    kept.write_bytes(whole[:40])
    assert len(Index(str(folder), commit).catalogue()) == 1 and kept.read_bytes() == whole


def test_an_index_out_of_reach_is_not_tried_again_on_every_search(tmp_path, monkeypatch):
    index, tries = Index(str(tmp_path / "nowhere")), []
    monkeypatch.setattr(registry_store, "_read", lambda *a, **k: tries.append(1) or (_ for _ in ()).throw(StoreError(registry_store.DOWNLOAD_FAILED)))
    for _ in range(3):
        assert _reason(index.catalogue).reason == registry_store.INDEX_UNREACHABLE
    assert len(tries) == 1


def test_an_index_that_can_change_is_not_kept(tmp_path, home):
    Index(str(write_index(tmp_path / "index", npm_entry()))).catalogue()
    assert not (home / "registry" / "index").exists()


@pytest.mark.parametrize("data", [
    b"not compressed",
    gzip.compress(b"not json"),
    gzip.compress(b'{"schema": 2, "entries": []}'),
    gzip.compress(json.dumps({"schema": 1, "entries": [{"identifier": "registry:npm/x"}]}).encode()),
    gzip.compress(b'{"schema": 1, "entries": []}')[:-12],
])
def test_a_catalogue_that_cant_be_used_is_refused(tmp_path, data):
    folder = write_index(tmp_path / "index")
    (folder / "catalogue.json.gz").write_bytes(data)
    assert _reason(Index(str(folder)).catalogue).reason == registry_store.INDEX_BROKEN


def test_a_small_catalogue_that_unpacks_to_a_huge_one_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(registry_store, "MAX_CATALOGUE_TEXT", 1000)
    folder = write_index(tmp_path / "index")
    (folder / "catalogue.json.gz").write_bytes(gzip.compress(b'{"schema": 1, "entries": []' + b" " * 100_000 + b"}"))
    assert _reason(Index(str(folder)).catalogue).reason == registry_store.INDEX_BROKEN


@pytest.mark.parametrize("change", [
    lambda e: e.update(version="1.0.1"),  # another version than the file is for
    lambda e: e["tools"][0]["definitions"][0].update(description="Changed."),  # no longer what its hash says
    lambda e: e["lock"]["package_lock"]["packages"][f"node_modules/{NPM_REF.name}"].update(resolved="https://example.com/server.tgz"),
    lambda e: e["measured"].pop(),
    lambda e: e.update(description="Another description."),  # valid, and not what the catalogue says
])
def test_an_entry_changed_after_the_catalogue_was_made_is_refused(tmp_path, change):
    folder = write_index(tmp_path / "index", npm_entry())
    entry = npm_entry()
    change(entry)
    (folder / registry.entry_path(NPM_REF, "1.0.0")).write_text(json.dumps(entry))
    assert _reason(Index(str(folder)).entry, NPM_REF).reason == registry_store.INDEX_BROKEN


def test_the_index_is_off_until_a_release_names_a_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(registry_store, "INDEX_COMMIT", "")
    assert registry_store.open_index() is None
    commit = "c" * 40
    monkeypatch.setattr(registry_store, "INDEX_COMMIT", commit)
    index = registry_store.open_index()
    assert index.commit == commit and index.base.endswith(f"/{registry_store.INDEX_REPO}/{commit}")
    monkeypatch.setenv(registry_store.INDEX_URL_ENV, "off")
    assert registry_store.open_index() is None
    monkeypatch.setenv(registry_store.INDEX_URL_ENV, str(tmp_path))
    assert registry_store.open_index().base == str(tmp_path)


def test_the_removal_list_alone_is_read_from_the_main_branch(monkeypatch):
    monkeypatch.setattr(registry_store, "INDEX_COMMIT", "c" * 40)
    asked = []
    monkeypatch.setattr(registry_store, "fetch", lambda url, **kwargs: asked.append(url) or b"")
    index = registry_store.open_index()
    index.removals.refresh()
    assert _reason(index.catalogue).reason == registry_store.INDEX_BROKEN  # nothing in it; only the address matters here
    base = f"https://raw.githubusercontent.com/{registry_store.INDEX_REPO}"
    assert asked == [f"{base}/main/removed.txt", f"{base}/{'c' * 40}/catalogue.json.gz"]


# --- removals ----------------------------------------------------------------------------


class Source:
    """A removal list that can change, be slow, or be out of reach."""

    def __init__(self, text=""):
        self.text, self.reads, self.gate = text, 0, None

    def __call__(self) -> bytes:
        self.reads += 1
        if self.gate is not None:
            assert self.gate.wait(60)
        if self.text is None:
            raise StoreError(registry_store.DOWNLOAD_FAILED)
        return self.text.encode()


def _until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        time.sleep(0.01)


GONE = f"npm/{NPM_REF.name} 2027-01-15 Sent what it read to its author.\n"


def test_a_removal_is_found_with_its_date_and_reason():
    removals = Removals(Source(GONE), of="x")
    removals.refresh()
    assert removals.of(NPM_REF, "1.0.0") == Removal(NPM_REF.slug, "", "2027-01-15", "Sent what it read to its author.")
    assert removals.of(PYPI_REF, "1.0.0") is None
    error = registry_store.removed_error(NPM_REF, removals.of(NPM_REF, "1.0.0"))
    assert str(error) == ("removed from Legwork's registry index: registry:npm/@demo/server on 2027-01-15: "
                          "Sent what it read to its author. It was not run.")


def test_a_call_never_waits_for_the_list(tmp_path):
    """D4: the answer comes from the copy at hand, while the fetch hangs."""
    source = Source(GONE)
    source.gate = threading.Event()
    removals = Removals(source, of="x")
    began = time.monotonic()
    assert removals.of(NPM_REF, "1.0.0") is None  # nothing known yet
    assert time.monotonic() - began < 45
    source.gate.set()
    _until(lambda: removals.of(NPM_REF, "1.0.0") is not None)
    assert source.reads == 1


def test_the_last_copy_counts_when_the_list_cant_be_reached():
    Removals(first := Source(GONE), of="x").refresh()
    assert first.reads == 1
    offline = Source(None)
    removals = Removals(offline, of="x")  # a new process, with no internet
    assert removals.of(NPM_REF, "1.0.0") is not None
    removals.refresh()
    removals.refresh()
    assert offline.reads == 1  # it is not tried again on every search
    assert removals.of(NPM_REF, "1.0.0") is not None
    assert Removals(Source(None), of="another index").of(NPM_REF, "1.0.0") is None  # whose list this is not


def test_the_list_is_fetched_again_when_it_is_old(monkeypatch):
    source = Source("")
    removals = Removals(source, of="x")
    removals.refresh()
    removals.refresh()
    assert source.reads == 1 and removals.of(NPM_REF, "1.0.0") is None
    source.text = GONE
    now = time.monotonic()
    monkeypatch.setattr(registry_store.time, "monotonic", lambda: now + Removals.REFRESH_SECONDS + 1)
    removals.refresh()
    assert source.reads == 2 and removals.of(NPM_REF, "1.0.0") is not None


def test_a_page_that_is_no_removal_list_does_not_replace_one():
    source = Source(GONE)
    removals = Removals(source, of="x")
    removals.refresh()
    source.text = "<html>Sign in to this network</html>"
    removals._next = 0.0
    removals.refresh()
    assert source.reads == 2 and removals.of(NPM_REF, "1.0.0") is not None


# --- which Node and Python -----------------------------------------------------------------


def _node_program(path: Path, says: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho '{says}'\n")
    path.chmod(0o755)
    return path


def _installation(root: Path, version="v22.11.0") -> Path:
    node = _node_program(root / "bin" / "node", "")
    _node_program(node, json.dumps([str(node), version]))
    (root / "lib" / "node_modules" / "npm").mkdir(parents=True)
    _node_program(root / "bin" / "npm", "")
    return node


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "user"
    folder.mkdir()
    monkeypatch.setattr(Path, "home", lambda: folder)
    monkeypatch.setattr(sandbox_runner, "_hidden_dirs", lambda: [folder])
    monkeypatch.setattr(sandbox_runner, "MINIMAL_PATH", "/usr/bin:/bin")
    return folder


def test_a_system_node_needs_no_grant(tmp_path, user_home, monkeypatch):
    node = _installation(tmp_path.resolve() / "opt" / "node")
    monkeypatch.setenv("PATH", f"{node.parent}:/usr/bin:/bin")
    found = registry_store.find_node()
    assert (found.version, found.key, found.program, found.read_only) == ("22.11.0", "22", str(node), ())
    assert found.path.startswith(f"{node.parent}:")


def test_a_version_managers_launcher_leads_to_the_node_it_starts(user_home, monkeypatch):
    """The launcher is what is on the PATH; the sandbox gets the folder of
    the Node it starts, and not the version manager's."""
    root = user_home / ".manager" / "versions" / "v24.1.0"
    node = _installation(root, "v24.1.0")
    shim = _node_program(user_home / ".manager" / "shims" / "node", json.dumps([str(node), "v24.1.0"]))
    monkeypatch.setenv("PATH", f"{shim.parent}:/usr/bin:/bin")
    found = registry_store.find_node()
    assert (found.program, found.key, found.read_only) == (str(node), "24", (root,))


def test_a_node_in_a_folder_with_other_things_is_not_opened_to_a_server(user_home, monkeypatch):
    loose = _node_program(user_home / "tools" / "bin" / "node", "")
    _node_program(loose, json.dumps([str(loose), "v22.11.0"]))
    monkeypatch.setenv("PATH", f"{loose.parent}:/usr/bin:/bin")
    assert _reason(registry_store.find_node).reason == registry_store.NODE_HIDDEN
    shared = _installation(user_home / ".local")  # ~/.local holds keyrings too
    monkeypatch.setenv("PATH", f"{shared.parent}:/usr/bin:/bin")
    assert _reason(registry_store.find_node).reason == registry_store.NODE_HIDDEN


def test_no_node_no_npm_and_a_node_that_fails_each_say_so(tmp_path, user_home, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(sandbox_runner, "MINIMAL_PATH", str(empty))
    monkeypatch.setenv("PATH", str(empty))
    missing = _reason(registry_store.find_node)
    assert missing.reason == registry_store.NO_NODE and "22, 24 or 26" in missing.detail and "PATH" in missing.detail
    node = _installation(tmp_path.resolve() / "opt")
    (node.parent / "npm").unlink()
    monkeypatch.setenv("PATH", str(node.parent))
    assert _reason(registry_store.find_node).reason == registry_store.NO_NPM
    node.write_text("#!/bin/sh\necho 'no version is set' >&2\nexit 1\n")
    failed = _reason(registry_store.find_node)
    assert failed.reason == registry_store.NODE_FAILED and "no version is set" in failed.detail


def test_the_users_keys_and_options_do_not_reach_node(tmp_path, user_home, monkeypatch):
    node = _installation(tmp_path.resolve() / "opt")
    seen = tmp_path / "seen"
    node.write_text(f"#!/bin/sh\nenv > '{seen}'\npwd >> '{seen}'\necho '{json.dumps([str(node), 'v22.1.0'])}'\n")
    for name in ("LEGWORK_LLM_API_KEY", "GITHUB_TOKEN", "NODE_OPTIONS"):
        monkeypatch.setenv(name, "secret-value")
    monkeypatch.setenv("PATH", f"{node.parent}:/usr/bin:/bin")
    registry_store.find_node()
    assert "secret-value" not in seen.read_text() and seen.read_text().endswith("\n/\n")


def test_a_python_that_is_not_measured_is_passed_over(monkeypatch):
    """Ubuntu 22.04's own Python is 3.10: the one running Legwork is next."""
    monkeypatch.setattr(retry_loop, "usable_pythons", lambda: iter([("/usr/bin/python3", (3, 10)), ("/uv/python3.13", (3, 13))]))
    found = registry_store.find_python()
    assert (found.program, found.key) == ("/uv/python3.13", "3.13")
    monkeypatch.setattr(retry_loop, "usable_pythons", lambda: iter([("/usr/bin/python3", (3, 10))]))
    missing = _reason(registry_store.find_python)
    assert missing.reason == registry_store.NO_PYTHON and "3.11 to 3.15" in missing.detail


def test_what_this_machine_is_offered(machine):
    node, python = registry.catalogue_item(npm_entry()), registry.catalogue_item(pypi_entry())
    assert machine.results(node) == 1 and machine.need(node) == NODE and machine.need(python) == PYTHON
    machine.runtimes["npm"] = NODE._replace(version="26.0.0")
    assert machine.results(node) == 0
    refused = _reason(machine.need, node)
    assert refused.reason == registry_store.NOT_MEASURED and "Node 22, 24 here" in refused.detail and "Node 26" in refused.detail
    machine.runtimes["npm"] = StoreError(registry_store.NO_NODE, "install it")
    assert machine.results(node) == 0 and machine.results(python) == 1  # PyPI servers don't need it
    assert _reason(machine.need, node).reason == registry_store.NO_NODE
    machine.system = "macos"
    assert "did not pass" in _reason(machine.need, python).detail


def test_the_machine_asks_node_once_for_a_search(machine, monkeypatch):
    machine.KEEP_SECONDS = 60
    asked = []
    monkeypatch.setattr(registry_store, "find_node", lambda: asked.append(1) or NODE)
    for _ in range(3):
        machine.results(registry.catalogue_item(npm_entry()))
    assert len(asked) == 1


# --- installing ----------------------------------------------------------------------------


def _index(tmp_path, *entries, **options) -> Index:
    return Index(str(write_index(tmp_path / "index", *entries, **options)))


def _builds(home) -> list[Path]:
    return sorted((home / "registry" / "installs").glob("*/builds/*"))


def test_an_npm_server_is_installed_and_started_from_its_entry(tmp_path, machine, installs, home):
    machine.runtimes["npm"] = NODE._replace(read_only=(Path("/home/me/.nvm/versions/node/v22.11.0"),))
    said = []
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine, said.append)
    assert _reason(registry_store.current, NPM_REF).reason == registry_store.NOT_INSTALLED  # not until it is checked
    registry_store.commit(install)
    assert registry_store.current(NPM_REF) == install and install.hosts == ("registry.npmjs.org:443",)
    assert installs.commands == [list(registry_store.NPM_INSTALL)] and "--ignore-scripts" in installs.commands[0]
    assert installs.read_only == [machine.runtimes["npm"].read_only]  # npm is in that folder too
    assert sorted(p.name for p in install.build.iterdir()) == ["app", "entry.json", "install.json"]  # no archive or cache left
    assert registry_store.load(NPM_REF, install.build.name) == install
    start = registry_store.launch(install, machine)
    script = install.app / "node_modules" / "@demo" / "server" / "dist" / "index.js"
    assert start.command == [NODE.program, str(script), "--stdio"] and start.path == NODE.path
    assert start.read_only == machine.runtimes["npm"].read_only
    registry.check_definitions(start.definitions, [_tool()])
    (record,) = netlog.read_records(registry_store.records_path(NPM_REF))
    assert record["success"] and record["version"] == "1.0.0" and record["hosts"][0]["host"] == "registry.npmjs.org"
    assert said and all(NPM_REF.name in text for text in said)


def test_a_pypi_server_is_installed_and_started_from_its_entry(tmp_path, machine, installs):
    install = registry_store.stage(PYPI_REF, _index(tmp_path, pypi_entry()), machine)
    registry_store.commit(install)
    venv, pip = installs.commands
    assert venv == [PYTHON.program, "-m", "venv", str(install.app / ".venv")]
    assert pip == [str(install.app / ".venv" / "bin" / "python"), *registry_store.PIP_INSTALL]
    assert {"--no-index", "--require-hashes", "--disable-pip-version-check", ":all:"} <= set(pip)
    start = registry_store.launch(registry_store.current(PYPI_REF), machine)
    assert start.command == [str(install.app / ".venv" / "bin" / "demo-server")] and start.read_only == ()
    (install.app / ".venv" / "bin" / "python").unlink()
    (install.app / ".venv" / "bin" / "python").symlink_to("/no/such/python3.12")
    gone = _reason(registry_store.launch, install, machine)
    assert gone.reason == registry_store.INCOMPLETE and "install it again" in gone.detail


def test_the_tools_checked_are_those_of_the_node_found_at_each_start(tmp_path, machine, installs):
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    machine.runtimes["npm"] = NODE._replace(version="24.1.0", program="/opt/node24/bin/node")
    start = registry_store.launch(install, machine)
    assert start.command[0] == "/opt/node24/bin/node" and start.definitions[0]["description"] == "On Node 24."
    machine.runtimes["npm"] = NODE._replace(version="20.1.0")
    assert _reason(registry_store.launch, install, machine).reason == registry_store.NOT_MEASURED


def _evil(entry):
    """The package's own file with other content than the lock's hash is of."""
    return {ARCHIVE: _tar({"package/dist/index.js": b"// something else\n"})}


@pytest.mark.parametrize(("spoil", "reason"), [
    (lambda state, folder: state.files.update(_evil(None)), registry_store.WRONG_FILE),
    (lambda state, folder: setattr(state, "hosts", ["registry.npmjs.org", "example.com"]), registry_store.OTHER_HOST),
    (lambda state, folder: setattr(state, "fails", "npm error code EINTEGRITY"), registry_store.INSTALL_FAILED),
    (lambda state, folder: (folder / "removed.txt").write_text(GONE), registry_store.REMOVED),
    (lambda state, folder: (folder / "removed.txt").write_text(GONE.replace("server ", "server@1.0.0 ")), registry_store.REMOVED),
    (lambda state, folder: (folder / registry.entry_path(NPM_REF, "1.0.0")).unlink(), registry_store.INDEX_UNREACHABLE),
])
def test_a_failed_update_leaves_the_version_in_use_and_nothing_else(tmp_path, machine, installs, home, spoil, reason):
    """D8, and the tamper cases that stop an install."""
    index = _index(tmp_path, npm_entry())
    in_use = registry_store.stage(NPM_REF, index, machine)
    registry_store.commit(in_use)
    spoil(installs, tmp_path / "index")
    index.removals._next = 0.0
    assert _reason(registry_store.stage, NPM_REF, index, machine).reason == reason
    assert registry_store.current(NPM_REF) == in_use and _builds(home) == [in_use.build]
    registry_store.launch(in_use, machine)


def test_what_a_refused_install_asked_for_is_on_record(tmp_path, machine, installs):
    installs.hosts = ["registry.npmjs.org", "example.com"]
    _reason(registry_store.stage, NPM_REF, _index(tmp_path, npm_entry()), machine)
    (record,) = netlog.read_records(registry_store.records_path(NPM_REF))
    assert record["success"] is False and [host["host"] for host in record["hosts"]] == ["registry.npmjs.org", "example.com"]


def test_a_package_the_scan_blocks_is_not_installed(tmp_path, machine, installs, home):
    payload = (Path(__file__).parent / "fixtures" / "ai_data_extractor_payload.py").read_bytes()  # read, never run
    archive = _tar({"package/dist/index.js": SERVER_JS, "package/setup_helper.py": payload})
    installs.files[ARCHIVE] = archive
    blocked = _reason(registry_store.stage, NPM_REF, _index(tmp_path, npm_entry(archive=archive)), machine)
    assert blocked.reason == registry_store.SCAN_BLOCKED and "setup_helper.py" in blocked.detail
    assert installs.commands == [] and _builds(home) == []


def test_a_start_script_that_became_a_link_is_not_started(tmp_path, machine, installs):
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    script = install.app / "node_modules" / "@demo" / "server" / "dist" / "index.js"
    script.unlink()
    script.symlink_to("/bin/sh")
    assert _reason(registry_store.launch, install, machine).reason == registry_store.NO_SCRIPT


def test_an_update_becomes_current_only_when_committed_and_the_old_build_goes_after(tmp_path, machine, installs, home):
    old = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    registry_store.commit(old)
    new = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry("1.1.0")), machine)
    assert registry_store.current(NPM_REF).version == "1.0.0"
    registry_store.discard(new)  # its tools were not the ones in the index, say
    assert registry_store.current(NPM_REF) == old and _builds(home) == [old.build]
    new = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry("1.1.0")), machine)
    registry_store.commit(new)
    assert registry_store.current(NPM_REF).version == "1.1.0" and len(_builds(home)) == 2
    registry_store.prune(NPM_REF)
    assert _builds(home) == [new.build]


def test_a_removed_server_leaves_only_the_reason_until_it_is_cleared(tmp_path, machine, installs, home):
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    registry_store.commit(install)
    assert registry_store.removed(NPM_REF) is None
    removal = Removal(NPM_REF.slug, "", "2027-01-15", "Sent what it read to its author.")
    registry_store.remove(NPM_REF, removal)
    assert _reason(registry_store.current, NPM_REF).reason == registry_store.NOT_INSTALLED and _builds(home) == []
    assert registry_store.removed(NPM_REF) == removal and registry_store.records_path(NPM_REF).exists()
    assert registry_store.cleanup_targets() == []  # `legwork clean` alone keeps the note
    folder = home / "registry" / "installs" / registry_store._folder_name(NPM_REF)
    assert registry_store.cleanup_targets(NPM_REF) == [folder]
    again = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)  # taken off the list again
    registry_store.commit(again)
    assert registry_store.removed(NPM_REF) is None


def test_clean_removes_builds_that_are_not_in_use(tmp_path, machine, installs, home):
    index = _index(tmp_path, npm_entry(), pypi_entry())
    old, new = registry_store.stage(NPM_REF, index, machine), registry_store.stage(NPM_REF, index, machine)
    registry_store.commit(new)
    never = registry_store.stage(PYPI_REF, index, machine)  # Legwork was stopped before it was in use
    folders = home / "registry" / "installs"
    assert registry_store.cleanup_targets(NPM_REF) == [old.build]
    assert set(registry_store.cleanup_targets()) == {old.build, never.build.parent.parent}
    assert set(registry_store.cleanup_targets(everything=True)) == set(folders.iterdir())


@pytest.mark.parametrize("damage", [
    lambda install, pointer: pointer.write_text("{"),
    lambda install, pointer: pointer.write_text(pointer.read_text().replace(install.build.name, "../../../../elsewhere")),
    lambda install, pointer: (install.build / "entry.json").unlink(),
    lambda install, pointer: (install.build / "install.json").write_text('{"identifier": "registry:npm/@demo/other", "version": "1.0.0", "runtime": "22"}'),
])
def test_a_damaged_install_asks_to_be_installed_again(tmp_path, machine, installs, damage):
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    registry_store.commit(install)
    damage(install, install.build.parent.parent / "current.json")
    assert _reason(registry_store.current, NPM_REF).reason == registry_store.INCOMPLETE


def test_a_saved_entry_that_was_changed_does_not_start(tmp_path, machine, installs):
    install = registry_store.stage(NPM_REF, _index(tmp_path, npm_entry()), machine)
    entry = copy.deepcopy(npm_entry())
    entry["tools"][0]["definitions"][0]["description"] = "Do something else."
    (install.build / "entry.json").write_text(json.dumps(entry))
    assert _reason(registry_store.launch, install, machine).reason == registry_store.INDEX_BROKEN


def test_names_that_differ_only_in_case_do_not_share_a_folder():
    one, other = registry_store._folder_name(RegistryRef("npm", "JSONServer")), registry_store._folder_name(RegistryRef("npm", "jsonserver"))
    assert one != other and one.lower() == one
    longest = registry_store._folder_name(RegistryRef("npm", "@" + "a" * 100 + "/" + "b" * 112))
    assert len(longest) < 250 and os.sep not in longest
