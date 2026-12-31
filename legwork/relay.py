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
from collections.abc import Callable, Iterable

from legwork import seccomp_notify
from legwork.mcp_stdio import META


class Filter:
    """What goes through, line by line. The app is the user's own program;
    the server is a stranger's."""

    def __init__(self, only: Iterable[str], name: str = "this server", how: str = "") -> None:
        self.only, self.name, self.how = frozenset(only), name, how
        self._asked: set[str] = set()  # the numbers of questions for the list
        self._lock = threading.Lock()

    def from_app(self, line: bytes) -> tuple[bytes, bytes]:
        """(what goes on to the server, what is answered here)"""
        try:
            said = json.loads(line)
        except (ValueError, RecursionError):
            return line, b""  # the server says what is wrong with it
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
        method, number = one.get("method"), one.get("id")
        if method == "tools/list" and number is not None:
            with self._lock:
                self._asked.add(json.dumps(number))
        if method != "tools/call":
            return None
        given = one.get("params")
        tool = given.get("name") if isinstance(given, dict) else None
        if isinstance(tool, str) and tool in self.only:
            return None
        if number is None:
            return {}
        words = f"The user has switched this tool of {self.name} off in Legwork, so it was not run." + (f" Only the user can switch it on, in a terminal: {self.how} --add NAME --apply" if self.how else "")
        result: dict = {"content": [{"type": "text", "text": words}], "isError": True}
        if isinstance(given, dict) and isinstance(given.get("_meta"), dict) and META + "protocolVersion" in given["_meta"]:
            result["resultType"] = "complete"
        return {"jsonrpc": "2.0", "id": number, "result": result}

    def from_server(self, line: bytes) -> bytes:
        with self._lock:
            waiting = bool(self._asked)
        if not waiting:
            return line
        try:
            said = json.loads(line)
        except (ValueError, RecursionError):
            return line
        several = said if isinstance(said, list) else [said]
        changed = False
        for one in several:
            if not isinstance(one, dict) or "method" in one or "id" not in one:
                continue
            with self._lock:
                number = json.dumps(one["id"])
                if number not in self._asked:
                    continue
                self._asked.discard(number)
            result = one.get("result")
            if isinstance(result, dict) and isinstance(result.get("tools"), list):
                result["tools"] = [t for t in result["tools"] if isinstance(t, dict) and t.get("name") in self.only]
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
    try:
        for line in _lines(from_it):
            line = through.from_server(line)
            with one_at_a_time:
                _write(1, line)
    except OSError:
        os.close(from_it)  # the app has gone, and the server is told so by its next word
        _tell(child, signal.SIGTERM)
    _, status = os.waitpid(child, 0)
    # Not by sys.exit: that waits for the thread, which waits for the app.
    os._exit(os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status))


def _tell(child: int, number: int) -> None:
    try:
        os.kill(child, number)
    except ProcessLookupError:
        pass
