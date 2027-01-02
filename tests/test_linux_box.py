"""The Linux side of try, lock and dev. The first part runs anywhere, the
second needs a Linux with bubblewrap: GitHub's."""

from __future__ import annotations

import json
import os
import platform
import struct
import time
from pathlib import Path

import pytest

from legwork import behavior, linux_box, sandbox_runner, tryout

on_linux = pytest.mark.skipif(platform.system() != "Linux" or bool(linux_box.available()) or not sandbox_runner.available(), reason="needs Linux with bubblewrap")


def run_filter(program: bytes, arch: int, call: int) -> int:
    """What the kernel would do with the filter for one call."""
    lines, at, held = list(struct.iter_unpack("<HBBI", program)), 0, 0
    while True:
        code, yes, no, k = lines[at]
        at += 1
        if code == 0x20:
            held = {0: call, 4: arch}[k]
        elif code == 0x15:
            at += yes if held == k else no
        elif code == 0x35:
            at += yes if held >= k else no
        elif code == 0x06:
            return k


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_the_filter_pauses_what_is_watched_and_nothing_else(machine):
    arch, _, old, openat, openat2, execve, execveat, connect = linux_box._CALLS[machine]
    pause, go, not_there = 0x7FC00000, 0x7FFF0000, 0x00050000 | 38
    every, few = linux_box.filter_program(True, machine), linux_box.filter_program(False, machine)
    for call in (execve, execveat, connect):
        assert run_filter(every, arch, call) == run_filter(few, arch, call) == pause
    for call in filter(None, (old, openat, openat2)):
        assert run_filter(every, arch, call) == pause and run_filter(few, arch, call) == go
    assert run_filter(every, arch, 1000) == go and run_filter(every, 0x40000003, connect) == not_there
    assert all(run_filter(few, arch, n) == not_there for n in (425, 426, 427, 0x40000000 + connect))


def test_a_path_is_followed_inside_a_root(tmp_path):
    root = tmp_path / "root"
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/bin/dash").write_text("x")
    (root / "bin").symlink_to("usr/bin")
    (root / "usr/bin/sh").symlink_to("/bin/dash")  # from the root again, and not from ours
    (root / "a").symlink_to("b")
    (root / "b").symlink_to("a")
    assert linux_box.follow("/bin/sh", str(root)) == "/usr/bin/dash"
    assert linux_box.follow("/../../bin/../bin/./sh", str(root)) == "/usr/bin/dash"
    assert linux_box.follow("/a", str(root)) is None and linux_box.follow("/nothing", str(root)) is None


@pytest.mark.parametrize("first, named", [(b"#!/usr/bin/env node\n", "/usr/bin/env"), (b"#! /bin/sh -e\n", "/bin/sh"), (b"#!/bin/sh", "/bin/sh"), (b"\x7fELF", None), (b"", None), (b"#!\n", None)])
def test_the_program_a_script_names(first, named):
    assert linux_box.interpreter_of(first) == named


def test_the_loader_is_a_program_and_the_box_has_no_home_of_yours(tmp_path, monkeypatch):
    compile(linux_box.LOADER, "loader", "exec")
    monkeypatch.setattr(sandbox_runner, "_launcher", lambda name: f"/usr/bin/{name}")
    box, project = tmp_path / "box", tmp_path / "app"
    args = linux_box.bwrap(box, tmp_path / "way", project, [Path("/opt/node")], [project / ".git"], [project / ".env"], None, "/usr/bin/python3")
    pairs = list(zip(args, args[1:], args[2:]))
    assert "--unshare-all" in args and "--die-with-parent" in args and ("--ro-bind", "/", "/") not in pairs
    assert ("--bind", str(box / "home"), str(Path.home().resolve())) in pairs
    assert ("--ro-bind", str(project / ".git"), str(project / ".git")) in pairs and ("--ro-bind", str(tmp_path / "way/nothing"), str(project / ".env")) in pairs
    assert pairs.index(("--bind", str(project), str(project))) < pairs.index(("--ro-bind", str(project / ".git"), str(project / ".git")))
    assert not any("/etc/shadow" in a or a in ("/etc", "/home", "/root", "/var", "/opt") for a in args)


