"""Two-phase sandboxed execution: dependency install (network open) then
entrypoint invocation (network closed), both with filesystem writes AND
reads confined to the sandbox's own working directory (reads outside the
user's home directory are still allowed — needed for Python/pip/system
libraries — but nothing under $HOME beyond the workdir itself).

Design doc: docs/designs/legwork-jit-ai-runtime.md, T5 and "Decided"
section (prompt-injection defense, two-phase network policy).

## vndee/llm-sandbox evaluation (2026-09-22)

T5 asked to evaluate `vndee/llm-sandbox` against the phase-based
network-cutoff requirement before building custom orchestration. Findings:

- Its only backends are Docker, Kubernetes, Podman, and Micromamba
  (`llm_sandbox.SandboxBackend`) — every one needs an external runtime
  installed and running. **None of the four were available on the
  evaluation machine** (no Docker, no Podman, no Kubernetes, no
  Micromamba) — confirmed by trying each, not assumed.
- Its `SessionConfig` has no first-class network-policy field; per-phase
  network control would go through `runtime_configs` (raw pass-through to
  the underlying Docker/Podman/K8s client's own options), which still
  requires one of those runtimes to exist.
- Verdict: not usable for T5 in this environment. Not a mark against the
  library — it's designed for exactly the container runtimes it lists —
  just a real evaluation result, not an assumption.

Built instead: macOS's native `sandbox-exec` (Seatbelt), which the CEO
review's validation spike already proved implements this exact two-phase
network policy correctly (verified in that spike: writes confined, network
allowed only in the install profile). This module hardens that spike
profile for real use — the spike's profile allowed unrestricted reads
everywhere, which is a real exfiltration risk specifically during the
network-open install phase (env vars, SSH keys, cloud credentials all live
under $HOME) — fixed here: reads outside $HOME are allowed (needed for
Python/pip/system libraries), reads under $HOME are confined to the
sandbox workdir only, in both phases.

**Linux (added 2026-09-26):** the same policy through bubblewrap
(`_bwrap_args`): the system read-only, home directories and /tmp, /run
replaced with empty private tmpfs (stand-in homes then read-only), only
the workdir writable, and a shared network namespace only while
installing, with just the DNS folders put back. Ubuntu 24.04+ needs an
AppArmor profile that allows user namespaces for bwrap alone
(`BWRAP_APPARMOR_PROFILE`; the error message prints the commands). Other
platforms raise `SandboxUnavailableError` rather than silently running
unsandboxed.

**Local sockets (fixed 2026-09-26):** the macOS install profile used to
allow `network*`, which includes connecting to any Unix socket on the
machine — the SSH agent, Docker, password-manager agents. It now allows IP
traffic, the DNS socket and sockets inside the workdir only. On Linux,
path sockets live in the hidden directories, and abstract sockets (which
belong to the network namespace install shares with the host) are covered
by a seccomp filter that refuses AF_UNIX sockets during install
(`no_unix_sockets_filter`, x86-64 and ARM64). The macOS profile also
allows only the system services builds were measured to need
(`_MACH_SERVICES`).

**Also disclosed:** both backends give real filesystem and network
confinement (which is what the two named threats — install-time
exfiltration, and the phase-2 cutoff — actually need), but not full
container-grade isolation (no separate PID namespace, no cgroup resource
limits, a runaway process can still consume host CPU/memory up to the
timeout). Approach B's move to real container orchestration is still the
eventual, more complete answer; this is what's actually available and
verifiable on this machine today.

## Environment isolation (found integrating T6, fixed here — 2026-09-22)

The filesystem/network sandboxing above says nothing about environment
*variables*. `subprocess.run()` with no `env=` override inherits the
**full parent process environment** — including secrets like
`LEGWORK_LLM_API_KEY` (llm_client.py). During the install phase, network is
open: a malicious install script wouldn't even need file access to
exfiltrate that key, `os.environ` is enough on its own. `install()` and
`invoke()` now build a minimal environment (PATH + a workdir-scoped HOME)
rather than inheriting anything, with an `extra_env` parameter for the one
thing callers actually need to add (e.g. prepending a fresh venv's `bin/`
to PATH so `pip`/`python` resolve there, not to Legwork's own environment).
"""

from __future__ import annotations

import contextlib
import functools
import os
import platform
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from legwork import denials

# AI repos often pull PyTorch: 5.3 GB on Linux (CUDA build). That took 66s
# on a GitHub runner's network and would take minutes on a home connection
# (measured 2026-09-26), so installs get 15 minutes.
INSTALL_TIMEOUT_SECONDS = 900
# A self-test that loads an AI model offline (docling, rembg) takes over a
# minute on first load (2026-10-01), so self-tests get 3 minutes.
INVOKE_TIMEOUT_SECONDS = 180

# Deliberately narrow — no inherited secrets. /opt/homebrew is included
# since that's where Homebrew-installed tools (including sandbox-exec's own
# dependencies on some setups) live on Apple Silicon Macs.
MINIMAL_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/opt/homebrew/sbin"

# Toolchains a README's install steps commonly need. Checked on
# MINIMAL_PATH, the only PATH the sandbox sees — so ~/.cargo/bin, ~/go/bin
# and the like don't count even when installed.
_TOOLCHAINS = ("node", "npm", "npx", "bun", "deno", "go", "cargo", "java", "ruby", "gem", "make", "cc", "git", "curl")


def available_toolchains() -> dict[str, bool]:
    return {name: shutil.which(name, path=MINIMAL_PATH) is not None for name in _TOOLCHAINS}


class SandboxUnavailableError(Exception):
    """No working sandbox backend on this platform. Never fall back to
    running unsandboxed — that would silently discard the security
    guarantees this module exists to provide."""


class DependencyInstallError(Exception):
    """The install-phase command exited non-zero."""


class InstallTimeoutExceeded(Exception):
    """The install-phase command exceeded INSTALL_TIMEOUT_SECONDS."""


class WrapperRuntimeError(Exception):
    """The invoke-phase command exited non-zero."""


class TimeoutExceeded(Exception):
    """The invoke-phase command exceeded INVOKE_TIMEOUT_SECONDS."""


