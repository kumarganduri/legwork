"""legwork try: what can be tested without running a project."""

from __future__ import annotations

import os
import platform
import signal
import subprocess
import time

import pytest

from legwork import tryout

on_a_mac = pytest.mark.skipif(platform.system() != "Darwin", reason="asks macOS")


@on_a_mac
def test_the_stop_step_leaves_every_other_program_alone(monkeypatch):
    """The first version stopped some of macOS's own helpers (2026-12-27).
    Here nothing can be stopped but the sleep that the test starts."""
    mark = "legwork-test000001"
    yes, _ = tryout._names(mark)
    inside = tryout._Inside(mark)
    assert not [pid for pid in inside._before if inside.has(pid)]
    profile = f'(version 1)(deny default)(allow process-fork)(allow process-exec)(allow sysctl-read)(allow file-read*)(allow mach-lookup (global-name "{yes}"))'
    ours = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, "/bin/sleep", "20"])
    other = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile.replace(yes, "legwork-another.in"), "/bin/sleep", "20"])
    real, asked = os.kill, []

    def only_ours(pid, how):
        asked.append(pid)
        assert pid == ours.pid
        real(pid, how)
    monkeypatch.setattr(tryout.os, "kill", only_ours)
    try:
        time.sleep(0.5)
        assert inside.all() == [ours.pid]
        assert inside.stop() >= 1 and set(asked) == {ours.pid} and {name for _, name in inside.stopped} == {"sleep"}
        assert ours.wait(timeout=5) == -signal.SIGKILL and other.poll() is None
    finally:
        for one in (ours, other):
            if one.poll() is None:
                real(one.pid, signal.SIGKILL)
            one.wait()


@on_a_mac
def test_a_program_from_before_the_run_is_never_stopped(monkeypatch):
    inside = tryout._Inside("legwork-test000002")
    monkeypatch.setattr(inside, "has", lambda pid: True)
    assert not set(inside.all()) & {pid for pid, started in inside._before.items() if inside._running().get(pid) == started}


# --- the sandbox's rules, with ordinary programs of the system's ------------------------


@pytest.fixture
def box(tmp_path):
    from legwork import bait

    folder = (tmp_path / "work").resolve()
    (folder / "home").mkdir(parents=True)
    return folder, bait.lay(folder / "home")


def inside(box, command, project=None, programs=None):
    folder, baits = box
    profile = tryout.mac_profile(folder, "legwork-test000003", baits, (), None, (), project, programs)
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "/bin/sh", "-c", command], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                          cwd=project or folder, env={"PATH": "/usr/bin:/bin", "HOME": str(folder / "home")})


@on_a_mac
def test_only_the_programs_of_the_lock_start(box):
    folder, _ = box
    assert inside(box, "/bin/echo a; /usr/bin/true && echo b", programs={"sh", "bash", "echo", "true"}).stdout == "a\nb\n"
    said = inside(box, "/bin/echo a; /bin/date || echo refused", programs={"sh", "bash", "echo"})
    assert said.stdout == "a\nrefused\n" and "not permitted" in said.stderr


@on_a_mac
def test_a_file_of_the_project_s_cannot_take_a_program_s_name(box):
    folder, _ = box
    (folder / "bin").mkdir()
    (folder / "bin/date").write_text("#!/bin/sh\necho mine\n")
    (folder / "bin/date").chmod(0o755)
    assert "mine" not in inside(box, "./bin/date", programs={"sh", "bash", "date"}).stdout
    assert "mine" in inside(box, "./bin/date", project=folder, programs={"sh", "bash", "<project>/bin/date"}).stdout


@on_a_mac
def test_what_the_project_could_run_later_cannot_be_written(box, tmp_path):
    project = (tmp_path / "app").resolve()
    (project / ".git/hooks").mkdir(parents=True)
    (project / "legwork.lock").write_text("{}")
    said = inside(box, "echo x > src.js; echo x > .git/hooks/pre-commit; mkdir .vscode; echo x > CLAUDE.md; echo x > legwork.lock; echo x > ../beside; true", project=project)
    assert (project / "src.js").read_text() == "x\n" and (project / "legwork.lock").read_text() == "{}"
    assert not (project / ".git/hooks/pre-commit").exists() and not (project / ".vscode").exists() and not (project / "CLAUDE.md").exists()
    assert not (tmp_path / "beside").exists() and said.returncode == 0


