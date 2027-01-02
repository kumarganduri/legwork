"""What the sandbox blocked while a tool ran (issue #5)."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import pytest

from legwork import denials, sandbox_runner

HOME = str(Path.home())


@pytest.mark.parametrize(
    ("op", "target", "said"),
    [
        ("network-outbound", "remote:*:443", "a network connection (port 443)"),
        ("network-outbound", "/private/var/run/mDNSResponder", "a DNS lookup (network is off)"),
        ("file-read-data", f"{HOME}/.ssh/id_ed25519", "reading ~/.ssh/id_ed25519"),
        ("file-write-create", "/private/tmp/x", "writing /private/tmp/x"),
        ("signal", "target:1234", "signalling a process outside its sandbox"),
    ],
)
def test_denials_that_matter_are_described(op, target, said):
    assert denials.describe(op, target) == said


@pytest.mark.parametrize(
    ("op", "target"),
    [
        ("file-write-data", "/dev/dtracehelper"),
        ("ipc-posix-shm-read-data", "apple.shm.notification_center"),
        ("file-read-data", f"{HOME}/.CFUserTextEncoding"),
        ("user-preference-read", "kcfpreferencesanyapplication"),
        ("file-read-data", "/usr/lib/libz.dylib"),
    ],
)
def test_the_noise_every_sandboxed_program_makes_is_dropped(op, target):
    assert denials.describe(op, target) is None


def test_the_kernel_line_format_is_parsed():
    m = denials.DENIAL_RE.match("3 duplicate reports for Sandbox: python3.12(4242) deny(1) network-outbound remote:*:443")
    assert m and m["pid"] == "4242" and m["op"] == "network-outbound" and m["repeat"] == "3"


@pytest.mark.skipif(platform.system() != "Darwin", reason="the live sandbox log is macOS")
def test_a_tools_blocked_network_attempt_is_attributed_to_it(tmp_path, monkeypatch):
    """A sandboxed child of a watched process tries the network: the watcher
    sees it, and only for that process tree."""
    monkeypatch.delenv(denials.RECORD_ENV, raising=False)
    sandbox_runner._check_backend_available()
    watcher = denials.Watcher()
    watcher.start()
    script = (
        "import time; from pathlib import Path; from legwork import sandbox_runner\n"
        "time.sleep(1)\n"
        "try:\n"
        f"    sandbox_runner.invoke(['/usr/bin/curl', '-sS', '--max-time', '3', 'https://93.184.215.14/'], Path({str(tmp_path)!r}), timeout=20)\n"
        "except Exception:\n"
        "    pass\n"
    )
    child = subprocess.Popen([sys.executable, "-c", script], env=dict(os.environ))
    watcher.watch(child.pid)
    since = time.monotonic()
    child.wait(timeout=60)
    watcher.done(child.pid)
    time.sleep(1)
    found = dict(watcher.collect(child.pid, since))
    watcher.close()
    assert "a network connection (port 443)" in found
    assert watcher.collect(999999, since) == []


def _denied(pid: int) -> str:
    return json.dumps({"eventMessage": f"Sandbox: curl({pid}) deny(1) network-outbound remote:*:443"})


@pytest.mark.skipif(platform.system() != "Darwin", reason="noting a tool's children uses macOS's libproc")
def test_a_denial_from_a_child_that_already_exited_is_still_attributed():
    """The line for a blocked curl arrives about 10 ms before curl is gone on
    a fast Mac and after it on a slow one, when no process list has it any
    more and the denial was dropped (a CI failure, 2026-11-14). Children
    noted while the call was in flight still say whose it was."""
    watcher = denials.Watcher()  # no log stream: the line is fed in below
    tool = subprocess.Popen(
        [sys.executable, "-c", "import subprocess, time\nc = subprocess.Popen(['/bin/sleep', '0.3'])\n"
                               "print(c.pid, flush=True)\nc.wait()\ntime.sleep(30)\n"],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        since = time.monotonic()
        watcher.watch(tool.pid)
        child = int(tool.stdout.readline())
        deadline = time.monotonic() + 10
        while subprocess.run(["/bin/ps", "-p", str(child)], capture_output=True).returncode == 0:
            assert time.monotonic() < deadline, "the child never exited"
            time.sleep(0.05)
        watcher.done(tool.pid)
        watcher._handle(_denied(child))
        assert watcher.collect(tool.pid, since) == [("a network connection (port 443)", 1)]
    finally:
        watcher.close()
        tool.kill()


def test_a_child_noted_long_ago_is_not_believed():
    """Process ids are reused: a note older than the keep time must not pin
    another program's denial on a tool."""
    watcher = denials.Watcher()
    gone = 999_999  # no such process
    with watcher._lock:
        watcher._roots.add(4242)
        watcher._seen[gone] = (4242, time.monotonic() - denials.SAMPLE_KEEP_SECONDS - 1)
    watcher._handle(_denied(gone))
    assert watcher.collect(4242, 0.0) == []
    with watcher._lock:
        watcher._seen[gone] = (4242, time.monotonic())
    watcher._handle(_denied(gone))
    assert watcher.collect(4242, 0.0) == [("a network connection (port 443)", 1)]


