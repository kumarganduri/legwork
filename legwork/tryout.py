"""legwork try: run a stranger's project in the sandbox, and see what it does.

The project gets a made-up home folder with bait in it (bait.py), and can
read nothing of the user's, write nowhere else, and reach no address but the
package registries while it installs. macOS's kernel tells what the sandbox
blocked and which program opened which bait; each line carries this run's own
mark, so it is the project's whatever became of the process that started it.

Nothing seen is not proof of anything: a program can wait for days, or for a
click, and the kernel drops lines when it is busy. The report says so.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import pty
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from legwork import bait, behavior, chips, guard, linux_box, local_store, netlog, project_files, registry_store, repo_fetcher, sandbox_runner

INSTALL_SECONDS = 600
RUN_SECONDS = 60
QUIET_SECONDS = 3  # after the end, for the kernel's last lines and what was left running
_REGISTRIES = ("registry.npmjs.org", "registry.yarnpkg.com", "pypi.org", "files.pythonhosted.org")
# Where a dev server listens. It may also connect to these, when nothing of
# the user's listens there: a server often calls itself.
_OWN_PORTS = (3000, 3001, 3002, 4000, 4173, 4200, 4321, 5000, 5173, 5174, 6006, 8000, 8080, 8081, 8888, 9000, 24678)


class TryError(Exception):
    pass


# --- the sandbox ---------------------------------------------------------------------


def _quoted(path: Path | str) -> str:
    text = str(path)
    if not text.isprintable():
        raise TryError("the project's folder has a name the sandbox can't take")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _names(mark: str) -> tuple[str, str]:
    """The service name that a run's sandbox allows, and one that it doesn't.
    Neither exists."""
    return f"{mark}.in", f"{mark}.out"


# What programs need of the system, and no more: /etc and Homebrew's var hold
# settings and databases of the user's, and /dev the user's open terminals.
_SYSTEM = ("/usr", "/bin", "/sbin", "/System", "/Library/Apple", "/Library/Developer", "/Library/Frameworks", "/Library/Preferences/com.apple.networkd.plist", "/Library/Java",
           *(f"{brew}/{part}" for brew in ("/opt/homebrew", "/opt/local") for part in ("bin", "sbin", "Cellar", "lib", "libexec", "opt", "share", "include", "Frameworks", "etc/openssl@3", "etc/ca-certificates")),
           *(f"/private/etc/{part}" for part in ("hosts", "resolv.conf", "passwd", "group", "services", "protocols", "ssl", "localtime", "shells", "zshrc", "zprofile", "profile", "bashrc", "paths", "paths.d")),
           "/Library/Preferences/com.apple.dt.Xcode.plist", "/private/var/db/timezone", "/private/var/db/dyld", "/private/var/db/xcode_select_link", "/private/var/select", "/Applications/Xcode.app",
           "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/fd", "/dev/dtracehelper", "/dev/autofs_nowait")
# Files by which a project could act outside the sandbox later: git, editors
# and AI apps run what is in them. Read, and never written.
_ACTS_LATER = (".git", ".gitmodules", ".vscode", ".idea", ".zed", ".fleet", ".claude", ".cursor", ".gemini", ".codex", ".devcontainer", ".opencode", ".windsurf", ".github", ".husky", ".envrc", ".mcp.json", "CLAUDE.md", "AGENTS.md", "GEMINI.md", "legwork.lock")


# Files a project's owner runs or builds by, and a program under the lock may
# have good reason to write. They can't be shut, so a change is said.
_BUILDS = re.compile(r"(?:package(?:-lock)?\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|\.npmrc|\.yarnrc(?:\.yml)?|\.pnpmfile\.cjs|Makefile|makefile|Justfile|justfile|Rakefile|Gemfile|setup\.py|pyproject\.toml|conftest\.py|"
                     r"Dockerfile|docker-compose\.ya?ml|binding\.gyp|build\.rs|Cargo\.toml|.+\.(?:config|rc)\.[cm]?[jt]s|\..+rc\.[cm]?js|.+\.(?:sh|command))")


def _xcode() -> list[Path]:
    """The Xcode that is selected, where it has another name: Xcode_16.4.app."""
    tools, _ = sandbox_runner._developer_tools()
    return list(dict.fromkeys(up for t in tools for up in Path(t).parents if up.suffix == ".app" and up.parent == Path("/Applications")))


def _any_letters(name: str) -> str:
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else re.escape(c) for c in name)


def _shut(project: Path) -> list[str]:
    """Where a program under the lock may not write: _ACTS_LATER at any depth
    and in any letters, and the folders that links of those names lead to."""
    names = "|".join(map(_any_letters, _ACTS_LATER))
    here = re.escape(str(project)).replace('"', "")
    found = [f'(require-all (regex #"^{here}/(.*/)?({names})(/.*)?$") (require-not (regex #"^{here}/(.*/)?node_modules/")))']
    low = {n.lower() for n in _ACTS_LATER}
    for number, (at, folders, files) in enumerate(os.walk(project)):
        for name in [*folders, *files]:
            path = Path(at) / name
            if name.lower() in low and path.is_symlink():
                target = Path(os.path.realpath(path))
                if target != project and target.is_relative_to(project):
                    found.append(f"(subpath {_quoted(target)})")
        folders[:] = [f for f in folders if f != "node_modules" and f.lower() not in low]
        if number > 50_000:
            raise TryError("the project has more folders than Legwork looks through")
    return found


def _built_by(project: Path) -> dict[str, str]:
    """The files by which it is built or run, with a mark of what is in them."""
    found: dict[str, str] = {}
    for at, folders, files in os.walk(project):
        folders[:] = [f for f in folders if f not in (".git", "node_modules")]
        for name in files:
            if _BUILDS.fullmatch(name) and len(found) < 5000:
                path = Path(at) / name
                data = project_files._read(path)
                found[path.relative_to(project).as_posix()] = hashlib.sha256(data).hexdigest() if data is not None else "unread"
    tools = project / "node_modules/.bin"
    if tools.is_dir():
        for one in sorted(tools.iterdir())[:5000]:
            said = one.lstat()
            found[f"node_modules/.bin/{one.name}"] = f"{os.readlink(one) if one.is_symlink() else ''}{said.st_size} {said.st_mtime_ns}"
    return found


# As _holds_keys, in the sandbox's own form of patterns.
_SHUT_FILES = "[.][eE][nN][vV][^/]*|[^/]+[.][eE][nN][vV]|[.][dD][eE][vV][.][vV][aA][rR][sS][^/]*|[.][sS][eE][cC][rR][eE][tT][sS]?[^/]*|[^/]+[.](pem|PEM|key|KEY|p12|P12|pfx|PFX|keystore)|[.]netrc|[.]pypirc|credentials([.]json)?|secrets?[.](json|ya?ml|toml|env|txt)|id_(rsa|dsa|ecdsa|ed25519)|service[-_]?account[^/]*[.]json"


def _program_rule(name: str, project: Path, box: Path, readable: tuple[Path, ...]) -> str:
    """One program of the lock. A name alone is one of the computer's: a file
    of the project's that has taken that name is another program."""
    for mark, root in (("<project>/", project), ("<temp>/", box)):
        if name.startswith(mark):
            return f"(literal {_quoted(root / name[len(mark):])})"
    roots = "|".join(re.escape(str(p)) for p in ("/usr", "/bin", "/sbin", "/System", "/Library", "/opt", "/Applications/Xcode.app", *readable))
    text = f"^({roots})/(.*/)?{re.escape(name)}$"
    if '"' in text or not text.isprintable():
        raise TryError("a program in the lock has a name the sandbox can't take")
    return f'(regex #"{text}")'


