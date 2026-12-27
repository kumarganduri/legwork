"""The Linux side of `legwork try`, `lock` and `dev`: what macOS's sandbox and
its log do in tryout.py, from the parts Linux has.

What is there to see: bubblewrap makes a file system of its own, with the
system's programs, the made-up home (at its own place, and at the place of
the user's real one), and nothing else. A program that isn't in the lock is
not refused there, it doesn't exist.

What may start: a program could be started through the system's own loader
(`ld.so /usr/bin/curl`), which has to be allowed for any to start. So there
are two layers. Landlock lets only the files of the lock be executed, and the
folders of programs hold only those.

What happened: seccomp pauses each start, each opened file and each
connection, and tells us, outside; we note it and let it go on (as
seccomp_notify.py does for tools). The paused call's memory could change
before it goes on, so nothing here relies on what was read there: that is for
the report. inotify tells of bait that was opened another way.

The way out: the box has a network of its own with nothing in it. A small
relay in it leads to Legwork's proxy through a socket in a file, and from the
user's browser to a server that listens in the box.

Needs Linux 5.13 (Landlock) for `dev`, bubblewrap, and a python3 of the
system's or of uv's.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import platform
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from legwork import sandbox_runner, seccomp_notify

# machine -> (AUDIT_ARCH, seccomp, open, openat, openat2, execve, execveat, connect)
_CALLS = {
    "x86_64": (0xC000003E, 317, 2, 257, 437, 59, 322, 42),
    "aarch64": (0xC00000B7, 277, None, 56, 437, 221, 281, 203),
}
_CALLS["amd64"], _CALLS["arm64"] = _CALLS["x86_64"], _CALLS["aarch64"]
_IO_URING = range(425, 428)
_ERRNO, _ENOSYS = 0x00050000, 38

# Folders of programs: with a lock, only its own are in them.
PROGRAMS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
# And others where programs lie that a program starts, not a person.
_HELPERS = ("/usr/lib/git-core", "/usr/libexec", "/usr/lib/gcc", "/usr/lib/gcc-cross", "/usr/lib/node_modules", "/usr/share/nodejs", "/usr/local/lib/node_modules")
_ETC = ("ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives", "ssl", "ca-certificates", "pki", "crypto-policies", "passwd", "group", "hosts", "nsswitch.conf", "localtime", "os-release",
        "protocols", "services", "mime.types", "nodejs", "python3", "python3.11", "python3.12", "python3.13", "bash.bashrc", "profile", "inputrc", "magic")


class BoxError(Exception):
    pass


# --- the file system -------------------------------------------------------------------


def follow(path: str, root: str = "") -> str | None:
    """Where a path leads, link by link, inside `root` (a process's own file
    system, /proc/<pid>/root). None when it leads nowhere."""
    waiting, at, links = [p for p in path.split("/")[::-1] if p not in ("", ".")], "", 0
    while waiting:
        part = waiting.pop()
        if part == "..":
            at = at.rpartition("/")[0]
            continue
        here = f"{at}/{part}"
        try:
            target = os.readlink(root + here)
        except OSError as exc:
            if exc.errno != errno.EINVAL:  # not a link
                return None
            at = here
            continue
        links += 1
        if links > 40:
            return None
        if target.startswith("/"):
            at = ""
        waiting += [p for p in target.split("/")[::-1] if p not in ("", ".")]
    return at or "/"


def interpreter_of(first: bytes) -> str | None:
    """The program that a script names in its first line."""
    match = re.match(rb"#![ \t]*([^\s]+)", first[:256])
    return match[1].decode("utf-8", "replace") if match else None


def _system() -> list[str]:
    """The system's own folders, as they are laid out here: /bin is a link
    into /usr on most, and a folder on some."""
    args = ["--ro-bind", "/usr", "/usr"]
    for one in ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32"):
        if os.path.islink(one):
            args += ["--symlink", os.readlink(one), one]
        elif os.path.isdir(one):
            args += ["--ro-bind", one, one]
    for one in _ETC:
        args += ["--ro-bind-try", f"/etc/{one}", f"/etc/{one}"]
    return args


def files_of(programs: Iterable[str], path: str, project: Path, box: Path, readable: tuple[Path, ...]) -> dict[str, list[str]]:
    """Each program of the lock -> the files it can be, links followed."""
    found: dict[str, list[str]] = {name: [] for name in programs}
    for name in found:
        for mark, root in (("<project>/", project), ("<temp>/", box)):
            if name.startswith(mark):
                found[name].append(str(root / name[len(mark):]))
    plain = {name for name in found if "/" not in name}
    for folder in dict.fromkeys([*path.split(":"), *PROGRAMS]):
        for name in plain:
            if os.path.isfile(f"{folder}/{name}") and (real := follow(f"{folder}/{name}")):
                found[name].append(real)
    # A program can be known by the name it has at the end of its links:
    # npm is npm-cli.js, sh is dash.
    for start in (*_HELPERS, *map(str, readable)):
        for at, folders, files in os.walk(start):
            for name in plain & set(files):
                if os.access(f"{at}/{name}", os.X_OK):
                    found[name].append(f"{at}/{name}")
            if at.count("/") - start.count("/") > 6:
                folders.clear()
    return {name: list(dict.fromkeys(files)) for name, files in found.items()}


def _loaders() -> list[str]:
    found = [str(p) for folder in ("/lib64", "/lib", "/usr/lib64", "/usr/lib") if os.path.isdir(folder) for p in Path(folder).glob("ld-*.so*")]
    found += [str(p) for folder in Path("/usr/lib").glob("*-linux-gnu") for p in folder.glob("ld-*.so*")]
    return list(dict.fromkeys(filter(None, map(follow, found))))


def _only(files: Iterable[str]) -> list[str]:
    """The folders of programs with these files in them, and nothing else."""
    kept = {f for f in files if f.rpartition("/")[0] in PROGRAMS}
    args = []
    for folder in PROGRAMS:
        if os.path.islink(folder) or not os.path.isdir(folder):
            continue
        args += ["--tmpfs", folder]
        for name in sorted(os.listdir(folder)):
            here = f"{folder}/{name}"
            real = follow(here)
            if here in kept and not os.path.islink(here):
                args += ["--ro-bind", here, here]
            elif os.path.islink(here) and real in {follow(k) or k for k in files}:
                args += ["--symlink", os.readlink(here), here]
        args += ["--remount-ro", folder]
    return args


def bwrap(box: Path, way: Path, project: Path, readable: Iterable[Path], shut: Iterable[Path], sealed: Iterable[Path], files: Iterable[str] | None, python: str) -> list[str]:
    """The box. `way`: the folder with the relay's sockets. `shut`: what may
    be read and not written. `sealed`: files that are empty in here. `files`:
    the programs there are, or None for all."""
    home = Path.home().resolve()
    args = [sandbox_runner._launcher("bwrap"), "--unshare-all", "--die-with-parent", "--new-session", *_system()]
    if files is not None:
        args += _only([*files, python])
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp", "--tmpfs", "/run"]
    # The made-up home also where the real one is: that one is asked for by a
    # program that doesn't go by $HOME.
    if home != Path("/") and not str(home).startswith(("/usr", "/etc", "/proc", "/dev")):
        args += ["--bind", str(box / "home"), str(home)]
    for one in dict.fromkeys(map(str, readable)):
        args += ["--ro-bind", one, one]
    args += ["--bind", str(box), str(box), "--ro-bind", str(way), str(way)]
    if not project.is_relative_to(box):
        args += ["--bind", str(project), str(project)]
    nothing = way / "nothing"
    for one in shut:
        args += ["--ro-bind", str(one), str(one)]
    for one in sealed:
        args += ["--ro-bind", str(nothing), str(one)]
    return [*args, "--chdir", str(project)]


# --- in the box ---------------------------------------------------------------------------


def filter_program(files: bool, machine: str | None = None) -> bytes | None:
    """The BPF program: starts and connections pause, and opened files when
    `files`. Another way to open a file, io_uring, is not there."""
    calls = _CALLS.get((machine or platform.machine()).lower())
    if calls is None:
        return None
    audit_arch, _, *opens, execve, execveat, connect = calls
    pause = [n for n in (*(opens if files else ()), execve, execveat, connect) if n is not None]

    def op(code: int, jt: int, jf: int, k: int) -> bytes:
        return struct.pack("<HBBI", code, jt, jf, k)

    lines = [op(0x20, 0, 0, 4), op(0x15, 1, 0, audit_arch), op(0x06, 0, 0, _ERRNO | _ENOSYS), op(0x20, 0, 0, 0)]
    # x32 calls have numbers of their own, that this filter doesn't know.
    lines += [op(0x35, 0, 1, 0x40000000), op(0x06, 0, 0, _ERRNO | _ENOSYS)]
    for number in _IO_URING:
        lines += [op(0x15, 0, 1, number), op(0x06, 0, 0, _ERRNO | _ENOSYS)]
    for number in pause:
        lines += [op(0x15, 0, 1, number), op(0x06, 0, 0, 0x7FC00000)]
    return b"".join([*lines, op(0x06, 0, 0, 0x7FFF0000)])


# Runs in the box, before the project's command and beside it. It holds the
# relay, starts the command under the filter, waits a moment for what the
# command left running, and says how it ended.
LOADER = r"""
import ctypes, json, os, signal, socket, struct, sys, threading, time
told = json.loads(sys.argv[1])
say = socket.socket(fileno=told["fd"])
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long

