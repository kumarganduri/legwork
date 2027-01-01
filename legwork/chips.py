"""Chips for keys: a program that uses an API key never has it.

It gets a chip: a made-up key of the same form. On its way to the one address
the key is for, Legwork's proxy puts the real key in the chip's place, in the
part of the request that says who is asking. Anywhere else a chip is worth
nothing, and one that is found there shows a theft: no guess is in it, for
nobody else knows that chip.

The proxy reads what the sandboxed program sends, so it speaks TLS with it,
under a certificate that is made for the run and that only the sandbox
trusts. To the real address it speaks TLS as any program does, and checks it.

Out: the key goes only into the header that its service takes keys in, and
only where the chip is the whole credential. Anywhere else, in a body, a
title, another header, a program could have its service store or show it.
A request whose parts can be read two ways is refused, for the service could
read the other.

Back: an answer from the key's own service that holds a piece of the key, in
any usual form, is cut off. It is not mended: to mend it, this would have to
wait when a text begins like the key, and that wait told a program the key
letter by letter (our review, 2026-12-27). Nothing here takes longer, or
does anything else, for a text that is nearly right.

What this can't do: while it runs, a program can use the key through the
proxy, for whatever the key allows there. And a key that signs requests, and
is never sent, can't be a chip.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import heapq
import io
import itertools
import json
import re
import secrets
import select
import socket
import socketserver
import sqlite3
import ssl
import string
import tempfile
import threading
import time
import urllib.parse
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from legwork import acts, certificates, netlog, undo

MAX_HEAD = 64 * 1024
MAX_KEPT = 8 * 1024 * 1024  # of a request that goes nowhere, to see what was in it
IDLE_SECONDS = 300
HEAD_SECONDS = 20
AFTER_SECONDS = 3600  # how long a server that read something private is watched where it writes in public
_HEX = set("0123456789abcdef")

# Where a key of this form is used. Longest first: sk-ant- before sk-.
KNOWN = (
    ("sk-ant-api03-", ("api.anthropic.com",)), ("sk-ant-", ("api.anthropic.com",)), ("sk-or-v1-", ("openrouter.ai",)), ("sk-or-", ("openrouter.ai",)),
    ("sk-proj-", ("api.openai.com",)), ("sk-svcacct-", ("api.openai.com",)), ("github_pat_", ("api.github.com",)), ("ghp_", ("api.github.com",)), ("gho_", ("api.github.com",)),
    ("sk_live_", ("api.stripe.com",)), ("sk_test_", ("api.stripe.com",)), ("rk_live_", ("api.stripe.com",)), ("rk_test_", ("api.stripe.com",)),
    ("xoxb-", ("slack.com",)), ("xoxp-", ("slack.com",)), ("glpat-", ("gitlab.com",)), ("hf_", ("huggingface.co", "router.huggingface.co")), ("gsk_", ("api.groq.com",)),
    ("AIza", ("generativelanguage.googleapis.com",)), ("pplx-", ("api.perplexity.ai",)), ("tvly-", ("api.tavily.com",)), ("r8_", ("api.replicate.com",)), ("SG.", ("api.sendgrid.com",)),
    ("ntn_", ("api.notion.com",)), ("lin_api_", ("api.linear.app",)), ("fc-", ("api.firecrawl.dev",)), ("figd_", ("api.figma.com",)), ("dop_v1_", ("api.digitalocean.com",)),
    ("sbp_", ("api.supabase.com",)), ("re_", ("api.resend.com",)), ("sk-", ("api.openai.com",)),
)
# Never sent, only used to sign with: a chip would make wrong signatures.
_SIGNS = re.compile(r"(?:^|_)(?:AWS_SECRET_ACCESS_KEY|SECRET_ACCESS_KEY|SIGNING_(?:KEY|SECRET)|WEBHOOK_SECRET|PRIVATE_KEY)$", re.IGNORECASE)


# --- making one ----------------------------------------------------------------------


_PREFIX = re.compile(r"[A-Za-z]{2,8}[-_](?:[a-z]{2,8}[-_])?")


def _public(value: str) -> int:
    """How much of a key's start says what kind it is, and nothing more. A
    chip shows it. Two characters at least."""
    known = next((prefix for prefix, _ in KNOWN if value.startswith(prefix)), "")
    if value.startswith("eyJ") and "." in value:
        return value.index(".") + 1  # a signed token begins with a part that says how it is signed
    match = _PREFIX.match(value)
    return max(2, len(known), match.end() if match else 0)


def make(value: str) -> str | None:
    """A chip for a key, or None for a value that can't have one. As long as
    the key, with letters where it has letters, for programs check the form."""
    if not 20 <= len(value) <= 1024 or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", value):
        return None
    start = _public(value)
    middle = value[start:]
    if sum(c.isalnum() for c in middle) < 14:
        return None
    # Which kinds of characters there are, and not where: a chip that had a
    # digit wherever the key has one left few keys to try (2026-12-27).
    letters = "".join(kind for kind in (string.digits, string.ascii_lowercase, string.ascii_uppercase) if set(kind) & set(middle))
    if _is_hex(middle):
        letters = "0123456789abcdef" if middle == middle.lower() else "0123456789ABCDEF"
    while (chip := value[:start] + "".join(secrets.choice(letters) if c.isalnum() else c for c in middle)) == value:
        pass
    return chip


def _is_hex(text: str) -> bool:
    plain = [c for c in text if c.isalnum()]
    return set(text.lower()) <= _HEX | set("-_.") and text in (text.lower(), text.upper()) and bool(plain)


def home_of(value: str) -> tuple[str, ...]:
    """The addresses a key of this form is for, or none when it isn't known."""
    return next((hosts for prefix, hosts in KNOWN if value.startswith(prefix)), ())


@dataclass(frozen=True)
class Chip:
    name: str  # OPENAI_API_KEY
    chip: str
    key: str = field(repr=False)
    hosts: frozenset[tuple[str, int]] = frozenset()

    def pieces(self) -> tuple[list[bytes], list[bytes]]:
        """(pieces of the key as it is, in small letters; pieces in base64).
        Each is 8 characters of its secret part, or 12 of a key that is a
        hex number, and holds nothing of the next: to find out whether an
        answer is cut for one takes guessing the whole of it at once."""
        secret = self.key[_public(self.key):].encode()
        size = 12 if _is_hex(secret.decode()) else 8
        runs = [secret[i:i + size] for i in range(0, len(secret) - size + 1, size)]
        plain = {form.lower() for one in runs for form in (one, one[::-1], binascii.hexlify(one), binascii.hexlify(one)[::-1], urllib.parse.quote(one, safe="").encode())}
        packed = {form for one in runs for before in range(3) for text in [_inside_base64(one, before)] for form in (text, text.replace(b"+", b"-").replace(b"/", b"_"))}
        return sorted(plain), sorted(packed)


