"""A server with some of its tools switched off.

An AI app takes every tool a server has into every conversation. Most are
never used. This stands between the two and passes on what is switched on:
the others are neither shown to the AI nor carried out. So they cost nothing,
and nobody can talk the AI into using one.

The server is the child of a fork, and starts in the sandbox as always. What
is here has no part in that, and sees only what the two say to each other.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterable

from legwork import seccomp_notify
from legwork.github import once
from legwork.mcp_stdio import META


LONGEST = 64 * 1024 * 1024  # a line: what has no end would fill the memory


def _read(line: bytes) -> object:
    """ValueError for what another reader could take for something else, or
    can read where we can't: a number of 5,000 digits, a name that stands twice."""
    try:
        return json.loads(line, object_pairs_hook=once)
    except RecursionError:
        raise ValueError("too deep") from None


class Filter:
    """What goes through, line by line. The app is the user's own program, but
    the arguments are the AI's; the server is a stranger's. What can't be read
    goes no further: a tool that is off could stand in it."""

    def __init__(self, only: Iterable[str], name: str = "this server", how: str = "") -> None:
        self.only, self.name, self.how = frozenset(only), name, how

    def from_app(self, line: bytes) -> tuple[bytes, bytes]:
        """(what goes on to the server, what is answered here)"""
        if not line.strip():
            return line, b""
        try:
            said = _read(line)
        except ValueError:
            return b"", _line({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Legwork can't read this message, so it was not passed on"}})
        several = said if isinstance(said, list) else [said]
        on, back = [], []
        for one in several:
            answer = self._stops(one)
            if answer is None:
                on.append(one)
            elif answer:
                back.append(answer)
        if len(on) == len(several):
            return line, b""
        rest = _line(on if isinstance(said, list) else on[0]) if on else b""
        return rest, b"".join(map(_line, back))

    def _stops(self, one: object) -> dict | None:
        """None for what may go; else the answer to it, empty for no answer."""
        if not isinstance(one, dict):
            return None
        number, given = one.get("id"), one.get("params")
        # Some servers don't mind capitals in a name.
        calls = any(isinstance(v, str) and v.lower() == "tools/call" for n, v in one.items() if n.lower() == "method")
        if not calls:
            return None
        names = [v for n, v in given.items() if n.lower() == "name"] if isinstance(given, dict) and not any(n.lower() == "params" and n != "params" for n in one) else []
        if len(names) == 1 and isinstance(names[0], str) and names[0] in self.only:
            return None
        if number is None:
            return {}
        words = f"The user has switched this tool of {self.name} off in Legwork, so it was not run." + (f" Only the user can switch it on, in a terminal: {self.how} --add NAME --apply" if self.how else "")
        result: dict = {"content": [{"type": "text", "text": words}], "isError": True}
        if isinstance(given, dict) and isinstance(given.get("_meta"), dict) and META + "protocolVersion" in given["_meta"]:
            result["resultType"] = "complete"
        return {"jsonrpc": "2.0", "id": number, "result": result}

    def from_server(self, line: bytes) -> bytes:
        """Every list of tools is made shorter, whichever question it says it
        is the answer to."""
        if b"tools" not in line.lower() and b"\\u" not in line:
            return line
        try:
            said = _read(line)
        except ValueError:
            return b""
        changed = False
        for one in said if isinstance(said, list) else [said]:
            for name, result in one.items() if isinstance(one, dict) else ():
                if name.lower() != "result" or not isinstance(result, dict):
                    continue
                for key, listed in result.items():
                    if key.lower() == "tools" and isinstance(listed, list):
                        result[key] = [t for t in listed if isinstance(t, dict) and t.get("name") in self.only]
                        changed = True
        return _line(said) if changed else line


def _line(one: object) -> bytes:
    return json.dumps(one, ensure_ascii=False).encode("utf-8", "surrogatepass") + b"\n"


def _lines(source: int):
    held = bytearray()
    while True:
        try:
            some = os.read(source, 65536)
        except OSError:
            some = b""
        if not some:
            if held:
                yield bytes(held)
            return
        start = len(held)
        held += some
        if len(held) > LONGEST:
            raise OSError("a line without an end")
        while (end := held.find(b"\n", start)) >= 0:
            yield bytes(held[: end + 1])
            del held[: end + 1]
            start = 0


def _write(to: int, data: bytes) -> None:
    while data:
        data = data[os.write(to, data):]


def beside(through: Filter, start: Callable[[], int]) -> int:
    """Run `start`, which becomes the server, in a child; stay between it and
    the app until it ends. In the child this returns what `start` does."""
    sys.stdout.flush()
    sys.stderr.flush()
    its_in, to_it = os.pipe()
    from_it, its_out = os.pipe()
    child = os.fork()
    if not child:
        os.dup2(its_in, 0)
        os.dup2(its_out, 1)
        for one in (its_in, to_it, from_it, its_out):
            os.close(one)
        return start()
    os.close(its_in)
    os.close(its_out)
    if (theirs := os.environ.pop(seccomp_notify.FD_ENV, "")).isdigit():
        os.close(int(theirs))  # the child's: who waits at its other end must see it close
    for how in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(how, lambda number, _: _tell(child, number))
    one_at_a_time = threading.Lock()

    def on() -> None:
        try:
            for line in _lines(0):
                rest, back = through.from_app(line)
                if back:
                    with one_at_a_time:
                        _write(1, back)
                if rest:
                    _write(to_it, rest)
        except OSError:
            pass  # one of the two has gone
        finally:
            os.close(to_it)  # by which a server knows that it is over

    threading.Thread(target=on, daemon=True).start()
    done = threading.Event()
    last = [time.monotonic()]  # when the server last said something

    def until_it_ends() -> None:
        _, status = os.waitpid(child, 0)
        # What it started can live on and hold its output open. It is given a
        # moment to say the rest.
        end = time.monotonic() + 10
        while not done.wait(0.1) and time.monotonic() < end and time.monotonic() - last[0] < 1:
            pass
        with one_at_a_time:
            # Not by sys.exit: that waits for a thread, which waits for the app.
            os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status))

    waits = threading.Thread(target=until_it_ends)
    waits.start()
    try:
        for line in _lines(from_it):
            last[0] = time.monotonic()
            if line := through.from_server(line):
                with one_at_a_time:
                    _write(1, line)
    except OSError:
        os.close(from_it)  # the app has gone, or a line has no end
        _tell(child, signal.SIGTERM)
    done.set()
    waits.join()
    return 0  # not reached: the number is the server's


def _tell(child: int, number: int) -> None:
    try:
        os.kill(child, number)
    except ProcessLookupError:
        pass