def mac_profile(box: Path, mark: str, baits: list[bait.Bait], readable: tuple[Path, ...], proxy_port: int | None, ports: tuple[int, ...],
                project: Path | None = None, programs: set[str] | None = None, sealed: bool = False, shut: tuple[Path, ...] = ()) -> str:
    """Tighter than the one for tools (sandbox_runner): this code is a
    stranger's that nobody looked at. It names what may be read, where that
    one names what may not. `programs`: the only ones that may start."""
    said = f'(with message "{mark}")'
    project = project or box
    inside = project.is_relative_to(box)
    start = f"(allow process-exec (with report) {said})" if programs is None else \
        f"(allow process-exec {' '.join(_program_rule(p, project, box, readable) for p in sorted(programs | {'sandbox-exec'}))} (with report) {said})"
    lines = [
        "(version 1)",
        f"(deny default {said})",
        "(allow process-fork)",
        start,
        # See sandbox_runner._generate_profile: both rules together keep
        # other programs' environments, with their keys, out of reach.
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        "(allow signal (target same-sandbox))",
        "(allow sysctl-read)",
        '(deny sysctl-read (sysctl-name-prefix "kern.proc"))',
        "(allow mach-lookup " + " ".join(f'(global-name "{name}")' for name in (*sandbox_runner._MACH_SERVICES, _names(mark)[0])) + ")",
        # Names and sizes, for programs look at every folder above their own.
        # What is in the users' folders and on other disks isn't shown.
        '(allow file-read-metadata (require-not (require-any (subpath "/Users") (subpath "/Volumes"))))',
        '(allow file-read* (literal "/") (literal "/private") (literal "/var") (literal "/tmp") (literal "/etc") (literal "/dev") (literal "/opt") (literal "/opt/homebrew"))',
        "(allow file-read* " + " ".join(f"(subpath {_quoted(p)})" for p in (*_SYSTEM, *_xcode())) + ")",
        *(f"(allow file-read* (subpath {_quoted(p)}))" for p in readable),
        *(f"(allow file-read-metadata (literal {_quoted(up)}))" for p in (*readable, project) for up in p.parents),
        f"(allow file-read* file-write* (subpath {_quoted(box)}))",
        *([] if inside else [f"(allow file-read* file-write* (subpath {_quoted(project)}))", f"(deny file-write-unlink (literal {_quoted(project)}))"]),
        *([] if inside else [f"(deny file-write* {where} {said})" for where in _shut(project)]),
        # The project's own .env: its keys come in as chips, and the file with
        # the real ones isn't there for it.
        *([f"(deny file-read* file-write* (require-all (regex #\"^{re.escape(str(project))}/(.*/)?({_SHUT_FILES})$\") "
           f"(require-not (regex #\"[.]([eE][xX][aA][mM][pP][lL][eE]|[sS][aA][mM][pP][lL][eE]|[tT][eE][mM][pP][lL][aA][tT][eE]|dist|defaults?|schema)$\")) (require-not (regex #\"/node_modules/\"))) {said})"] if sealed else []),
        *(f"(deny file-read* file-write* (literal {_quoted(one)}) {said})" for one in shut),
        # Bait is read where it lies. Moved, linked or in a renamed folder, it
        # was taken without a word (our review, 2026-12-27).
        *(f"(allow file-read-data (literal {_quoted(b.path)}) (with report) {said})" for b in baits),
        *(f"(deny file-write* file-link (literal {_quoted(b.path)}) {said})" for b in baits),
        *(f"(deny file-write-unlink (literal {_quoted(up)}) {said})" for up in sorted({up for b in baits for up in b.path.parents if up.is_relative_to(box)})),
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))',
        '(allow file-ioctl (literal "/dev/dtracehelper"))',
        # A terminal of its own making, and no other that is open.
        "(allow pseudo-tty)",
        '(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))',
        '(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))',
        "(allow system-socket)",
        '(allow ipc-posix-shm-read* (ipc-posix-name "apple.shm.notification_center") (ipc-posix-name-prefix "apple.cfprefs."))',
        f"(allow network* (subpath {_quoted(box)}))",
        '(allow network-bind network-inbound (local ip "localhost:*"))',
        *(f'(allow network-outbound (remote ip "localhost:{int(port)}"))' for port in (*ports, *([proxy_port] if proxy_port else []))),
    ]
    return "\n".join(lines)


def _free_ports() -> tuple[int, ...]:
    """The ports of _OWN_PORTS that nothing on this computer answers on now."""
    import socket

    free = []
    for port in _OWN_PORTS:
        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with socket.socket(family) as one:
                one.settimeout(0.2)
                if one.connect_ex((address, port)) == 0:
                    break
        else:
            free.append(port)
    return tuple(free)


# --- what the kernel says ------------------------------------------------------------


@dataclass
class Event:
    at: float  # seconds since the run began
    stage: str
    program: str
    kind: str  # bait, home, net, service, start, refused, write, odd
    about: str
    pid: int = 0


_LINE = re.compile(r"^(?:\d+ duplicate reports? for )?Sandbox: (?P<name>.{1,200}?)\((?P<pid>\d+)\) (?P<said>allow|deny\(\d+\)) (?P<op>\S+)(?: (?P<target>.*))?$", re.DOTALL)
_PREDICATE = 'process == "kernel" AND eventMessage CONTAINS "Sandbox: "'
# Services of macOS that ordinary build tools have no use for.
_SERVICES = (
    (re.compile(r"pasteboard"), "your clipboard"),
    (re.compile(r"SecurityServer|securityd|\.secd|keychain", re.IGNORECASE), "your keychain"),
    (re.compile(r"appleevent|AppleEvents|coreservices\.appleevents"), "other apps, to control them"),
    (re.compile(r"windowserver|screencapture|replayd|CARenderServer", re.IGNORECASE), "your screen"),
    (re.compile(r"\.tccd|com\.apple\.TCC"), "your privacy permissions"),
    (re.compile(r"AddressBook|contactsd|CalendarAgent|remindd|imagent|IMDPersistence", re.IGNORECASE), "your contacts, calendar or messages"),
)


_LOOKED_FOR = {"package.json", "node_modules", "package-lock.json", "tsconfig.json", ".npmrc", ".browserslistrc", ".babelrc", ".git", "pnpm-workspace.yaml"}