@dataclass(frozen=True)
class ExecutionResult:
    command: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    # Hosts an install reached through Legwork's recording proxy (issue #5).
    contacted: tuple[dict, ...] = ()


_BWRAP_INSTALL_HINT = (
    "Install bubblewrap: `sudo apt install bubblewrap` (Debian/Ubuntu), "
    "`sudo dnf install bubblewrap` (Fedora), `sudo pacman -S bubblewrap` (Arch)."
)


# Ubuntu 24.04+ blocks unprivileged user namespaces through AppArmor unless
# a program's profile allows them. This lets bwrap alone create sandboxes,
# the same way Ubuntu handles Chrome and Flatpak, instead of switching the
# restriction off for the whole system. CI applies exactly these commands.
BWRAP_APPARMOR_PROFILE = """abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
"""
_APPARMOR_FIX = (
    "Ubuntu 24.04+ restricts user namespaces with AppArmor; allow them for bwrap only:\n"
    "  sudo tee /etc/apparmor.d/bwrap <<'EOF'\n" + BWRAP_APPARMOR_PROFILE + "EOF\n"
    "  sudo apparmor_parser -r /etc/apparmor.d/bwrap\n"
)


def _apparmor_restricts_userns() -> bool:
    try:
        return Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns").read_text().strip() == "1"
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def _bwrap_probe_error() -> str | None:
    """Why bwrap can't make a sandbox on this machine, or None if it can.
    Checked once: installed isn't enough when unprivileged user namespaces
    are turned off (e.g. Ubuntu 24.04's AppArmor restriction)."""
    try:
        result = subprocess.run(
            ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return None if result.returncode == 0 else (result.stderr.strip() or f"exit {result.returncode}")


def _check_backend_available() -> None:
    system = platform.system()
    if system == "Darwin":
        if shutil.which("sandbox-exec") is None:
            raise SandboxUnavailableError(
                "sandbox-exec not found on PATH — expected to be present on macOS "
                "by default. Refusing to run unsandboxed."
            )
        return
    if system == "Linux":
        if shutil.which("bwrap") is None:
            raise SandboxUnavailableError(
                f"Legwork's Linux sandbox needs bubblewrap, which isn't installed. {_BWRAP_INSTALL_HINT} "
                "Refusing to run unsandboxed."
            )
        error = _bwrap_probe_error()
        if error:
            raise SandboxUnavailableError(
                f"bubblewrap is installed but can't create a sandbox here ({error}). "
                + (_APPARMOR_FIX if _apparmor_restricts_userns() else "Unprivileged user namespaces are probably disabled. ")
                + "Refusing to run unsandboxed."
            )
        return
    raise SandboxUnavailableError(
        f"No sandbox backend for platform {system!r}: Legwork supports macOS (sandbox-exec) and "
        "Linux (bubblewrap). Refusing to run unsandboxed."
    )


def available() -> bool:
    """Whether this machine can run Legwork's sandbox at all."""
    try:
        _check_backend_available()
    except SandboxUnavailableError:
        return False
    return True


_PRIVATE_DIRS = ("/tmp", "/var/tmp", "/run", "/var/run")  # empty inside the Linux sandbox (_bwrap_args)


def _hidden_dirs() -> list[Path]:
    """Home directories to replace with an empty tmpfs, parents first."""
    home = Path.home().resolve()
    candidates = {Path("/home"), Path("/root"), home}
    keep = [p for p in candidates if p != Path("/") and p.is_dir()]
    return sorted(keep, key=lambda p: len(p.parts))


def _bwrap_args(
    workdir: Path,
    allow_network: bool,
    extra_writable: tuple[Path, ...] = (),
    read_only: tuple[Path, ...] = (),
    die_with_parent: bool = True,
) -> list[str]:
    """The Linux equivalent of _generate_profile: everything read-only, home
    directories and every place local sockets live (/tmp, /run) replaced by
    empty private tmpfs, only the workdir writable, and no network unless
    `allow_network`. Local sockets — SSH agent, Docker, dbus — sit in
    exactly those hidden places, so they're unreachable in both phases."""
    real_workdir = str(workdir.resolve())
    args = [
        _launcher("bwrap"),
        "--unshare-all",
        *(["--die-with-parent"] if die_with_parent else []),
        "--new-session",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--tmpfs", "/var/tmp",
        "--tmpfs", "/run",
    ]
    if os.path.isdir("/var/run") and not os.path.islink("/var/run"):
        args += ["--tmpfs", "/var/run"]
    if allow_network:
        args.append("--share-net")
        # /etc/resolv.conf usually points into /run; put back only DNS.
        for dns_dir in ("/run/systemd/resolve", "/run/NetworkManager", "/run/resolvconf"):
            args += ["--ro-bind-try", dns_dir, dns_dir]
    hidden = [str(d) for d in _hidden_dirs()]
    for d in hidden:
        args += ["--tmpfs", d]
    args += ["--bind", real_workdir, real_workdir]
    for d in read_only:  # `legwork serve --allow-read`
        args += ["--ro-bind", str(Path(d).resolve()), str(Path(d).resolve())]
    # After the read-only ones: the later mount wins, and a folder granted for
    # reading and for changing must end up changeable, as it does on macOS.
    for d in extra_writable:
        args += ["--bind", str(Path(d).resolve()), str(Path(d).resolve())]
    interpreter = interpreter_home()
    if interpreter is not None:
        args += ["--ro-bind", str(interpreter), str(interpreter)]
    # Then make the stand-in homes read-only, so writing there fails as it
    # does on macOS instead of quietly landing in a throwaway tmpfs. The
    # workdir is its own mount and stays writable.
    for d in reversed(hidden):
        args += ["--remount-ro", d]
    args += ["--chdir", real_workdir]
    return args


# --- Linux: no Unix sockets while installing ----------------------------------
#
# During install the sandbox shares the host's network namespace (it needs
# the internet), and abstract Unix sockets belong to the network namespace,
# not the filesystem — so hiding /tmp and /run doesn't hide them. Services
# such as an X11 display listen on them. This seccomp filter makes
# socket(AF_UNIX, ...) fail for install commands; internet sockets and
# socketpair() (what pipes between processes use) still work. Syscalls from
# a non-native ABI (32-bit, x32) are refused outright, since their socket
# calls can't be inspected. Added 2026-09-27.

_BPF_LD_W_ABS, _BPF_JEQ_K, _BPF_JGE_K, _BPF_RET_K = 0x20, 0x15, 0x35, 0x06
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_RET_ERRNO = 0x00050000
_EAFNOSUPPORT, _ENOSYS = 97, 38
_IO_URING_FIRST, _IO_URING_LAST = 425, 427  # io_uring_setup, _enter, _register
_AF_UNIX = 1
# machine -> (AUDIT_ARCH value, socket syscall number)
_SECCOMP_ARCHES = {
    "x86_64": (0xC000003E, 41),
    "amd64": (0xC000003E, 41),
    "aarch64": (0xC00000B7, 198),
    "arm64": (0xC00000B7, 198),
}


def _bpf(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k)


def no_unix_sockets_filter(machine: str | None = None) -> bytes | None:
    """The seccomp program (for bwrap --seccomp), or None on an architecture
    this doesn't cover."""
    arch = _SECCOMP_ARCHES.get((machine or platform.machine()).lower())
    if arch is None:
        return None
    audit_arch, socket_nr = arch
    deny = _SECCOMP_RET_ERRNO | _EAFNOSUPPORT
    # io_uring can open sockets without calling socket(), so the AF_UNIX check
    # never sees them (pre-launch review, 2026-10-03). Its three calls
    # (io_uring_setup/enter/register, 425-427 on x86-64 and ARM64 alike) get
    # ENOSYS, what older kernels say, and programs fall back to ordinary I/O.
    return b"".join(
        [
            _bpf(_BPF_LD_W_ABS, 0, 0, 4),  # 0: A = arch
            _bpf(_BPF_JEQ_K, 1, 0, audit_arch),  # 1: native -> 3
            _bpf(_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | _ENOSYS),  # 2: other ABIs refused
            _bpf(_BPF_LD_W_ABS, 0, 0, 0),  # 3: A = syscall number
            _bpf(_BPF_JGE_K, 5, 0, 0x40000000),  # 4: x32 calls -> 10
            _bpf(_BPF_JGE_K, 0, 1, _IO_URING_FIRST),  # 5: >= 425 ? 6 : 7
            _bpf(_BPF_JGE_K, 0, 4, _IO_URING_LAST + 1),  # 6: >= 428 ? 7 : 11 (io_uring)
            _bpf(_BPF_JEQ_K, 0, 4, socket_nr),  # 7: socket() ? 8 : 12
            _bpf(_BPF_LD_W_ABS, 0, 0, 16),  # 8: A = domain (args[0], low word)
            _bpf(_BPF_JEQ_K, 0, 2, _AF_UNIX),  # 9: AF_UNIX ? 10 : 12
            _bpf(_BPF_RET_K, 0, 0, deny),  # 10: refused
            _bpf(_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | _ENOSYS),  # 11: io_uring: "not on this kernel"
            _bpf(_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW),  # 12: allowed
        ]
    )


@functools.lru_cache(maxsize=None)
def _launcher(name: str) -> str:
    """The sandbox launcher's absolute path, found with Legwork's own PATH.
    Launched by bare name, it was looked up in the child's PATH, which puts
    the tool's writable folders first: install code could plant a fake
    sandbox-exec in .venv/bin and the next step ran it unsandboxed
    (pre-launch review, 2026-10-03)."""
    found = shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin") or shutil.which(name)
    # Not found: an absolute path anyway, so it fails to start rather than
    # being searched for in the child's PATH. Real runs check availability first.
    return os.path.realpath(found) if found else f"/usr/bin/{name}"


def _refuse_link(workdir: Path) -> None:
    """A work folder is made by Legwork as a folder. A link in its place was
    put there by something else, and following it would open whatever it
    points to. The profile stops a tool from leaving one; this catches one
    left before that rule existed."""
    if workdir.is_symlink():
        raise SandboxUnavailableError(
            f"{workdir} is a link and not the folder Legwork made, so a tool may have replaced it. Refusing to run. "
            "Remove the link, and don't use the tool it belongs to again until you know where the link came from."
        )


def _sandboxed_argv(
    command: list[str],
    workdir: Path,
    allow_network: bool,
    profile: MacProfile | None,
    extra_writable: tuple[Path, ...] = (),
    seccomp_fd: int | None = None,
    read_only: tuple[Path, ...] = (),
    die_with_parent: bool = True,
) -> list[str]:
    if platform.system() == "Darwin":
        # Inline (-p) with every path passed as a parameter (-D): no path is
        # ever part of the profile text, and there's no profile file for
        # sandboxed code to rewrite before the next launch (pre-launch QA,
        # 2026-10-02).
        params = [arg for name, value in profile.params.items() for arg in ("-D", f"{name}={value}")]
        return [_launcher("sandbox-exec"), "-p", profile.text, *params, *command]
    seccomp = ["--seccomp", str(seccomp_fd)] if seccomp_fd is not None else []
    return [*_bwrap_args(workdir, allow_network, extra_writable, read_only, die_with_parent), *seccomp, "--", *command]


_MACH_SERVICES = (
    "com.apple.system.opendirectoryd.libinfo",
    "com.apple.system.opendirectoryd.membership",
    "com.apple.system.notification_center",
    "com.apple.system.logger",
    "com.apple.logd",
    "com.apple.diagnosticd",
    "com.apple.SystemConfiguration.configd",
    "com.apple.SystemConfiguration.DNSConfiguration",
    "com.apple.dnssd.service",
    "com.apple.trustd",
    "com.apple.trustd.agent",
    "com.apple.cfprefsd.daemon",
    "com.apple.cfprefsd.agent",
)


class SandboxGrantError(Exception):
    """A requested --allow-read folder isn't safe or doesn't exist."""


# Never grantable, even on request: where credentials and private data live.
# Relative to $HOME. A grant equal to, inside, or CONTAINING any of these is
# refused: granting ~/Library used to expose Keychains, Mail and Messages
# beneath it (pre-launch QA, 2026-10-02).
_SECRET_DIRS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".config", ".azure", ".password-store",
    ".netrc", ".legwork", ".legwork.env", ".git-credentials", ".npmrc", ".pypirc", ".gitconfig",
    ".zsh_history", ".bash_history", ".python_history", ".psql_history", ".mysql_history",
    # Shell startup files often export keys; AI clients' configs hold tokens
    # (fresh QA, 2026-10-03).
    ".zshrc", ".zshenv", ".zprofile", ".bashrc", ".bash_profile", ".profile", ".envrc",
    ".claude.json", ".claude", ".codex", ".cursor", ".gemini", ".continue",
    # Linux keyrings and browser profiles, and more tools' credential files
    # (fresh QA, 2026-10-03).
    ".local/share/keyrings", ".mozilla", ".thunderbird", ".pki", ".var/app", "snap",
    ".pgpass", ".vault-token", ".terraform.d", ".cargo/credentials", ".cargo/credentials.toml",
    ".gem/credentials", ".m2/settings.xml", ".gradle/gradle.properties", ".dbt", ".databrickscfg",
    "Library/Keychains", "Library/Cookies", "Library/Application Support", "Library/Messages",
    "Library/Mail", "Library/Safari", "Library/Containers", "Library/Group Containers",
)