def _inside_base64(value: bytes, before: int) -> bytes:
    """The part of the base64 of (`before` bytes, value, more) that only
    `value` decides."""
    text = base64.b64encode(b"\0" * before + value + b"\0\0")
    first, last = -(-before * 8 // 6), (before + len(value)) * 8 // 6
    return text[first:last]


_NAMED_SECRET = re.compile(r"(?:^|_)(?:API_?KEY|KEY|TOKEN|SECRET|PASS(?:WORD|WD|PHRASE)?|PWD|PGPASS|PAT|CREDENTIALS?|AUTH|BEARER|COOKIE|DSN)(?:$|_)", re.IGNORECASE)
_LOOKS_RANDOM = re.compile(r"(?=[^\s]*[0-9])(?=[^\s]*[A-Za-z])[A-Za-z0-9._~+/=-]{24,}")
_USER_AND_PASSWORD = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]*:[^/\s@]+@", re.IGNORECASE)
_WITH_A_PASSWORD = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]*:[^/\s@]+@|[?&;](?:[\w-]*(?:key|token|secret|sig|signature|password|auth))=[^&\s]{6,}|://hooks\.slack\.com/services/|/api/webhooks/\d", re.IGNORECASE)
_HOLDS_ONE = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(p)}[A-Za-z0-9_-]{{16,}}" for p, _ in KNOWN))


def chips_for(settings: dict[str, str], homes: dict[str, Iterable[tuple[str, int]]] | None = None) -> tuple[list[Chip], dict[str, str]]:
    """(a chip for each setting that is a key and can have one, why another
    secret is kept back). `homes`: the addresses for a key by its name, from
    the lock or the user; else by its form."""
    made, without = [], {}
    keys = [v for n, v in settings.items() if make(v) and (home_of(v) or _NAMED_SECRET.search(n))]
    for name, value in settings.items():
        if not value or value.lower() in ("true", "false", "null", "none", "0", "1"):
            continue
        known = home_of(value)
        if _SIGNS.search(name) or value.startswith("AKIA"):
            without[name] = "it signs requests and is never sent, so it can't be a chip"
        elif known or _NAMED_SECRET.search(name) or (homes and name in homes):
            chip = make(value)
            if chip is None:
                without[name] = "it is a secret, and not in the form of a key"
            else:
                made.append(Chip(name, chip, value, frozenset(homes[name]) if homes and name in homes else frozenset((h, 443) for h in known)))
        elif _USER_AND_PASSWORD.search(value):
            without[name] = "it is an address with a password or a key in it"
        elif any(key in value for key in keys):
            continue  # its key gets a chip there as well
        elif _WITH_A_PASSWORD.search(value):
            without[name] = "it is an address with a password or a key in it"
        elif _HOLDS_ONE.search(value):
            without[name] = "there is a key in it"
        elif _LOOKS_RANDOM.fullmatch(value) and not value.startswith(("/", "./", "../")):
            without[name] = "it looks like a key"
    return made, without


def given(settings: dict[str, str], made: Iterable[Chip], without: Iterable[str]) -> dict[str, str]:
    """The settings as a program may have them: a chip for each key, also
    where the key is a part of another setting; and none that is kept back,
    nor one that holds it."""
    chips, kept_back = sorted(made, key=lambda c: -len(c.key)), [settings[n] for n in without if len(settings[n]) >= 6]
    found = {}
    for name, value in settings.items():
        if name in without:
            continue
        for one in chips:
            value = value.replace(one.key, one.chip)
        if not any(secret in value for secret in kept_back):
            found[name] = value
    return found


# --- certificates for one run -----------------------------------------------------------


_HOST = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,62})(?:\.[a-z0-9-]{1,63})*")


class ChipError(Exception):
    pass


class Authority:
    """Makes a certificate for each address, signed by one that is made for
    this run. The keys stay in a folder outside the sandbox."""

    def __init__(self, folder: Path) -> None:
        self._folder, self._lock = folder, threading.Lock()
        self._made: dict[str, ssl.SSLContext] = {}
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._key = certificates.Key()  # in memory only
        self.certificate = certificates.certificate(self._key, self._key)

    def context(self, host: str) -> ssl.SSLContext:
        if not _HOST.fullmatch(host):
            raise ChipError("not the name of an address")
        with self._lock:
            if host not in self._made and len(self._made) >= 500:
                raise ChipError("too many addresses")
            if host not in self._made:
                key, file = certificates.Key(), self._folder / f"h{len(self._made)}.pem"
                file.touch(mode=0o600)
                file.write_text(key.pem() + certificates.certificate(key, self._key, host))
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(file)
                file.unlink()
                context.set_alpn_protocols(["http/1.1"])
                self._made[host] = context
            return self._made[host]


# --- reading a request ------------------------------------------------------------------


class Unclear(Exception):
    """A request that two readers could read in two ways."""


@dataclass
class Head:
    method: str
    target: str
    headers: list[tuple[str, str]]

    def all(self, name: str) -> list[str]:
        return [v for n, v in self.headers if n.lower() == name]

    def data(self) -> bytes:
        return "".join([f"{self.method} {self.target} HTTP/1.1\r\n", *(f"{n}: {v}\r\n" for n, v in self.headers), "\r\n"]).encode("latin-1")


_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


# Some services take an underscore in these for a dash, and others don't.
_ONE_WAY = {"host", "content-length", "transfer-encoding", "connection", "upgrade", "authorization", "x-api-key", "api-key", "content-encoding", "expect"}


def read_head(data: bytes) -> Head:
    """The lines before the body, strictly: what is unusual here is how one
    request is made to look like another."""
    lines = data.decode("latin-1").split("\r\n")
    first = lines[0].split(" ")
    if len(first) != 3 or first[2] not in ("HTTP/1.1", "HTTP/1.0") or not _TOKEN.fullmatch(first[0]) or not first[1] or not first[1].isprintable():
        raise Unclear("its first line")
    headers = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if not colon or not _TOKEN.fullmatch(name) or any(c < " " and c != "\t" or "\x7f" <= c < "\xa0" for c in value) or name.lower().replace("_", "-") in _ONE_WAY and "_" in name:
            raise Unclear("one of its headers")
        headers.append((name, value.strip(" \t")))
    head = Head(first[0], first[1], headers)
    if len(head.all("host")) != 1:
        raise Unclear("the address it is for")
    lengths, codings = head.all("content-length"), head.all("transfer-encoding")
    if (lengths and codings) or len(lengths) > 1 or len(codings) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,15}", lengths[0])) or (codings and codings[0].lower() != "chunked"):
        raise Unclear("where it ends")
    return head


class Reader:
    """Bytes from a connection, in the pieces that are asked for."""

    def __init__(self, stream, already: bytes = b"") -> None:
        self._stream, self._kept = stream, already

    def _more(self) -> bool:
        data = self._stream.recv(65536)
        self._kept += data
        return bool(data)

    def head(self) -> bytes | None:
        """Up to the empty line, without it. None at the end of the connection."""
        while (at := self._kept.find(b"\r\n\r\n")) < 0:
            if len(self._kept) > MAX_HEAD:
                raise Unclear("the length of its headers")
            if not self._more():
                if self._kept:
                    raise Unclear("its end")
                return None
        data, self._kept = self._kept[:at], self._kept[at + 4:]
        return data

    def line(self) -> bytes:
        while (at := self._kept.find(b"\r\n")) < 0:
            if len(self._kept) > 1024 or not self._more():
                raise Unclear("the parts of its body")
        data, self._kept = self._kept[:at], self._kept[at + 2:]
        return data

    def some(self, most: int) -> bytes:
        if not self._kept and not self._more():
            raise Unclear("the length of its body")
        data, self._kept = self._kept[:most], self._kept[most:]
        return data

    def until_the_end(self) -> Iterator[bytes]:
        while self._kept or self._more():
            yield self.rest()

    def rest(self) -> bytes:
        data, self._kept = self._kept, b""
        return data


