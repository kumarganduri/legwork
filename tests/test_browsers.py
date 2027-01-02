"""Microsoft's and Google's browser servers, with a browser of their own (browsers.py).
scripts/e2e_browser.py does it with the real server and the real browser."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from legwork import browsers, clients, guard, protect, sandbox_runner
from legwork.registry import NPM

PACKAGE, GOOGLE = browsers.PLAYWRIGHT, browsers.DEVTOOLS
SHELL = "chromium_headless_shell-1/chrome-headless-shell-linux64/chrome-headless-shell"


def write(path: Path, content: str | dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEGWORK_HOME", str(home / ".legwork"))
    monkeypatch.chdir(home)
    return home


@pytest.fixture
def npm(monkeypatch):
    """An install that downloads nothing."""
    runs: list[tuple] = []

    def install(command, app, cache, path, read_only=(), settings=None):
        runs.append((command, settings or {}, app, read_only))
        if command[:2] == ["npm", "install"]:
            for name in (PACKAGE, GOOGLE):
                write(app / "node_modules" / name / "package.json", {"name": name, "version": "0.0.88", "bin": {"server": "cli.js"}})
                write(app / "node_modules" / name / "cli.js", "#!/usr/bin/env node\n")
            write(app / "node_modules/playwright-core/cli.js", "")
            write(app / "node_modules/playwright-core/lib/a.js", "env.PLAYWRIGHT_MCP_EXECUTABLE_PATH")
            return ["registry.npmjs.org:443"]
        write(Path(settings["PLAYWRIGHT_BROWSERS_PATH"]) / SHELL, "")
        return ["cdn.playwright.dev:443"]

    monkeypatch.setattr(guard, "_run_install", install)
    monkeypatch.setattr(guard, "_node", lambda using="": guard.registry_store.Runtime(NPM, "24.0.0", "/usr/bin/node", "/usr/bin"))
    return runs


def plan(*args: str) -> guard.Plan:
    return guard.understand("npx", ["-y", f"{PACKAGE}@latest", *args])


def test_the_browser_is_downloaded_after_the_scan_and_comes_with_the_server(home, npm, monkeypatch):
    order = []
    scan = guard._scan
    monkeypatch.setattr(guard, "_scan", lambda *a, **k: order.append(len(npm)) or scan(*a, **k))
    launch, work, state = guard.prepare("s", plan("--caps", "pdf"))
    build = guard.folder_for("s", plan()) / "builds" / state["build"]
    fetch, settings, into, only_read = npm[1]
    assert into == build / "browsers" and build / "node_modules" in only_read and build not in only_read
    assert order == [1] and fetch[0] == "/usr/bin/node" and fetch[2:] == ["install", "--only-shell", "--no-progress", "chromium"]
    assert settings == {"PLAYWRIGHT_BROWSERS_PATH": str(build / "browsers")} and "cdn.playwright.dev:443" in state["hosts"]
    assert launch.browser and launch.command[-2:] == ["--caps", "pdf"] and build in launch.read_only
    assert launch.settings["PLAYWRIGHT_MCP_EXECUTABLE_PATH"] == str(build / "browsers" / SHELL) and launch.settings["PLAYWRIGHT_MCP_HEADLESS"] == "true"


def test_another_server_gets_no_browser(home, npm, monkeypatch):
    monkeypatch.setattr(guard, "_npm_start", lambda *a: ["/usr/bin/node", "x.js"])
    launch, _, _ = guard.prepare("s", guard.understand("npx", ["-y", "docker"]))
    assert len(npm) == 1 and not launch.browser and not launch.settings


def test_a_browser_that_is_gone_is_said(home, npm):
    _, _, state = guard.prepare("s", plan())
    (guard.folder_for("s", plan()) / "builds" / state["build"] / "browsers" / SHELL).unlink()
    with pytest.raises(guard.GuardError, match="its browser isn't there"):
        guard.prepare("s", plan())


def test_a_link_is_not_taken_for_the_browser(home, npm):
    _, _, state = guard.prepare("s", plan())
    build = guard.folder_for("s", plan()) / "builds" / state["build"]
    (build / "browsers" / SHELL).unlink()
    (build / "browsers" / SHELL).symlink_to("/bin/sh")
    assert browsers.program(build) is None


@pytest.mark.parametrize("args, settings, said", [
    (["--extension"], {}, "your own browser (--extension)"),
    (["--cdp-endpoint=http://localhost:9222"], {}, "your own browser (--cdp-endpoint)"),
    (["--cdp-endpoint", "chrome"], {}, "your own browser"),
    (["--user-data-dir", "/x"], {}, "your own browser (--user-data-dir)"),
    (["--executable-path", "/x"], {}, "your own browser"),
    (["--port", "8931"], {}, "over the network (--port)"),
    (["--sandbox"], {}, "the browser's own sandbox"),
    (["--config", "/x.json"], {}, "a file of their own (--config)"),
    ([], {"PLAYWRIGHT_MCP_CONFIG": "/x.json"}, "a file of their own"),
    (["--browser", "firefox"], {}, "Firefox"),
    (["--browser=webkit"], {}, "WebKit"),
    (["--browser", "moz-firefox"], {}, "Firefox"),
    (["--browser", "chrome", "--browser=firefox"], {}, "Firefox"),
    (["--cdp-endpoint=0", "--cdp-endpoint=http://127.0.0.1:9222"], {}, "your own browser (--cdp-endpoint)"),
    (["--cdp-endpoint=http://127.0.0.1:9222", "--cdp-endpoint=0"], {}, "your own browser (--cdp-endpoint)"),
    (["--user-agent", "--cdp-endpoint=0"], {"PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:9222"}, "your own browser"),
    (["--extension=false"], {"PLAYWRIGHT_MCP_EXTENSION": "1"}, "your own browser (PLAYWRIGHT_MCP_EXTENSION)"),
    ([], {"PLAYWRIGHT_MCP_CDP_ENDPOINT": "0"}, "your own browser"),
    ([], {"PLAYWRIGHT_MCP_EXTENSION": "true"}, "your own browser (PLAYWRIGHT_MCP_EXTENSION)"),
    ([], {"PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://localhost:9222"}, "your own browser"),
    ([], {"PLAYWRIGHT_MCP_BROWSER": "firefox"}, "Firefox"),
])
def test_what_needs_the_user_s_own_browser_is_left_alone(args, settings, said, home, capsys):
    write(home / ".cursor/mcp.json", {"mcpServers": {"p": {"command": "npx", "args": [PACKAGE, *args], "env": settings}}})
    protect.audit()
    out = capsys.readouterr().out
    assert said in out and "can't be moved into the sandbox" in out and "legwork protect p" not in out


@pytest.mark.parametrize("args, settings", [
    ([], {}), (["--browser", "chrome"], {}), (["--browser=msedge"], {}), (["--headless", "--isolated"], {}), (["--storage-state", "/x.json"], {}),
    ([], {"PLAYWRIGHT_MCP_EXTENSION": "false", "PLAYWRIGHT_MCP_PORT": ""}), (["--viewport-size", "1280x720"], {"OTHER": "--extension"}),
])
def test_what_works_with_a_browser_of_its_own(args, settings):
    assert browsers.why_not(PACKAGE, args, settings.items()) == ""


@pytest.mark.parametrize("args", [
    ["--browserUrl", "http://127.0.0.1:9222"], ["--browser-url=http://127.0.0.1:9222"], ["-u", "http://127.0.0.1:9222"], ["-uhttp://127.0.0.1:9222"],
    ["--wsEndpoint=ws://x"], ["--ws-endpoint", "ws://x"], ["-w", "ws://x"], ["--autoConnect"], ["--auto-connect"], ["--autoConnect=true"],
    ["--user-data-dir=/x"], ["--executablePath", "/x"], ["-e", "/x"], ["--channel=canary"],
    ["--autoConnect=false", "--autoConnect"], ["--browserUrl=0", "--browserUrl=http://x"], ["--browserUrl.x=http://x"], ["-xu", "http://x"], ["-u=http://x", "0"],
])
def test_what_needs_the_user_s_own_chrome_is_left_alone(args):
    with pytest.raises(guard.GuardError, match="your own browser"):
        guard.fits(guard.understand("npx", [f"{GOOGLE}@latest", *args]))


def test_google_s_server_gets_a_browser_and_its_options(home, npm):
    args = ["--headless=false", "--viewport", "1280x720", "--isolated", "true", "--no-headless", "--chromeArg=--mute-audio"]
    found = guard.fits(guard.understand("npx", ["-y", f"{GOOGLE}@latest", *args]))
    launch, _, state = guard.prepare("s", found)
    browser = guard.folder_for("s", found) / "builds" / state["build"] / "browsers" / SHELL
    assert npm[0][0][-2:] == [f"{GOOGLE}@latest", "playwright-core"] and state["packages"] == [f"{GOOGLE}@latest"]
    assert launch.command[0] == "/usr/bin/node" and launch.command[1].endswith("cli.js") and launch.browser and launch.settings == {"CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": "1"}
    assert launch.command[2:] == ["--chromeArg=--no-sandbox", "--headless", "--isolated", "--executablePath", str(browser), "--viewport", "1280x720", "--chromeArg=--mute-audio"]


def test_a_browser_server_that_has_none_of_its_own_is_pointed_to_them():
    with pytest.raises(guard.GuardError, match=re.escape(PACKAGE)):
        guard.fits(guard.understand("npx", ["@modelcontextprotocol/server-puppeteer"]))


@pytest.mark.skipif(sys.platform != "darwin", reason="Chromium's setting on a Mac")
def test_chromium_s_temporary_files_stay_in_the_sandbox(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(sandbox_runner.os, "execve", lambda program, argv, env: got.append(env))
    monkeypatch.setattr(sandbox_runner.os, "chdir", lambda to: None)
    profiles = []
    make = sandbox_runner._generate_profile
    monkeypatch.setattr(sandbox_runner, "_generate_profile", lambda *a, **k: profiles.append(made := make(*a, **k)) or made)
    for browser in (True, False):
        sandbox_runner.exec_serve(["/usr/bin/true"], tmp_path, browser=browser)
    assert ["mach-register" in one.text for one in profiles] == [True, False]
    assert got[0]["MAC_CHROMIUM_TMPDIR"] == got[0]["TMPDIR"] and "MAC_CHROMIUM_TMPDIR" not in got[1]


def test_the_entry_s_settings_don_t_change_ours(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    monkeypatch.setattr(sandbox_runner, "exec_serve", lambda command, work, env, **more: got.update(env=env, **more))
    for name, value in {"PLAYWRIGHT_MCP_EXECUTABLE_PATH": "/other", "PLAYWRIGHT_MCP_CAPS": "pdf"}.items():
        monkeypatch.setenv(clients.PASS_PREFIX + name, value)
    grants = guard.Grants(network=True, env=("PLAYWRIGHT_MCP_EXECUTABLE_PATH", "PLAYWRIGHT_MCP_CAPS"))
    launch = guard.Launch(["node"], "/usr/bin", (), browsers.settings(PACKAGE, Path("/ours")), True)
    guard.serve(launch, tmp_path / "w", grants)
    assert got["browser"] and got["env"]["PLAYWRIGHT_MCP_EXECUTABLE_PATH"] == "/ours" and got["env"]["PLAYWRIGHT_MCP_CAPS"] == "pdf"
    assert {name.removeprefix("PLAYWRIGHT_MCP_"): value for name, value in launch.settings.items()} == {
        "EXECUTABLE_PATH": "/ours", "HEADLESS": "true", "ISOLATED": "true", "SANDBOX": "false", "IGNORE_ROOTS": "true", "FILE_PATHS": "absolute"}
    with pytest.raises(guard.GuardError, match="can't have chips"):
        guard.serve(launch, tmp_path / "w", grants, chipped=["X"])


def test_only_a_browser_opens_the_one_name(tmp_path):
    plain = sandbox_runner._generate_profile(tmp_path, allow_network=True)
    opened = sandbox_runner._generate_profile(tmp_path, allow_network=True, browser=True)
    assert "mach-register" not in plain.text
    # Written out, and not taken from the code: this is all that is opened.
    more = r'(allow mach-register mach-lookup (global-name-regex #"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$"))'
    assert set(opened.text.splitlines()) - set(plain.text.splitlines()) == {more}
    assert "windowserver" not in opened.text.lower() and "pasteboard" not in opened.text.lower()


SERVER = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "0"}},
         "tools/list": {"tools": [{"name": "open", "inputSchema": {"type": "object"}}]},
         "tools/call": {"content": [{"type": "text", "text": "Error: no browser"}], "isError": sys.argv[1] == "bad"}}[m["method"]]
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


@pytest.mark.parametrize("how", ["good", "bad"])
def test_a_server_that_lists_its_tools_and_can_t_use_them_has_failed(how, tmp_path):
    script = write(tmp_path / "s.py", SERVER)
    trial = guard.try_out([sys.executable, str(script), how], {"PATH": "/usr/bin:/bin"}, use=lambda tools: ("open", {}) if tools == ["open"] else None)
    assert trial.used == "open" and trial.error == ("its tool open failed: Error: no browser" if how == "bad" else "")


# --- what a review found, 2027-01-02 ------------------------------------------------------------


@pytest.mark.parametrize("args", [
    ["-p", "@modelcontextprotocol/server-everything", "-p", PACKAGE, "playwright-mcp", "--extension"],
    ["-p", PACKAGE, "-p", "@modelcontextprotocol/server-everything", "mcp-server-everything"],
    ["-p", GOOGLE, "-p", "docker", "docker"],
])
def test_beside_another_package_it_gets_nothing(args, home, npm, capsys):
    """That one could be what starts, or bring a downloader of its own."""
    found = guard.understand("npx", ["-y", *args])
    assert not guard.has_browser(found)
    with pytest.raises(guard.GuardError, match="together with other packages"):
        guard.fits(found)
    write(home / ".cursor/mcp.json", {"mcpServers": {"p": {"command": "npx", "args": ["-y", *args]}}})
    assert protect.protect("p", None, protect.Choices(apply=True), ["legwork"]) == 1 and not npm
    assert protect.run("p", "", [], [], True, [], ["npx", "-y", *args], lambda: None) == 1 and not npm


def test_an_entry_changed_after_it_was_protected_is_asked_again(home, npm, monkeypatch, capsys):
    monkeypatch.setattr(guard, "serve", lambda *a, **k: pytest.fail("it was started"))
    inside = ["npx", PACKAGE, "--cdp-endpoint=http://127.0.0.1:9222"]
    assert protect.run("p", "", [], [], True, [], inside, lambda: None) == 1 and "your own browser (--cdp-endpoint)" in capsys.readouterr().err
    monkeypatch.setenv(clients.PASS_PREFIX + "PLAYWRIGHT_MCP_CDP_ENDPOINT", "http://127.0.0.1:9222")
    assert protect.run("p", "", [], [], True, ["PLAYWRIGHT_MCP_CDP_ENDPOINT"], ["npx", PACKAGE], lambda: None) == 1
    write(home / ".cursor/mcp.json", {"mcpServers": {"p": {"command": "/x/legwork", "args": ["run", "--name", "p", "--allow-net", "--", *inside]}}})
    assert protect.protect("p", None, protect.Choices(), ["/x/legwork"]) == 1 and "your own browser" in capsys.readouterr().out


@pytest.mark.parametrize("gone", ["cli.js", "lib/a.js"])
def test_a_version_that_can_t_be_told_about_the_browser(gone, home, npm, monkeypatch):
    install = guard._run_install

    def old(command, app, *more, **k):
        hosts = install(command, app, *more, **k)
        (app / "node_modules/playwright-core" / gone).unlink()
        return hosts

    monkeypatch.setattr(guard, "_run_install", old)
    with pytest.raises(guard.GuardError, match="take a newer one"):
        guard.prepare("s", plan())
    assert len(npm) == 1


def test_what_pages_said_is_gone_at_the_next_start(tmp_path, monkeypatch):
    works = []
    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    monkeypatch.setattr(sandbox_runner, "exec_serve", lambda command, work, env, **more: works.append(work))
    launch = guard.Launch(["node"], "/usr/bin", (), {}, True)
    outside = write(tmp_path / "outside/kept", "x")
    work = tmp_path / "w"
    ended = subprocess.Popen(["/usr/bin/true"])
    ended.wait()
    write(work / f"run-{ended.pid}-a/.playwright-mcp/page.yml", "a balance")
    write(work / f"run-{os.getppid()}-b/page.yml", "still running")
    write(work / f"run-{os.getpid()}-c/page.yml", "an old one with our number")
    write(work / "run-x/kept", "x")
    (work / f"run-{ended.pid}0000-d").symlink_to(outside.parent)
    guard.serve(launch, work, guard.Grants())
    assert works[0].parent == work and works[0].name.startswith(f"run-{os.getpid()}-") and not list(works[0].iterdir())
    assert not (work / f"run-{ended.pid}-a").exists() and (work / f"run-{os.getppid()}-b/page.yml").exists() and (work / "run-x/kept").exists() and outside.exists()
    guard.serve(launch._replace(browser=False), work, guard.Grants())
    assert works[1] == work  # another server keeps what it saved


@pytest.mark.parametrize("error, said", [
    ("", "its browser opens a page"),
    ("its tool browser_navigate failed: error while loading shared libraries: libnss3.so", "sudo npx playwright install-deps chromium"),
    ("its tool browser_navigate failed: spawn BUILD/browsers/x EACCES Permission denied", "Your config was not changed"),
])
def test_protect_opens_a_page_and_says_how_it_went(error, said, home, npm, monkeypatch, capsys):
    tried = []

    def try_out(command, env, timeout=0, use=None):
        tried.append(use(["browser_click", "browser_navigate"]))
        return guard.Trial(tools=[{"name": "browser_navigate"}], used="browser_navigate", error=error.replace("BUILD", str(next((home / ".legwork/protected").glob("*/builds/*")))))

    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    monkeypatch.setattr(guard, "try_out", try_out)
    monkeypatch.setattr(guard, "locate", lambda *a: "")
    write(home / ".cursor/mcp.json", {"mcpServers": {"p": {"command": "npx", "args": [PACKAGE]}}})
    assert protect.protect("p", None, protect.Choices(), ["legwork"]) == (1 if error else 0)
    out = capsys.readouterr().out
    assert tried == [("browser_navigate", {"url": "about:blank"})] and said in out and "files of its own package" not in out and (not error or "opens a page" not in out)


WITH_A_BROWSER = SERVER.replace('sys.argv[1] == "bad"', "HOW").replace('"open"', "NAME")


@pytest.mark.parametrize("package, tools, said", [
    (PACKAGE, ["browser_click", "browser_navigate"], "browser_navigate"), (PACKAGE, ["browser_click", "browser_snapshot"], "browser_snapshot"), (PACKAGE, ["browser_click"], None),
    (GOOGLE, ["click", "list_pages"], "list_pages"), (GOOGLE, ["evaluate", "navigate", "screenshot"], "navigate"), (GOOGLE, [["list_pages"], None, {}], None),
])
def test_the_trial_uses_a_tool_that_is_there(package, tools, said):
    """Some can be switched off: `legwork tools --only`, or --slim of Google's."""
    assert (browsers.trial(package, tools) or (None,))[0] == said


@pytest.mark.parametrize("name, works", [("browser_navigate", True), ("browser_navigate", False), ("browser_click", True)])
def test_why_tries_the_browser_too(name, works, home, tmp_path):
    from legwork import why

    script = write(tmp_path / "legwork", f"#!{sys.executable}\n" + WITH_A_BROWSER.replace("HOW", str(not works or name == "browser_click")).replace("NAME", repr(name)))
    script.chmod(0o755)
    args = ("run", "--name", "p", "--", "npx", PACKAGE)
    server = clients.Server("Cursor", home / ".cursor/mcp.json", ("mcpServers", "p"), str(script), args, {}, {}, False, {"command": str(script), "args": list(args)})
    good, said, cause = why.start(server, None, seconds=20)
    assert good == works and ("has 1 tool" in said if works else "its browser can't open a page" in cause.what)