# Not writable even on request: a file left here is started by the system, the
# shell or another program later, outside the sandbox.
_STARTUP_DIRS = ("Library", ".local", "bin", ".cargo", ".vscode", ".oh-my-zsh", ".nvm", "go/bin", "Applications")


def check_write_grants(paths: list[str] | tuple[str, ...]) -> tuple[Path, ...]:
    """Validate `legwork run --allow-write` folders: everything
    check_read_grants refuses, files, places programs start from, and
    anything outside your home folder and external drives."""
    home = Path.home().resolve()
    granted = check_read_grants(paths, "--allow-write")
    for raw, path in zip(paths, granted):
        if not path.is_dir():
            raise SandboxGrantError(f"--allow-write {raw}: name a folder")
        for startup in _STARTUP_DIRS:
            if _within(path, home / startup) or _within(home / startup, path):
                raise SandboxGrantError(f"--allow-write {raw}: programs start from ~/{startup}; refusing.")
        if not _within(path, home) and not _within(path, Path("/Volumes")) and not _within(path, Path("/mnt")) and not _within(path, Path("/media")):
            raise SandboxGrantError(f"--allow-write {raw}: only folders in your home folder or on another drive can be written to.")
    return granted


def check_read_grants(paths: list[str] | tuple[str, ...], flag: str = "--allow-read") -> tuple[Path, ...]:
    """Validate `legwork serve --allow-read` folders: they must exist, and
    can't be /, your home folder or anything above it, a place secrets live
    (~/.ssh, ~/.aws, ~/.config, keychains, ~/.legwork.env...), or a folder
    that contains one (~/Library). Returns resolved paths."""
    home = Path.home().resolve()
    granted = []
    for raw in paths:
        # An empty path resolved to the current folder, so a cleared setting
        # (`--allow-read ""` from a plugin's config) granted whatever folder
        # the client started in (found 2026-11-01).
        if not raw.strip():
            raise SandboxGrantError(f"{flag} was given an empty path. Name the folder, e.g. ~/Downloads.")
        path = _without_data_volume(Path(raw).expanduser().resolve())
        # Refusals come before the existence check: a secret folder is refused
        # as such whether or not it exists here.
        if path == Path("/") or _within(home, path):
            raise SandboxGrantError(
                f"{flag} {raw}: that's your whole home folder (or above it). "
                "Grant the specific folder the tool needs, e.g. ~/Downloads."
            )
        for secret in _SECRET_DIRS:
            if _within(path, home / secret):
                raise SandboxGrantError(f"{flag} {raw}: ~/{secret} holds credentials or private data; refusing.")
            if _within(home / secret, path):
                raise SandboxGrantError(
                    f"{flag} {raw}: that folder contains ~/{secret}, which holds credentials or "
                    "private data. Grant the specific subfolder the tool needs instead."
                )
        if not path.exists():
            raise SandboxGrantError(f"{flag} {raw}: no such file or folder")
        granted.append(path)
    return tuple(granted)