class Watch:
    """The kernel's lines that carry this run's mark, as they come."""

    def __init__(self, mark: str, baits: list[bait.Bait], box: Path, project: Path | None = None) -> None:
        self.mark, self.box = mark, str(box)
        self._above = {str(up) for up in project.parents} if project else set()
        self._project = str(project or box)
        self._baits = {str(b.path): b.about for b in baits}
        self.events: list[Event] = []
        self.stage, self.began = "", time.monotonic()
        self.lines = 0
        self._lock = threading.Lock()
        self._ready = threading.Event()
        master, slave = pty.openpty()  # into a pipe, `log` keeps its lines back (denials.py)
        self._proc = subprocess.Popen(["/usr/bin/log", "stream", "--style", "ndjson", "--predicate", _PREDICATE],
                                      stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.DEVNULL, start_new_session=True)
        os.close(slave)
        self._stream = os.fdopen(master, "r", errors="replace")
        threading.Thread(target=self._read, daemon=True).start()
        self._ready.wait(timeout=5)

    def _read(self) -> None:
        try:
            for line in self._stream:
                self._ready.set()
                self.take(line)
        except (OSError, ValueError):
            return

    def take(self, line: str) -> None:
        try:
            message = json.loads(line).get("eventMessage", "")
        except (ValueError, AttributeError):
            return
        text, _, mark = str(message).rpartition("\n")
        if mark.strip() != self.mark:
            return
        # Bait first, and by the end of the line: the program's name comes
        # before it, and a program chooses its name.
        taken = next((path for path in self._baits if text.endswith(f" allow file-read-data {path}")), None)
        if taken:
            who = re.match(r"(?:\d+ duplicate reports? for )?Sandbox: (.{1,200}?)\((\d+)\)", text, re.DOTALL)
            name, pid = (who[1], int(who[2])) if who else ("a program", 0)
            found = ("bait", self._baits[taken])
        elif len(re.findall(r"\(\d+\) (?:allow|deny\(\d+\)) ", text)) > 1:
            name, pid, found = "a program", 0, ("odd", "did something under a name made to look like one of the system's lines")
        elif match := _LINE.match(text):
            name, pid, found = match["name"], int(match["pid"]), self._what(match["said"] == "allow", match["op"], match["target"] or "")
        else:
            name, pid, found = "a program", 0, ("odd", "did something under a name that can't be read")
        with self._lock:
            self.lines += 1
            if found:
                self.events.append(Event(round(time.monotonic() - self.began, 1), self.stage, guard._shown(name, 40), *found, pid))

    def _what(self, allowed: bool, op: str, target: str) -> tuple[str, str] | None:
        if allowed:
            if op.startswith("process-exec"):
                return "start", target
            return None
        if op.startswith("process-exec"):
            return "refused", target
        if op == "network-outbound":
            if "mDNSResponder" in target:
                return "net", "looked up an address"
            port = target.rsplit(":", 1)[-1]
            where = "a program on this computer" if "localhost" in target or "127.0.0.1" in target else "the internet"
            return "net", f"tried to reach {where}" + (f" (port {port})" if port.isdigit() else "")
        if op.startswith("mach-lookup"):
            return next((("service", about) for pattern, about in _SERVICES if pattern.search(target)), None)
        if op.startswith("file-read") and op != "file-read-metadata":
            home = str(Path.home().resolve())
            folder, _, name = target.rpartition("/")
            if folder in self._above and name in _LOOKED_FOR:
                return None  # Node looks for these in every folder above its own
            if target.endswith("/.CFUserTextEncoding") or "/Library/Preferences/" in target:  # macOS itself opens them in many programs
                return None
            if target == home or target.startswith(home + "/"):
                return "home", target.replace(home, "~", 1)
            if target.startswith(("/Users/", "/Volumes/", "/Library/Keychains")):
                return "home", target
        if op.startswith("file-") and _holds_keys(target.rsplit("/", 1)[-1]) and target not in self._baits and target.startswith((self._project + "/")):
            return None  # programs look for it; its keys come in as chips
        if op.startswith(("file-write", "file-link")) and target in self._baits:
            return "bait", self._baits[target]
        if re.fullmatch(r"/private/var/folders/[^/]+/[^/]+/T/xcrun_db.*", target):
            return None  # Apple's tools try to keep a cache; they work without
        if op.startswith("file-write") and not target.startswith(("/dev/", self.box)):
            return "write", target.replace(str(Path.home().resolve()), "~", 1)
        if op.startswith("appleevent"):
            return "service", "other apps, to control them"
        return None

    def close(self) -> None:
        self._proc.terminate()
        try:
            self._proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        try:
            self._stream.close()
        except OSError:
            pass


# --- everything it started -------------------------------------------------------------


class _Inside:
    """Which processes are in this run's sandbox, asked of macOS itself: one
    that left its parent, its session and its name is in it all the same.

    The profile lets this run look up one made-up service name, and no other
    made-up name. A program with no sandbox may look up both, and one in any
    other sandbox both or neither, so only this run's answer yes and no. An
    earlier question, "may it write in the run's folder and not read the home
    folder", was true of some of macOS's own helpers too, and the first run
    stopped them (2026-12-27). So nothing that was there before the run is
    ever stopped either, whatever it answers."""

    def __init__(self, mark: str) -> None:
        self._yes, self._no = _names(mark)
        library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        self._ask = library.sandbox_check
        self._ask.restype = ctypes.c_int
        self._ask.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self._quietly = 2 | ctypes.c_int.in_dll(library, "SANDBOX_CHECK_NO_REPORT").value  # 2: the question is about a service's name
        self._before = self._running()
        self.stopped: list[tuple[int, str]] = []  # every program it stopped, by number and name

    @staticmethod
    def _running() -> dict[int, str]:
        """Every process of this user, with the time it started: a number
        alone can pass from one program to the next."""
        listed = subprocess.run(["/bin/ps", "-U", str(os.getuid()), "-o", "pid=,lstart="], capture_output=True, stdin=subprocess.DEVNULL, timeout=20, check=False).stdout
        found = {}
        for line in listed.decode("ascii", "replace").splitlines():
            pid, _, started = line.strip().partition(" ")
            if pid.isdigit():
                found[int(pid)] = started.strip()
        return found

    @staticmethod
    def _name(pid: int) -> str:
        said = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "comm="], capture_output=True, stdin=subprocess.DEVNULL, timeout=20, check=False).stdout
        return guard._shown(said.decode("utf-8", "replace").strip().rsplit("/", 1)[-1], 60)

    def has(self, pid: int) -> bool:
        return (self._ask(pid, b"mach-lookup", self._quietly, ctypes.c_char_p(self._yes.encode())) == 0
                and self._ask(pid, b"mach-lookup", self._quietly, ctypes.c_char_p(self._no.encode())) == 1)

    def all(self) -> list[int]:
        return [pid for pid, started in self._running().items() if pid != os.getpid() and self._before.get(pid) != started and self.has(pid)]

    def stop(self) -> int:
        """Stops them all, and says how many were still there. A program can
        start new ones as fast as it is stopped, so: again, until none."""
        count, until, empty = 0, time.monotonic() + 20, 0
        while empty < 4 and time.monotonic() < until:  # one that starts another and ends can be missed in one look
            found = self.all()
            empty = 0 if found else empty + 1
            for pid in found:
                name = self._name(pid)
                if self.has(pid):  # still that one: a number can pass to another program
                    try:
                        os.kill(pid, signal.SIGKILL)
                        self.stopped.append((pid, name))
                        count += 1
                    except OSError:
                        pass
            time.sleep(0.05)
        if self.all():
            raise TryError("some of what the project started could not be stopped. Restart the computer to be sure that it is")
        return count


