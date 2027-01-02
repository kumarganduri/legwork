"""What the sandbox blocked while a served tool ran (issue #5), on macOS.

The kernel logs each sandbox denial live, e.g.

    Sandbox: curl(80179) deny(1) network-outbound remote:*:443
    Sandbox: cat(80180) deny(1) file-read-data /Users/you/.zshrc

It doesn't keep them for `log show` later, and it hides network destinations
(only the port is shown). So the hub runs one `log stream` while it serves
tools, keeps only denials from each tool's own processes (found through the
mark each tool's sandbox puts on its lines, or else through the
parent-process chain), and drops the noise every sandboxed program makes
(a debugging device, shared-memory and preference lookups). What's left, a
network attempt, a read or write outside what the tool may touch, a signal
to another process, goes into the reply and the tool's record.

A denial's line arrives after the process that was denied may have exited
(a blocked `curl` is gone about 10 ms later), so while a call is in flight
the watcher notes each tool's child processes as they come and go. A child
that lived less than a few milliseconds was missed that way, and a slow
machine made it worse (the 0.8.0 release run, 2026-12-31). So each sandbox
also has a mark of its own, which the kernel writes on the lines of
everything inside it: a marked line needs no process to be found alive.
Linux has no such log: SeccompWatcher below records network
attempts there instead (seccomp_notify.py).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import platform
import pty
import re
import secrets
import subprocess
import threading
import time
from collections import Counter, deque
from pathlib import Path

from legwork import seccomp_notify

DENIAL_RE = re.compile(r"^(?:(?P<repeat>\d+) duplicate reports? for )?Sandbox: (?P<name>.+?)\((?P<pid>\d+)\) deny\(\d+\) (?P<op>\S+)(?: (?P<target>.*))?$")
_SAYS = re.compile(r"\(\d+\) deny\(\d+\) ")
ODD = "something, by a program or for a file whose name is made to look like one of the system's own lines"
_PREDICATE = 'process == "kernel" AND (eventMessage BEGINSWITH "Sandbox: " OR eventMessage CONTAINS "duplicate report")'
_NOISE_WRITES = ("/dev/dtracehelper", "/dev/tty", "/dev/null")
_NOISE_READ_PARTS = ("/.CFUserTextEncoding", "/Library/Preferences/")
RECORD_ENV = "LEGWORK_RECORD_DENIALS"  # "off" to not watch
MARK_ENV = "LEGWORK_DENIAL_MARK"  # to `legwork serve` and `run`, which take it out before the tool starts
_MARK_RE = re.compile(r"legwork-[0-9a-f]{16}")


def new_mark() -> str:
    """A word for one sandbox, which no other tool can guess."""
    return f"legwork-{secrets.token_hex(8)}"


def is_mark(text: str) -> bool:
    """It is pasted into the sandbox's rules, so it is exactly this or nothing."""
    return _MARK_RE.fullmatch(text) is not None


# While a call is in flight, how often a tool's child processes are noted,
# and how long a noted one is believed after it was last seen. Lines arrive
# up to about 1.5 s late; process ids are reused eventually, and a stale one
# would pin another app's denial on a tool.
SAMPLE_SECONDS = 0.005
SAMPLE_KEEP_SECONDS = 10.0


def describe(op: str, target: str) -> str | None:
    """A denial in words, or None for the noise every sandboxed program makes."""
    target = (target or "").strip()
    home = str(Path.home())
    if op == "network-outbound":
        if "mDNSResponder" in target:
            return "a DNS lookup (network is off)"
        port = target.rsplit(":", 1)[-1] if target.startswith("remote:") else ""
        return f"a network connection{f' (port {port})' if port.isdigit() else ''}"
    if op.startswith("file-read"):
        if not target.startswith(home) or any(p in target for p in _NOISE_READ_PARTS):
            return None
        return f"reading {target.replace(home, '~', 1)}"
    if op.startswith("file-write"):
        if target.startswith(_NOISE_WRITES):
            return None
        return f"writing {target.replace(home, '~', 1)}"
    if op.startswith("signal"):
        return "signalling a process outside its sandbox"
    return None


class _Events:
    """Denials by tool process, as they arrive: what collect() and
    wait_for() read."""

    # How long a call's reply waits for lines to arrive, in seconds: (a call
    # that looks fine, one that looks like it hit the sandbox). macOS's lines
    # arrive up to about 1.5 s late (see the hub's _report_denials).
    latency = (0.3, 1.5)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[tuple[float, int, str]] = deque(maxlen=20000)

    def collect(self, root: int, since: float, until: float | None = None) -> list[tuple[str, int]]:
        """What was blocked for `root`'s processes between `since` and `until`
        (monotonic, by when the line arrived): [(description, count)], most
        frequent first."""
        with self._lock:
            found = Counter()
            for at, owner, text in self._events:
                if owner == root and at >= since and (until is None or at <= until):
                    found[text] += 1
        return found.most_common()

    def wait_for(self, root: int, since: float, timeout: float) -> list[tuple[str, int]]:
        """collect(), waiting up to `timeout` for the first line: the kernel's
        lines arrive from at once to about 1.5 s after the denial."""
        deadline = time.monotonic() + timeout
        while True:
            found = self.collect(root, since)
            if found or time.monotonic() >= deadline:
                return found
            time.sleep(0.05)