def _marked(mark: str, name: str = "curl") -> str:
    return json.dumps({"eventMessage": f"Sandbox: {name}(999999) deny(1) network-outbound remote:*:443\n{mark}"})


def test_a_line_from_before_it_was_watched_doesn_t_hide_the_later_ones():
    """A server that was refused something while it started was taken for
    another app's, and what it tried in the next minute was left out."""
    watcher = denials.Watcher()  # not started: the lines are handed in
    server = subprocess.Popen(["/bin/sleep", "30"])
    try:
        def line(what):
            watcher._handle(json.dumps({"eventMessage": f"Sandbox: python3({server.pid}) deny(1) {what}"}))

        since = time.monotonic()
        line("file-write-create /private/tmp/x")
        watcher.watch(server.pid)
        line("network-outbound remote:*:443")
        assert watcher.collect(server.pid, since) == [("a network connection (port 443)", 1)]
    finally:
        watcher.close()
        server.kill()
        server.wait()


def test_a_marked_line_needs_no_process_to_be_found():
    """No process has this number: only the mark says whose line it is."""
    watcher, ours, other = denials.Watcher(), denials.new_mark(), denials.new_mark()
    watcher.expect(ours, 4242)
    watcher._handle(_marked(ours))
    assert watcher.collect(4242, 0.0) == [("a network connection (port 443)", 1)]
    watcher._handle(_marked(other))  # another hub's tool
    watcher._handle(_marked(other, name=f"x\n{ours}"))  # it can put our mark in its name, and not at the end
    assert watcher.collect(4242, 0.0) == [("a network connection (port 443)", 1)]


@pytest.mark.parametrize("name, op", [("new\nline", "network-outbound remote:*:443"), ("x(99) deny(1) y", "network-outbound remote:*:443"), ("cat", "file-read-data /Users/x/a\nb"), ("cat", "file-read-data /x (9) deny(1) y")])
def test_a_name_hides_no_denial(name, op):
    """It was refused all the same, and the user wasn't told (the third review)."""
    watcher, mark = denials.Watcher(), denials.new_mark()
    watcher.expect(mark, 4242)
    watcher._handle(json.dumps({"eventMessage": f"Sandbox: {name}(12) deny(1) {op}\n{mark}"}))
    assert watcher.collect(4242, 0.0) == [(denials.ODD, 1)]


@pytest.mark.parametrize("mark", ["legwork-123", 'legwork-0123456789abcdef"))(allow default)', "legwork-0123456789abcdef\n", ""])
def test_only_a_mark_goes_into_the_rules(tmp_path, mark):
    assert sandbox_runner._generate_profile(tmp_path, False, mark=mark).text == sandbox_runner._generate_profile(tmp_path, False).text


@pytest.mark.skipif(platform.system() != "Darwin", reason="the live sandbox log is macOS")
def test_a_child_nobody_saw_alive_is_reported_and_the_tool_never_gets_the_mark(tmp_path, monkeypatch):
    """The 0.8.0 release run missed one on a slow Mac (2026-12-31). Here
    nobody looks for child processes at all."""
    monkeypatch.delenv(denials.RECORD_ENV, raising=False)
    monkeypatch.setattr(denials.Watcher, "_sample", lambda self: None)
    monkeypatch.setattr(denials.Watcher, "_refresh", lambda self: False)
    watcher, mark = denials.Watcher(), denials.new_mark()
    watcher.start()
    serve = (
        "from pathlib import Path; from legwork import sandbox_runner\n"
        "sandbox_runner.exec_serve(['/bin/sh', '-c', '/usr/bin/nc -z -w 1 203.0.113.9 443; /usr/bin/env'],"
        f" Path({str(tmp_path)!r}))\n"
    )
    try:
        since = time.monotonic()
        tool = subprocess.Popen([sys.executable, "-c", serve], env={**os.environ, denials.MARK_ENV: mark}, stdout=subprocess.PIPE, text=True)
        watcher.expect(mark, tool.pid)
        said = tool.communicate(timeout=60)[0]
        assert "PATH=" in said and mark not in said and denials.MARK_ENV not in said
        assert ("a network connection (port 443)", 1) in watcher.wait_for(tool.pid, since, 10)
    finally:
        watcher.close()