def _without_data_volume(path: Path) -> Path:
    """macOS also reaches your files through the data volume:
    /System/Volumes/Data/Users/you is /Users/you, so the checks compare the
    short form (fresh QA, 2026-10-03)."""
    data = Path("/System/Volumes/Data")
    if platform.system() == "Darwin" and _within(path, data) and path != data:
        return Path("/", *path.parts[len(data.parts):])
    return path


def _within(path: Path, root: Path) -> bool:
    """`path` is `root` or inside it, ignoring letter case. macOS's default
    filesystem does: ~/.SSH is ~/.ssh, and /USERS/me is your home, so an
    exact comparison let both through (pre-launch QA, 2026-10-02). On a
    case-sensitive filesystem this only refuses a few more look-alikes."""
    # NFC first: macOS stores names decomposed (NFD), so an accented home
    # folder could otherwise be spelled two ways (pre-launch review, 2026-10-03).
    path_parts = [unicodedata.normalize("NFC", p).casefold() for p in path.parts]
    root_parts = [unicodedata.normalize("NFC", p).casefold() for p in root.parts]
    return path_parts[: len(root_parts)] == root_parts


def interpreter_home() -> Path | None:
    """The Python installation running Legwork, when it lives under $HOME
    (uv's managed Pythons, pyenv). Builds may create their venv from it, so
    the sandbox gets read-only access to exactly this folder — it holds an
    interpreter and its standard library, nothing personal. Without it, a
    Mac with only uv's Python (no Homebrew) couldn't build at all (found in
    pre-launch testing, 2026-09-26)."""
    base = Path(sys.base_prefix).resolve()
    home = Path.home().resolve()
    if base.is_relative_to(home) and base != home and (base / "bin").is_dir():
        return base
    return None