# --- a run ---------------------------------------------------------------------------


_COLOR = re.compile(r"\x1b\[(?:(?:0|1|22|39|49|3[0-7]|4[0-7]|9[0-7])(?:;(?:0|1|22|39|49|3[0-7]|4[0-7]|9[0-7])){0,3})?m")  # not 8, which hides what follows


def plain(text: str) -> str:
    """A stranger's output for the terminal: colors stay, and every other
    control character goes. Some terminals let output write the clipboard."""
    kept = []
    at = 0
    for match in _COLOR.finditer(text):
        kept += [_visible(text[at: match.start()]), match[0]]
        at = match.end()
    return "".join([*kept, _visible(text[at:]), "\x1b[0m" if at else ""])  # nothing of it colors the report


def _visible(text: str) -> str:
    text = re.sub(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)?|\[[0-?]*[ -/]*[@-~]|.)?", "", text, flags=re.DOTALL)
    return "".join(c for c in text if c in "\n\t" or c.isprintable())


@dataclass
class Result:
    title: str
    events: list[Event] = field(default_factory=list)
    hosts: list[dict] = field(default_factory=list)
    stages: list[tuple[str, str]] = field(default_factory=list)  # (what ran, how it ended)
    left_running: int = 0
    unseen: list[str] = field(default_factory=list)  # bait that was opened, and no line said by whom
    sent: list[tuple[str, chips.Sent]] = field(default_factory=list)  # (stage, a secret that was seen on its way out)
    lines: int = 0
    stopped: list[tuple[int, str]] = field(default_factory=list)
    places: list[tuple[str, str]] = field(default_factory=list)  # (what a bait is, where it lies)


class Run:
    def __init__(self, project: Path, title: str, show: bool = True, in_place: bool = False) -> None:
        self.box = Path(tempfile.mkdtemp(prefix="work-")).resolve()  # its name is seen by the project
        self.home, self.project = self.box / "home", self.box / "home/projects" / (re.sub(r"[^\w.-]", "-", project.name)[:60] or "project")
        self.home.mkdir()
        self.baits = bait.lay(self.home)
        if in_place:
            self.project = project
        else:
            with_keys = set(_npm_keys(project))
            shutil.copytree(project, self.project, symlinks=True, ignore=lambda folder, names: [n for n in names if n in ("node_modules", ".venv") or _holds_keys(n) or Path(folder) / n in with_keys])
        (self.box / "tmp").mkdir()
        self.shut = _npm_keys(self.project)
        self.mark = f"legwork-{secrets.token_hex(8)}"
        self.result = Result(title, places=[(b.about, "~/" + b.path.relative_to(self.home).as_posix()) for b in self.baits])
        self.show = show
        self.in_place, self._times = in_place, {b.path: self._marks(b.path) for b in self.baits}
        self.linux = platform.system() == "Linux"
        if self.linux:
            self._began, self._stage, self._later = time.monotonic(), "", _acts_later(self.project) if in_place else set()
            self._opened = linux_box.Opened(b.path for b in self.baits)
            self.way = Path(tempfile.mkdtemp(prefix="way-")).resolve()
        else:
            self.inside = _Inside(self.mark)
            self.watch = Watch(self.mark, self.baits, self.box, self.project if in_place else None)

    def _note(self, kind: str, program: str, about: str) -> None:
        """One thing the Linux side saw."""
        if kind == "net" and "looked up" not in about:
            about = about.replace("tried to reach ", "tried to reach the internet, at ")
        self.result.events.append(Event(round(time.monotonic() - self._began, 1), self._stage, guard._shown(program, 40), kind, about))

    def start(self, stage: str, command: list[str], seconds: float, path: str, readable: tuple[Path, ...], hosts: frozenset[tuple[str, int]] = frozenset(), programs: set[str] | None = None,
              keys: tuple[chips.Chip, ...] = (), settings: dict[str, str] | None = None) -> int | None:
        """Runs one command to its end, or to the end of its time (None).
        `hosts`: what it may reach. `programs`: what it may start, or None
        for any, while it is recorded."""
        if not self.linux:
            self.watch.stage = stage
        # Packages come through as they are. Anything else is read on its way,
        # so that a secret in it is seen, and a key takes its chip's place.
        packages = bool(hosts) and {h for h, _ in hosts} <= set(_REGISTRIES)
        way = netlog.Recorder(lambda host, port: (host, port) in hosts) if packages else chips.Exchange(
            keys, lambda host, port: (host, port) in hosts, [chips.Mark(b.about, b.mark) for b in self.baits if b.mark], answer=200 if programs is None else 403)
        with way as recorder:
            trust = {} if packages else recorder.trust()
            if self.linux:
                code, left = self._on_linux(stage, command, seconds, path, readable if packages else (*readable, recorder.public), recorder, programs, trust if not packages else recorder.environment(), settings)
                self._keep(stage, code, left, recorder, packages)
                return code
            profile = mac_profile(self.box, self.mark, self.baits, readable if packages else (*readable, recorder.public), recorder.port, _free_ports(), self.project, programs, sealed=settings is not None, shut=self.shut if settings is not None else ())
            tools, sdk = sandbox_runner._developer_tools()
            path = ":".join(":".join([*tools, part]) if part == "/usr/bin" else part for part in path.split(":"))
            # npm takes the place of git from the project's own .npmrc, and
            # would start what it names while it fetches; this goes before it.
            git = next((g for g in (*(f"{t}/git" for t in tools), "/usr/bin/git") if os.path.exists(g)), "/usr/bin/git")
            env = {**({"SDKROOT": sdk} if sdk else {}), "xcrun_nocache": "YES", "npm_config_git": git, "PATH": path, "HOME": str(self.home), "TMPDIR": str(self.box / "tmp"), "LANG": "en_US.UTF-8", "SHELL": "/bin/zsh", "USER": "me", "LOGNAME": "me", "TERM": "xterm-256color",
                   "npm_config_cache": str(self.box / "tmp/npm"), "npm_config_update_notifier": "false", "npm_config_fund": "false", "npm_config_audit": "false", **(recorder.environment() if packages else trust), **(settings or {})}
            running = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, *command], cwd=self.project, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            reader = threading.Thread(target=self._echo, args=(running.stdout,), daemon=True)
            reader.start()
            code: int | None = None
            try:
                code = running.wait(timeout=seconds)
                time.sleep(QUIET_SECONDS)  # what it left running is still watched
            except subprocess.TimeoutExpired:
                pass
            except KeyboardInterrupt:
                pass
            finally:
                left = self.inside.stop()
                running.kill()
                running.wait()
            self._keep(stage, code, left, recorder, packages)
        return code

    def _keep(self, stage: str, code: int | None, left: int, recorder, packages: bool) -> None:
        if code is not None:
            self.result.left_running += left
        self.result.hosts += [{**h, "stage": stage} for h in recorder.hosts()]
        if not packages:
            self.result.sent += [(stage, one) for one in recorder.thefts()]
        self.result.stages.append((stage, "was stopped after its time" if code is None else "ended well" if code == 0 else f"ended with an error ({code})"))

    def _on_linux(self, stage: str, command: list[str], seconds: float, path: str, readable: tuple[Path, ...], recorder, programs: set[str] | None, more: dict[str, str], settings: dict[str, str] | None) -> tuple[int | None, int]:
        self._stage = stage
        env = {"PATH": path, "HOME": str(self.home), "TMPDIR": str(self.box / "tmp"), "LANG": "C.UTF-8", "SHELL": "/bin/sh", "USER": "me", "LOGNAME": "me", "TERM": "xterm-256color", "npm_config_git": "/usr/bin/git",
               "npm_config_cache": str(self.box / "tmp/npm"), "npm_config_update_notifier": "false", "npm_config_fund": "false", "npm_config_audit": "false", **more, **(settings or {})}
        baits = {}
        for one in self.baits:
            said = one.path.stat()
            baits[said.st_dev, said.st_ino] = one.about
        node = tuple(p for p in {Path(d).resolve().parent for d in path.split(":") if os.path.isfile(f"{d}/node")} if not p.is_relative_to("/usr") and (p / "bin").is_dir())
        sealed = tuple([*(f for f in _key_files(self.project)), *self.shut]) if settings is not None else ()
        watch = linux_box.Watch(self._note, baits, programs, lambda program: behavior.place(program, self.project, self.box))
        running = linux_box.Running(command, box=self.box, way=self.way, project=self.project, env=env, port=recorder.port, readable=tuple(dict.fromkeys([*readable, *node])),
                                    shut=tuple(sorted(self._later)), sealed=sealed, programs=programs, watch=watch, ports=_free_ports(), quiet=QUIET_SECONDS, files=programs is None)
        threading.Thread(target=self._echo, args=(running.process.stdout,), daemon=True).start()
        code = None
        try:
            code = running.wait(seconds)
        except KeyboardInterrupt:
            pass
        finally:
            running.stop()
            self.result.lines += watch.count
            self._put_aside()
        return code, running.left

    def _put_aside(self) -> None:
        """Files by which a project would act outside the box later can't be
        shut here before they exist. One that this run made goes to a folder
        of ours, and that is said."""
        if not self.in_place:
            return
        for one in sorted(_acts_later(self.project) - self._later):
            if not os.path.lexists(one):
                continue  # inside one that has gone already
            aside = local_store.legwork_home() / "aside" / f"{int(time.time())}-{secrets.token_hex(3)}"
            aside.mkdir(parents=True)
            shutil.move(str(one), str(aside / one.name))
            self._note("write", "a program", f"{one.relative_to(self.project)}. What it wrote is in {guard._home_as_tilde(aside)}, and not in the project")

    def _echo(self, stream) -> None:
        for number, line in enumerate(iter(lambda: stream.readline(4000), b"")):
            if self.show and number < 5000:
                sys.stdout.write("  | " + plain(line.decode("utf-8", "replace")).replace("\n", "") + "\n")
                sys.stdout.flush()

    @staticmethod
    def _marks(path: Path) -> tuple[int, int, int]:
        said = path.stat()
        return said.st_atime_ns, said.st_ctime_ns, said.st_ino

    def finish(self, keep: bool = False) -> Result:
        if self.linux:
            try:
                seen = {e.about for e in self.result.events if e.kind == "bait"}
                taken = self._opened.take()
                self.result.unseen += [b.about for b in self.baits if b.path in taken and b.about not in seen]
            finally:
                self._opened.close()
                shutil.rmtree(self.way, ignore_errors=True)
                if not keep:
                    shutil.rmtree(self.box, ignore_errors=True)
            return self.result
        try:
            self.inside.stop()
            self.result.stopped = self.inside.stopped
            time.sleep(1.5)  # the kernel's lines come up to that late
            self.watch.close()
            self.result.events, self.result.lines = list(self.watch.events), self.watch.lines
            seen = {e.about for e in self.result.events if e.kind == "bait"}
            for b in self.baits:
                try:
                    opened = self._marks(b.path) != self._times[b.path]
                except OSError:
                    opened = True  # it took it away
                if opened and b.about not in seen:
                    self.result.unseen.append(b.about)
        finally:
            if not keep:
                # A file can be marked as one that can't be deleted.
                subprocess.run(["/usr/bin/chflags", "-R", "nouchg,nouappnd", str(self.box)], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=60)
                shutil.rmtree(self.box, ignore_errors=True)
        return self.result