class SeccompWatcher(_Events):
    """Linux: the network attempts each served tool's sandbox refused,
    reported by its seccomp listener (seccomp_notify.py). Each tool has its
    own listener, so attribution is exact, and a paused call is recorded
    before it returns: no waiting for lines."""

    latency = (0.0, 0.0)

    @staticmethod
    def available() -> bool:
        return (platform.system() == "Linux" and seccomp_notify.filter_program() is not None
                and os.environ.get(RECORD_ENV, "").strip().lower() != "off")

    def start(self) -> None:
        pass

    def watch(self, pid: int) -> None:
        pass

    def done(self, pid: int) -> None:
        pass

    def adopt(self, root: int, listener: int, alive=lambda: True) -> None:
        """Answer `listener` for the tool whose process is `root`."""
        def report(text: str) -> None:
            with self._lock:
                self._events.append((time.monotonic(), root, text))

        threading.Thread(target=seccomp_notify.serve, args=(listener, report, alive), daemon=True).start()

    def close(self) -> None:
        pass  # each listener closes when its sandbox exits


_libproc = None


def _children(pid: int) -> list[int] | None:
    """The process ids of `pid`'s children right now, from macOS's libproc
    (about 10 microseconds), or None where that isn't available."""
    global _libproc
    if _libproc is None:
        try:
            lib = ctypes.CDLL(ctypes.util.find_library("proc") or "libproc.dylib")
            lib.proc_listchildpids.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
            lib.proc_listchildpids.restype = ctypes.c_int
            _libproc = lib
        except (OSError, AttributeError):
            _libproc = False
    if not _libproc:
        return None
    buffer = (ctypes.c_int * 256)()
    count = _libproc.proc_listchildpids(pid, buffer, ctypes.sizeof(buffer))
    return [child for child in buffer[:max(0, min(count, 256))] if child > 0]


def watcher() -> Watcher | SeccompWatcher:
    """This system's watcher."""
    return SeccompWatcher() if platform.system() == "Linux" else Watcher()


