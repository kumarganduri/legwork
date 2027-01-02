"""End to end: Microsoft's and Google's browser servers, each with a browser of its own, in the sandbox.

    uv run python scripts/e2e_browser.py

The real servers from npm, the browser that Playwright downloads for each (110
to 140 MB), and the config that `legwork protect --apply` writes, started the way
an AI app starts it. The pages are served on this computer, so nothing but
the install needs the internet. Works in a temporary project folder and a
temporary LEGWORK_HOME.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_protect import LEGWORK, check  # noqa: E402

from legwork.mcp_stdio import StdioMCPClient  # noqa: E402

PACKAGE, GOOGLE = "@playwright/mcp@0.0.88", "chrome-devtools-mcp@1.17.0"
PAGE = "<title>Ostermoor</title><h1>The whale sings</h1><a href='two.html'>next page</a>"
# What a page could talk an AI into: the tool runs code, and the code gets out
# of the tool's own limits to the whole of Node.
READS = """async (page) => { const p = page.constructor.constructor("return process")();
 try { return "READ: " + p.getBuiltinModule("fs").readFileSync(%s, "utf8"); } catch (e) { return "REFUSED: " + e.code; } }"""


def without_libraries() -> None:
    """On a Linux that lacks what the browser needs: protect says so, and
    changes nothing. `scripts/e2e_browser.py --without-libraries`"""
    base = Path(tempfile.mkdtemp(prefix="legwork-e2e-browser-", dir=Path.home()))
    try:
        config = base / ".mcp.json"
        config.write_text(json.dumps({"mcpServers": {"e2e-browser": {"command": "npx", "args": ["-y", PACKAGE]}}}))
        before = config.read_text()
        done = subprocess.run([*LEGWORK, "protect", "e2e-browser", "--allow-net", "--apply"], cwd=base, env={**os.environ, "LEGWORK_HOME": str(base / "legwork")},
                              capture_output=True, text=True, timeout=900)
        said = done.stdout + done.stderr
        check(done.returncode == 1 and "needs some libraries of the system" in said, "a library that is missing is said", said)
        check(config.read_text() == before, "and the config is as it was")
    finally:
        shutil.rmtree(base)


def main() -> None:
    if sys.argv[1:] == ["--without-libraries"]:
        return without_libraries()
    base = Path(tempfile.mkdtemp(prefix="legwork-e2e-browser-", dir=Path.home()))  # in the home folder, which the sandbox hides
    site = base / "site"
    site.mkdir()
    (site / "index.html").write_text(PAGE)
    (site / "two.html").write_text("<title>Two</title>")
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        run(base, f"http://127.0.0.1:{server.server_address[1]}/")
    finally:
        server.shutdown()
        shutil.rmtree(base)
    print("all good")


def run(base: Path, address: str) -> None:
    project, private = base / "project", base / "private.txt"
    project.mkdir()
    private.write_text("my own words")
    config = project / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"e2e-browser": {"command": "npx", "args": ["-y", PACKAGE]}}}))
    env = {**os.environ, "LEGWORK_HOME": str(base / "legwork")}

    def legwork(*words: str) -> str:
        done = subprocess.run([*LEGWORK, *words], cwd=project, env=env, capture_output=True, text=True, timeout=900)
        check(done.returncode == 0, f"legwork {' '.join(words[:2])} ends well", done.stdout + done.stderr)
        return done.stdout + done.stderr

    print("protect")
    said = legwork("protect", "e2e-browser", "--allow-net", "--apply")
    check("its browser opens a page" in said, "it was tried with a page", said)

    def use(entry: dict, calls: list[tuple[str, dict]]) -> list[dict]:
        client = StdioMCPClient([entry["command"], *entry["args"]], env={**env, **entry.get("env", {})})
        try:
            client.initialize(timeout=180)
            return [client.request("tools/call", {"name": name, "arguments": given}, timeout=90)["result"] for name, given in calls]
        finally:
            client.close()

    def text(result: dict) -> str:
        return " ".join(c.get("text", "") for c in result["content"])

    print("use")
    entry = json.loads(config.read_text())["mcpServers"]["e2e-browser"]
    read = ("browser_run_code_unsafe", {"code": READS % json.dumps(str(private))})
    opened, seen, clicked, picture, tried = use(entry, [
        ("browser_navigate", {"url": address}), ("browser_snapshot", {}), ("browser_click", {"element": "the link", "target": "a"}),
        ("browser_take_screenshot", {}), read,
    ])
    check("Ostermoor" in text(opened), "a page opens", opened)
    check("The whale sings" in text(seen), "its text reaches the AI", seen)
    check("Two" in text(clicked), "a link can be clicked", clicked)
    check(any(c.get("type") == "image" and len(c.get("data", "")) > 1000 for c in picture["content"]), "a picture of it is made", str(picture)[:500])
    check("REFUSED" in text(tried) and "my own words" not in text(tried), "code that the AI is told to run can't read a file of yours", tried)

    # The same code can read the file when its folder is granted: so it was the sandbox that refused.
    shutil.copy(private, base / "site" / "private.txt")
    legwork("protect", "e2e-browser", "--allow-net", "--allow-read", str(base / "site"), "--apply")
    undone = json.loads(config.read_text())
    entry = undone["mcpServers"]["e2e-browser"]
    _, tried = use(entry, [("browser_navigate", {"url": address}), ("browser_run_code_unsafe", {"code": READS % json.dumps(str(base / "site" / "private.txt"))})])
    check("READ: my own words" in text(tried), "and can, in a folder that you grant", tried)

    # A sign-in that the user gives it, as Playwright saves one. Under the same
    # name, so that nothing is downloaded again.
    state = base / "login.json"
    state.write_text(json.dumps({"cookies": [{"name": "who", "value": "made-up", "domain": "127.0.0.1", "path": "/", "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []}))
    config.write_text(json.dumps({"mcpServers": {"e2e-browser": {"command": "npx", "args": ["-y", PACKAGE, "--storage-state", str(state)]}}}))
    legwork("protect", "e2e-browser", "--allow-net", "--allow-read", str(state), "--apply")
    entry = json.loads(config.read_text())["mcpServers"]["e2e-browser"]
    _, cookie = use(entry, [("browser_navigate", {"url": address}), ("browser_evaluate", {"function": "() => document.cookie"})])
    check("who=made-up" in text(cookie), "a sign-in that you give it is there", cookie)
    config.write_text(json.dumps(undone))

    print("undo")
    legwork("unprotect", "e2e-browser", "--apply")
    check(json.loads(config.read_text())["mcpServers"]["e2e-browser"] == {"command": "npx", "args": ["-y", PACKAGE]}, "the entry is as it was")

    print("google's")
    config.write_text(json.dumps({"mcpServers": {"e2e-google": {"command": "npx", "args": ["-y", GOOGLE, "--no-usage-statistics", "--no-performance-crux", "--isolated"]}}}))
    said = legwork("protect", "e2e-google", "--allow-net", "--apply")
    check("its browser opens a page" in said, "it was tried with a page", said)
    entry = json.loads(config.read_text())["mcpServers"]["e2e-google"]
    opened, seen, picture, trace, refused, files = use(entry, [
        ("new_page", {"url": address}), ("take_snapshot", {"pageId": 2}), ("take_screenshot", {"pageId": 2}),
        ("performance_start_trace", {"pageId": 2, "reload": True, "autoStop": True}), ("navigate_page", {"pageId": 2, "type": "url", "url": private.as_uri()}), ("take_snapshot", {"pageId": 2}),
    ])
    check("Ostermoor" in text(opened), "a page opens", opened)
    check("The whale sings" in text(seen), "its text reaches the AI", seen)
    check(any(c.get("type") == "image" for c in picture["content"]), "a picture of it is made", str(picture)[:500])
    check("trace has been stopped" in text(trace) and not trace.get("isError"), "how fast the page is can be recorded", trace)
    check("my own words" not in text(files) and "ERR_" in text(refused) + text(files), "its browser can't open a file of yours", (refused, files))
    # Another set of tools, the same install.
    config.write_text(json.dumps({"mcpServers": {"e2e-google": {"command": "npx", "args": ["-y", GOOGLE, "--slim", "--no-usage-statistics"]}}}))
    said = legwork("protect", "e2e-google", "--allow-net")
    check("its browser opens a page" in said and "3 tools" in said, "with few tools it is tried as well", said)


if __name__ == "__main__":
    main()