def python_in_sandbox() -> str | None:
    """A Python that exists inside the Linux sandbox, to run the seccomp
    loader for a served command that isn't Python: the system's, else the one
    running Legwork. None when the sandbox would see neither, and then the
    command starts without a record. The real path is returned: a python3 on
    the PATH can be a link into $HOME, which the sandbox hides, and a server
    started through that would not start at all."""
    interpreter = interpreter_home()
    hidden = [*_hidden_dirs(), *(Path(d).resolve() for d in _PRIVATE_DIRS)]
    for found in (shutil.which("python3", path=MINIMAL_PATH), getattr(sys, "_base_executable", None)):
        if not found:
            continue
        real = Path(found).resolve()
        visible = not any(real.is_relative_to(d) for d in hidden) or (interpreter is not None and real.is_relative_to(interpreter))
        if visible and os.access(real, os.X_OK):
            return str(real)
    return None


def _ancestors_under_home(path: Path, home: Path) -> list[Path]:
    if not path.is_relative_to(home):
        return []
    return [a for a in [path, *path.parents] if a.is_relative_to(home)]


@dataclass(frozen=True)
class MacProfile:
    """A sandbox-exec profile and the paths it refers to. Paths go in
    `params` and reach sandbox-exec as -D NAME=value, read in the profile as
    (param "NAME"); they're never pasted into `text`. Pasted in, a granted
    path containing a quote and parentheses could rewrite the rules and
    switch the sandbox off (pre-launch QA, 2026-10-02)."""

    text: str
    params: dict[str, str]


# The name under which Chromium's processes find the first of them, with its
# process number. Nothing else is opened for a browser: it also asks for the
# clipboard, the keychain, the Dock and the window system, and the one without
# a window does without them (browsers.py).
_CHROMIUM = r'(allow mach-register mach-lookup (global-name-regex #"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$"))'


def _generate_profile(
    workdir: Path,
    allow_network: bool,
    extra_writable: tuple[Path, ...] = (),
    read_only: tuple[Path, ...] = (),
    local_network: bool = False,
    proxy_port: int | None = None,
    proxy_only: bool = False,
    mark: str | None = None,
    browser: bool = False,
) -> MacProfile:
    """`mark` is written by the kernel on the line of everything this sandbox
    refuses by default, so that denials.py can tell whose line it is.
    `browser`: it starts Chromium, whose processes find each other by a name."""
    real_workdir = str(workdir.resolve())
    home = str(Path.home().resolve())
    params = {"HOME_DIR": home, "WORKDIR": real_workdir}

    def param(prefix: str, path: Path | str) -> str:
        name = f"{prefix}_{sum(1 for k in params if k.startswith(prefix + '_'))}"
        params[name] = str(path)
        return f'(param "{name}")'

    lines = [
        "(version 1)",
        f'(deny default (with message "{mark}"))' if mark and denials.is_mark(mark) else "(deny default)",
        "(allow process-fork)",
        "(allow process-exec)",
        "(allow sysctl-read)",
        # Not the other programs of the user. By number, macOS gives out a
        # program's whole environment, with the API keys in it, for any that
        # isn't Apple's own; and an install has the internet to send them by
        # (found by our review, 2026-12-27). It takes both rules: with either
        # one alone the answer still came (measured on macOS 26.6).
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        '(deny sysctl-read (sysctl-name-prefix "kern.proc"))',
        # System services: only what Python, pip, npm, git and curl were
        # measured to need (user lookups, DNS and network config, TLS
        # certificate checks, logging, preferences). A bare (allow
        # mach-lookup) also reached services that open apps, read the
        # clipboard or script other apps (tightened 2026-09-26).
        "(allow mach-lookup " + " ".join(f'(global-name "{name}")' for name in _MACH_SERVICES) + ")",
        *([_CHROMIUM] if browser else []),
        "(allow iokit-open)",
        # Its own children too, which inherit this sandbox: moviepy could
        # start ffmpeg but not stop it (os.kill: Operation not permitted,
        # 2026-10-01). Processes outside the sandbox stay out of reach.
        "(allow signal (target same-sandbox))",
        # Reads: allowed everywhere EXCEPT under the user's home directory
        # (needed for Python/pip/system libraries, which mostly live
        # outside $HOME) — then separately re-allowed for the sandbox
        # workdir specifically, even though it's under $HOME. This matters
        # most during the install phase, when network is also open:
        # unrestricted read + open network is the exfiltration path named
        # as the primary attack surface (env vars, SSH keys, cloud
        # credentials all live under $HOME).
        '(allow file-read* (require-not (subpath (param "HOME_DIR"))))',
        '(allow file-read* (subpath (param "WORKDIR")))',
        '(allow file-write* (subpath (param "WORKDIR")))',
    ]
    # Not the terminals: they are files outside $HOME that the user can read,
    # so a line typed in any open window could be read here (2026-12-27).
    # Its own input and output are open already, and need no rule.
    lines.append('(deny file-read* file-write* (regex #"^/dev/(tty|pty|cu)"))')
    # A workdir under $HOME (e.g. saved wrappers in ~/.legwork): Python
    # resolves its own binary's real path at startup, which stats every
    # parent directory, and fails with "realpath: Operation not permitted"
    # when those are denied. Allow metadata (not contents, not siblings) on
    # exactly the ancestor directories between $HOME and the workdir.
    home_path, workdir_path = Path(home), Path(real_workdir)
    interpreter = interpreter_home()
    if interpreter is not None:
        lines.append(f"(allow file-read* (subpath {param('INTERPRETER', interpreter)}))")
    extra = [Path(d).resolve() for d in extra_writable]
    for d in extra:
        lines.append(f"(allow file-read* file-write* (subpath {param('WRITABLE', d)}))")
    # A folder a tool may write in is its to fill, not to replace. Allowed to
    # write to the folder's own path, a tool emptied it, removed it and left a
    # link to another folder there; the next start followed the link and
    # opened that folder to the tool (found by our review, 2026-12-25).
    # Later rules win, so these narrow the allows above.
    for name in ('(param "WORKDIR")', *(param("ROOT", d) for d in extra)):
        lines.append(f"(deny file-write-create file-write-unlink (literal {name}))")
    grants = [Path(d).resolve() for d in read_only]
    for d in grants:  # `legwork serve --allow-read`: read-only, exactly this folder
        lines.append(f"(allow file-read* (subpath {param('GRANT', d)}))")
    metadata = set(_ancestors_under_home(workdir_path, home_path))
    for d in [*extra, *grants]:
        metadata |= set(_ancestors_under_home(d, home_path))
    if interpreter is not None:
        metadata |= set(_ancestors_under_home(interpreter, home_path))
    for ancestor in sorted(metadata):
        lines.append(f"(allow file-read-metadata (literal {param('ANCESTOR', ancestor)}))")
    # `> /dev/null` is in nearly every install script and xcrun stub; without
    # this it fails with "Operation not permitted" (second CI run). Data
    # writes to exactly these two devices, nothing else under /dev.
    lines.append('(allow file-write-data (literal "/dev/null") (literal "/dev/zero"))')
    if allow_network:
        # Internet only. A bare (allow network*) also allowed connecting to
        # any Unix socket on the machine — the SSH agent, Docker (root-
        # equivalent), password-manager and GPG agents — so an install
        # script could use your SSH keys (found 2026-09-26, pre-launch).
        # IP traffic anywhere, DNS's one system socket, and Unix sockets
        # inside the workdir; nothing else local.
        lines += [
            "(allow system-socket)",
            # Strict mode: only Legwork's recording proxy, so the record of
            # hosts an install reached is complete (issue #5).
            *([] if proxy_only and proxy_port else ['(allow network-outbound (remote ip "*:*"))']),
            '(allow network-inbound (local ip "localhost:*"))',
            '(allow network-bind (local ip "*:*"))',
            '(allow network-outbound (literal "/private/var/run/mDNSResponder"))',
            '(allow network* (subpath (param "WORKDIR")))',
        ]
        if not local_network:
            # Installs reached services on this Mac (a database, a browser's
            # debug port, a notebook) over 127.0.0.1 and ::1 (pre-launch
            # review, 2026-10-03). Later rules win, so this narrows the allow
            # above to the internet. Served tools given --allow-net keep
            # localhost: some drive their own helper processes over it.
            lines.append('(deny network-outbound (remote ip "localhost:*"))')
        if proxy_port:
            # Legwork's recording proxy is the one local port an install may
            # reach; it only connects to public addresses (netlog.py).
            lines.append(f'(allow network-outbound (remote ip "localhost:{int(proxy_port)}"))')
    return MacProfile("\n".join(lines), params)