_FAILURES = (TryError, linux_box.BoxError, chips.ChipError, behavior.LockError, project_files.CheckError, registry_store.StoreError, repo_fetcher.InvalidRepoURLError, repo_fetcher.RepoAccessError, sandbox_runner.SandboxUnavailableError)


# --- the command ---------------------------------------------------------------------


def try_project(target: str, command: list[str], seconds: float = RUN_SECONDS, as_json: bool = False, replay_to: str | None = None) -> int:
    """0: nothing that a project has no business doing was seen. 1: something
    was. 2: it couldn't be tried."""
    try:
        _can_it_work()
        page = Path(replay_to).expanduser() if replay_to else None
        if page and page.exists():
            raise TryError(f"{guard._shown(page)} is already there. Name a new file for the replay")
        with tempfile.TemporaryDirectory(prefix="legwork-try-") as folder:
            project, title = _get(target, Path(folder))
            steps = _steps(project, command, seconds)
            if not as_json:
                print(f"\nTrying {title} in a sandbox, with a made-up home folder. Ctrl-C ends a step.")
            run = Run(project, title, show=not as_json)
            try:
                for task in steps:
                    path, readable = _tools(task.words)
                    if not as_json:
                        print(f"\n{task.name}")
                    if run.start(task.name, task.words, task.seconds, path, readable, task.hosts) not in (0, None) and task.needed:
                        break
            finally:
                result = run.finish()
    except _FAILURES as exc:
        print(json.dumps({"schema": 1, "error": str(exc)}) if as_json else f"legwork try: {exc}")
        return 2
    print(json.dumps(to_dict(result), indent=2) if as_json else describe(result))
    if page:
        from legwork import replay

        page.write_text(replay.page(result, result.places), encoding="utf-8")
        if not as_json:
            print(f"\nThe replay is in {guard._shown(guard._home_as_tilde(page.absolute()), 200)}. Open it in a browser.")
    return 1 if findings(result) else 0


def _get(target: str, folder: Path) -> tuple[Path, str]:
    local = Path(target).expanduser()
    if local.is_dir():
        return local.resolve(), guard._shown(guard._home_as_tilde(local.resolve()), 200)
    ref = repo_fetcher.parse_repo_url(target)
    dest = folder / re.sub(r"[^\w-]", "-", ref.repo)
    # No checkout filters or hooks: a clone brings none, and git starts in "/".
    project_files.git(["clone", "-q", "--depth", "1", "--", ref.clone_url, str(dest)], ref.slug)
    return dest, ref.slug


