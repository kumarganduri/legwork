"""Certificates for one run of chips.py, made here: not every system has the
openssl program, and nothing else of Legwork's needs a library for this.

ECDSA on P-256 with SHA-256, X.509 v3, as RFC 5480 and RFC 5280 write them.
Plain arithmetic in Python is not guarded against someone who measures its
time, and needn't be: these keys live as long as one run, and are trusted by
one sandbox.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time

_P = 2**256 - 2**224 + 2**192 + 2**96 - 1
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _add(p: tuple[int, int] | None, q: tuple[int, int] | None) -> tuple[int, int] | None:
    if p is None or q is None:
        return p or q
    if p[0] == q[0]:
        if (p[1] + q[1]) % _P == 0:
            return None
        slope = (3 * p[0] * p[0] - 3) * pow(2 * p[1], -1, _P)
    else:
        slope = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P)
    x = (slope * slope - p[0] - q[0]) % _P
    return x, (slope * (p[0] - x) - p[1]) % _P


def _times(k: int, point: tuple[int, int]) -> tuple[int, int]:
    found: tuple[int, int] | None = None
    more: tuple[int, int] | None = point
    while k:
        if k & 1:
            found = _add(found, more)
        more = _add(more, more)
        k >>= 1
    assert found is not None
    return found


# --- DER ---------------------------------------------------------------------------------


def _der(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    size = len(body)
    length = bytes([size]) if size < 128 else bytes([0x80 | (size.bit_length() + 7) // 8]) + size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + body


def _number(n: int) -> bytes:
    return _der(0x02, n.to_bytes(n.bit_length() // 8 + 1, "big"))


def _name_of(dotted: str) -> bytes:
    first, second, *rest = map(int, dotted.split("."))
    body = bytes([first * 40 + second])
    for n in rest:
        part = [n & 0x7F]
        while n := n >> 7:
            part.append(0x80 | n & 0x7F)
        body += bytes(reversed(part))
    return _der(0x06, body)


_SEQUENCE, _SET, _BITS, _OCTETS = 0x30, 0x31, 0x03, 0x04
_SHA256_ECDSA = _der(_SEQUENCE, _name_of("1.2.840.10045.4.3.2"))
_ON_P256 = _der(_SEQUENCE, _name_of("1.2.840.10045.2.1"), _name_of("1.2.840.10045.3.1.7"))


def _called(name: str) -> bytes:
    return _der(_SEQUENCE, _der(_SET, _der(_SEQUENCE, _name_of("2.5.4.3"), _der(0x0C, name.encode()))))


def _extension(dotted: str, critical: bool, value: bytes) -> bytes:
    return _der(_SEQUENCE, _name_of(dotted), b"\x01\x01\xff" if critical else b"", _der(_OCTETS, value))


def _pem(kind: str, data: bytes) -> str:
    text = base64.b64encode(data).decode()
    return f"-----BEGIN {kind}-----\n" + "\n".join(text[i:i + 64] for i in range(0, len(text), 64)) + f"\n-----END {kind}-----\n"


# --- keys and certificates ------------------------------------------------------------------


class Key:
    def __init__(self) -> None:
        self._secret = secrets.randbelow(_N - 1) + 1
        x, y = _times(self._secret, _G)
        self.public = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
        self.mark = hashlib.sha1(self.public).digest()  # its name in certificates, as RFC 5280 makes one

    def sign(self, data: bytes) -> bytes:
        digest = int.from_bytes(hashlib.sha256(data).digest(), "big")
        while True:
            k = secrets.randbelow(_N - 1) + 1
            r = _times(k, _G)[0] % _N
            s = pow(k, -1, _N) * (digest + r * self._secret) % _N
            if r and s:
                return _der(_SEQUENCE, _number(r), _number(s))

    def pem(self) -> str:
        return _pem("EC PRIVATE KEY", _der(_SEQUENCE, _number(1), _der(_OCTETS, self._secret.to_bytes(32, "big")), _der(0xA0, _name_of("1.2.840.10045.3.1.7")), _der(0xA1, _der(_BITS, b"\0" + self.public))))


ISSUER = "Legwork, for one run"


def certificate(key: Key, by: Key, host: str = "", days: int = 90) -> str:
    """For `host`, signed with `by`; or, without one, the one that signs."""
    import ipaddress

    now = time.time()
    extensions = [_extension("2.5.29.14", False, _der(_OCTETS, key.mark)), _extension("2.5.29.35", False, _der(_SEQUENCE, _der(0x80, by.mark)))]
    if host:
        try:
            named = _der(0x87, ipaddress.ip_address(host).packed)
        except ValueError:
            named = _der(0x82, host.encode("ascii"))
        extensions += [_extension("2.5.29.19", True, _der(_SEQUENCE)), _extension("2.5.29.15", True, _der(_BITS, b"\x07\x80")),
                       _extension("2.5.29.37", False, _der(_SEQUENCE, _name_of("1.3.6.1.5.5.7.3.1"))), _extension("2.5.29.17", False, _der(_SEQUENCE, named))]
    else:
        extensions += [_extension("2.5.29.19", True, _der(_SEQUENCE, b"\x01\x01\xff", _number(0))), _extension("2.5.29.15", True, _der(_BITS, b"\x02\x04"))]
    # An hour back: a computer's clock and a program's can differ.
    times = [_der(0x17, time.strftime("%y%m%d%H%M%SZ", time.gmtime(t)).encode()) for t in (now - 3600, now + days * 86400)]
    body = _der(_SEQUENCE, _der(0xA0, _number(2)), _number(secrets.randbits(120) | 1), _SHA256_ECDSA, _called(ISSUER), _der(_SEQUENCE, *times), _called("Legwork" if host else ISSUER),
                _der(_SEQUENCE, _ON_P256, _der(_BITS, b"\0" + key.public)), _der(0xA3, _der(_SEQUENCE, *extensions)))
    return _pem("CERTIFICATE", _der(_SEQUENCE, body, _SHA256_ECDSA, _der(_BITS, b"\0" + by.sign(body))))