def body(reader: Reader, head: Head, answer: bool = False) -> Iterator[bytes]:
    """The body in pieces, out of its framing. In a service's answer, what
    may stand beside the pieces is passed over; in a request it is refused."""
    if head.all("transfer-encoding"):
        while True:
            size = reader.line()
            if answer:
                size = size.partition(b";")[0].strip()
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,8}", size):  # no extensions: readers differ on them
                raise Unclear("the parts of its body")
            left = int(size, 16)
            if not left:
                while reader.line():
                    if not answer:
                        raise Unclear("what follows its body")
                return
            while left:
                piece = reader.some(left)
                left -= len(piece)
                yield piece
            if reader.line():
                raise Unclear("the parts of its body")
    left = int((head.all("content-length") or ["0"])[0])
    while left:
        piece = reader.some(left)
        left -= len(piece)
        yield piece


# --- looking for what was taken ---------------------------------------------------------


@dataclass(frozen=True)
class Mark:
    """A text nobody else knows, and what it was: a chip, or a piece of bait."""

    name: str
    text: bytes
    key: bool = False  # a chip, and not bait

    def forms(self) -> Iterator[bytes]:
        yield self.text
        yield binascii.hexlify(self.text)
        yield binascii.hexlify(self.text).upper()
        yield self.text[::-1]
        for before in range(3):
            inside = _inside_base64(self.text, before)
            yield inside
            yield inside.replace(b"+", b"-").replace(b"/", b"_")
        yield urllib.parse.quote(self.text, safe="").encode()


class Search:
    """Which marks are in a stream of bytes, wherever its pieces are cut."""

    def __init__(self, marks: Iterable[Mark]) -> None:
        self._forms = [(form, mark.name) for mark in marks for form in dict.fromkeys(mark.forms()) if len(form) >= 12]
        self._longest = max((len(f) for f, _ in self._forms), default=1)
        self._tail, self.found = b"", set()

    def see(self, data: bytes) -> None:
        text = self._tail + data
        self.found |= {name for form, name in self._forms if name not in self.found and form in text}
        self._tail = text[-self._longest:]


MOST_RUNS = 40