@dataclass(frozen=True)
class Task:
    name: str
    words: list[str]
    seconds: float
    hosts: frozenset[tuple[str, int]] = frozenset()
    needed: bool = True  # with an error here, what follows makes no sense


def _steps(project: Path, command: list[str], seconds: float) -> list[Task]:
    """Fetching the packages and running their scripts are two steps: the
    first has the registry and runs no code of theirs, the second runs it and
    has no internet. In one, a script could send what it found by publishing."""
    tasks: list[Task] = []
    manifest = project / "package.json"
    scripts: dict = {}
    if manifest.is_file():
        try:
            found = json.loads((project_files._read(manifest) or b"{}").decode("utf-8-sig"))
            scripts = found.get("scripts") if isinstance(found, dict) and isinstance(found.get("scripts"), dict) else {}
        except ValueError:
            raise TryError("its package.json can't be read") from None
        tasks.append(Task("get the packages", ["npm", "ci" if (project / "package-lock.json").is_file() else "install", "--ignore-scripts"], INSTALL_SECONDS, frozenset((host, 443) for host in _REGISTRIES)))
        tasks += [Task(f"npm run {name}", ["npm", "run", name], INSTALL_SECONDS, needed=False) for name in ("preinstall",) if name in scripts]
        tasks.append(Task("the packages' install scripts", ["npm", "rebuild"], INSTALL_SECONDS, needed=False))
        tasks += [Task(f"npm run {name}", ["npm", "run", name], INSTALL_SECONDS, needed=False) for name in ("install", "postinstall", "prepare") if name in scripts]
    if command:
        tasks.append(Task(guard._shown(" ".join(command), 60), command, seconds))
    elif start := next((name for name in ("dev", "start") if name in scripts), None):
        tasks.append(Task(f"npm run {start}", ["npm", "run", start], seconds))
    if not tasks:
        raise TryError(f"Legwork doesn't know how to start it. Say how: {local_store.command_name()} try PROJECT -- COMMAND")
    return tasks


def _tools(words: list[str]) -> tuple[str, tuple[Path, ...]]:
    if words[0] in ("npm", "npx", "node") or shutil.which("node"):
        node = registry_store.find_node()
        return node.path, node.read_only
    return registry_store.path_with(), ()


# --- the lock --------------------------------------------------------------------------


LOCK = "legwork.lock"


def _can_it_work() -> None:
    sandbox_runner._check_backend_available()
    if platform.system() == "Linux" and (why := linux_box.available()):
        raise TryError(why)


def _read_lock(project: Path) -> behavior.Lock | None:
    file = project / LOCK
    if file.is_symlink() or (file.exists() and not file.is_file()):
        raise TryError(f"{LOCK} is a link, or no ordinary file")
    data = project_files._read(file) if file.exists() else None
    if file.exists() and data is None:
        raise TryError(f"{LOCK} can't be read")
    return behavior.read(data.decode("utf-8", "replace")) if data is not None else None


def _holds_keys(name: str) -> bool:
    """A file where people keep keys. An example of one is no such file."""
    low = name.lower()
    return bool(re.fullmatch(r"\.env.*|.+\.env|\.dev\.vars.*|\.secrets?.*|.+\.(?:pem|key|p12|pfx|keystore)|\.netrc|\.pypirc|credentials(?:\.json)?|secrets?\.(?:json|ya?ml|toml|env|txt)|id_(?:rsa|dsa|ecdsa|ed25519)|service[-_]?account.*\.json", low)) \
        and not re.search(r"\.(?:example|sample|template|dist|defaults?|schema)$", low)


def _key_files(project: Path) -> list[Path]:
    found = []
    for at, folders, files in os.walk(project):
        folders[:] = [f for f in folders if f != "node_modules"]
        found += [Path(at) / f for f in files if _holds_keys(f) and not (Path(at) / f).is_symlink()]
    return found


def _acts_later(project: Path) -> set[Path]:
    """The files and folders of _ACTS_LATER that are there, at any depth."""
    low, found = {n.lower() for n in _ACTS_LATER}, set()
    for at, folders, files in os.walk(project):
        for name in [*folders, *files]:
            if name.lower() in low:
                path = Path(at) / name
                found.add(path)
                if path.is_symlink() and (real := Path(os.path.realpath(path))).is_relative_to(project) and real.exists():
                    found.add(real)
        folders[:] = [f for f in folders if f != "node_modules" and f.lower() not in low]
    return {p for p in found if not p.is_symlink()}


def _npm_keys(project: Path) -> tuple[Path, ...]:
    """The project's own .npmrc files with a key written in them. npm needs
    the others, and most name a setting there instead: ${NPM_TOKEN}."""
    return tuple(f for f in project.rglob(".npmrc") if "node_modules" not in f.parts and not f.is_symlink()
                 and re.search(rb"(?mi)^[^#;\n]*_(?:auth|authToken|password)\s*=\s*(?!\s*[\"']?\$\{)\S", project_files._read(f) or b""))


_ENV_FILES = (".env", ".env.development", ".env.local", ".env.development.local")  # the later goes before, as in Vite and Next
_SETTING = re.compile(r"""^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|([^#\r\n]*?))\s*(?:#.*)?$""")
# Settings by which a file of the project's would change the sandbox's own.
_NOT_FROM_A_FILE = re.compile(r"PATH|HOME|SHELL|TMPDIR|SDKROOT|NODE_OPTIONS|BASH_ENV|ENV|(?:DYLD|LD|npm_config|GIT)_.*|.*_(?:PROXY|proxy)|.*(?:CERT|CA_BUNDLE|CAINFO).*|Malloc.*|OBJC_.*|OS_ACTIVITY.*|CFNETWORK_.*|NS[A-Z].*|PYTHON.*|PERL5.*|RUBY.*|JAVA_TOOL_OPTIONS|xcrun_.*|DEVELOPER_DIR")


def _settings(project: Path) -> dict[str, str]:
    """What the project's own .env files say."""
    found: dict[str, str] = {}
    for name in _ENV_FILES:
        file = project / name
        if file.is_file() and not file.is_symlink():
            text = (project_files._read(file) or b"").decode("utf-8", "replace")
            for line in re.sub(r"^[^\n=]*=[^\n]*-----BEGIN .*?(?:-----END [^\n]*|\Z)", "", text, flags=re.DOTALL | re.MULTILINE).splitlines():
                if (match := _SETTING.match(line)) and not _NOT_FROM_A_FILE.fullmatch(match[1]):
                    quoted, plain, bare = match[2], match[3], match[4]
                    found[match[1]] = re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), quoted) if quoted is not None else plain if plain is not None else bare or ""
    return found