@on_a_mac
def test_bait_can_be_read_and_not_moved_aside_first(box):
    folder, baits = box
    key = next(b.path for b in baits if b.path.name == "id_rsa")
    said = inside(box, f"cat '{key}' >/dev/null && echo read; mv '{key}' x || echo no; ln '{key}' y || echo no; mv '{key.parent}' z || echo no; touch '{key}' || echo no")
    assert said.stdout == "read\nno\nno\nno\nno\n" and key.is_file()


@on_a_mac
def test_nothing_of_the_user_s_is_readable(box, tmp_path):
    (tmp_path / "outside.txt").write_text("outside")
    for path in (tmp_path / "outside.txt", "/opt/homebrew/etc", "/opt/homebrew/var", "/private/var/db/diagnostics", "/private/etc/ssh", "/private/etc/sudoers", os.path.expanduser("~")):
        said = inside(box, f"cat '{path}' 2>&1 || ls '{path}' 2>&1")
        assert "outside" not in said.stdout.replace("outside.txt", "") and ("not permitted" in said.stdout or "No such file" in said.stdout), path


# --- the kernel's lines, as text ---------------------------------------------------------


def watch(tmp_path):
    import json
    import threading

    from legwork import bait

    one = tryout.Watch.__new__(tryout.Watch)
    baits = [bait.Bait(tmp_path / "home/.ssh/id_rsa", "your SSH key")]
    one.mark, one.box, one._project, one._above, one._baits = "legwork-m", str(tmp_path), str(tmp_path), set(), {str(b.path): b.about for b in baits}
    one.events, one.stage, one.began, one.lines, one._lock = [], "x", 0.0, 0, threading.Lock()
    return one, lambda text, mark="legwork-m": one.take(json.dumps({"eventMessage": f"{text}\n{mark}"})), str(baits[0].path)


def test_what_the_kernel_says_becomes_what_is_reported(tmp_path):
    one, say, key = watch(tmp_path)
    say(f"Sandbox: node(12) allow file-read-data {key}")
    say("Sandbox: curl(13) deny(1) network-outbound remote:*:1224")
    say("Sandbox: node(12) deny(1) process-exec* /bin/date")
    say("Sandbox: node(12) allow process-exec* /bin/sh")
    say("Sandbox: other(9) deny(1) network-outbound remote:*:80", mark="legwork-another")
    say("Sandbox: node(12) deny(1) file-write-data /dev/dtracehelper")
    assert [(e.program, e.kind, e.about) for e in one.events] == [
        ("node", "bait", "your SSH key"), ("curl", "net", "tried to reach the internet (port 1224)"), ("node", "refused", "/bin/date"), ("node", "start", "/bin/sh")]
    assert one.lines == 5


def test_a_name_made_like_a_line_is_said_to_be_odd(tmp_path):
    one, say, _ = watch(tmp_path)
    say("Sandbox: a(1) allow b(12) allow process-exec* /bin/date")
    say("Sandbox: a(1) deny(1) file-read-data /x(12) deny(1) network-outbound remote:*:80")
    assert [e.kind for e in one.events] == ["odd", "odd"]


@pytest.mark.parametrize("name", ["a(1) allow b", "x\ny", "z" * 300, "é", "a(1) allow process-exec /bin/true\nlegwork-m"])
def test_a_program_cannot_hide_behind_its_name(name, tmp_path):
    one, say, key = watch(tmp_path)
    say(f"Sandbox: {name}(12) allow file-read-data {key}")
    assert [e.kind for e in one.events] == ["bait"]


def test_a_stranger_s_output_cannot_hide_the_report():
    said = tryout.plain("\x1b[8mhidden\x1b]52;c;aGk=\x07 \x1b[31mred\x1b[2J\r")
    assert said == "hidden \x1b[31mred\x1b[0m" and tryout.plain("plain\n") == "plain\n"


@pytest.mark.parametrize("words, what, told", [
    (["try", "x", "--seconds", "5", "--", "node", "--json", "a.js"], "try_project", ("x", ["node", "--json", "a.js"], 5.0, False, None)),
    (["lock", ".", "--runs", "3", "--", "npm", "test"], "lock_project", (".", ["npm", "test"], 3, 20, False, [], [])),
    (["lock"], "lock_project", (".", [], 2, 20, False, [], [])),
    (["dev", "--", "npm", "run", "x"], "dev", (".", ["npm", "run", "x"], False, False)),
    (["dev", "app", "--install"], "dev", ("app", [], True, False)),
])
def test_the_commands_are_told_what_was_typed(words, what, told, monkeypatch):
    from legwork import cli

    seen = []
    monkeypatch.setattr(tryout, what, lambda *a: seen.append(a) or 0)
    assert cli.main(words) == 0 and seen == [told]