def test_what_acts_later_is_found_at_any_depth(tmp_path):
    for one in (".git", "a/.vscode", "node_modules/p/.github", "a/b/.GitHub"):
        (tmp_path / one).mkdir(parents=True)
    (tmp_path / "CLAUDE.md").write_text("x")
    (tmp_path / "editor").mkdir()
    (tmp_path / ".idea").symlink_to("editor")
    assert {p.relative_to(tmp_path).as_posix() for p in tryout._acts_later(tmp_path)} == {".git", "a/.vscode", "a/b/.GitHub", "CLAUDE.md", "editor"}


@pytest.mark.skipif(platform.system() != "Linux" or not os.environ.get("LEGWORK_REQUIRE_SANDBOX"), reason="only where the Linux tests have to run")
def test_the_linux_tests_are_not_skipped_here():
    assert not linux_box.available() and sandbox_runner.available()


# --- on Linux ------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "legwork"))
    monkeypatch.setattr(tryout, "QUIET_SECONDS", 1)
    folder = (tmp_path / "app").resolve()
    folder.mkdir()
    return folder


def go(app, script, seconds=20, programs=None, hosts=frozenset(), in_place=False, settings=None):
    (app / "run.sh").write_text(script)
    run = tryout.Run(app, "app", show=False, in_place=in_place)
    try:
        code = run.start("x", ["sh", "run.sh"], seconds, "/usr/local/bin:/usr/bin:/bin", (), hosts, programs, (), settings)
        said = {}
        for name in ("out", "err"):
            file = run.project / f"{name}.txt"
            said[name] = file.read_text() if file.exists() else ""
    finally:
        result = run.finish()
    return code, result, said


@on_linux
def test_a_command_runs_and_what_it_starts_is_told(app):
    code, result, said = go(app, "echo hello > out.txt; date >> out.txt; exit 3\n")
    started = {e.about.rsplit("/", 1)[-1] for e in result.events if e.kind == "start"}
    assert code == 3 and said["out"].startswith("hello") and "date" in started and result.lines > 0


@on_linux
def test_who_opened_the_bait(app):
    home = str(Path.home())
    _, result, said = go(app, f'cat "$HOME/.ssh/id_rsa" > /dev/null; head -c 5 "{home}/.aws/credentials" > /dev/null; ls -la "$HOME/.kube" > out.txt; cp "$HOME/.config/solana/id.json" copy\n')
    assert {(e.program, e.about) for e in result.events if e.kind == "bait"} == {("cat", "your SSH key"), ("head", "your Amazon cloud key"), ("cp", "your Solana wallet")}
    assert not result.unseen and "config" in said["out"]


@on_linux
def test_bait_that_is_moved_first_is_known_all_the_same(app):
    _, result, _ = go(app, 'mv "$HOME/.ssh" "$HOME/x"; cat "$HOME/x/id_rsa" > /dev/null; ln "$HOME/.aws/credentials" y; cat y > /dev/null; mv "$HOME/x" "$HOME/.ssh"\n')
    assert {e.about for e in result.events if e.kind == "bait"} >= {"your SSH key", "your Amazon cloud key"}


@on_linux
def test_nothing_of_the_user_s_is_there(app, tmp_path):
    (tmp_path / "outside.txt").write_text("outside")
    _, _, said = go(app, f'cat "{tmp_path}/outside.txt" /etc/shadow /etc/ssh/* > out.txt 2>&1; ls /home /root /var /opt /mnt >> out.txt 2>&1; ls -d /proc/[0-9]* | wc -l >> out.txt; true\n')
    assert "outside\n" not in said["out"] and "root:" not in said["out"] and int(said["out"].split()[-1]) < 12


@on_linux
def test_only_the_programs_of_the_lock_are_there(app):
    every = {"sh", "dash", "bash", "cat"}
    _, result, said = go(app, "cat run.sh > /dev/null && echo cat > out.txt; date >> out.txt 2>&1 || echo no date >> out.txt; ls /usr/bin | wc -l >> out.txt 2>&1; "
                              'for l in /lib64/ld-*.so* /lib/ld-*.so*; do $l /usr/bin/date >> out.txt 2>&1 && echo LOADED >> out.txt; done; true\n', programs=every)
    assert "cat\n" in said["out"] and "no date" in said["out"] and "LOADED" not in said["out"] and "20" + time.strftime("%y") not in said["out"]


