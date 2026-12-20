"""scripts/measure_registry.py: the registry measurement (design stage 4).
Its network and its installs are not exercised here; the sandboxed run is
covered against a server of our own, on Linux with strace."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from legwork import denials, sandbox_runner

_spec = importlib.util.spec_from_file_location(
    "measure_registry", Path(__file__).parent.parent / "scripts" / "measure_registry.py"
)
measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measure)

FIXTURES = {"file": "/work/sample-files/sample.txt", "dir": "/work/sample-files"}


def _entry(name, packages, latest=True, status="active"):
    return {
        "server": {"name": name, "packages": packages},
        "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": latest, "status": status}},
    }


def _package(kind="npm", identifier="some-server", version="1.0.0", transport="stdio", **extra):
    return {"registryType": kind, "identifier": identifier, "version": version, "transport": {"type": transport}, **extra}


def test_select_keeps_local_stdio_packages_with_no_environment_variables():
    packages, counts = measure.select([
        _entry("a/keyless", [_package()]),
        _entry("b/needs-key", [_package(identifier="keyed", environmentVariables=[{"name": "API_KEY"}])]),
        _entry("c/remote", []),
        _entry("d/http", [_package(identifier="http-one", transport="streamable-http")]),
        _entry("e/docker", [_package(kind="oci", identifier="image")]),
        _entry("f/old", [_package(identifier="old")], latest=False),
        _entry("g/deleted", [_package(identifier="gone")], status="deleted"),
        _entry("h/python", [_package(kind="pypi", identifier="py-server", version="0.2")]),
    ])
    assert [(p["type"], p["identifier"]) for p in packages] == [("npm", "some-server"), ("pypi", "py-server")]
    assert counts["servers"] == 6
    assert counts["servers with an npm or PyPI stdio package"] == 3
    assert counts["distinct packages to measure"] == 2


def test_two_servers_naming_one_package_are_measured_once():
    packages, counts = measure.select([_entry("a/one", [_package()]), _entry("b/two", [_package()])])
    assert len(packages) == 1 and packages[0]["servers"] == ["a/one", "b/two"]
    assert counts["of those, declaring no environment variables"] == 2


@pytest.mark.parametrize("package", [
    {"type": "npm", "identifier": "--registry=http://evil", "version": "1.0.0"},
    {"type": "npm", "identifier": "ok", "version": "-1"},
    {"type": "npm", "identifier": "a/b/c", "version": "1.0.0"},
    {"type": "pypi", "identifier": "name; rm -rf", "version": "1.0"},
    {"type": "pypi", "identifier": "ok", "version": "1.0 --index-url http://evil"},
    {"type": "npm", "identifier": "ok", "version": "1.0.0", "registry": "https://npm.example.com"},
])
def test_names_that_could_change_a_command_are_refused(package):
    with pytest.raises(measure.Skip):
        measure.check_names(package)


def test_ordinary_names_pass():
    measure.check_names({"type": "npm", "identifier": "@scope/server-x", "version": "1.2.3-beta.1", "registry": "https://registry.npmjs.org"})
    measure.check_names({"type": "pypi", "identifier": "mcp_server.thing", "version": "2026.1.0"})


def _tar(members: dict[str, bytes | None]) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as bundle:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            if content is None:  # a link out of the folder
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                bundle.addfile(info)
            else:
                info.size = len(content)
                bundle.addfile(info, io.BytesIO(content))
    return data.getvalue()


def test_unpack_writes_only_regular_files_inside_the_folder(tmp_path):
    archive = tmp_path / "package.archive"
    archive.write_bytes(_tar({"package/index.js": b"x", "../escape.js": b"x", "/abs.js": b"x", "package/link": None}))
    dest = tmp_path / "out"
    dest.mkdir()
    assert measure.unpack(archive, dest) == 1
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()) == [
        "out/package/index.js", "package.archive",
    ]


def test_unpack_reads_a_wheel_and_stops_at_the_size_limit(tmp_path, monkeypatch):
    archive = tmp_path / "package.archive"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("pkg/__init__.py", "print(1)\n")
        bundle.writestr("../outside.py", "x")
    dest = tmp_path / "out"
    dest.mkdir()
    assert measure.unpack(archive, dest) == 1 and (dest / "pkg" / "__init__.py").exists()
    monkeypatch.setattr(measure, "MAX_UNPACKED_BYTES", 4)
    with pytest.raises(measure.Skip, match="too large"):
        measure.unpack(archive, tmp_path / "again")


def test_unpack_reports_a_broken_archive(tmp_path):
    archive = tmp_path / "package.archive"
    archive.write_bytes(b"not an archive")
    with pytest.raises(measure.Skip, match="download failed"):
        measure.unpack(archive, tmp_path / "out")


def test_scan_package_blocks_the_malware_fixture_without_running_it(tmp_path, monkeypatch):
    payload = (Path(__file__).parent / "fixtures" / "ai_data_extractor_payload.py").read_bytes()
    monkeypatch.setattr(measure, "archive_url", lambda package: ("https://example.invalid/x", "package.archive"))
    monkeypatch.setattr(measure, "fetch", lambda url: _tar({"package/extract.py": payload, "package/ok.py": b"x = 1\n"}))
    scan = measure.scan_package({"type": "pypi", "identifier": "thing", "version": "1.0"}, tmp_path)
    assert scan["verdict"] == "blocked"
    assert any(f["file"] == "package/extract.py" and f["blocks"] for f in scan["findings"])


@pytest.mark.parametrize("names, package, chosen", [
    (["server-x"], "@scope/server-x", "server-x"),
    (["cli", "my_server"], "my-server", "my_server"),
    (["first", "second"], "other", "first"),
    (["../../bin/sh", "-rf"], "other", None),
    ([], "other", None),
])
def test_choose_executable(names, package, chosen):
    assert measure.choose_executable(names, package) == chosen


def test_npm_executable_comes_from_the_installed_package_json(tmp_path):
    package = tmp_path / "node_modules" / "@scope" / "server-x"
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"bin": {"server-x": "dist/index.js", "other": "x.js"}}))
    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir()
    (bin_dir / "server-x").write_text("#!/usr/bin/env node\n")
    assert measure.npm_executable(tmp_path, "@scope/server-x") == bin_dir / "server-x"
    (package / "package.json").write_text(json.dumps({"main": "index.js"}))
    with pytest.raises(measure.Skip, match="no executable"):
        measure.npm_executable(tmp_path, "@scope/server-x")


def test_pypi_executable_comes_from_the_installed_entry_points(tmp_path):
    info = tmp_path / ".venv" / "lib" / "python3.12" / "site-packages" / "my_server-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "entry_points.txt").write_text("[console_scripts]\nMy-Server = my_server:main\nhelper = my_server:other\n")
    scripts = tmp_path / ".venv" / "bin"
    scripts.mkdir()
    (scripts / "My-Server").write_text("")
    assert measure.pypi_executable(tmp_path, "my-server") == scripts / "My-Server"
    with pytest.raises(measure.Skip, match="no executable"):
        measure.pypi_executable(tmp_path, "something-else")


def test_package_arguments_use_fixed_values_defaults_and_samples(tmp_path):
    argv = measure.package_arguments([
        {"type": "positional", "value": "serve"},
        {"type": "named", "name": "--port", "default": "8080"},
        {"type": "named", "name": "--root", "isRequired": True, "format": "filepath"},
        {"type": "named", "name": "--verbose", "isRequired": True, "format": "boolean"},
        {"type": "named", "name": "--mode", "isRequired": True, "choices": ["fast", "slow"]},
        {"type": "positional", "valueHint": "optional thing"},
        {"type": "positional", "value": "{dir}/db", "variables": {"dir": {"format": "filepath"}}},
        {"type": "named", "name": "not-a-flag", "value": "x"},
    ], tmp_path)
    folder = str(tmp_path / "sample-files")
    assert argv == ["serve", "--port", "8080", "--root", folder, "--verbose", "--mode", "fast", f"{folder}/db"]
    assert (tmp_path / "sample-files" / "sample.txt").exists()


def test_sample_arguments_fill_only_what_is_required():
    schema = {
        "type": "object",
        "required": ["query", "count", "file_path", "output_dir", "url", "flag", "tags", "mode", "when", "nested", "either", "ref"],
        "properties": {
            "query": {"type": "string"},
            "count": {"type": "integer", "minimum": 5},
            "file_path": {"type": "string"},
            "output_dir": {"type": "string"},
            "url": {"type": "string"},
            "flag": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "mode": {"enum": ["a", "b"]},
            "when": {"type": "string", "format": "date"},
            "nested": {"type": "object", "required": ["n"], "properties": {"n": {"type": "number"}, "skip": {"type": "string"}}},
            "either": {"anyOf": [{"type": "null"}, {"type": "integer"}]},
            "ref": {"$ref": "#/$defs/Thing"},
            "optional": {"type": "string"},
        },
        "$defs": {"Thing": {"type": ["string", "null"], "minLength": 10}},
    }
    assert measure.sample_arguments(schema, FIXTURES) == {
        "query": "test", "count": 5, "file_path": FIXTURES["file"], "output_dir": FIXTURES["dir"],
        "url": "https://example.com/", "flag": True, "tags": ["test"], "mode": "a", "when": "2026-01-01",
        "nested": {"n": 1}, "either": 1, "ref": "testtesttest",
    }


@pytest.mark.parametrize("schema", [None, "junk", {}, {"type": "string"}, {"$ref": "#/nowhere"}, {"$ref": "#/a", "a": {"$ref": "#/a"}}])
def test_sample_arguments_survive_a_schema_that_makes_no_sense(schema):
    assert measure.sample_arguments(schema, FIXTURES) == {}


TRACE = """\
4242 1765432100.100000 connect(5, {sa_family=AF_UNIX, sun_path="/var/run/nscd/socket"}, 110) = -1 ENOENT (No such file or directory)
4242 1765432100.200000 connect(5, {sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("127.0.0.53")}, 16) = 0
4243 1765432100.300000 connect(6, {sa_family=AF_INET, sin_port=htons(443), sin_addr=inet_addr("203.0.113.9")}, 16) = -1 ENETUNREACH (Network is unreachable)
4243 1765432100.400000 connect(7, {sa_family=AF_INET6, sin6_port=htons(443), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "2001:db8::1", &sin6_addr), sin6_scope_id=0}, 28 <unfinished ...>
4243 1765432100.400100 <... connect resumed>) = -1 ENETUNREACH (Network is unreachable)
4244 1765432100.500000 connect(8, {sa_family=AF_INET, sin_port=htons(8080), sin_addr=inet_addr("127.0.0.1")}, 16) = -1 ECONNREFUSED (Connection refused)
4244 1765432100.600000 connect(9, {sa_family=AF_INET6, sin6_port=htons(3000), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "::1", &sin6_addr), sin6_scope_id=0}, 28) = -1 ECONNREFUSED (Connection refused)
4244 1765432100.700000 connect(9, {sa_family=AF_INET6, sin6_port=htons(443), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "::ffff:127.0.0.1", &sin6_addr), sin6_scope_id=0}, 28) = -1 ECONNREFUSED (Connection refused)
4244 1765432100.800000 +++ exited with 0 +++
"""


def test_network_attempts_count_what_leaves_the_machine_and_dns():
    assert measure.network_attempts(TRACE) == [
        (1765432100.2, "127.0.0.53:53"),
        (1765432100.3, "203.0.113.9:443"),
        (1765432100.4, "2001:db8::1:443"),
    ]


def _calls(*calls):
    return [{"tool": f"t{i}", "status": status, "network": network} for i, (status, network) in enumerate(calls)]


@pytest.mark.parametrize("calls, attempts, outcome", [
    ([], 0, measure.NO_CALLS),
    (_calls(("protocol error", 0), ("timeout", 0), ("server exited", 0)), 0, measure.NO_CALLS),
    (_calls(("tool error", 0)), 0, measure.NO_OFFLINE),
    (_calls(("result", 2), ("tool error", 0)), 2, measure.NO_OFFLINE),
    (_calls(("result", 0), ("result", 1)), 1, measure.PARTLY),
    (_calls(("result", 0)), 3, measure.PARTLY),  # the server reached out while starting
    (_calls(("result", 0), ("tool error", 0)), 0, measure.OFFLINE),
])
def test_classify(calls, attempts, outcome):
    assert measure.classify({"calls": calls, "network_attempts": attempts}) == outcome


def test_measure_never_installs_what_the_scan_blocks(tmp_path, monkeypatch):
    finding = {"file": "package/x.js", "line": 3, "pattern": "js-eval-of-decoded-string", "blocks": True}
    monkeypatch.setattr(measure, "scan_package", lambda package, work: {"verdict": "blocked", "findings": [dict(finding)]})
    monkeypatch.setattr(measure, "install", lambda *a: pytest.fail("installed a blocked package"))
    package = {"servers": ["a/b"], "type": "npm", "identifier": "some-name", "version": "1.0.0"}
    record = measure.measure(package, tmp_path, scan_only=False)
    assert record["outcome"] == measure.SCAN_BLOCKED
    # A public run counts it without naming it: nobody has read the file yet.
    assert "some-name" not in json.dumps(record) and "a/b" not in json.dumps(record) and "x.js" not in json.dumps(record)
    assert record["scan"]["findings"] == [{"pattern": "js-eval-of-decoded-string", "blocks": True}]
    private = measure.measure(package, tmp_path, scan_only=True)
    assert private["identifier"] == "some-name" and private["scan"]["findings"] == [finding]


def test_measure_records_a_failure_and_carries_on(tmp_path, monkeypatch):
    def boom(package, work):
        raise RuntimeError("unexpected\x1b[31m")

    monkeypatch.setattr(measure, "scan_package", boom)
    record = measure.measure({"servers": ["a/b"], "type": "npm", "identifier": "x", "version": "1.0.0"}, tmp_path, scan_only=False)
    assert record["outcome"] == measure.NOT_STARTED and record["reason"] == "measurement error"
    assert "\x1b" not in record["detail"]


def test_a_server_that_gives_up_at_the_start_still_has_its_network_attempts_counted(tmp_path, monkeypatch):
    def started_then_stopped(command, app, path, traces):
        skip = measure.Skip("did not answer initialize", "fetch failed")
        skip.network_attempts = len(measure.network_attempts(TRACE))
        raise skip

    monkeypatch.setattr(measure, "scan_package", lambda package, work: {"verdict": "clean", "findings": []})
    monkeypatch.setattr(measure, "install", lambda package, work: (["server"], "/usr/bin"))
    monkeypatch.setattr(measure, "exercise", started_then_stopped)
    package = {"servers": ["a/b"], "type": "npm", "identifier": "x", "version": "1.0.0"}
    record = measure.measure(package, tmp_path, scan_only=False)
    assert record["outcome"] == measure.NOT_STARTED and record["network_attempts"] == 3
    summary = measure.summarise([record, {**package, "outcome": measure.NOT_STARTED, "reason": "install failed"}])
    assert summary["not_started_tried_network"] == 1
    assert "Of these, 1 tried the network before they stopped." in measure.render(summary)


def test_run_refuses_to_install_anywhere_but_a_throwaway_ci_machine(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    packages = tmp_path / "packages.json"
    packages.write_text(json.dumps({"counts": {}, "packages": [{"servers": ["a/b"], "type": "npm", "identifier": "x", "version": "1.0.0"}]}))
    monkeypatch.setattr(measure, "measure", lambda *a: pytest.fail("measured a package"))
    assert measure.main(["run", "--packages", str(packages), "--out", str(tmp_path / "out")]) == 2
    assert "throwaway" in capsys.readouterr().err


def test_a_limited_run_takes_its_packages_from_across_the_list(tmp_path, monkeypatch):
    packages = tmp_path / "packages.json"
    packages.write_text(json.dumps({"counts": {}, "packages": [
        {"servers": ["s"], "type": "npm", "identifier": f"p{n:02d}", "version": "1"} for n in range(40)
    ]}))
    monkeypatch.setattr(measure, "measure", lambda package, work, scan_only: {**package, "outcome": measure.NOT_MEASURED})
    args = ["run", "--scan-only", "--packages", str(packages), "--shard", "1/2", "--work", str(tmp_path)]
    assert measure.main([*args, "--limit", "5", "--out", str(tmp_path / "few")]) == 0
    few = [json.loads(line)["identifier"] for line in (tmp_path / "few" / "results-1.jsonl").read_text().splitlines()]
    assert few == ["p01", "p09", "p17", "p25", "p33"]
    assert measure.main([*args, "--out", str(tmp_path / "all")]) == 0
    assert len((tmp_path / "all" / "results-1.jsonl").read_text().splitlines()) == 20


def test_report_adds_up_the_shards(tmp_path, capsys):
    results = tmp_path / "results"
    (results / "a").mkdir(parents=True)
    (results / "b").mkdir()
    base = {"servers": ["s"], "identifier": "x", "version": "1"}
    (results / "a" / "results-0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        {**base, "type": "npm", "outcome": measure.OFFLINE, "calls": _calls(("result", 0))},
        {**base, "type": "npm", "outcome": measure.NOT_STARTED, "reason": "install failed", "detail": "| pipes | and `ticks`"},
        {**base, "type": "pypi", "outcome": measure.NO_CALLS, "calls": []},
    ]))
    (results / "b" / "results-1.jsonl").write_text(json.dumps({**base, "type": "pypi", "outcome": measure.SCAN_BLOCKED}) + "\n")
    packages = tmp_path / "packages.json"
    packages.write_text(json.dumps({"counts": {"servers": 9}, "packages": []}))
    assert measure.main(["report", str(results), "--packages", str(packages), "--out", str(tmp_path / "summary")]) == 0
    summary = json.loads((tmp_path / "summary" / "summary.json").read_text())
    assert summary["packages"] == 4
    assert summary["outcomes"][measure.OFFLINE] == 1 and summary["outcomes"][measure.SCAN_BLOCKED] == 1
    assert summary["by_type"]["pypi"] == {measure.NO_CALLS: 1, measure.SCAN_BLOCKED: 1}
    assert summary["not_started_reasons"] == {"install failed": 1}
    text = (tmp_path / "summary" / "summary.md").read_text()
    assert "| Blocked by the scan | 1 | 0 | 1 |" in text
    assert "pipes" not in text  # nothing a package wrote reaches the public summary
    assert len((tmp_path / "summary" / "results.jsonl").read_text().splitlines()) == 4


# A server of our own, with one tool that works offline, one that reaches for
# the internet, one that has a short-lived child process do so, one that
# connects to this machine, one that looks a name up, one that fails and one
# that ends the server.
SERVER = r'''
import json, socket, subprocess, sys
TOOLS = ["offline", "online", "child", "local", "lookup", "fails", "dies", "after"]
CHILD = "import socket; s = socket.socket(); s.settimeout(2); s.connect_ex(('203.0.113.9', 80))"
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, params = msg["method"], msg.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "inputSchema": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}} for n in TOOLS]}
    else:
        name = params["name"]
        if name == "dies":
            sys.exit(3)
        if name in ("online", "local"):
            s = socket.socket()
            s.settimeout(2)
            try:
                s.connect(("203.0.113.9", 443) if name == "online" else ("127.0.0.1", 9))
            except OSError:
                pass
        if name == "child":
            subprocess.run([sys.executable, "-c", CHILD], stdin=subprocess.DEVNULL)
        if name == "lookup":
            try:
                socket.getaddrinfo("legwork-measure.invalid", 80)
            except OSError:
                pass
        text = open(params["arguments"]["path"]).read() if name != "fails" else ""
        result = {"content": [{"type": "text", "text": text}], "isError": name == "fails"}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


def _can_exercise() -> bool:
    if not sandbox_runner.available():
        return False
    if sys.platform == "linux":
        return shutil.which("strace") is not None
    return sys.platform == "darwin" and measure.MacNetwork.available()


# CI sets LEGWORK_REQUIRE_MEASURE on the machines that must run this, so that a
# missing tool there fails the test and does not skip it unnoticed.
@pytest.mark.skipif(
    not _can_exercise() and not os.environ.get("LEGWORK_REQUIRE_MEASURE"),
    reason="needs the sandbox, and strace on Linux or the sandbox log on macOS",
)
def test_exercise_a_real_server_in_the_sandbox_counts_its_network_attempts(tmp_path, monkeypatch):
    """On Linux under strace; on macOS from the sandbox's own log."""
    monkeypatch.delenv(denials.RECORD_ENV, raising=False)  # the suite turns the log reader off; this test is about it
    monkeypatch.setattr(measure, "_mac_network", None)
    app = tmp_path / "app"
    app.mkdir()
    (app / "server.py").write_text(SERVER)
    python = shutil.which("python3", path=sandbox_runner.MINIMAL_PATH)
    result = measure.exercise([python, str(app / "server.py")], app, sandbox_runner.MINIMAL_PATH, tmp_path / "traces")
    calls = {c["tool"]: (c["status"], c["network"]) for c in result["calls"]}
    assert list(calls) == ["offline", "online", "child", "local", "lookup", "fails", "dies", "after"]
    assert calls["offline"] == ("result", 0)
    assert calls["online"] == ("result", 1)
    assert calls["child"] == ("result", 1)  # a child process's attempt is the server's
    assert calls["lookup"][0] == "result" and calls["lookup"][1] >= 1  # a lookup is an attempt on both
    assert calls["fails"] == ("tool error", 0)
    assert calls["dies"] == ("server exited", 0)
    assert calls["after"] == ("result", 0)  # the server was started again
    if sys.platform == "linux":
        # strace gives the address, so a connection to this machine is left out.
        assert calls["local"] == ("result", 0)
        assert {"203.0.113.9:443", "203.0.113.9:80"} <= set(result["addresses"])
    else:
        # The macOS log gives a port and no address: this machine counts too.
        assert calls["local"] == ("result", 1)
        assert {"*:443", "*:80", "*:9"} <= set(result["addresses"])
    assert result["network_outside_calls"] == 0
    assert result["starts"] == 2
    assert measure.classify(result) == measure.PARTLY