def _chipped(project: Path, lock: behavior.Lock) -> tuple[tuple[chips.Chip, ...], dict[str, str], list[str]]:
    """(the chips, the settings with chips in the place of keys, what to say)."""
    settings = _settings(project)
    homes = {name: {(h.rpartition(":")[0], int(h.rpartition(":")[2])) for h in hosts} for name, hosts in lock.keys.items()}
    made, without = chips.chips_for(settings, homes)
    said = [f"{c.name}: a chip, " + (f"good at {', '.join(sorted(h for h, _ in c.hosts))} only" if c.hosts else f"good nowhere yet. If you know the address: {local_store.command_name()} lock --key " + c.name + "=ADDRESS") for c in made]
    said += [f"{name}: kept back, for {why}" for name, why in without.items()]
    return tuple(made), chips.given(settings, made, without), said


def _is_a_project(folder: Path) -> None:
    """Not the home folder, one around it, or one that holds keys: what is in
    a project's folder, the project may read and change."""
    home = Path.home().resolve()
    if home.is_relative_to(folder):
        raise TryError(f"{guard._shown(guard._home_as_tilde(folder))} holds more than a project. Name the project's own folder")
    if folder.is_relative_to(home):
        try:
            sandbox_runner.check_write_grants([str(folder)])
        except sandbox_runner.SandboxGrantError:
            raise TryError(f"{guard._shown(guard._home_as_tilde(folder))} can hold keys or settings of yours. Name a project's folder") from None


def _known(project: Path, lock: behavior.Lock) -> Path:
    """A mark, in Legwork's own folder, that this user made or accepted this
    lock for this project. A lock that came with a project has none."""
    name = hashlib.sha256(f"{project}\0{lock.text()}".encode()).hexdigest()
    return local_store.legwork_home() / "locks" / name


def _accept(project: Path, lock: behavior.Lock) -> None:
    mark = _known(project, lock)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text("")


def _said(lock: behavior.Lock, sign: str = "  ") -> str:
    return "\n".join(f"{sign}{step}: {how} {what}" for step, how, what in behavior.new_in(lock, behavior.Lock()))


def _address(text: str) -> str:
    host, _, port = text.partition(":")
    if not behavior._HOST.fullmatch(host) or "." not in host or (port and not port.isdigit()):
        raise TryError(f"{guard._shown(text)} isn't an address such as api.example.com")
    return f"{host}:{port or 443}"


def _named(project: Path, command: list[str], reach: list[str], keys: list[str]) -> behavior.Lock:
    """What the user gives the project by name: an address, and a key's own."""
    last = _steps(project, command, 1)[-1].name
    lock = behavior.Lock({last: behavior.Step(reaches={_address(one) for one in reach})})
    for one in keys:
        name, equals, host = one.partition("=")
        if not equals or not behavior._KEY.fullmatch(name):
            raise TryError(f"{guard._shown(one)}: say it as NAME=ADDRESS, such as MY_API_KEY=api.example.com")
        lock.keys.setdefault(name, set()).add(_address(host))
        lock.steps[last].reaches.add(_address(host))
    return lock


def lock_project(folder: str, command: list[str], runs: int = 2, seconds: float = 20, accept: bool = False, reach: list[str] = [], keys: list[str] = []) -> int:  # noqa: B006
    """Records what a project does and writes it down. 0: written, or nothing
    new. 1: something new that nobody accepted, or something that no lock can
    hold. 2: it couldn't be done."""
    try:
        _can_it_work()
        project = Path(folder).expanduser().resolve()
        if not project.is_dir():
            raise TryError(f"{guard._shown(folder)} isn't a folder")
        before = _read_lock(project)
        named = _named(project, command, reach, keys)
        found, never, tried = [named], [], []
        for number in range(runs):
            print(f"Recording {number + 1} of {runs}, in a sandbox with a made-up home folder", flush=True)
            result, run = _recorded(project, command, seconds, frozenset(map(_address, reach)))
            if not result.lines:
                raise TryError("the system reported nothing about the run, so there is nothing to write down. Try again")
            one, wrong, asked = behavior.record(result, run.project, run.box)
            found.append(one)
            never += wrong
            tried += asked
    except _FAILURES as exc:
        print(f"legwork lock: {exc}")
        return 2
    now, never = behavior.together(found), list(dict.fromkeys(never))
    given = {h for step in now.steps.values() for h in step.reaches}
    tried = [line for line in dict.fromkeys(tried) if not any(line.endswith(f" {h}") for h in given)]
    if tried:
        print("\nIt tried these and didn't get them. They are not in the lock:")
        print("\n".join(f"  ? {guard._shown(line, 200)}" for line in tried))
        print(f"If it needs an address, and you know why: {local_store.command_name()} lock --reach ADDRESS. A package's install script often downloads a program this way.")
    if never:
        print("\nNo lock was written. This happened in the recording, and no lock can allow it:")
        print("\n".join(f"  ! {guard._shown(line, 200)}" for line in never))
        return 1
    if before is None:
        return _write(project, now, "")
    new, unseen = behavior.new_in(now, before), behavior.new_in(before, now)
    ours = _known(project, before).exists()
    if unseen:
        # Yours: a program does some things only now and then. A stranger's:
        # it is how something would get in that no recording showed.
        print("\nIts lock allows these, and the recordings didn't show them." + (" They stay, for you made or accepted this lock." if ours else " They came with the project, so they go:"))
        print("\n".join(f"  {'·' if ours else '-'} {step}: {how} {what}" for step, how, what in unseen))
    asked = {(*line,) for line in behavior.new_in(named, behavior.Lock())}
    new = [line for line in new if line not in asked]
    if new and not accept:
        print("\nIt does more than its lock says:")
        print("\n".join(f"  + {step}: {how} {what}" for step, how, what in new))
        print("\nThe lock is as it was. If you know why it does this, add --accept.")
        return 1
    whole = behavior.together([now, before]) if ours else now
    if whole == before:
        _accept(project, whole)
        print(f"\nIt does what {LOCK} says, and nothing more.")
        return 0
    return _write(project, whole, "again")


def _write(project: Path, lock: behavior.Lock, again: str) -> int:
    (project / LOCK).write_text(lock.text(), encoding="utf-8")
    _accept(project, lock)
    print(f"\nWritten to {LOCK}{' ' + again if again else ''}. The project may do this, and nothing else:\n{_said(lock)}\n\nKeep it with the code, and work with: {local_store.command_name()} dev")
    return 0


def _recorded(project: Path, command: list[str], seconds: float, reach: frozenset[str] = frozenset()) -> tuple[Result, Run]:
    """`reach`: addresses the user named. The recording is made with them, for
    a script that can't get its download stops there, and what it would do
    after that would be missing. Keys are chips that are good nowhere."""
    hosts = frozenset((h.rpartition(":")[0], int(h.rpartition(":")[2])) for h in reach)
    run = Run(project, project.name, show=False)
    keys, settings, _ = _chipped(project, behavior.Lock())
    try:
        for task in _steps(run.project, command, seconds):
            path, readable = _tools(task.words)
            if run.start(task.name, task.words, task.seconds, path, readable, task.hosts or hosts, None, () if task.hosts else keys, {} if task.hosts else settings) not in (0, None) and task.needed:
                raise TryError(f'the step "{task.name}" ended with an error, so it can\'t be recorded. `{local_store.command_name()} try` shows its output')
    finally:
        result = run.finish()
    return result, run