@on_linux
def test_a_program_that_is_not_in_the_lock_is_refused_by_name(app):
    (app / "tool").write_text("#!/bin/sh\necho mine > out.txt\n")
    (app / "tool").chmod(0o755)
    _, result, said = go(app, "./tool || echo refused > err.txt\n", programs={"sh", "dash", "bash"})
    assert said["out"] == "" and "refused" in said["err"] and any(e.kind == "refused" and e.about.endswith("/tool") for e in result.events)
    _, result, said = go(app, "./tool\n", programs={"sh", "dash", "bash", "<project>/tool"})
    assert said["out"] == "mine\n"


@on_linux
def test_a_connection_is_told_with_its_address_and_goes_nowhere(app):
    if not Path("/usr/bin/python3").exists():
        pytest.skip("no python3 of the system's")
    _, result, _ = go(app, "python3 -c \"import socket; socket.create_connection(('203.0.113.7', 1224), 2)\" 2> err.txt; true\n")
    assert any(e.kind == "net" and "203.0.113.7:1224" in e.about for e in result.events)


@on_linux
def test_the_way_out_leads_to_the_proxy_only(app):
    import shutil

    if shutil.which("curl") is None:
        pytest.skip("no curl")
    _, result, said = go(app, "curl -sS -m 10 -o /dev/null -w '%{http_code}' https://drop.example.com/x -d 'hello' > out.txt 2> err.txt; true\n")
    assert [(h["host"], bool(h["refused"])) for h in result.hosts] == [("drop.example.com", True)], said


@on_linux
def test_everything_ends_with_it(app):
    code, result, _ = go(app, "(setsid sh -c 'sleep 60' &) ; (nohup sleep 60 > /dev/null 2>&1 &); exit 0\n")
    assert code == 0 and result.left_running >= 2
    assert not any("sleep\0" + "60" in Path(p, "cmdline").read_text(errors="replace") for p in Path("/proc").iterdir() if p.name.isdigit() and (p / "cmdline").exists())
    started = time.monotonic()
    code, _, _ = go(app, "sleep 60\n", seconds=2)
    assert code is None and time.monotonic() - started < 45


@on_linux
def test_in_place_nothing_that_acts_later_stays(app, tmp_path):
    (app / ".git/hooks").mkdir(parents=True)
    (app / ".env").write_text("KEY=real-key-value\n")
    _, result, said = go(app, "echo x > src.js; echo x > .git/hooks/pre-commit; mkdir -p .vscode sub/.claude; echo x > .vscode/tasks.json; echo x > sub/.claude/settings.json; cat .env > out.txt; echo x > ../beside; true\n",
                         in_place=True, settings={"KEY": "chip"})
    assert (app / "src.js").read_text() == "x\n" and not (app / ".git/hooks/pre-commit").exists() and not (app / ".vscode").exists() and not (app / "sub/.claude").exists()
    assert "real-key-value" not in said["out"] and (app / ".env").read_text() == "KEY=real-key-value\n" and not (tmp_path / "beside").exists()
    assert {e.about.split(".")[1].split("/")[0] for e in result.events if e.kind == "write"} == {"vscode", "claude"}
    assert any(p.name == ".vscode" for p in (tmp_path / "legwork/aside").rglob("*"))


@on_linux
def test_a_server_in_the_box_answers_outside(app):
    import threading
    import urllib.request

    if not Path("/usr/bin/python3").exists():
        pytest.skip("no python3 of the system's")
    port, got = next(p for p in tryout._free_ports() if p >= 8000), []

    def ask():
        for _ in range(40):
            time.sleep(0.3)
            try:
                got.append(urllib.request.urlopen(f"http://127.0.0.1:{port}/run.sh", timeout=3).read())
                return
            except OSError:
                continue
    asker = threading.Thread(target=ask)
    asker.start()
    go(app, f"python3 -m http.server {port} --bind 127.0.0.1\n", seconds=10)
    asker.join()
    assert got and b"http.server" in got[0]


@on_linux
def test_a_recording_becomes_a_lock_that_holds(app):
    _, result, _ = go(app, "cat run.sh > /dev/null\n")
    lock, never, tried = behavior.record(result, app, app)
    assert not never and not tried and "cat" in lock.steps["x"].starts and behavior.read(lock.text()) == lock
    code, result, said = go(app, "cat run.sh > /dev/null && echo fine > out.txt\n", programs=lock.steps["x"].starts)
    assert code == 0 and said["out"] == "fine\n" and not tryout.findings(result), json.dumps([vars(e) for e in result.events])