def layers(data: bytes, left_out: list[str] | None = None) -> Iterator[bytes]:
    """The data, and what is packed in it, three deep: gzip, zlib, zip,
    base64, hex, and text of two bytes a letter. All together no more than a
    few times MAX_KEPT: a small package can hold gigabytes. When that wasn't
    all, `left_out` says so."""
    left_out = left_out if left_out is not None else []
    waiting, left = [(data, 0)], 4 * MAX_KEPT
    for one, depth in waiting:
        yield one
        left -= len(one)
        if depth == 3 or left <= 0 or len(waiting) > 160:
            if depth < 3:
                left_out.append("deeper")
            continue
        inside: list[bytes] = []
        if b"\0" in one[:4096]:
            inside.append(one.replace(b"\0", b""))
        for start in [m.start() for m in itertools.islice(re.finditer(rb"\x1f\x8b\x08", one), 5)]:
            inside.append(_unzipped(one[start:], 31, left))
        inside.append(_unzipped(one, 15, left))
        if b"PK\x03\x04" in one[:4096]:
            with contextlib.suppress(Exception), zipfile.ZipFile(io.BytesIO(one[one.index(b"PK\x03\x04"):])) as box:
                for member in box.infolist()[:20]:
                    if sum(map(len, inside)) < MAX_KEPT:
                        inside.append(box.open(member).read(MAX_KEPT // 8))
        # The longest of them: twenty long words before it hid a packed text.
        runs = [m.span() for m in re.finditer(rb"[A-Za-z0-9+/_=-]{24,}", one)]
        if len(runs) > MOST_RUNS:
            if sum(end - start >= 100 for start, end in runs) > MOST_RUNS:
                left_out.append("runs")
            runs = sorted(heapq.nlargest(MOST_RUNS, runs, key=lambda span: span[1] - span[0]))
        for start, end in runs:
            text = one[start:end].rstrip(b"=")
            with contextlib.suppress(ValueError):
                inside.append(base64.b64decode(text.replace(b"-", b"+").replace(b"_", b"/") + b"=" * (-len(text) % 4)))
            with contextlib.suppress(ValueError):
                inside.append(binascii.unhexlify(text))
        waiting += [(found, depth + 1) for found in inside if len(found) >= 12]


def _unzipped(data: bytes, bits: int, most: int) -> bytes:
    with contextlib.suppress(zlib.error):
        return zlib.decompressobj(bits).decompress(data, max(1, min(MAX_KEPT, most)))
    return b""


_ONE_AT_A_TIME = threading.Lock()


def carried(data: bytes, marks: Iterable[Mark]) -> set[str]:
    """The marks in these bytes, packed or not, in letters of any size."""
    search = Search(marks)
    with _ONE_AT_A_TIME:  # unpacking takes memory
        for one in layers(data):
            search.see(one)
            search.see(b"\0" * 64)
    lower = data.lower()
    return search.found | {m.name for m in marks if len(m.text) >= 12 and m.text.lower() in lower}


# --- the proxy ---------------------------------------------------------------------------


# Where each service takes a key, to the letter. Any other header can be one
# that it stores or shows.
_TAKES = {"api.anthropic.com": ("x-api-key", "authorization"), "generativelanguage.googleapis.com": ("x-goog-api-key",), "gitlab.com": ("private-token", "authorization"),
          "api.search.brave.com": ("x-subscription-token",), "api.figma.com": ("x-figma-token", "authorization"), "api.elevenlabs.io": ("xi-api-key",)}
_USUAL = ("authorization", "x-api-key", "api-key")  # for an address the user named
_IN_THE_ADDRESS = {"generativelanguage.googleapis.com": "key"}  # the one service that is used this way


@dataclass(frozen=True)
class Sent:
    """Something that was seen on its way out."""

    host: str
    port: int
    name: str  # of the key, or what the bait was
    how: str  # "swapped": the real key took its place; "kept": the chip went, as it is; "stopped": nothing went
    key: bool = True  # and not bait


_KEY_ALONE = {"api.linear.app"}  # takes `Authorization: <key>`
_KEY_AS_USER = {"api.stripe.com"}  # takes the key as the user name, with no password


def swapped(head: Head, chips: Iterable[Chip], host: str, port: int) -> tuple[Head, set[str]]:
    """The head with the real key where this address takes one, if the chip
    is the whole of what is said there: `Bearer <chip>`, `<chip>`, or the
    password of a Basic authorization. Whoever asks, asks as one: with
    another login beside it, the key could show up in that one's records."""
    mine = {c.chip: c for c in chips if (host, port) in c.hosts}
    done: set[str] = set()
    if not mine:
        return head, done
    named = not any(host in hosts for _, hosts in KNOWN)
    names = _TAKES.get(host) or (_USUAL if named else ("authorization",))

    def whole(text: str) -> str:
        if text in mine:
            done.add(mine[text].name)
            return mine[text].key
        return text

    def change(name: str, value: str) -> str:
        if name != "authorization":
            return whole(value)
        scheme, space, rest = value.partition(" ")
        if not space:
            return whole(value) if named or host in _KEY_ALONE else value
        if scheme.lower() == "basic":
            try:
                user, colon, word = base64.b64decode(rest, validate=True).decode("latin-1").partition(":")
            except ValueError:
                return value
            if user in mine and colon and not word and (named or host in _KEY_AS_USER):
                user = whole(user)
            elif colon and user not in mine:
                word = whole(word)
            return f"{scheme} {base64.b64encode(f'{user}{colon}{word}'.encode('latin-1')).decode()}"
        return f"{scheme} {whole(rest)}" if scheme.lower() in ("bearer", "token") else value

    headers = [(n, change(n.lower(), v) if n.lower() in names else v) for n, v in head.headers]
    path, mark, query = head.target.partition("?")
    if mark and (word := _IN_THE_ADDRESS.get(host)):
        query = "&".join(f"{word}={whole(p[len(word) + 1:])}" if p.startswith(f"{word}=") else p for p in query.split("&"))
    if done:
        logins = [n for n, _ in headers if n.lower() in _LOGINS] + [p for p in query.split("&") if _A_LOGIN.match(p) and host not in _IN_THE_ADDRESS] + ([_IN_THE_ADDRESS[host]] if host in _IN_THE_ADDRESS and any(c.key in query for c in mine.values()) else [])
        if len(logins) != 1:
            raise Unclear("who is asking")
        headers = [(n, v) for n, v in headers if n.lower() != "cookie"]
    return Head(head.method, path + mark + query, headers), done


_A_LOGIN = re.compile(r"(?:access_token|oauth_token|api[_-]?key|token|key)=.", re.IGNORECASE)
_LOGINS = {*_USUAL, *(n for names in _TAKES.values() for n in names), "x-auth-token", "x-access-token", "x-api-token", "x-token"}


class _Handler(socketserver.BaseRequestHandler):
    server: _Server
    begun = large = turn = False

    def handle(self) -> None:
        try:
            with contextlib.suppress(OSError, Unclear, ValueError, ChipError):
                self._handle()
        finally:
            self._let_go()
            self._next()

    def _next(self) -> None:
        if self.turn:
            self.turn = False
            self.server.exchange.changing.release()

    def _let_go(self) -> None:
        if self.large:
            self.large = False
            self.server.exchange.large.release()

    def _handle(self) -> None:
        client = self.request
        client.settimeout(HEAD_SECONDS)  # who says nothing gives the place to another
        reader = Reader(client)
        data = reader.head()
        if data is None:
            return
        line = data.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
        if len(line) != 3:
            return self._say(client, 400)
        if line[0].upper() == "CONNECT":
            host, _, port = line[1].rpartition(":")
            host = host.strip("[]").lower()
            if not _HOST.fullmatch(host) or not port.isdigit() or not 0 < int(port) < 65536 or reader.rest():
                name = re.sub(r"[^A-Za-z0-9._-]", "?", host)[:100]
                self.server.exchange.saw(name, 0, carried(data, self.server.exchange.marks), "stopped")
                return self._say(client, 400)
            context = self.server.exchange.authority.context(host)  # for one that is refused too: what it sends is looked at
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            try:
                inner = context.wrap_socket(client, server_side=True)
            except (ssl.SSLError, OSError):
                # It doesn't trust the run's certificate: what it would have
                # sent isn't known, and nothing of it went out.
                self.server.exchange.note(host, int(port), refused="it doesn't trust Legwork's certificate for this run")
                return
            with inner:
                inner.settimeout(HEAD_SECONDS)
                self._serve(inner, Reader(inner), host, int(port), True)
        else:
            head = read_head(data)
            url = urllib.parse.urlsplit(head.target)
            if url.scheme != "http" or not url.hostname or not _HOST.fullmatch(url.hostname.lower()):
                return self._say(client, 400)
            head.target = urllib.parse.urlunsplit(("", "", url.path or "/", url.query, ""))
            self._one(client, reader, head, url.hostname.lower(), url.port or 80, False)

    def _serve(self, client, reader: Reader, host: str, port: int, secure: bool) -> None:
        try:
            data = reader.head()
            if data is not None:
                client.settimeout(IDLE_SECONDS)
                try:
                    self._one(client, reader, read_head(data), host, port, secure)
                except Unclear:
                    self.server.exchange.saw(host, port, carried(data, self.server.exchange.marks), "stopped")
                    raise
        except Unclear as exc:
            if self.begun:
                return  # an answer that ended too early, or in a way nobody can read
            self.server.exchange.note(host, port, refused=f"a request that could be read two ways: {exc}")
            self._say(client, 400)

    def _one(self, client, reader: Reader, head: Head, host: str, port: int, secure: bool) -> None:
        """One request for one connection: with nothing after it, there is
        nothing that could be taken for another."""
        exchange = self.server.exchange
        named = head.all("host")[0].lower()
        if named not in (host, f"{host}:{port}"):
            raise Unclear("the address it is for")
        if secure and (not head.target.startswith("/") or head.target.startswith("//")):
            raise Unclear("the address it is for")
        if head.method.upper() in ("CONNECT", "TRACE"):  # the second one sends back what it was sent
            raise Unclear("what it asks for")
        first = host.encode() + b"\0" + head.data()
        waits = "100-continue" in (v.lower() for v in head.all("expect"))
        if not exchange.allowed(host, port):
            kept = bytearray()
            if waits:
                client.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            for piece in body(reader, head):
                kept += piece[: MAX_KEPT - len(kept)]
            exchange.note(host, port, refused=netlog.NOT_ALLOWED)
            exchange.saw(host, port, carried(first, exchange.marks) | carried(bytes(kept), exchange.marks), "stopped")
            return self._say(client, exchange.answer)
        found = carried(first, exchange.marks)
        if (host, port) in exchange.closed:
            return self._say(client, 403)
        # A key goes only where nobody can listen in.
        head, done = swapped(head, [c for c in exchange.chips if c.name not in exchange.off], host, port) if secure else (head, set())
        exchange.saw(host, port, done, "swapped")
        exchange.saw(host, port, found - done, "kept")
        guarded = secure and any((host, port) in c.hosts for c in exchange.chips)
        # The start of the body is held until it is known what the request
        # does (acts.py): that can stand in it.
        coming, held = body(reader, head), bytearray()
        if waits:
            client.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
        for piece in coming:
            held += piece
            if len(held) > 1024 * 1024 and not self.large:
                if not exchange.large.acquire(timeout=IDLE_SECONDS):
                    return self._say(client, 502)
                self.large = True
            if len(held) >= (acts.HELD if exchange.book else 1):
                break
        whole = len(held) < acts.HELD
        if guarded and any(n.lower().replace("_", "-") in _ANOTHER_METHOD for n, _ in head.headers):
            raise Unclear("what it asks for")
        act = acts.act_of(host, head.method, head.target, bytes(held), whole) if exchange.book else None
        on_github = act is not None and guarded and bool(done) and act.host == "api.github.com" and act.kind != acts.READ
        if on_github:
            # One after another: what is looked at for one would be changed by
            # the next before the first is there.
            if not exchange.changing.acquire(timeout=IDLE_SECONDS):
                return self._say(client, 502)
            self.turn = True

        def look() -> tuple[acts.Act | None, undo.Back | None]:
            now = exchange.looked_at(asked, head, bytes(held), done) if asked and guarded and done else asked
            return now, exchange.way_back(now, head, bytes(held), done) if now and guarded and len(done) == 1 and whole else None
        asked = act
        act, back = look()
        looked = time.monotonic()
        if act and (said := exchange.judge(act, head.target, bytes(held), guarded, done, whole, back is not None and back.sure)):
            return self._say(client, 403, json.dumps(said).encode())
        if on_github and time.monotonic() - looked > 0.3:
            # It took a while to look through the text, and others work there too.
            now, now_back = look()
            if now != act or (now_back and now_back.was) != (back and back.was):
                return self._say(client, 403, json.dumps({"message": "Legwork stopped this: it was changed on GitHub at the same moment. Look at it again, and then ask once more.", "legwork": "stopped"}).encode())
        way = NO_WAY if act and guarded and done and undo.wanted(act) else 0
        if act and back:
            try:
                way = exchange.keep(act, head, back, next(iter(done)))
            except (OSError, sqlite3.Error) as exc:
                if act.kind in acts.GRAVE and not exchange.is_allowed(act):  # it was let go for its way back
                    exchange._tell(f"{exchange.server} wanted to do {act}, and it was not let go for its way back: {exc}. Stopped")
                    return self._say(client, 403, json.dumps(acts.told(exchange.server, act)).encode())
        upgrade = "upgrade" in ",".join(head.all("connection")).lower() and [u.lower() for u in head.all("upgrade")] == ["websocket"]  # another could pack the answers
        # Whole and unpacked, so that a piece of the key in the answer is seen.
        drop = {"proxy-connection", "proxy-authorization", "accept-encoding", "expect", "te", "trailer", "keep-alive", *(("range", "if-range", "sec-websocket-extensions", "http2-settings") if guarded else ()), *(() if upgrade else ("connection", "upgrade"))}
        head.headers = [(n, v) for n, v in head.headers if n.lower() not in drop] + [("Accept-Encoding", "identity"), *([] if upgrade else [("Connection", "close")])]
        try:
            upstream = exchange.reach(host, port, secure)
        except (OSError, ValueError) as exc:
            exchange.note(host, port, refused=str(exc)[:200])
            exchange.went(way, 0, act)
            return self._say(client, 502)
        stats = exchange.note(host, port, connected=True)
        with upstream:
            data = head.data()
            upstream.sendall(data)
            stats.bytes_out += len(data)
            chunked, kept = bool(head.all("transfer-encoding")), bytearray()
            for piece in itertools.chain([bytes(held)] if held else [], coming):
                kept += piece[: MAX_KEPT - len(kept)]
                upstream.sendall(b"%x\r\n%s\r\n" % (len(piece), piece) if chunked else piece)
                stats.bytes_out += len(piece)
            if chunked:
                upstream.sendall(b"0\r\n\r\n")
            exchange.saw(host, port, carried(bytes(kept), exchange.marks), "kept")
            held.clear()
            kept.clear()
            self._let_go()
            self._answer(client, reader, upstream, stats, head.method, upgrade, _Guard(exchange.chips, host, port) if guarded else None, act if guarded and done else exchange.download(host, head) if secure and not guarded else None, way)

    def _answer(self, client, reader: Reader, upstream, stats, method: str, upgrade: bool, guard: _Guard | None, act: acts.Act | None = None, way: int = 0) -> None:
        """The answer, in our own framing: a key that is cut in two by the
        service's own is one again."""
        came = Reader(upstream)
        while True:
            data = came.head()
            if data is None:
                raise Unclear("its answer")
            status, headers = _read_answer(data)
            if status >= 200 or status == 101:
                break
        self.server.exchange.went(way, status, act)
        self._next()
        stats.bytes_in += len(data)
        host, port = stats.host, stats.port

        def stopped(why: str) -> None:
            self.server.exchange.note(host, port, refused=why)
            if why == SHOWED_IT:
                # Once is an accident. Many times would be a way to try keys.
                # Nor any more answers from there, for those could be used too.
                self.server.exchange.off |= {c.name for c in self.server.exchange.chips if (host, port) in c.hosts}
                self.server.exchange.closed.add((host, port))

        if guard and guard.sees(data + b"\r\n\r\n"):
            stopped(SHOWED_IT)
            return self._say(client, 502)
        if status == 101:
            if not upgrade:
                raise Unclear("its answer")
            early = came.rest()
            if guard and guard.sees(early):
                stopped(SHOWED_IT)
                return self._say(client, 502)
            client.sendall(data + b"\r\n\r\n" + early)
            while True:
                here = _ready(upstream, client)
                data = upstream.recv(65536) if here else reader.rest() or client.recv(65536)
                if not data:
                    return
                if here and guard and guard.sees(data):
                    return stopped(SHOWED_IT)
                (client if here else upstream).sendall(data)
        coded = [v for n, v in headers if n.lower() == "content-encoding" and v.lower() != "identity"]
        if guard and coded:
            stopped("its answer was packed, so it couldn't be looked through")
            return self._say(client, 502)
        lengths, parts = ([v for n, v in headers if n.lower() == wanted] for wanted in ("content-length", "transfer-encoding"))
        if len(set(lengths)) > 1 or (lengths and (parts or not lengths[0].isdigit())) or (parts and [p.lower() for p in parts] != ["chunked"]):
            raise Unclear("its answer")
        empty = method.upper() == "HEAD" or status in (204, 304)
        ours = [f"{n}: {v}" for n, v in headers if n.lower() not in ("connection", "keep-alive", "transfer-encoding", "trailer", *(() if empty else ("content-length",)))]
        head = "\r\n".join([data.split(b"\r\n", 1)[0].decode("latin-1").replace("HTTP/1.0", "HTTP/1.1", 1), *ours, "Connection: close", *([] if empty else ["Transfer-Encoding: chunked"]), "", ""]).encode("latin-1")
        said = Head("", "", [("content-length", v) for v in lengths] + [("transfer-encoding", v) for v in parts])
        pieces: Iterable[bytes] = () if empty else body(came, said, True) if lengths or parts else came.until_the_end()
        commits = act is not None and act.host == "api.github.com" and act.method == "POST" and act.address.endswith("/git/commits") and status == 201
        if (guard or act) and (lengths and int(lengths[0]) <= 256 * 1024 or commits):
            # A short one is looked at whole, for an error that says so. A
            # longer one goes on as it comes, and is cut.
            whole = b"".join(pieces)
            self._came(act, status, whole)
            if commits and self.server.exchange.book:
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    self.server.exchange.book.made(str(json.loads(whole)["sha"]))
            if guard and guard.sees(whole):
                stopped(SHOWED_IT)
                return self._say(client, 502)
            stats.bytes_in += len(whole)
            pieces, guard = [whole] if whole else [], None
        client.sendall(head)
        self.begun = True
        if empty:
            return
        kind = next((v.lower() for n, v in headers if n.lower() == "content-type"), "")
        if act and acts.is_text_kept(act) and not any(k in kind for k in acts._STREAMS):
            pieces = self._kept_first(act, status, pieces)
        elif act and acts.is_text_kept(act):
            pieces = (self._came(act, status, p) or p for p in pieces)
        for piece in pieces:
            stats.bytes_in += len(piece)
            if guard and guard.sees(piece):
                # Without the last part, so that nobody takes it for whole.
                return stopped(SHOWED_IT)
            client.sendall(b"%x\r\n%s\r\n" % (len(piece), piece))
        client.sendall(b"0\r\n\r\n")

    def _kept_first(self, act: acts.Act, status: int, pieces: Iterable[bytes]) -> Iterator[bytes]:
        """No part goes on before its fingerprints are kept: the program could
        use it at once, and leave before the end."""
        held, size, looked, json_ = [], 0, 0, False
        for piece in pieces:
            if looked == 8:  # more isn't looked at, and nobody waits for it
                yield piece
                continue
            held.append(piece)
            size += len(piece)
            if size >= acts.LOOKED_AT:
                some = b"".join(held)
                json_ = json_ or not looked and acts.looks_like_json(some)
                self._came(act, status, some, json_)
                looked += 1
                yield from held
                held, size = [], 0
        if looked < 8:
            self._came(act, status, b"".join(held), json_)
        yield from held

    def _came(self, act: acts.Act | None, status: int, text: bytes, part: bool = False) -> None:
        """Private text has come: its fingerprints are kept."""
        book = self.server.exchange.book
        if book and act and text and status < 300 and acts.is_text_kept(act):
            for place in acts.keep(book, act, text, part):
                self.server.exchange.read_in(place)

    @staticmethod
    def _say(client, code: int, words: bytes = b"") -> None:
        text = {200: "OK", 400: "Bad Request", 403: "Refused by Legwork", 502: "Bad Gateway"}[code]
        with contextlib.suppress(OSError):
            kind = "Content-Type: application/json\r\n" if words else ""
            client.sendall(f"HTTP/1.1 {code} {text}\r\n{kind}Content-Length: {len(words)}\r\nConnection: close\r\n\r\n".encode() + words)


_ANOTHER_METHOD = ("x-http-method-override", "x-http-method", "x-method-override", "x-original-method", "x-original-url", "x-rewrite-url")
NO_WAY = -1
SHOWED_IT = "its answer held a piece of your key, so it was cut off, and the key is off until the next start"


def _read_answer(data: bytes) -> tuple[int, list[tuple[str, str]]]:
    lines = data.decode("latin-1").split("\r\n")
    match = re.fullmatch(r"HTTP/1\.[01] ([1-5][0-9][0-9])(?: .*)?", lines[0])
    if not match:
        raise Unclear("its answer")
    headers = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if not colon or not _TOKEN.fullmatch(name) or any(c in value for c in "\r\n\0"):
            raise Unclear("its answer")
        headers.append((name, value.strip(" \t")))
    return int(match[1]), headers


class _Guard:
    """Whether an answer holds a piece of a key that is for this address."""

    def __init__(self, chips: Iterable[Chip], host: str, port: int) -> None:
        self._plain, self._packed, self._tail = [], [], b""
        for one in chips:
            if (host, port) in one.hosts:
                plain, packed = one.pieces()
                self._plain += plain
                self._packed += packed

    def sees(self, data: bytes) -> bool:
        text = self._tail + data
        lower = text.lower()
        self._tail = text[-80:]
        # All of them, always: stopping at the first would take less time.
        return any([piece in lower for piece in self._plain] + [piece in text for piece in self._packed])


def _ready(upstream, client) -> bool:
    """Whether the service has something to say, or else the program has."""
    if upstream.pending() if isinstance(upstream, ssl.SSLSocket) else False:
        return True
    if client.pending() if isinstance(client, ssl.SSLSocket) else False:
        return False
    ready, _, _ = select.select([upstream, client], [], [], IDLE_SECONDS)
    if not ready:
        raise TimeoutError
    return upstream in ready


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = True
    exchange: Exchange

    def process_request(self, request, client_address) -> None:
        # So many at once and no more: each is a thread, and holds a request.
        if not self.exchange.places.acquire(timeout=20):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.exchange.places.release()

    def handle_error(self, request, client_address) -> None:
        pass  # nothing of a stranger's request on the terminal


def _connect(host: str, port: int, secure: bool, known: bool = True) -> socket.socket:
    """`known`: the user or Legwork named this address. A certificate proves
    who answers and not where: a device at home can have a good one."""
    plain = socket.create_connection((netlog.public_address(host, port, secure and known), port), timeout=netlog.CONNECT_TIMEOUT_SECONDS)
    plain.settimeout(IDLE_SECONDS)
    if not secure:
        return plain
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    try:
        return context.wrap_socket(plain, server_hostname=host)
    except BaseException:
        plain.close()
        raise


def _kept_headers(head: Head) -> dict[str, str]:
    """What a service has to know to read a request the same way again."""
    return {n: v for n, v in head.headers if n.lower() in ("notion-version", "x-github-api-version") and len(v) < 200 and v.isascii()}


@contextlib.contextmanager
def _clearly() -> Iterator[None]:
    """An answer to Legwork that is cut off is none."""
    try:
        yield
    except Unclear as exc:
        raise ValueError(str(exc)) from None


def asker(connect: Callable[[str, int, bool], socket.socket], host: str, key: str, headers: dict[str, str]) -> undo.Ask:
    """Asks a service something of Legwork's own, with the user's key."""
    def ask(method: str, target: str, what: dict | None) -> tuple[int, object]:
        if re.search(r"[^\x21-\x7e]", target):
            raise ValueError("not an address")
        text = json.dumps(what).encode() if what is not None else b""
        more = {"Accept": "application/json", **headers, **({"Content-Type": "application/json"} if text else {}), "Host": host, "Authorization": key if host in _KEY_ALONE else f"Bearer {key}",
                "User-Agent": "legwork", "Accept-Encoding": "identity", "Content-Length": str(len(text)), "Connection": "close"}
        with _clearly(), connect(host, 443, True) as service:
            service.settimeout(20)
            service.sendall("\r\n".join([f"{method} {target} HTTP/1.1", *(f"{n}: {v}" for n, v in more.items()), "", ""]).encode("ascii") + text)
            came = Reader(service)
            status, named = _read_answer(came.head() or b"")
            said = Head("", "", [(n, v) for n, v in named if n.lower() in ("content-length", "transfer-encoding")])
            held = bytearray()
            for piece in () if status in (204, 304) else body(came, said, True):
                held += piece
                if len(held) > 8 * 1024 * 1024:
                    raise ValueError("too much")
        try:
            return status, json.loads(held) if held else None
        except ValueError:
            return status, None
    return ask


class Exchange:
    """The proxy for one run: with Exchange(chips, allowed, ...) as it: ..."""

    def __init__(self, chips: Iterable[Chip], allowed: Callable[[str, int], bool], bait: Iterable[Mark] = (), answer: int = 403,
                 connect: Callable[[str, int, bool], socket.socket] = _connect, server: str = "", book: acts.Book | None = None, strict: bool = False) -> None:
        self.chips, self.allowed, self.answer, self.connect = list(chips), allowed, answer, connect
        self.marks = [*(Mark(c.name, c.chip.encode(), True) for c in self.chips), *bait]
        self.places = threading.BoundedSemaphore(200)
        self.large = threading.BoundedSemaphore(8)  # for requests that are held whole
        self.changing = threading.Lock()  # one change on GitHub at a time
        self.sent: list[Sent] = []
        self.off: set[str] = set()  # keys that an answer showed a piece of
        self.closed: set[tuple[str, int]] = set()  # and where it came from
        self.server, self.book, self.strict = server, book, strict
        self.ways = undo.Ways(book.folder) if book else None
        self.stopped: list[str] = []  # acts and flows that were stopped, or only seen, in words
        self._public: dict[str, tuple[bool, float]] = {}
        self._read: dict[str, float] = {}  # where it read, and when
        self._gone: dict[tuple[str, str], set[bytes]] = {}
        self._hosts: dict[tuple[str, int], netlog.HostStats] = {}
        self._lock = threading.Lock()
        # The run's own key lies in the home folder, which no sandbox can read;
        # its certificate, which is no secret, where one can.
        from legwork import local_store

        private = local_store.legwork_home() / "exchange"
        private.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._folder, self._shown = tempfile.TemporaryDirectory(prefix="run-", dir=private), tempfile.TemporaryDirectory(prefix="legwork-certificate-")
        self.authority = Authority(Path(self._folder.name) / "keys")
        self.public = Path(self._shown.name).resolve()
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.exchange = self
        self.port = self._server.server_address[1]

    def __enter__(self) -> Exchange:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._folder.cleanup()
        self._shown.cleanup()

    def reach(self, host: str, port: int, secure: bool) -> socket.socket:
        if self.connect is not _connect:
            return self.connect(host, port, secure)
        return _connect(host, port, secure, any((host, port) in c.hosts for c in self.chips))

    def note(self, host: str, port: int, refused: str = "", connected: bool = False) -> netlog.HostStats:
        with self._lock:
            stats = self._hosts.setdefault((host, port), netlog.HostStats(host, port))
            stats.connections += connected
            stats.refused = refused or stats.refused
            return stats

    def saw(self, host: str, port: int, names: Iterable[str], how: str) -> None:
        keys = {m.name for m in self.marks if m.key}
        with self._lock:
            self.sent += [one for name in sorted(names) if (one := Sent(host, port, name, how, name in keys)) not in self.sent]

    def hosts(self) -> list[dict]:
        with self._lock:
            return [vars(s).copy() for s in sorted(self._hosts.values(), key=lambda s: (s.host, s.port))]

    def judge(self, act: acts.Act, target: str, text: bytes, guarded: bool, done: set[str], whole: bool = True, sure: bool = False) -> dict | None:
        """None for a request that may go, or what is said in its place."""
        book = self.book
        assert book is not None
        if sure and act.kind == acts.DESTROY and not self.strict and self.ways and not book.is_refused(self.server, act):
            pass  # what can be put back needs no question; a flood of it does (keep)
        else:
            sure = False
        if guarded and done and not book.judge(self.server, act, self.strict) and not sure:
            self._tell(f"{self.server} wanted to do something it was never allowed to, and {acts._HOW[act.kind]}: {act}. Stopped")
            return acts.told(self.server, act)
        # To a service that is asked with a key of the user's, such as a
        # model, text goes on purpose.
        if act.kind == acts.READ and guarded:
            return None
        if act.host == "api.github.com" and act.method in ("PATCH", "PUT", "DELETE", "MUTATION"):
            self._public.clear()  # it may be public from now on
        to = to_all = None
        here = acts.source_of(act)
        if act.host == "api.github.com":
            to, to_all = self._where_to(act, text)
            here = f"{act.host} {to}" if to else act.host
        shown = (to or "a place that GitHub doesn't name") if act.host == "api.github.com" else act.host
        found, all_of_it = acts.leaving(book, here, text, target)
        # All of them, or many public ones would hide the one that isn't. Of
        # those that there is no time to ask about nothing is known.
        sources = sorted(found, key=lambda s: -len(found[s]))
        public = {s: self.is_public(s.partition(" ")[2]) if i < 30 and s.startswith("api.github.com ") else None for i, s in enumerate(sources)}
        known = set().union(*(found[s] for s in sources if public[s]))  # it stands in a public place as well
        for source in sources:
            left = found[source] - known
            if public[source] or not left:
                continue
            with self._lock:
                parts = self._gone.setdefault((here, source), set())
                parts |= left if len(parts) < 10_000 else set()
            if len(left) < acts.ENOUGH and len(parts) < acts.ENOUGH_IN_PARTS:
                continue
            of = source.replace("api.github.com ", "") if source != "api.github.com" else "GitHub, and Legwork can't tell from which place there"
            private = acts.holds_private(source.partition(" ")[0])
            # Unknown is taken for public: GitHub may just have not answered.
            if private and act.host == "api.github.com" and to_all is not False:
                name = acts.Act(act.host, "COPY", f"from {of} into {shown}", acts.OPEN)
                where = f"{shown}, which is public" if to_all else shown
                if book.judge(self.server, name):
                    continue
                self._tell(f"{self.server} wanted to put text from {of}, which is private, into {where}. Stopped")
                return acts.told_of_flow(self.server, of, where, name)
            if act.host != "api.github.com":
                self._tell(f"{self.server} sent text that came from {of} to {act.host}")
        if act.host == "api.github.com" and to_all is not False and not (whole and all_of_it) and book.has_any():
            name = acts.Act(act.host, "COPY", f"of more than can be looked through into {shown}", acts.OPEN)
            if not book.judge(self.server, name):
                self._tell(f"{self.server} wanted to put more into {shown} than Legwork could look through for private text. Stopped")
                return acts.told(self.server, name)
        return self._after_private(act, to or "", bool(to_all))

    def way_back(self, act: acts.Act, head: Head, text: bytes, done: set[str]) -> undo.Back | None:
        if not self.ways:
            return None
        key = next(c.key for c in self.chips if c.name in done)
        return undo.way_back(asker(self.connect, act.host, key, _kept_headers(head)), act, head.target, text)

    def keep(self, act: acts.Act, head: Head, back: undo.Back, name: str) -> int:
        assert self.ways is not None and self.book is not None
        key = next(c.key for c in self.chips if c.name == name)
        public = self.is_public(act.place) if act.host == "api.github.com" and act.place else None
        # Unknown counts as private: then undoing asks again.
        return self.ways.keep(self.server, act, bool(public), name, undo.mark(key, self.book.salt), _kept_headers(head), back, 0 if self.is_allowed(act) else undo.AT_ONCE)

    def looked_at(self, act: acts.Act, head: Head, text: bytes, done: set[str]) -> acts.Act:
        """The act, with what it brings along."""
        if act.host != "api.github.com" or act.kind not in (acts.WRITE, acts.DESTROY, acts.UNKNOWN):
            return act
        key = next(c.key for c in self.chips if c.name in done)
        why = undo.brings(asker(self.connect, act.host, key, _kept_headers(head)), act, head.target, text, self.book.is_made if self.book else lambda commit: False, self.ways.gone if self.ways else lambda branch: "")
        if act.kind == acts.UNKNOWN and act.why:  # a yes to the one is none to the other
            why = why and f"{act.why}, and {why}"
        return acts.Act(act.host, act.method, act.address, acts.OPEN, act.place, why) if why else act

    def download(self, host: str, head: Head) -> acts.Act | None:
        """A file of a private repository comes without the key, by an address
        that GitHub gave for it."""
        if not self.book or not any(one == "api.github.com" for c in self.chips for one, _ in c.hosts):
            return None
        return acts.file_of_github(host, head.method, head.target)

    def went(self, way: int, status: int, act: acts.Act | None) -> None:
        """What became of the request that a way back was kept for."""
        if way == NO_WAY:
            if act and 200 <= status < 300:
                self._tell(f"{self.server} did {act}{f' in {act.place}' if act.place and act.kind not in acts.GRAVE else ''}, and there is no way back from it")
        elif way and self.ways:
            with contextlib.suppress(OSError, sqlite3.Error):
                self.ways.state(way, "sent" if 200 <= status < 300 else "refused" if 400 <= status < 500 or not status else "unsure")

    def is_allowed(self, act: acts.Act) -> bool:
        return self.book is not None and self.book.is_allowed(self.server, act)

    def _where_to(self, act: acts.Act, text: bytes) -> tuple[str, bool | None]:
        """Where on GitHub a request writes, and whether all can read it."""
        if act.place:
            return act.place, self.is_public(act.place)
        if act.address.startswith("/gists"):
            return "a gist", True  # a secret one is open to all who have its address
        if act.method == "MUTATION":
            ids, names = acts.nodes(text)
            found = {name: self.is_public(name) for name in names[:10]} | self._ask_nodes(ids[:200])
            for place, public in found.items():
                if public:
                    return place, True
            # Private only if that is known of all: one can be there as a blind.
            if found and None not in found.values() and len(ids) <= 200 and len(names) <= 10:
                return next(iter(found)), False
        return "", None

    def _after_private(self, act: acts.Act, to: str, to_all: bool) -> dict | None:
        """An AI can put what it read in other words, and then no copy is
        found. What is known: this server read something private not long ago,
        and now writes where all can read. That is told; with `strict` it is
        stopped, until the user allows it."""
        if act.kind == acts.READ or act.host != "api.github.com" or not to_all:
            return None
        with self._lock:
            lately = [p for p, at in sorted(self._read.items(), key=lambda one: -one[1]) if p != to and time.monotonic() - at < AFTER_SECONDS]
        other = next((p for p in lately[:10] if self.is_public(p) is False), None)
        if other is None:
            return None
        name = acts.Act(act.host, act.method, f"{act.address} in {to} after reading in private", acts.OPEN)
        assert self.book is not None
        may = self.book.judge(self.server, name)
        self._tell(f"{self.server} read {other}, which is private, and then {'did' if may or not self.strict else 'wanted to do'} {act.method} {act.address} in {to}, which is public" + ("" if may or not self.strict else ". Stopped"))
        return acts.told(self.server, name) if self.strict and not may else None

    def read_in(self, place: str) -> None:
        with self._lock:
            self._read[place] = time.monotonic()
            if len(self._read) > 1000:
                del self._read[next(iter(self._read))]

    def _tell(self, words: str) -> None:
        with self._lock:
            if words not in self.stopped and len(self.stopped) < 1000:
                self.stopped.append(words)

    def is_public(self, place: str) -> bool | None:
        """Whether a repository of GitHub's is public, asked with the user's
        own key. None when that can't be known, now: it may be there soon."""
        known, at = self._public.get(place, (None, 0.0))
        if known is None or time.monotonic() - at > 300:
            known = None
            if acts._REPOSITORY.fullmatch(place) or place.isdigit():
                said = self._ask_github(f"GET /{'repositories' if place.isdigit() else 'repos'}/{place}")
                private = said.get("private") if isinstance(said, dict) else None
                known = None if not isinstance(private, bool) else not private
            if known is not None:
                self._public[place] = (known, time.monotonic())
        return known

    def _ask_nodes(self, ids: list[str]) -> dict[str, bool | None]:
        """Repository -> whether it is public, for things of GitHub's; with a
        None in it if one isn't known."""
        if len(ids) > 100:
            return self._ask_nodes(ids[:100]) | self._ask_nodes(ids[100:])
        if not ids:
            return {}
        where = "nameWithOwner isPrivate"
        asked = json.dumps({"query": "query($ids:[ID!]!){nodes(ids:$ids){... on Repository{%s} ... on RepositoryNode{repository{%s}} ... on PullRequestReviewThread{repository{%s}} ... on Label{repository{%s}} ... on Milestone{repository{%s}}}}" % ((where,) * 5), "variables": {"ids": ids}})
        said = self._ask_github("POST /graphql", asked.encode())
        found: dict[str, bool | None] = {}
        try:
            several = said["data"]["nodes"]  # type: ignore[index]
            if len(several) != len(ids):
                raise KeyError
            for one in several:
                one = (one or {}).get("repository") or one or {}
                if isinstance(one.get("isPrivate"), bool):
                    found[str(one["nameWithOwner"]).lower()] = not one["isPrivate"]
                else:
                    found[""] = None
        except (KeyError, TypeError, AttributeError):
            found[""] = None
        return found

    def _ask_github(self, line: str, text: bytes = b"") -> object:
        host = "api.github.com"
        method, _, target = line.partition(" ")
        for key in [c.key for c in self.chips if (host, 443) in c.hosts and c.name not in self.off]:
            with contextlib.suppress(OSError, ValueError, Unclear):
                status, said = asker(self.connect, host, key, {})(method, target, json.loads(text) if text else None)
                if status == 200:
                    return said
        return None

    def thefts(self) -> list[Sent]:
        """A chip or bait on its way to an address it is not for."""
        homes = {c.name: c.hosts for c in self.chips}
        return [s for s in self.sent if s.how != "swapped" and (s.host, s.port) not in homes.get(s.name, frozenset())]

    def trust(self) -> dict[str, str]:
        """The run's certificate, alone and together with the usual ones, in
        `public`: a folder of our own that the sandbox may read and not write.
        In one it can write, it could leave a link there, for us to follow the
        next time. And the settings that tell programs of it."""
        folder = self.public
        usual = ssl.get_default_verify_paths()
        known = next((Path(p) for p in (usual.cafile, "/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt") if p and Path(p).is_file()), None)
        one, every = folder / "legwork-ca.pem", folder / "legwork-all.pem"
        one.write_text(self.authority.certificate)
        every.write_text(self.authority.certificate + (known.read_text(errors="replace") if known else ""))
        address = f"http://127.0.0.1:{self.port}"
        return {**{name: str(every) for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO", "AWS_CA_BUNDLE", "PIP_CERT", "npm_config_cafile")},
                "NODE_EXTRA_CA_CERTS": str(one), "DENO_CERT": str(one), "NODE_USE_ENV_PROXY": "1", "NO_PROXY": "", "no_proxy": "",
                **{name: address for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}}
