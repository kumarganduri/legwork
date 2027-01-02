"""Microsoft's Playwright server, with a browser of its own (browsers.py).
scripts/e2e_browser.py does it with the real server and the real browser."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from legwork import browsers, clients, guard, protect, sandbox_runner
from legwork.registry import NPM

PACKAGE = browsers.PLAYWRIGHT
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
    runs: list[tuple[list[str], dict]] = []

    def install(command, app, cache, path, read_only=(), settings=None):
        runs.append((command, settings or {}))
        if command[:2] == ["npm", "install"]:
            write(app / "node_modules" / PACKAGE / "package.json", {"name": PACKAGE, "version": "0.0.88", "bin": {"playwright-mcp": "cli.js"}})
            write(app / "node_modules" / PACKAGE / "cli.js", "#!/usr/bin/env node\n")
            write(app / "node_modules/playwright-core/cli.js", "")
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
    fetch, settings = npm[1]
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
    ([], {"PLAYWRIGHT_MCP_EXTENSION": "true"}, "your own browser (--extension)"),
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
    assert browsers.why_not(args, settings.items()) == ""


def test_another_browser_server_is_pointed_to_it():
    with pytest.raises(guard.GuardError, match=re.escape(PACKAGE)):
        guard.fits(guard.understand("npx", ["chrome-devtools-mcp@latest"]))


def test_the_entry_s_settings_don_t_change_ours(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(sandbox_runner, "_check_backend_available", lambda: None)
    monkeypatch.setattr(sandbox_runner, "exec_serve", lambda command, work, env, **more: got.update(env=env, **more))
    for name, value in {"PLAYWRIGHT_MCP_EXECUTABLE_PATH": "/other", "PLAYWRIGHT_MCP_CAPS": "pdf"}.items():
        monkeypatch.setenv(clients.PASS_PREFIX + name, value)
    grants = guard.Grants(network=True, env=("PLAYWRIGHT_MCP_EXECUTABLE_PATH", "PLAYWRIGHT_MCP_CAPS"))
    launch = guard.Launch(["node"], "/usr/bin", (), browsers.settings(Path("/ours")), True)
    guard.serve(launch, tmp_path / "w", grants)
    assert got["browser"] and got["env"]["PLAYWRIGHT_MCP_EXECUTABLE_PATH"] == "/ours" and got["env"]["PLAYWRIGHT_MCP_CAPS"] == "pdf"
    with pytest.raises(guard.GuardError, match="can't have chips"):
        guard.serve(launch, tmp_path / "w", grants, chipped=["X"])


def test_only_a_browser_opens_the_one_name(tmp_path):
    plain = sandbox_runner._generate_profile(tmp_path, allow_network=True)
    opened = sandbox_runner._generate_profile(tmp_path, allow_network=True, browser=True)
    assert "mach-register" not in plain.text
    assert set(opened.text.splitlines()) - set(plain.text.splitlines()) == {sandbox_runner._CHROMIUM}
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
    trial = guard.try_out([sys.executable, str(script), how], {"PATH": "/usr/bin:/bin"}, use=("open", {}))
    assert trial.tools and trial.error == ("its tool open failed: Error: no browser" if how == "bad" else "")