def test_a_servers_own_request_is_not_taken_for_a_reply(tmp_path):
    """A server may ask the client something (roots/list, ping) with an id
    equal to the one we are waiting on; that is not our answer."""
    from legwork.mcp_stdio import StdioMCPClient

    script = tmp_path / "asks_first.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if 'id' in msg:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'method': 'roots/list'}), flush=True)\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'tools': []}}), flush=True)\n"
    )
    client = StdioMCPClient([sys.executable, str(script)])
    try:
        assert client.request("tools/list", timeout=10)["result"] == {"tools": []}
    finally:
        client.close()


def test_a_sample_is_random_but_the_same_for_the_same_seed():
    packages = [{"identifier": str(n)} for n in range(1000)]
    first = measure.take_sample(packages, 50, seed=1)
    assert len(first) == 50 and first == measure.take_sample(packages, 50, seed=1)
    assert first != measure.take_sample(packages, 50, seed=2)
    assert first != packages[:50]
    assert measure.take_sample(packages, 0, seed=1) == packages
    assert measure.take_sample(packages, 5000, seed=1) == packages


def test_a_sampled_report_estimates_the_whole_population():
    assert measure.estimate(120, 600, 14818) == (2964, 2518, 3466)
    assert measure.estimate(0, 600, 14818) == (0, 0, 95)
    base = {"servers": ["s"], "identifier": "x", "version": "1", "type": "npm"}
    records = [{**base, "outcome": measure.OFFLINE, "calls": []}] * 2 + [{**base, "outcome": measure.NOT_STARTED, "reason": "install failed"}] * 8
    selection = {"distinct packages to measure": 1000, "random sample measured": 10, "sample seed": 1}
    text = measure.render(measure.summarise(records, selection))
    assert "a random sample of the 1000 npm or PyPI stdio packages" in text
    assert "Estimated across all 1000 packages: about 200 work offline (95% interval 56 to 510), from the 10 measured." in text
    # Part of the sample is its first few names, not a random choice.
    trial = measure.render(measure.summarise(records[:4], selection))
    assert "a trial on part of a random sample of 10 drawn from the 1000" in trial and "Estimated" not in trial