class Watcher(_Events):
    """One `log stream` for a hub; tools register their process ids."""

    def __init__(self) -> None:
        super().__init__()
        self._roots: set[int] = set()
        self._parent: dict[int, int] = {}
        self._snapshot_at = 0.0
        self._foreign: set[int] = set()
        self._marks: dict[str, int] = {}
        self._foreign_since = time.monotonic()
        self._proc: subprocess.Popen | None = None
        self._stream = None
        self._ready = threading.Event()
        # Calls in flight per tool, and the children seen under them:
        # pid -> (parent, when last seen).
        self._busy: Counter[int] = Counter()
        self._seen: dict[int, tuple[int, float]] = {}
        self._sampling = False
        self._closed = False

    @staticmethod
    def available() -> bool:
        return (platform.system() == "Darwin" and Path("/usr/bin/log").exists()
                and os.environ.get(RECORD_ENV, "").strip().lower() != "off")

    def start(self) -> None:
        with self._lock:
            if self._proc is not None or not self.available():
                return
            # Through a pseudo-terminal: into a pipe, `log stream` buffers its
            # output and lines arrived only once kilobytes had piled up, so a
            # call's denials were missed (2026-10-13). On a terminal it writes
            # each line as it happens.
            master, slave = pty.openpty()
            self._proc = subprocess.Popen(
                ["/usr/bin/log", "stream", "--style", "ndjson", "--predicate", _PREDICATE],
                stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            os.close(slave)
            self._stream = os.fdopen(master, "r", errors="replace")
        threading.Thread(target=self._read, daemon=True).start()
        # The stream takes a moment to attach, and a denial before then is
        # lost: a tool's very first call wasn't reported (2026-10-13). It
        # prints a "Filtering the log data..." line once it's listening.
        self._ready.wait(timeout=5)

    def expect(self, mark: str, pid: int) -> None:
        """Lines with `mark` are from the tool whose process is `pid`."""
        with self._lock:
            self._marks[mark] = pid

    def watch(self, pid: int) -> None:
        """A call to the tool whose process is `pid` is starting."""
        with self._lock:
            if pid not in self._roots:
                # It may have been refused something while it started, and been
                # taken for another app's: its lines would be left out for a minute.
                self._foreign.clear()
            self._roots.add(pid)
            self._busy[pid] += 1
            start = not self._sampling and not self._closed and _children(os.getpid()) is not None
            self._sampling = self._sampling or start
        if start:
            threading.Thread(target=self._sample, daemon=True).start()

    def done(self, pid: int) -> None:
        """That call has returned."""
        with self._lock:
            self._busy[pid] -= 1
            if self._busy[pid] <= 0:
                del self._busy[pid]

    def _sample(self) -> None:
        """Note the processes under each tool with a call in flight, until
        none has had one for a moment: the last children are exiting then."""
        idle_since = None
        while True:
            with self._lock:
                roots = list(self._busy)
                if self._closed:
                    self._sampling = False
                    return
            now = time.monotonic()
            if roots:
                idle_since = None
            else:
                idle_since = idle_since or now
                if now - idle_since > 0.25:
                    with self._lock:
                        if not self._busy:
                            self._sampling = False
                            self._seen = {p: v for p, v in self._seen.items() if now - v[1] < SAMPLE_KEEP_SECONDS}
                            return
                time.sleep(SAMPLE_SECONDS)
                continue
            found = {}
            queue = list(roots)
            while queue and len(found) < 4096:
                parent = queue.pop()
                for child in _children(parent) or ():
                    if child not in found:
                        found[child] = (parent, now)
                        queue.append(child)
            if found:
                with self._lock:
                    self._seen.update(found)
            time.sleep(SAMPLE_SECONDS)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc, self._proc = self._proc, None
            stream, self._stream = self._stream, None
        if proc is not None:
            proc.terminate()
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def _read(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            lines = iter(stream)
            for line in lines:
                self._handle(line)
        except (OSError, ValueError):  # the stream closed; ValueError when close() did it between two lines
            return

    def _handle(self, line: str) -> None:
        self._ready.set()
        try:
            message = json.loads(line).get("eventMessage", "")
        except (ValueError, AttributeError):
            return
        match, mark = self._parse(message)
        if mark and len(_SAYS.findall(str(message))) != 1 or (mark and not match):
            # The line has the words of two, or can't be read: a program
            # chooses its own name, and the names of files it asks for.
            with self._lock:
                if mark in self._marks:
                    self._events.append((time.monotonic(), self._marks[mark], ODD))
            return
        if not match:
            return
        text = describe(match["op"], match["target"] or "")
        if text is None:
            return
        root = self._whose(match, mark)
        if root is None:
            return
        with self._lock:
            for _ in range(int(match["repeat"] or 1)):
                self._events.append((time.monotonic(), root, text))

    @staticmethod
    def _parse(message: object) -> tuple[re.Match | None, str | None]:
        """A line's denial, and the mark of the sandbox it came from. The
        kernel puts the mark last, on a line of its own; a program that puts
        one in its own name comes before that."""
        text, _, last = str(message or "").rpartition("\n")
        mark = last if text and is_mark(last) else None
        return DENIAL_RE.match(text if mark else str(message or "")), mark

    def _whose(self, match: re.Match, mark: str | None) -> int | None:
        """The watched tool process a line is from, if any."""
        if mark is None:
            return self._root_of(int(match["pid"]))
        with self._lock:
            return self._marks.get(mark)  # another hub's tool has a mark we don't know

    def _root_of(self, pid: int) -> int | None:
        """The watched tool process that `pid` descends from, if any. Other
        apps' sandboxes log here too: processes found not to belong to a tool
        are remembered for a minute, so they don't cost a lookup each time."""
        with self._lock:
            if time.monotonic() - self._foreign_since > 60:
                self._foreign.clear()
                self._foreign_since = time.monotonic()
            if pid in self._foreign:
                return None
            root = self._walk(pid)
        if root is None and self._refresh():
            with self._lock:
                root = self._walk(pid)
                if root is None and pid in self._parent:
                    self._foreign.add(pid)
        return root

    def _walk(self, pid: int) -> int | None:
        seen, current, now = set(), pid, time.monotonic()
        while current and current not in seen:
            if current in self._roots:
                return current
            seen.add(current)
            # A child noted during a call first: it may have exited before
            # this line arrived, and then no `ps` snapshot has it.
            noted = self._seen.get(current)
            if noted is not None and now - noted[1] < SAMPLE_KEEP_SECONDS:
                current = noted[0]
            else:
                current = self._parent.get(current, 0)
        return None

    def _refresh(self) -> bool:
        """The parent of every process now, at most a few times a second."""
        now = time.monotonic()
        with self._lock:
            if now - self._snapshot_at < 0.1:
                return False
            self._snapshot_at = now
        try:
            out = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5,
                                 stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        parents = {}
        for line in out.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit():
                parents[int(fields[0])] = int(fields[1])
        with self._lock:
            self._parent.update(parents)
        return True