# Temp files belong in the workdir (TMPDIR). Python and most tools honour
# TMPDIR, but macOS's mktemp ignores it and writes to the per-user folder
# under /var/folders, which the profile doesn't let sandboxed code write —
# so installers doing `mktemp -d` failed (magpie, trending trial
# 2026-09-26). This shim adds `-p "$TMPDIR"` unless the caller named its
# own template (a path, or a bare XXX template meant for the current dir).
_MKTEMP_SHIM = """#!/bin/sh
skip=
for a in "$@"; do
  if [ -n "$skip" ]; then skip=; continue; fi
  case "$a" in
    -t|-p) skip=1 ;;
    -*) ;;
    */*|*XXX*) exec /usr/bin/mktemp "$@" ;;
  esac
done
exec /usr/bin/mktemp -p "$TMPDIR" "$@"
"""


@functools.lru_cache(maxsize=1)
def _developer_tools() -> tuple[tuple[str, ...], str]:
    """Where Apple's developer tools are, as the stubs in /usr/bin would find
    them, and the headers that go with them. Empty without any: asking a stub
    would open a window that offers to install them."""
    try:
        said = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10, cwd="/", env={"PATH": MINIMAL_PATH}, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return (), ""
    root = Path(said.strip())
    if not root.is_absolute() or ":" in str(root) or not (root / "usr/bin").is_dir():
        return (), ""
    folders = [f for f in (root / "usr/bin", root / "Toolchains/XcodeDefault.xctoolchain/usr/bin") if f.is_dir()]
    sdks = [d for d in (root / "Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk", root / "SDKs/MacOSX.sdk") if d.is_dir()]
    return tuple(map(str, folders)), str(sdks[0]) if sdks else ""


def _build_env(workdir: Path, extra_env: dict[str, str] | None) -> dict[str, str]:
    """A minimal environment, NOT inherited from the parent process — see
    the module docstring's "Environment isolation" section for why."""
    real_workdir = workdir.resolve()
    tmp = real_workdir / ".tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {"PATH": MINIMAL_PATH, "HOME": str(real_workdir), "TMPDIR": str(tmp)}
    if extra_env:
        env.update(extra_env)
    if platform.system() == "Darwin":  # GNU mktemp honours TMPDIR itself
        shim_dir = real_workdir / ".legwork-bin"
        _write_owned_file(shim_dir, "mktemp", _MKTEMP_SHIM, 0o755)
        env["PATH"] = f"{shim_dir}:{env['PATH']}"
        # /usr/bin/python3, git, make and cc are xcrun stubs, which look up the
        # real tool and keep the answer in the user's own temp folder. The
        # user's git and make read it there too, outside the sandbox, so it is
        # not writable here (it was until 2026-12-27). It can be read, which
        # does no harm: without it, a stub that is called by its full path
        # took from 1.6 to 19 seconds each time. By name, the real tools come
        # right before them.
        tools, sdk = _developer_tools()
        env["PATH"] = ":".join(":".join([*tools, part]) if part == "/usr/bin" else part for part in env["PATH"].split(":"))
        if sdk:
            env.setdefault("SDKROOT", sdk)
    return env