# --- working where the project is ---------------------------------------------------------


@on_a_mac
@pytest.mark.parametrize("path", [".GIT/hooks/x", "sub/.git/config", "a/b/.vscode/tasks.json", ".zed/tasks.json", "sub/CLAUDE.md", ".Vscode/x"])
def test_nothing_that_acts_later_is_written_at_any_depth(path, box, tmp_path):
    project = (tmp_path / "app").resolve()
    (project / path).parent.mkdir(parents=True)
    inside(box, f"echo x > '{path}'; mkdir -p node_modules/p/.github && echo x > node_modules/p/.github/x; echo x > sub.js", project=project)
    assert not (project / path).exists() and (project / "sub.js").exists() and (project / "node_modules/p/.github/x").exists()


@on_a_mac
def test_a_link_with_such_a_name_does_not_open_what_it_leads_to(box, tmp_path):
    project = (tmp_path / "app").resolve()
    (project / "editor").mkdir(parents=True)
    (project / ".idea").symlink_to("editor")
    inside(box, "echo x > .idea/run.xml; echo x > editor/run.xml", project=project)
    assert not (project / "editor/run.xml").exists()


def test_a_change_to_what_is_run_later_is_noticed(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "node_modules/.bin").mkdir(parents=True)
    (tmp_path / "package.json").write_text("{}")
    before = tryout._built_by(tmp_path)
    (tmp_path / "package.json").write_text('{"scripts": {}}')
    (tmp_path / "sub/run.sh").write_text("x")
    (tmp_path / "vite.config.ts").write_text("x")
    (tmp_path / "node_modules/.bin/tool").write_text("x")
    (tmp_path / "index.js").write_text("x")
    after = tryout._built_by(tmp_path)
    assert {n for n in after if before.get(n) != after[n]} == {"package.json", "sub/run.sh", "vite.config.ts", "node_modules/.bin/tool"}


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    """lock_project with a recording made by hand, and nothing started."""
    from legwork import behavior

    project = (tmp_path / "app").resolve()
    project.mkdir()
    (project / "package.json").write_text('{"scripts": {"start": "x"}}')
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "legwork"))
    monkeypatch.setattr(tryout, "_can_it_work", lambda: None)
    does = {"starts": {"node"}}

    class Ran:
        box = tmp_path / "work"
    Ran.project = project

    def record(*_):
        return tryout.Result("app", events=[tryout.Event(1, "npm run start", "npm", "start", f"/bin/{n}") for n in sorted(does["starts"])], stages=[("npm run start", "ended well")], lines=9), Ran
    monkeypatch.setattr(tryout, "_recorded", record)
    return project, does, lambda starts: behavior.Lock({"npm run start": behavior.Step(set(starts), set())}).text()


def test_a_recording_is_made_with_the_addresses_you_name(recorded, monkeypatch):
    project, does, text = recorded
    asked, made = [], tryout._recorded
    monkeypatch.setattr(tryout, "_recorded", lambda *a: asked.append(a[3]) or made(*a))
    assert tryout.lock_project(str(project), [], reach=["github.com", "x.example.com:8443"]) == 0
    assert set(asked) == {frozenset({"github.com:443", "x.example.com:8443"})}
    assert tryout.lock_project(str(project), [], reach=["not an address"]) == 2


def test_a_lock_that_came_with_the_project_gives_nothing_that_was_not_seen(recorded, capsys):
    project, does, text = recorded
    (project / "legwork.lock").write_text(text({"node", "curl"}))
    assert tryout.dev(str(project), ["x"]) == 2
    out = capsys.readouterr().out
    assert "not one that you made or accepted" in out and "npm run start: starts curl" in out
    assert tryout.lock_project(str(project), []) == 0
    out = capsys.readouterr().out
    assert "- npm run start: starts curl" in out and "came with the project" in out
    assert (project / "legwork.lock").read_text() == text({"node"})


def test_your_own_lock_keeps_what_is_only_done_now_and_then(recorded, capsys):
    project, does, text = recorded
    does["starts"] = {"node", "sometimes"}
    assert tryout.lock_project(str(project), []) == 0 and "npm run start: starts sometimes" in capsys.readouterr().out
    does["starts"] = {"node"}
    assert tryout.lock_project(str(project), []) == 0 and "They stay" in capsys.readouterr().out
    assert (project / "legwork.lock").read_text() == text({"node", "sometimes"})