def pump(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    for one, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
        try:
            one.shutdown(how)
        except OSError:
            pass

def join(a, b):
    first = threading.Thread(target=pump, args=(a, b), daemon=True)
    first.start()
    pump(b, a)
    first.join()
    a.close(), b.close()

def serve(listener, target):
    while True:
        try:
            one, _ = listener.accept()
        except OSError:
            return
        def go(one=one):
            try:
                other = target(one)
            except (OSError, ValueError):
                one.close()
                return
            join(one, other)
        threading.Thread(target=go, daemon=True).start()

def out(_):
    other = socket.socket(socket.AF_UNIX)
    other.connect(told["way"] + "/out")
    return other

def into(one):
    port = struct.unpack("!H", one.recv(2, socket.MSG_WAITALL))[0]
    for address in ("127.0.0.1", "::1"):
        try:
            return socket.create_connection((address, port), timeout=5)
        except OSError:
            last = address
    raise OSError(last)

proxy = socket.create_server(("127.0.0.1", told["port"]))
threading.Thread(target=serve, args=(proxy, out), daemon=True).start()
back = socket.socket(fileno=told["back"])
threading.Thread(target=serve, args=(back, into), daemon=True).start()

def landlock(files):
    ruleset = libc.syscall(444, ctypes.byref(ctypes.c_uint64(1)), ctypes.c_size_t(8), 0)
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "Landlock")
    for name in files:
        try:
            fd = os.open(name, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            continue
        rule = ctypes.create_string_buffer(struct.pack("=Qi", 1, fd))
        if libc.syscall(445, ruleset, 1, rule, 0) < 0:
            raise OSError(ctypes.get_errno(), "Landlock")
        os.close(fd)
    if libc.syscall(446, ruleset, 0) < 0:
        raise OSError(ctypes.get_errno(), "Landlock")
    os.close(ruleset)

child = os.fork()
if child == 0:
    try:
        proxy.close(), back.close()
        os.setsid()
        libc.prctl(38, 1, 0, 0, 0)
        if told["files"] is not None:
            landlock(told["files"])
        program = bytes.fromhex(told["program"])
        code = ctypes.create_string_buffer(program, len(program))
        class Fprog(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
        fprog = Fprog(len(program) // 8, ctypes.addressof(code))
        listener = libc.syscall(ctypes.c_long(told["seccomp"]), ctypes.c_long(1), ctypes.c_long(8), ctypes.byref(fprog))
        if listener < 0:
            raise OSError(ctypes.get_errno(), "seccomp")
        say.sendmsg([b"L"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", listener))])
        os.close(listener)
        say.close()
        for number in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(number, signal.SIG_DFL)
        os.execvp(told["command"][0], told["command"])
    except FileNotFoundError:
        os._exit(127)
    except BaseException as exc:
        try:
            say.sendall(b"N" + str(exc).encode()[:200])
        except OSError:
            pass
        os._exit(126)
while True:
    pid, status = os.wait()
    if pid == child:
        break
time.sleep(told["quiet"])
mine = {1, os.getpid()}
left = 0
for name in os.listdir("/proc"):
    if name.isdigit() and int(name) not in mine:
        try:
            with open("/proc/" + name + "/stat") as f:
                left += f.read().rpartition(")")[2].split()[0] != "Z"
        except OSError:
            pass
code = os.waitstatus_to_exitcode(status)
try:
    say.sendall(b"E" + json.dumps([code if code >= 0 else 128 - code, left]).encode())
except OSError:
    pass
os._exit(0)
"""


# --- outside: what it does ------------------------------------------------------------------


class Watch:
    """Answers the paused calls, and notes them: `note(kind, program, about)`."""

    def __init__(self, note: Callable[[str, str, str], None], baits: dict[tuple[int, int], str], allowed: set[str] | None, name: Callable[[str], str], machine: str | None = None) -> None:
        self._note, self._baits, self._allowed, self._name = note, baits, allowed, name
        calls = _CALLS[(machine or platform.machine()).lower()]
        _, _, self._open, self._openat, self._openat2, self._execve, self._execveat, self._connect = calls
        self.count = 0
        self.pids: set[int] = set()

    def answer(self, listener: int) -> None:
        poller = select.poll()
        poller.register(listener, select.POLLIN)
        try:
            while True:
                ready = poller.poll(1000)
                if not ready:
                    continue
                if any(event & (select.POLLHUP | select.POLLERR | select.POLLNVAL) for _, event in ready):
                    return
                buffer = bytearray(seccomp_notify._NOTIF.size)
                try:
                    fcntl.ioctl(listener, seccomp_notify._IOCTL_RECV, buffer, True)
                except InterruptedError:
                    continue
                except OSError as exc:
                    if exc.errno == errno.ENOENT:
                        continue
                    return
                number, pid, _, call, _, _, *args = seccomp_notify._NOTIF.unpack(buffer)
                refuse = False
                try:
                    refuse = self.see(pid, call, args)
                except (OSError, ValueError, struct.error):
                    pass  # it has gone meanwhile, or its memory can't be read
                said = seccomp_notify._RESP.pack(number, 0, -errno.EACCES, 0) if refuse else seccomp_notify._RESP.pack(number, 0, 0, seccomp_notify._FLAG_CONTINUE)
                try:
                    fcntl.ioctl(listener, seccomp_notify._IOCTL_SEND, said)
                except OSError as exc:
                    if exc.errno != errno.ENOENT:
                        return
        finally:
            os.close(listener)

    def see(self, pid: int, call: int, args: list[int]) -> bool:
        """Notes one paused call. True when it is to be refused."""
        self.count += 1
        self.pids.add(pid)
        if call == self._connect:
            raw = seccomp_notify._read_memory(pid, args[1], min(args[2], 128))
            text = seccomp_notify.describe(struct.unpack("=H", raw[:2])[0], raw)
            if text:
                self._note("net", self._who(pid), "looked up an address" if "DNS" in text else text.replace("a network connection to", "tried to reach"))
            return False
        at, where = (None, args[0]) if call in (self._open, self._execve) else (args[0], args[1])
        path = self._path(pid, at, _text(pid, where))
        if path is None:
            return False
        root = f"/proc/{pid}/root"
        if call in (self._execve, self._execveat):
            return self._starts(pid, path, root)
        said = os.stat(root + path)
        about = self._baits.get((said.st_dev, said.st_ino))
        if about:
            self._note("bait", self._who(pid), about)
        return False

    def _starts(self, pid: int, path: str, root: str) -> bool:
        who, refuse = self._who(pid), False
        for _ in range(4):  # a script, the program it names, and what that one names
            if not os.path.isfile(root + path):
                return refuse
            name = self._name(path)
            if self._allowed is not None and name not in self._allowed:
                self._note("refused", who, path)
                refuse = True
            else:
                self._note("start", who, path)
            with open(root + path, "rb") as file:
                named = interpreter_of(file.read(256))
            following = follow(named, root) if named else None
            if not following:
                return refuse
            path = following
        return refuse

    @staticmethod
    def _who(pid: int) -> str:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as file:
            return file.read().rstrip("\n")

    @staticmethod
    def _path(pid: int, at: int | None, text: str) -> str | None:
        """The real path of what a call names, in the process's own file system."""
        if not text.startswith("/"):
            number = -100 if at is None else ctypes.c_int(at & 0xFFFFFFFF).value
            start = os.readlink(f"/proc/{pid}/cwd" if number == -100 else f"/proc/{pid}/fd/{number}")
            if not start.startswith("/"):
                return None
            text = f"{start}/{text}" if text else start
        return follow(text, f"/proc/{pid}/root")


def _text(pid: int, address: int) -> str:
    """A text in a process's memory, up to its end. In two steps: the page
    after it may not be there."""
    data = b""
    while len(data) < 4096 and b"\0" not in data:
        size = 4096 - (address + len(data)) % 4096
        data += seccomp_notify._read_memory(pid, address + len(data), min(size, 4096))
    return data.split(b"\0", 1)[0].decode("utf-8", "surrogateescape")


class Opened:
    """inotify on the bait itself, whatever name or place it is opened by."""

    def __init__(self, paths: Iterable[Path]) -> None:
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self._fd < 0:
            raise BoxError("this Linux gives no word of opened files")
        self._names = {}
        for path in paths:
            watch = self._libc.inotify_add_watch(self._fd, os.fsencode(path), 0x20 | 0x1)  # IN_OPEN, IN_ACCESS
            if watch >= 0:
                self._names[watch] = path

    def take(self) -> set[Path]:
        found, data = set(), b""
        while True:
            try:
                data += os.read(self._fd, 65536)
            except OSError:
                break
        while len(data) >= 16:
            watch, _, _, size = struct.unpack("iIII", data[:16])
            if watch in self._names:
                found.add(self._names[watch])
            data = data[16 + size:]
        return found

    def close(self) -> None:
        os.close(self._fd)


# --- outside: the relay -----------------------------------------------------------------------


def _join(one: socket.socket, other: socket.socket) -> None:
    def pump(a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        for end, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
            try:
                end.shutdown(how)
            except OSError:
                pass

    first = threading.Thread(target=pump, args=(one, other), daemon=True)
    first.start()
    pump(other, one)
    first.join()
    one.close()
    other.close()


def _serve(listener: socket.socket, target: Callable[[], socket.socket]) -> None:
    def each() -> None:
        while True:
            try:
                one, _ = listener.accept()
            except OSError:
                return
            try:
                other = target()
            except OSError:
                one.close()
                continue
            threading.Thread(target=_join, args=(one, other), daemon=True).start()

    threading.Thread(target=each, daemon=True).start()


def listening(pid: int) -> set[int]:
    """The ports on which something listens in a process's own network."""
    found = set()
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/{pid}/net/{name}").read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 3 and fields[3] == "0A":
                found.add(int(fields[1].rpartition(":")[2], 16))
    return found


# --- one run ----------------------------------------------------------------------------------


class Running:
    """One command in the box, until it ends or is stopped."""

    def __init__(self, command: list[str], *, box: Path, way: Path, project: Path, env: dict[str, str], port: int, readable: tuple[Path, ...], shut: tuple[Path, ...], sealed: tuple[Path, ...],
                 programs: set[str] | None, watch: Watch, ports: tuple[int, ...], quiet: float, files: bool) -> None:
        python = sandbox_runner.python_in_sandbox()
        program = filter_program(files)
        if python is None or program is None:
            raise BoxError("this needs a python3 of the system's, on x86-64 or ARM64")
        base = sandbox_runner.interpreter_home()
        if base is not None and Path(python).is_relative_to(base):
            readable = (*readable, base)
        allowed = files_of(programs, env["PATH"], project, box, readable) if programs is not None else None
        start = None if allowed is None else [f for some in allowed.values() for f in some]
        if start is not None and landlock_version() < 1:
            raise BoxError("this needs Linux 5.13 or later, with Landlock switched on")
        way.mkdir(mode=0o700, exist_ok=True)
        for name in ("out", "nothing"):
            (way / name).unlink(missing_ok=True)
        (way / "nothing").write_bytes(b"")
        self._out = socket.socket(socket.AF_UNIX)
        self._out.bind(str(way / "out"))
        self._out.listen(64)
        _serve(self._out, lambda: socket.create_connection(("127.0.0.1", port), timeout=10))
        back = socket.socket(socket.AF_UNIX)
        (way / "in").unlink(missing_ok=True)
        back.bind(str(way / "in"))
        back.listen(64)
        self._way, self._ports, self._bridges = way, ports, {}
        hub, inner = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        told = {"fd": inner.fileno(), "back": back.fileno(), "way": str(way), "port": port, "program": program.hex(), "seccomp": _CALLS[platform.machine().lower()][1], "command": command, "quiet": quiet,
                "files": None if start is None else [*start, *_loaders()]}
        args = bwrap(box, way, project, readable, shut, sealed, start, python)
        self.process = subprocess.Popen([*args, "--", python, "-I", "-c", LOADER, json.dumps(told)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        start_new_session=True, pass_fds=(inner.fileno(), back.fileno()))
        inner.close()
        back.close()
        self._hub, self.left, self.code = hub, 0, None
        self._watch, self._over = watch, threading.Event()
        listener = self._first()
        threading.Thread(target=watch.answer, args=(listener,), daemon=True).start()
        threading.Thread(target=self._look, daemon=True).start()

    def _first(self) -> int:
        """The listener, or why there is none."""
        self._hub.settimeout(30)
        try:
            data, ancillary, _, _ = self._hub.recvmsg(256, socket.CMSG_SPACE(4))
        except OSError:
            data, ancillary = b"", []
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS and len(payload) >= 4:
                return struct.unpack("i", payload[:4])[0]
        self.stop()
        said = self.process.stdout.read(2000).decode("utf-8", "replace").strip() if self.process.stdout else ""
        raise BoxError("the sandbox didn't start: " + (data[1:].decode("utf-8", "replace") or said[-300:] or "no reason given"))

    def _look(self) -> None:
        """Opens the way in for each port on which the project listens."""
        while not self._over.wait(0.4):
            pid = next(iter(sorted(self._watch.pids)), None)
            alive = [p for p in list(self._watch.pids)[-20:] if os.path.exists(f"/proc/{p}/net/tcp")]
            if pid is None or not alive:
                continue
            for port in listening(alive[-1]) & set(self._ports) - set(self._bridges):
                try:
                    here = socket.create_server(("127.0.0.1", port))
                except OSError:
                    continue
                self._bridges[port] = here
                _serve(here, lambda port=port: self._into(port))

    def _into(self, port: int) -> socket.socket:
        one = socket.socket(socket.AF_UNIX)
        one.settimeout(10)
        one.connect(str(self._way / "in"))
        one.sendall(struct.pack("!H", port))
        one.settimeout(None)
        return one

    def wait(self, seconds: float) -> int | None:
        """How it ended, or None when its time was over."""
        try:
            self.process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return None
        self._hub.settimeout(2)
        try:
            data = self._hub.recv(4096)
            self.code, self.left = json.loads(data[data.index(b"E") + 1:])
        except (OSError, ValueError):
            self.code = self.process.returncode or 1  # it stopped the one that would have told
        return self.code

    def stop(self) -> None:
        """All of it: the box has its own numbers for processes, and ends with
        its first one."""
        self._over.set()
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.process.wait()
        for one in (self._hub, self._out, *self._bridges.values()):
            one.close()


def landlock_version() -> int:
    """0 without it."""
    if platform.system() != "Linux":
        return 0
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return max(0, libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint32(1)))


def available() -> str:
    """Why it can't work here, or ""."""
    if shutil.which("bwrap") is None:
        return "bubblewrap isn't installed"
    if filter_program(True) is None:
        return "this processor isn't covered yet"
    if sandbox_runner.python_in_sandbox() is None:
        return "it needs a python3 of the system's"
    return ""