def _write_owned_file(directory: Path, name: str, text: str, mode: int) -> None:
    """Write a file Legwork owns inside a workdir that sandboxed code can also
    write, without following links it may have planted there: this runs
    outside the sandbox, so a symlinked .legwork-bin/mktemp let a tool have
    Legwork overwrite and chmod 755 any file of yours (pre-launch review,
    2026-10-03). The folder is opened without following links and the file is
    created relative to it, so neither can be swapped for a link in between."""
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        directory.unlink()
    directory.mkdir(exist_ok=True)
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.unlink(name, dir_fd=dir_fd)  # whatever is there now: file, link or fifo
        except FileNotFoundError:
            pass
        except IsADirectoryError:
            shutil.rmtree(directory / name)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=dir_fd)
        try:
            os.fchmod(fd, mode)
            os.write(fd, text.encode())
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _run_sandboxed(
    command: list[str],
    workdir: Path,
    allow_network: bool,
    timeout: float,
    timeout_error: type[Exception],
    extra_env: dict[str, str] | None = None,
    extra_writable: tuple[Path, ...] = (),
    read_only: tuple[Path, ...] = (),
    proxy_port: int | None = None,
    proxy_only: bool = False,
) -> ExecutionResult:
    _check_backend_available()
    _refuse_link(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    profile = None
    if platform.system() == "Darwin":
        profile = _generate_profile(workdir, allow_network=allow_network, extra_writable=extra_writable,
                                    read_only=read_only, proxy_port=proxy_port, proxy_only=proxy_only)

    started = time.monotonic()
    with contextlib.ExitStack() as stack:
        seccomp_fd = None
        program = no_unix_sockets_filter() if platform.system() == "Linux" and allow_network else None
        if program is not None:
            seccomp_file = stack.enter_context(tempfile.TemporaryFile())
            seccomp_file.write(program)
            seccomp_file.seek(0)
            seccomp_fd = seccomp_file.fileno()
        full_command = _sandboxed_argv(command, workdir, allow_network, profile, extra_writable, seccomp_fd, read_only)
        # stdin is /dev/null: inherited, it was the hub's MCP transport, so an
        # npm step could end the hub's input and install code could read the
        # client's messages (pre-launch QA, 2026-10-02). Its own session, so
        # anything it left running (`nohup ... &`) is killed when it's done.
        # Output goes to temp files, not pipes, and we wait on the process, not
        # on end-of-output: a child that left the session and kept a pipe open
        # made the wait (and the timeout's cleanup) block indefinitely
        # (pre-launch review, 2026-10-03).
        out = stack.enter_context(tempfile.TemporaryFile())
        err = stack.enter_context(tempfile.TemporaryFile())
        proc = subprocess.Popen(
            full_command,
            pass_fds=(seccomp_fd,) if seccomp_fd is not None else (),
            cwd=workdir,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=_build_env(workdir, extra_env),
            start_new_session=True,
        )
        with _RUNNING_LOCK:
            _RUNNING.add(proc)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_session(proc)
            proc.kill()
            proc.wait()
            raise timeout_error(
                f"{' '.join(command)!r} exceeded {timeout}s inside the sandbox"
            ) from exc
        finally:
            _kill_session(proc)
            with _RUNNING_LOCK:
                _RUNNING.discard(proc)
        stdout, stderr = _read_back(out), _read_back(err)
    duration = time.monotonic() - started

    return ExecutionResult(
        command=command,
        exit_code=proc.returncode,
        stdout=stdout,
        stderr=stderr,
        duration_seconds=duration,
    )


_MAX_CAPTURE_BYTES = 20 * 1024 * 1024  # an install's log; more is noise
_RUNNING: set[subprocess.Popen] = set()
_RUNNING_LOCK = threading.Lock()


def stop_all() -> None:
    """Stop every install and self-test still running. The hub calls this on
    exit: each runs in its own session, so on macOS an install left behind
    kept running, with network, after the hub was gone (pre-launch review,
    2026-10-03). Linux's --die-with-parent already covered it."""
    with _RUNNING_LOCK:
        running = list(_RUNNING)
    for proc in running:
        _kill_session(proc)
        try:
            proc.kill()
        except OSError:
            pass


def _read_back(f) -> str:
    f.seek(0)
    return f.read(_MAX_CAPTURE_BYTES).decode("utf-8", errors="replace")


def _kill_session(proc: subprocess.Popen) -> None:
    """Kill everything left in the process's session (it was started with
    start_new_session, so its pid is the group id)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def install(
    command: list[str],
    workdir: Path,
    timeout: float = INSTALL_TIMEOUT_SECONDS,
    extra_env: dict[str, str] | None = None,
    cache_dir: Path | None = None,
    read_only: tuple[Path, ...] = (),
) -> ExecutionResult:
    """Run a dependency-install command (e.g. `pip install -r
    requirements.txt`) with network access allowed but filesystem
    reads/writes confined to `workdir` (reads outside $HOME are still
    allowed, for Python/pip/system libraries) and a minimal, non-inherited
    environment (`extra_env` to add anything specific — e.g. a venv's PATH).
    `cache_dir`, also writable, holds pip/npm/uv downloads so a retry in the
    same build doesn't fetch a multi-GB dependency again. `read_only` folders
    may be read though they are under $HOME (the user's own Node).
    Raises InstallTimeoutExceeded on timeout, DependencyInstallError on a
    non-zero exit."""
    env = dict(extra_env or {})
    writable: tuple[Path, ...] = ()
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        writable = (cache_dir,)
        env.update(
            PIP_CACHE_DIR=str(cache_dir / "pip"),
            npm_config_cache=str(cache_dir / "npm"),
            UV_CACHE_DIR=str(cache_dir / "uv"),
            XDG_CACHE_HOME=str(cache_dir / "xdg"),
        )
    from legwork import netlog

    with netlog.Recorder() as recorder:
        env.update(recorder.environment())
        try:
            result = _run_sandboxed(
                command,
                workdir,
                allow_network=True,
                timeout=timeout,
                timeout_error=InstallTimeoutExceeded,
                extra_env=env,
                extra_writable=writable,
                read_only=read_only,
                proxy_port=recorder.port,
                proxy_only=install_network_is_complete(),
            )
        except InstallTimeoutExceeded as exc:
            exc.contacted = tuple(recorder.hosts())  # type: ignore[attr-defined]
            raise
        contacted = tuple(recorder.hosts())
    result = ExecutionResult(result.command, result.exit_code, result.stdout, result.stderr, result.duration_seconds, contacted)
    if result.exit_code != 0:
        error = DependencyInstallError(
            f"{' '.join(command)!r} failed (exit {result.exit_code}): {result.stderr.strip()}"
        )
        error.contacted = contacted  # type: ignore[attr-defined]
        raise error
    return result


INSTALL_NETWORK_ENV = "LEGWORK_INSTALL_NETWORK"


def install_network_is_complete() -> bool:
    """Whether installs may reach the internet only through Legwork's
    recording proxy, so the record of hosts is complete. Experimental and
    macOS only: LEGWORK_INSTALL_NETWORK=proxy. Otherwise code that opens its
    own connections can skip the proxy (issue #5)."""
    return platform.system() == "Darwin" and os.environ.get(INSTALL_NETWORK_ENV, "").strip().lower() == "proxy"


def invoke(
    command: list[str],
    workdir: Path,
    timeout: float = INVOKE_TIMEOUT_SECONDS,
    extra_env: dict[str, str] | None = None,
) -> ExecutionResult:
    """Run the entrypoint-invocation command with network access cut,
    filesystem reads/writes confined to `workdir` (same read-outside-$HOME
    allowance as install), minimal non-inherited environment. Raises
    TimeoutExceeded on timeout, WrapperRuntimeError on a non-zero exit."""
    result = _run_sandboxed(
        command,
        workdir,
        allow_network=False,
        timeout=timeout,
        timeout_error=TimeoutExceeded,
        extra_env=extra_env,
    )
    if result.exit_code != 0:
        raise WrapperRuntimeError(
            f"{' '.join(command)!r} failed (exit {result.exit_code}): {result.stderr.strip()}"
        )
    return result


def start_behind_proxy(command: list[str], workdir: Path, port: int, extra_env: dict[str, str], allow_read: tuple[Path, ...] = (), allow_write: tuple[Path, ...] = ()) -> subprocess.Popen:
    """Like exec_serve, for a server whose keys are chips (chips.py): Legwork
    stays, with its proxy at `port`, and the server talks to the AI app over
    the same standard input and output. On macOS the proxy is the only way
    out. On Linux another way is open, and what a server can take out by it is
    a chip, worth nothing."""
    _check_backend_available()
    _refuse_link(workdir)
    profile = None
    if platform.system() == "Darwin":
        profile = _generate_profile(workdir, allow_network=True, extra_writable=allow_write, read_only=allow_read, proxy_port=port, proxy_only=True, mark=os.environ.pop(denials.MARK_ENV, None))
    with contextlib.ExitStack() as stack:
        seccomp_fd = None
        program = no_unix_sockets_filter() if platform.system() == "Linux" else None
        if program is not None:
            held = stack.enter_context(tempfile.TemporaryFile())
            held.write(program)
            held.seek(0)
            seccomp_fd = held.fileno()
        argv = _sandboxed_argv(command, workdir, allow_network=True, profile=profile, extra_writable=allow_write, seccomp_fd=seccomp_fd, read_only=allow_read, die_with_parent=True)
        return subprocess.Popen([shutil.which(argv[0]) or argv[0], *argv[1:]], cwd=workdir, env=_build_env(workdir, extra_env), pass_fds=(seccomp_fd,) if seccomp_fd is not None else ())


def exec_serve(
    command: list[str],
    workdir: Path,
    extra_env: dict[str, str] | None = None,
    allow_read: tuple[Path, ...] = (),
    allow_network: bool = False,
    notify_fd: int | None = None,
    allow_write: tuple[Path, ...] = (),
    browser: bool = False,
) -> NoReturn:
    """Replace this process with `command` running under the invoke-phase
    policy (network off, reads/writes confined to `workdir`, minimal env),
    with no timeout: an MCP server lives as long as the client that launched
    it, and stdio is inherited directly because stdio IS the MCP transport.
    Never returns. On macOS the profile is passed inline, never as a file:
    a file in `workdir` could be rewritten by the sandboxed code before the
    next launch.

    `allow_read` (already checked by check_read_grants) and `allow_network`
    are the user's explicit grants from `legwork serve --allow-read/--allow-net`;
    without them a served tool sees no files of yours and no network. With
    network on, Linux gets the same no-Unix-sockets filter as installs.

    `allow_write` (already checked by check_write_grants) are folders the
    user lets a server change, from `legwork run --allow-write`.

    `notify_fd` (Linux, from the hub): a socket to send the seccomp listener
    over, which reports what the tool tried to reach with network off
    (seccomp_notify.py). Without network the tool starts through its loader;
    otherwise the socket is closed and nothing is reported."""
    _check_backend_available()
    _refuse_link(workdir)
    profile = None
    if platform.system() == "Darwin":  # inline: no file in the writable workdir to tamper with
        profile = _generate_profile(workdir, allow_network=allow_network, extra_writable=allow_write,
                                    read_only=allow_read, local_network=True, mark=os.environ.pop(denials.MARK_ENV, None), browser=browser)
    seccomp_fd = None
    if platform.system() == "Linux" and allow_network:
        program = no_unix_sockets_filter()
        if program is not None:
            seccomp_fd = os.memfd_create("legwork-seccomp")
            os.write(seccomp_fd, program)
            os.lseek(seccomp_fd, 0, os.SEEK_SET)
            os.set_inheritable(seccomp_fd, True)  # must survive the exec into bwrap
    if notify_fd is not None:
        from legwork import seccomp_notify

        wrapped = None
        if platform.system() == "Linux" and not allow_network:
            wrapped = seccomp_notify.wrap(command, notify_fd, python=python_in_sandbox())
        if wrapped is None:
            os.close(notify_fd)  # the hub sees the socket close and records nothing
        else:
            command = wrapped
            os.set_inheritable(notify_fd, True)  # into bwrap, then the loader
    # No --die-with-parent here: it fires when the *thread* that started the
    # server exits, and MCP clients (the hub among them) may start servers
    # from short-lived threads; the hub's tools died right after installing
    # on Linux (2026-09-27). A served MCP server exits when its client closes
    # stdin anyway.
    argv = _sandboxed_argv(
        command, workdir, allow_network=allow_network, profile=profile, extra_writable=allow_write,
        seccomp_fd=seccomp_fd, read_only=allow_read, die_with_parent=False,
    )
    os.chdir(workdir)
    env = _build_env(workdir, extra_env)
    if browser:
        # Chromium on a Mac takes its folder for temporary files from here, and
        # not from TMPDIR. Without it a recording of how fast a page is failed.
        env["MAC_CHROMIUM_TMPDIR"] = env["TMPDIR"]
    os.execve(shutil.which(argv[0]), argv, env)