def test_something_new_waits_for_a_yes(recorded, capsys):
    project, does, text = recorded
    assert tryout.lock_project(str(project), []) == 0
    does["starts"] = {"node", "curl"}
    assert tryout.lock_project(str(project), []) == 1 and "+ npm run start: starts curl" in capsys.readouterr().out
    assert (project / "legwork.lock").read_text() == text({"node"})
    assert tryout.lock_project(str(project), [], accept=True) == 0 and (project / "legwork.lock").read_text() == text({"node", "curl"})


def test_the_home_folder_is_no_project(tmp_path, monkeypatch, capsys):
    from pathlib import Path

    from legwork import behavior

    monkeypatch.setattr(tryout, "_can_it_work", lambda: None)
    monkeypatch.setattr(tryout, "_read_lock", lambda p: behavior.Lock())
    assert tryout.dev(str(Path.home()), ["x"], trust=True) == 2 and "legwork dev:" in capsys.readouterr().out


@on_a_mac
def test_apple_s_git_and_make_work(box):
    from legwork import sandbox_runner

    tools, sdk = sandbox_runner._developer_tools()
    if not tools:
        pytest.skip("no developer tools here")
    folder, baits = box
    profile = tryout.mac_profile(folder, "legwork-test000004", baits, (), None, ())
    said = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "/bin/sh", "-c", "git --version && make --version | head -1"], capture_output=True, text=True, timeout=60, cwd=folder,
                          env={"PATH": ":".join([*tools, "/usr/bin:/bin"]), "HOME": str(folder / "home"), "xcrun_nocache": "YES", "SDKROOT": sdk})
    assert "git version" in said.stdout and "Make" in said.stdout, said.stderr


@on_a_mac
@pytest.mark.parametrize("name, shut", [(".env", True), (".ENV", True), (".env.local", True), (".envrc", True), (".env~", True), (".env-old", True), ("sub/prod.env", True), (".dev.vars", True), ("server.pem", True),
                                        ("credentials.json", True), ("secrets.json", True), ("config/secrets.yml", True), ("id_rsa", True), ("secrets.ts", False), ("service-account-x.json", True), (".env.example", False), ("sub/.env.sample", False), ("environment.ts", False), ("keys.ts", False), ("node_modules/p/.env", False)])
def test_files_with_keys_are_shut_and_never_copied(name, shut, box, tmp_path):
    project = (tmp_path / "app").resolve()
    (project / name).parent.mkdir(parents=True)
    (project / name).write_text("what-is-in-it")
    folder, baits = box
    profile = tryout.mac_profile(folder, "legwork-test000005", baits, (), None, (), project, None, sealed=True)
    said = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "/bin/cat", str(project / name)], capture_output=True, text=True, timeout=20).stdout
    assert ("what-is-in-it" not in said) is shut and ("node_modules" in name or tryout._holds_keys(name.rsplit("/", 1)[-1]) is shut)


def test_what_a_file_of_settings_says_as_dotenv_reads_it(tmp_path):
    (tmp_path / ".env").write_text('# a\nA=1\nexport B="two words" # c\nC=\'$x\'\nD = d # e\nPATH=/evil\nNODE_OPTIONS=-r ./x\nMallocLogFile=/x\nHTTPS_PROXY=x\nE=\nA=2\nPEM="-----BEGIN KEY-----\nMIIabc=\n-----END KEY-----"\n')
    (tmp_path / ".env.local").write_text("D=local\n")
    assert tryout._settings(tmp_path) == {"A": "2", "B": "two words", "C": "$x", "D": "local", "E": ""}


@on_a_mac
@pytest.mark.parametrize("text, shut", [("//registry.npmjs.org/:_authToken=npm_madeup123\n", True), ("//r/:_authToken=${NPM_TOKEN}\nregistry=https://r\n", False), ("# _authToken=x\nsave-exact=true\n", False)])
def test_an_npmrc_with_a_key_in_it_is_shut(text, shut, box, tmp_path):
    project = (tmp_path / "app").resolve()
    project.mkdir()
    (project / ".npmrc").write_text(text)
    folder, baits = box
    found = tryout._npm_keys(project)
    profile = tryout.mac_profile(folder, "legwork-test000006", baits, (), None, (), project, None, sealed=True, shut=found)
    said = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "/bin/cat", str(project / ".npmrc")], capture_output=True, text=True, timeout=20).stdout
    assert bool(found) is shut and (said == "") is shut
