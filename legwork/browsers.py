"""Servers that drive a web browser: Microsoft's Playwright server, with a
browser of its own.

Such a server was left alone, for the browser it opens is yours: with your
cookies, and on a Mac with a line to the window system, which a sandbox can't
give away by halves. But Playwright also has a browser without a window (the
"headless shell"), and that one needs neither (measured on macOS 26.6,
2027-01-02). So Legwork installs it beside the server, and the two run in one
sandbox: no cookie, no sign-in, no clipboard, no keychain and no file of
yours. The sandbox of the browser's own can't start inside another one, so it
is switched off: a page that breaks out of the browser is in Legwork's.

It matters more here than for most servers. What a page says reaches the AI,
and one of the server's tools runs code that the AI writes, with all that the
server may reach.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

PLAYWRIGHT = "@playwright/mcp"
ABOUT = ("it gets a browser of its own, without a window: none of your cookies, sign-ins or open pages. "
         "A sign-in it should have: export it to a file, and add --storage-state FILE to the server's arguments")
DOWNLOADS = "downloading a browser without a window for it (about 90 MB, from Microsoft's address for Playwright)"

# What only makes sense with the user's own browser, or is ours to say.
_YOURS = "it is set to use your own browser ({}), with your sign-ins in it. That can't be done in a sandbox; without it, it gets a browser of its own"
_REFUSED = {
    "--extension": _YOURS, "--cdp-endpoint": _YOURS, "--endpoint": _YOURS, "--user-data-dir": _YOURS, "--executable-path": _YOURS,
    "--port": "it is set to be reached over the network ({}), and `protect` is for a server that the app starts",
    "--config": "its options are in a file of their own ({}), where Legwork doesn't look, and it could name your own browser; put them in its arguments instead",
    "--sandbox": "it asks for the browser's own sandbox ({}), which can't start inside Legwork's",
}
_ONLY = "it asks for {}; in the sandbox only Chromium works"
_FOLDER = "browsers"  # in the build, so it is read-only when the server runs

# Opens a page that is on no network: a server lists its tools without a
# browser, and then fails at the first one.
TRIAL = ("browser_navigate", {"url": "about:blank"})


def why_not(args: Iterable[str], settings: Iterable[tuple[str, str]]) -> str:
    """Why this Playwright entry can't have a browser of its own, or ""."""
    said: dict[str, str] = {}
    words = list(args)
    for i, word in enumerate(words):
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            said[name] = value if equals else words[i + 1] if i + 1 < len(words) else ""
    for name, value in settings:
        if name.startswith("PLAYWRIGHT_MCP_") and value and value.lower() not in ("false", "0"):
            said.setdefault("--" + name.removeprefix("PLAYWRIGHT_MCP_").lower().replace("_", "-"), value)
    for name, reason in _REFUSED.items():
        if name in said:
            return reason.format(name)
    browser = said.get("--browser", "").lower()
    if browser.startswith(("firefox", "webkit")):
        return _ONLY.format("Firefox" if browser.startswith("firefox") else "WebKit")
    return ""


def install_command(build: Path, node: str) -> tuple[list[str], dict[str, str]] | None:
    """(what downloads the browser, its settings), or None when this version
    of the server has no such part."""
    script = build / "node_modules" / "playwright-core" / "cli.js"
    if not script.is_file():
        return None
    return [node, str(script), "install", "--only-shell", "--no-progress", "chromium"], {"PLAYWRIGHT_BROWSERS_PATH": str(build / _FOLDER)}


def program(build: Path) -> Path | None:
    for name in ("chrome-headless-shell", "headless_shell"):
        for found in sorted((build / _FOLDER).glob(f"chromium_headless_shell-*/*/{name}")):
            if found.is_file() and found.resolve().is_relative_to(build.resolve()):
                return found
    return None


def settings(browser: Path) -> dict[str, str]:
    """As settings and not as arguments: a version that doesn't know one
    leaves it out, where it would stop at an argument. The files it writes go
    to its own folder (not to the app's project, which it can't reach), and
    are named in full, so that the AI finds them."""
    return {
        "PLAYWRIGHT_MCP_EXECUTABLE_PATH": str(browser), "PLAYWRIGHT_MCP_HEADLESS": "true", "PLAYWRIGHT_MCP_ISOLATED": "true",
        "PLAYWRIGHT_MCP_SANDBOX": "false", "PLAYWRIGHT_MCP_IGNORE_ROOTS": "true", "PLAYWRIGHT_MCP_FILE_PATHS": "absolute",
    }
