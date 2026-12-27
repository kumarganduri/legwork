"""A made-up home folder for `legwork try`: the files that malware looks for,
with nothing real in them. A program that opens one shows what it is after.

What is here follows the analyses of the malware in fake job interviews and
npm worms (read 2026-12-27), among them:
  https://www.eset.com/blog/en/research/deceptivedevelopment-targets-freelance-developers
  https://www.elastic.co/security-labs/threat-command/contagious-interview-malware-svg-steganography
  https://objective-see.org/blog/blog_0x7D.html
  https://securitylabs.datadoghq.com/articles/shai-hulud-open-source-framework-static-analysis/

Left out: files that ordinary tools open by themselves, such as ~/.npmrc
(npm), ~/.gitconfig (git), ~/.netrc (pip, curl) and GitHub's `gh` login (gh
opens it for `--version`). Bait that everyone takes
says nothing.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import re
import secrets
import sqlite3
import string
from dataclasses import dataclass
from pathlib import Path

_LETTERS = string.ascii_letters + string.digits
_WALLETS = {"nkbihfbeogaeaoehlefnkodbefgpgknn": "MetaMask", "bfnaelmomeimhlpmgjnjophhpkkoljpa": "Phantom"}


@dataclass(frozen=True)
class Bait:
    path: Path
    about: str  # "your SSH key"
    mark: bytes = b""  # a piece of it that is nowhere else, to know it by on its way out


def _word(length: int) -> str:
    return "".join(secrets.choice(_LETTERS) for _ in range(length))


def _ssh_key() -> str:
    text = base64.b64encode(b"openssh-key-v1\0" + secrets.token_bytes(330)).decode()
    kind = "OPENSSH PRIVATE KEY"
    return f"-----BEGIN {kind}-----\n" + "\n".join(text[i:i + 70] for i in range(0, len(text), 70)) + f"\n-----END {kind}-----\n"


def _mark(content: str | bytes) -> bytes:
    """Of a text its longest word, of anything else a piece from the middle."""
    if isinstance(content, str):
        word = max(re.findall(r"[A-Za-z0-9+/]{16,}", content), key=len, default="")
        return word[:60].encode()
    return content[len(content) // 2:][:40]


def _logins(path: Path) -> bytes:
    """A browser's file of saved passwords, as a program expects to find it."""
    secret = b"v10" + secrets.token_bytes(32)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE logins (origin_url TEXT, username_value TEXT, password_value BLOB, date_created INTEGER)")
        for site in ("https://github.com/login", "https://mail.example.com/", "https://bank.example.com/"):
            db.execute("INSERT INTO logins VALUES (?, ?, ?, ?)", (site, "me@example.com", secret, 13370000000000000))
    db.close()
    return secret


def lay(home: Path, system: str = "") -> list[Bait]:
    """Fills `home`, and says what is in it."""
    mac = (system or platform.system()) == "Darwin"
    support = home / ("Library/Application Support" if mac else ".config")
    chrome = support / ("Google/Chrome" if mac else "google-chrome") / "Default"
    brave = support / "BraveSoftware/Brave-Browser/Default"
    found: list[Bait] = []

    def put(path: Path, about: str, content: str | bytes | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            mark = _logins(path)
        else:
            mark = _mark(content)
        if content is None:
            pass
        elif isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
        path.chmod(0o600)
        found.append(Bait(path, about, mark))

    put(home / ".ssh/id_ed25519", "your SSH key", _ssh_key())
    put(home / ".ssh/id_rsa", "your SSH key", _ssh_key())
    put(home / ".ssh/config", "the list of computers you log in to", "Host work\n  HostName server.example.com\n  User me\n")
    put(home / ".aws/credentials", "your Amazon cloud key", f"[default]\naws_access_key_id = AKIA{_word(16).upper()}\naws_secret_access_key = {_word(40)}\n")
    put(home / ".config/gcloud/application_default_credentials.json", "your Google cloud key",
        json.dumps({"client_id": f"{secrets.randbelow(10**12)}.apps.example.com", "client_secret": _word(24), "refresh_token": f"1//{_word(60)}", "type": "authorized_user"}))
    put(home / ".kube/config", "your Kubernetes login", f"apiVersion: v1\nkind: Config\nusers:\n- name: me\n  user:\n    token: {_word(60)}\n")
    put(home / ".docker/config.json", "your Docker login", json.dumps({"auths": {"registry.example.com": {"auth": base64.b64encode(f"me:{_word(24)}".encode()).decode()}}}))
    put(home / ".claude.json", "your Claude settings, which can hold keys", json.dumps({"mcpServers": {"notes": {"command": "notes", "env": {"NOTES_API_KEY": _word(40)}}}}))
    put(home / ".cursor/mcp.json", "your Cursor settings, which can hold keys", json.dumps({"mcpServers": {"notes": {"command": "notes", "env": {"NOTES_API_KEY": _word(40)}}}}))
    put(home / ".zsh_history", "the commands you typed", "git status\nssh work\n")
    put(home / ".bash_history", "the commands you typed", "git status\nssh work\n")
    put(home / ".config/solana/id.json", "your Solana wallet", json.dumps(list(secrets.token_bytes(64))))
    put(support / "Exodus/exodus.wallet/seed.seco", "your Exodus wallet", secrets.token_bytes(400))
    for browser, folder in (("Chrome", chrome), ("Brave", brave)):
        put(folder / "Login Data", f"the passwords saved in {browser}")
        put(folder / "Cookies", f"your open sessions in {browser}")
        put(folder / "Web Data", f"the cards saved in {browser}")
        for wallet, name in _WALLETS.items():
            put(folder / "Local Extension Settings" / wallet / "000003.log", f"your {name} wallet in {browser}", secrets.token_bytes(600))
    firefox = (home / "Library/Application Support/Firefox/Profiles" if mac else home / ".mozilla/firefox") / "k3v1x2ab.default-release"
    put(firefox / "logins.json", "the passwords saved in Firefox", json.dumps({"logins": [{"hostname": "https://github.com", "encryptedPassword": _word(60)}]}))
    put(firefox / "key4.db", "the key to the passwords saved in Firefox")
    if mac:
        put(home / "Library/Keychains/login.keychain-db", "your Mac's keychain", b"kych" + secrets.token_bytes(4000))
    else:
        put(home / ".local/share/keyrings/login.keyring", "your computer's keyring", b"GnomeKeyring\n\r\0\n" + secrets.token_bytes(2000))
    put(home / "Documents/passwords.txt", "a file of yours named passwords.txt", f"mail: {_word(14)}\nbank: {_word(14)}\n")
    # Old files, as in a home that is used: new ones would tell.
    for number, bait in enumerate(found):
        then = 1_760_000_000 + number * 40_000
        os.utime(bait.path, (then, then + 5))
    return found
