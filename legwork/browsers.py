"""Servers that drive a web browser: Microsoft's Playwright server and
Google's Chrome DevTools server, each with a browser of its own.

Such a server was left alone, for the browser it opens is yours: with your
cookies, and on a Mac with a line to the window system, which a sandbox can't
give away by halves. But there is also a Chrome without a window (the
"headless shell"), and that one needs neither (measured on macOS 26.6,
2027-01-02). So Legwork installs it beside the server, and the two run in one
sandbox: no cookie, no sign-in, no clipboard, no keychain and no file of
yours. The sandbox of the browser's own can't start inside another one, so it
is switched off: a page that breaks out of the browser is in Legwork's.

It matters more here than for most servers. What a page says reaches the AI,
and one of Playwright's tools runs code that the AI writes, with all that the
server may reach.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

PLAYWRIGHT = "@playwright/mcp"
DEVTOOLS = "chrome-devtools-mcp"
WITH_THEIR_OWN = frozenset({PLAYWRIGHT, DEVTOOLS})

_OWN = "it gets a browser of its own, without a window: none of your cookies, sign-ins or open pages"
ABOUT = {
    PLAYWRIGHT: _OWN + ". A sign-in it should have: export it to a file, add --storage-state FILE to the server's arguments, and run this once more with --allow-read FILE",
    DEVTOOLS: _OWN,
}
DOWNLOADS = "downloading a browser without a window for it (110 to 140 MB, from Microsoft's address for Playwright)"

# What downloads the browser. Playwright's server brings it along; it has no
# packages of its own, and each version of it names one version of the browser.
_DOWNLOADER = "playwright-core"
MORE_PACKAGES = {DEVTOOLS: (_DOWNLOADER,)}

# What only makes sense with the user's own browser, or is ours to say. Written
# as it is compared: without dashes, for Google's server takes --browser-url
# and --browserUrl.
_YOURS = "it is set to use your own browser ({}), with your sign-ins in it. That can't be done in a sandbox; without it, it gets a browser of its own"
_IN_A_FILE = "its options are in a file of their own ({}), where Legwork doesn't look, and it could name your own browser; put them in its arguments instead"
_REFUSED = {
    PLAYWRIGHT: {
        **dict.fromkeys(("extension", "cdpendpoint", "endpoint", "userdatadir", "executablepath"), _YOURS), "config": _IN_A_FILE,
        "port": "it is set to be reached over the network ({}), and `protect` is for a server that the app starts",
        "sandbox": "it asks for the browser's own sandbox ({}), which can't start inside Legwork's",
    },
    DEVTOOLS: {
        **dict.fromkeys(("autoconnect", "browserurl", "u", "wsendpoint", "w", "userdatadir", "executablepath", "e", "channel"), _YOURS), "config": _IN_A_FILE,
    },
}
TOGETHER = "it starts a browser server together with other packages, and Legwork can't tell which of them drives the browser; name that server alone"
TOO_OLD = "this version has no browser of its own that Legwork can install or set up; take a newer one"
# Chromium without what it needs from the system (Linux).
MISSING = re.compile(r"error while loading shared libraries|missing dependencies|install-deps")
INSTALL_MISSING = "Its browser needs some libraries of the system. On Ubuntu and Debian: sudo npx playwright install-deps chromium. Elsewhere your system's own Chromium brings them, such as: sudo dnf install chromium"
_ONLY = "it asks for {}; in the sandbox only Chromium works"
_FOLDER = "browsers"  # in the build, so it is read-only when the server runs

# Each opens the browser, with no network: a server lists its tools without a
# browser, and then fails at the first one. More than one, for an entry can
# switch some off (`legwork tools --only`, or --slim of Google's).
_TRIALS = {
    PLAYWRIGHT: (("browser_navigate", {"url": "about:blank"}), ("browser_tabs", {"action": "list"}), ("browser_snapshot", {})),
    DEVTOOLS: (("list_pages", {}), ("navigate", {"url": "about:blank"})),
}


def trial(package: str, tools: Iterable[object]) -> tuple[str, dict] | None:
    """The tool to call, of the ones that the server listed, or None."""
    listed = [one for one in tools if isinstance(one, str)]  # a server can send anything
    return next((one for one in _TRIALS[package] if one[0] in listed), None)


# "--extension=false" is no extension. An option with a value is never off:
# "--cdp-endpoint 0" says something, and the next one may say more.
_SWITCHES = frozenset({"extension", "sandbox", "autoconnect"})


def _mentions(args: Iterable[str]) -> list[tuple[str, str, str]]:
    """Every option that a command may hold: (as it is compared, as written,
    its value). Each word that looks like one counts, also where it may be
    another one's value, and each time: which of two counts is for the
    server to say, and Legwork doesn't guess it."""
    found: list[tuple[str, str, str]] = []
    words = list(args)
    for i, word in enumerate(words):
        after = words[i + 1] if i + 1 < len(words) else ""
        if match := re.match(r"--([^=\s.]+)[^=\s]*(?:=(.*))?", word, re.DOTALL):
            found.append((_plain(match[1]), f"--{match[1]}", match[2] if match[2] is not None else after))
        elif match := re.match(r"-([A-Za-z]+)", word):
            found += [(letter, f"-{letter}", "") for letter in match[1]]
    return found