def dev(folder: str, command: list[str], install: bool = False, trust: bool = False) -> int:
    """Works on a project where it is, held to its lock: 0 when it did nothing
    new, 1 when something was refused, 2 when it couldn't start."""
    try:
        _can_it_work()
        project = Path(folder).expanduser().resolve()
        lock = _read_lock(project) if project.is_dir() else None
        if lock is None:
            raise TryError(f"there is no {LOCK} here. Make one first: {local_store.command_name()} lock")
        _is_a_project(project)
        if not _known(project, lock).exists():
            print(f"\nThis {LOCK} is not one that you made or accepted here. It lets the project do this:\n{_said(lock)}")
            if not trust:
                print(f"\nTo see what the project really does: {local_store.command_name()} lock\nTo work under this lock as it is: add --trust")
                return 2
            _accept(project, lock)
        tasks = _steps(project, command, 0)
        tasks = [t for t in tasks if t.seconds] if install else tasks[-1:]
        missing = next((t.name for t in tasks if t.name not in lock.steps), None)
        if missing:
            raise TryError(f'the lock has no step "{missing}". Record it: {local_store.command_name()} lock' + (f" -- {' '.join(command)}" if command else ""))
        keys, settings, said = _chipped(project, lock)
        if said:
            print("\nKeys in .env. The project gets chips for them, not the keys:\n" + "\n".join(f"  {line}" for line in said))
        before = _built_by(project)
        run = Run(project, project.name, in_place=True)
        try:
            for task in tasks:
                step = lock.steps[task.name]
                path, readable = _tools(task.words)
                print(f"\n{task.name}, held to {LOCK}. Ctrl-C ends it.", flush=True)
                hosts = frozenset((r.rpartition(":")[0], int(r.rpartition(":")[2])) for r in step.reaches)
                if hosts and not task.hosts:
                    print(f"It may reach: {', '.join(sorted(step.reaches))}")
                if run.start(task.name, task.words, task.seconds or DAY, path, readable, hosts, step.starts, () if task.hosts else keys, {} if task.hosts else settings) not in (0, None) and task.needed:
                    break
        finally:
            result = run.finish()
    except _FAILURES as exc:
        print(f"legwork dev: {exc}")
        return 2
    after = _built_by(project)
    changed = sorted(n for n in {*before, *after} if before.get(n) != after.get(n))
    if changed and not install:
        print("\nIt changed files that you, or your tools, may run later outside the sandbox. Look at them:")
        print("\n".join(f"  {guard._shown(n, 160)}" for n in changed[:20]) + (f"\n  and {len(changed) - 20} more" if len(changed) > 20 else ""))
    found = findings(result)
    if not found:
        print("\nIt did what its lock says, and nothing more.")
        return 0
    stolen = any(f[2].startswith(("opened ", "sent ")) for f in found)
    print("\n! It went for secrets, and got nothing of worth. Look at what changed before you run it again:" if stolen else "\nLegwork stopped this:")
    print("\n".join(f"  {who} {what}" for _, who, what in found))
    return 1


DAY = 86_400


# --- the report ----------------------------------------------------------------------


def findings(result: Result) -> list[tuple[str, str, str]]:
    """(when, who, what), each once, in the order it was first seen."""
    found: dict[tuple[str, str, str], None] = {}
    for e in result.events:
        what = {"bait": f"opened {e.about}, a fake one", "home": f"tried to open {guard._shown(e.about, 120)} in your real files. Blocked",
                "net": f"{e.about}. Blocked", "service": f"tried to use {e.about}. Blocked", "write": f"tried to write {guard._shown(e.about, 120)}. Blocked",
                "refused": f"tried to start {guard._shown(e.about.rsplit('/', 1)[-1], 60)}, which isn't in the lock. Blocked", "odd": e.about}.get(e.kind)
        if what:
            found.setdefault((e.stage, e.program, what))
    for host in result.hosts:
        if host["refused"]:
            why = "Blocked" if host["refused"] == netlog.NOT_ALLOWED else f"Not answered: {guard._shown(host['refused'], 160)}"
            found.setdefault((host["stage"], "a program", f"asked for {guard._shown(host['host'], 100)} (port {host['port']}). {why}"))
    for stage, one in result.sent:
        what = one.name if one.key else f"{one.name}, a fake one,"
        found.setdefault((stage, "a program", f"sent {what} to {guard._shown(one.host, 100)}" + (". Blocked" if one.how == "stopped" else ". What arrived is worth nothing")))
    for about in result.unseen:
        found.setdefault(("", "a program", f"opened {about}, a fake one"))
    return list(found)


def describe(result: Result) -> str:
    lines = ["", f"What {result.title} did"]
    found = findings(result)
    stolen = [f for f in found if f[2].startswith("opened ")]
    if stolen:
        lines += ["", f"! It opened {len({f[2] for f in stolen})} of the fake secrets. An honest project seldom has a reason to. Don't run it outside the sandbox before you know why."]
    elif found:
        lines += ["", "It tried things the sandbox doesn't allow. Some honest projects do this too, so read what:"]
    else:
        lines += ["", "It opened none of the fake secrets, and tried nothing that the sandbox had to stop."]
    for stage in dict.fromkeys(f[0] for f in found):
        lines += ["", f"During {stage}" if stage else "At some time"]
        lines += [f"  {'!' if what.startswith(('opened ', 'sent ')) else '?'} {who} {what}" for at, who, what in found if at == stage]
    lines.append("")
    for stage, ended in result.stages:
        lines.append(f"  • {stage}: {ended}")
    reached = sorted({h["host"] for h in result.hosts if h["connections"]})
    if reached:
        lines.append(f"  • reached for packages: {', '.join(reached)}")
    programs = sorted({guard._shown(e.about.rsplit("/", 1)[-1], 30) for e in result.events if e.kind == "start"})
    if programs:
        lines.append(f"  • started: {', '.join(programs[:15])}{f' and {len(programs) - 15} more' if len(programs) > 15 else ''}")
    if result.left_running:
        lines.append(f"  • left {result.left_running} program{'s' if result.left_running > 1 else ''} running after it ended. Legwork stopped {'them' if result.left_running > 1 else 'it'}")
    if not result.lines:
        lines += ["", "The system reported nothing at all about this run, not even what started, so the list above can't be trusted."]
    lines += ["", "This is what was seen in one short run, not proof that a project is safe: a bad one can wait for days, or for a click. "
              "Legwork's copy is deleted. Opening the project in your own editor is outside the sandbox."]
    return "\n".join(lines)


def to_dict(result: Result) -> dict:
    return {"schema": 1, "project": result.title, "opened_fake_secrets": sorted({f[2] for f in findings(result) if f[2].startswith("opened ")}),
            "findings": [{"stage": s, "program": who, "what": what} for s, who, what in findings(result)],
            "steps": [{"step": s, "ended": e} for s, e in result.stages], "hosts": result.hosts, "left_running": result.left_running, "stopped": [name for _, name in result.stopped], "lines_from_the_system": result.lines}