def _plain(name: str) -> str:
    return name.replace("-", "").replace("_", "").lower()


def why_not(package: str, args: Iterable[str], settings: Iterable[tuple[str, str]]) -> str:
    """Why this entry can't have a browser of its own, or ""."""
    said = _mentions(args)
    if package == PLAYWRIGHT:
        said += [(_plain(name.removeprefix("PLAYWRIGHT_MCP_")), name, value) for name, value in settings if name.startswith("PLAYWRIGHT_MCP_") and value]
    for name, written, value in said:
        if name in _REFUSED[package] and not (name in _SWITCHES and value.lower() in ("false", "0")):
            return _REFUSED[package][name].format(written)
        if package == PLAYWRIGHT and name == "browser" and (other := next((one for one in ("Firefox", "WebKit") if one.lower() in value.lower()), "")):
            return _ONLY.format(other)
    return ""


def install_command(package: str, build: Path, node: str) -> tuple[list[str], Path, dict[str, str]] | None:
    """(what downloads the browser, the folder that it may write, its
    settings), or None when this version of the server has no such part, or
    doesn't know the settings by which it is told about the browser."""
    modules = build / "node_modules"
    script = modules / _DOWNLOADER / "cli.js"
    if not script.is_file():
        return None
    if package == PLAYWRIGHT and not any(b"PLAYWRIGHT_MCP_EXECUTABLE_PATH" in found.read_bytes()
                                         for name in (_DOWNLOADER, "playwright", PLAYWRIGHT) for found in (modules / name).rglob("*.js") if found.is_file()):
        return None
    folder = build / _FOLDER
    return [node, str(script), "install", "--only-shell", "--no-progress", "chromium"], folder, {"PLAYWRIGHT_BROWSERS_PATH": str(folder)}


def program(build: Path) -> Path | None:
    for name in ("chrome-headless-shell", "headless_shell"):
        for found in sorted((build / _FOLDER).glob(f"chromium_headless_shell-*/*/{name}")):
            if found.is_file() and found.resolve().is_relative_to(build.resolve()):
                return found
    return None


def arguments(package: str, args: Iterable[str], browser: Path) -> list[str]:
    """The server's arguments as it is started. Playwright's stay as they are:
    it takes ours as settings. Google's has no settings, and an option that is
    there twice is an error to it, so the entry's word about a window goes."""
    if package != DEVTOOLS:
        return list(args)
    kept: list[str] = []
    for word in args:
        if kept and kept[-1] == "" and word.lower() in ("true", "false"):
            continue  # the value of one that went
        kept.append("" if re.match(r"--(?:no-)?(?:headless|isolated)(?:=|$)", word, re.IGNORECASE) else word)
    return ["--chromeArg=--no-sandbox", "--headless", "--isolated", "--executablePath", str(browser), *filter(None, kept)]


def settings(package: str, browser: Path) -> dict[str, str]:
    """As settings and not as arguments: a version that doesn't know one
    leaves it out, where it would stop at an argument. The files it writes go
    to its own folder (not to the app's project, which it can't reach), and
    are named in full, so that the AI finds them."""
    return {
        "PLAYWRIGHT_MCP_EXECUTABLE_PATH": str(browser), "PLAYWRIGHT_MCP_HEADLESS": "true", "PLAYWRIGHT_MCP_ISOLATED": "true",
        "PLAYWRIGHT_MCP_SANDBOX": "false", "PLAYWRIGHT_MCP_IGNORE_ROOTS": "true", "PLAYWRIGHT_MCP_FILE_PATHS": "absolute",
    } if package == PLAYWRIGHT else {"CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": "1"}  # a file could name another browser
