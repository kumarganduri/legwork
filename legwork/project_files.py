"""A project's files for `legwork check`: from a folder, or from a repository
on GitHub without a checkout. Reads, and runs nothing but git.

The names, links and settings here can be a stranger's, made to be missed. So
a path is followed as the system would follow it, and whatever can't be
followed or read is named in `odd` or `gaps`, never left out.
"""

from __future__ import annotations

import os
import posixpath
import stat
import subprocess
import tempfile
import threading
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from legwork import guard, repo_fetcher

MAX_FILE = 1_000_000
MAX_NAMES = 300_000
MAX_READ = 80_000_000  # all the files read at once, together
_SKIPPED = {"node_modules", ".git", ".venv", "venv", "site-packages"}
_NOT_SKIPPED_IN = {".vscode", ".claude", ".cursor", ".gemini", ".codex", ".devin", ".devcontainer", ".opencode", ".windsurf", ".github", ".agents"}


class CheckError(Exception):
    pass


def _skipped(folders: list[str]) -> bool:
    """Whether a file in these folders is left out: in a package's own files,
    but not in a folder of an app's that has such a name."""
    of_an_app = False
    for one in map(fold, folders):
        if one == ".git" or (one in _SKIPPED and not of_an_app):
            return True
        of_an_app = of_an_app or one in _NOT_SKIPPED_IN
    return False


_NOT_READ = "it leads into a folder that Legwork doesn't read"


def fold(name: str) -> str:
    """One form for every way to write a name that a Mac takes for the same:
    .VSCode, or `package.json` with a long s."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", name).casefold())


@dataclass
class Tree:
    title: str
    names: dict[str, object]  # path in the project -> what `load` takes
    links: dict[str, str | None]  # path -> what the link says; None when it wasn't read
    load: Callable[[object], bytes | None]  # None: too large
    odd: dict[str, str] = field(default_factory=dict)  # path -> why it can't be read
    gaps: list[tuple[str, str]] = field(default_factory=list)  # (where, what couldn't be seen)
    git: list[tuple[str, dict[str, list[str]] | None]] = field(default_factory=list)  # (a git settings file, its settings; None: not understood)
    commit: str = ""
    empty: list[str] = field(default_factory=list)  # folders with no file in them
    read_already: dict[tuple[str, bool], list[str]] = field(default_factory=dict)  # (a script, whether it is started) -> the signs in it
    npm: dict[str, dict[str, str]] = field(default_factory=dict)  # a folder -> the npm scripts in it
    git_read: set[Path] = field(default_factory=set)
    hooks: list[str] = field(default_factory=list)
    git_elsewhere: list[str] = field(default_factory=list)
    fetch: Callable[[list[str]], None] = lambda names: None  # gets files that will be read, all in one request

    def __post_init__(self) -> None:
        self._sorted: list[tuple[str, str]] = []
        self._packages: dict[str, list[str]] | None = None
        self._folders: set[str] = {""}
        self._by_fold: dict[str, str] = {}
        for name in [*self.names, *self.links, *self.odd, *(f"{e}/" for e in self.empty)]:
            at = posixpath.dirname(name)
            if not name.endswith("/"):
                self._by_fold.setdefault(fold(name), name)
            while at not in self._folders:
                self._folders.add(at)
                self._by_fold.setdefault(fold(at), at)
                at = posixpath.dirname(at)

    def resolve(self, path: str) -> tuple[str, str]:
        """("file" or "folder", its real name) as the system finds it, or
        ("missing" or "out", ""), or ("odd", why)."""
        if len(path) > 4096:  # longer than any system opens
            return "missing", ""
        waiting, at, followed = path.split("/")[::-1], "", 0
        # One for each folder below `at` that isn't there, for `..` can lead out
        # of them again: whether it is in an app's folder, as in _skipped.
        gone: list[bool] = []
        while waiting:
            part = waiting.pop()
            if part in ("", "."):
                continue
            if gone and part == "..":
                gone.pop()
                continue
            if part == "..":
                if not at:
                    return "out", ""
                at = posixpath.dirname(at)
                continue
            if gone:
                one = fold(part)
                if one == ".git" or (one in _SKIPPED and not gone[-1]):
                    return "odd", _NOT_READ
                gone.append(gone[-1] or one in _NOT_SKIPPED_IN)
                continue
            here = f"{at}/{part}" if at else part
            if here not in self.names and here not in self.links and here not in self._folders and here not in self.odd:
                here = self._by_fold.get(fold(here), here)
            if here in self.odd:
                return "odd", self.odd[here]
            if here not in self._folders and _skipped(here.split("/")):
                return "odd", _NOT_READ
            if here in self.links:
                target, followed = self.links[here], followed + 1
                if target is None or target.startswith("/") or followed > 40:
                    return "out", ""
                waiting += target.split("/")[::-1]
                continue
            if here not in self.names and here not in self._folders:
                gone = [not {fold(f) for f in here.split("/")}.isdisjoint(_NOT_SKIPPED_IN)]
                continue
            at = here
        if gone:
            return "missing", ""
        return ("file", at) if at in self.names else ("folder", at) if at in self._folders else ("missing", "")

    def packages(self, name: str) -> list[str]:
        """The folders of this name that hold a package.json."""
        if self._packages is None:
            self._packages = {}
            for one in self.names:
                if fold(posixpath.basename(one)) == "package.json":
                    self._packages.setdefault(posixpath.basename(posixpath.dirname(one)), []).append(posixpath.dirname(one))
        return self._packages.get(name, [])

    def read(self, path: str) -> bytes | None:
        """A file's bytes, or None when it is too large or no file."""
        kind, name = self.resolve(path)
        return self.load(self.names[name]) if kind == "file" else None

    def under(self, folder: str) -> list[tuple[str, str]]:
        """(the rest of its name, its name) for all that is in a folder. Two
        folders whose names differ in letters only are one on a Mac."""
        if not self._sorted:
            self._sorted = sorted((fold(n), n) for n in [*self.names, *self.links, *self.odd])
        if not folder:
            return [(n, n) for _, n in self._sorted]
        low, depth = fold(folder), folder.count("/") + 1
        found = self._sorted[bisect_left(self._sorted, (low + "/", "")): bisect_left(self._sorted, (low + "0", ""))]  # "0" comes after "/"
        return [("/".join(n.split("/")[depth:]), n) for _, n in found]


# --- a folder ------------------------------------------------------------------------


def _read(path: object) -> bytes | None:
    """At most MAX_FILE bytes of a plain file. Opened without waiting: a pipe
    under a file's name would never answer."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)  # type: ignore[arg-type]
        with os.fdopen(handle, "rb") as file:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                return None
            data = file.read(MAX_FILE + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_FILE else None


def from_folder(folder: Path) -> Tree:
    root = folder.expanduser().resolve()
    if not root.is_dir():
        raise CheckError(f"{guard._shown(folder)} isn't a folder")
    names: dict[str, object] = {}
    links: dict[str, str | None] = {}
    odd: dict[str, str] = {}
    gaps: list[tuple[str, str]] = []
    gits: list[Path] = []
    empty: list[str] = []

    def hidden(exc: OSError) -> None:
        where = Path(exc.filename or root)
        gaps.append((where.relative_to(root).as_posix() if where.is_relative_to(root) else ".", "its files can't be listed"))

    for at, folders, files in os.walk(root, onerror=hidden):
        here = Path(at)
        if not folders and not files and here != root:
            empty.append(here.relative_to(root).as_posix())
        for name in [*folders, *files]:
            path = here / name
            rel = path.relative_to(root).as_posix()
            try:
                mode = path.lstat().st_mode
                if fold(name) == ".git":
                    gits.append(path)
                elif stat.S_ISLNK(mode):
                    links[rel] = os.readlink(path)
                elif stat.S_ISREG(mode):
                    names[rel] = path
                elif not stat.S_ISDIR(mode):
                    odd[rel] = "it is no ordinary file"
            except OSError:
                odd[rel] = "it can't be read"
        inner = here.relative_to(root).parts
        folders[:] = [f for f in folders if not _skipped([*inner, f]) and not (here / f).is_symlink()]
        if len(names) + len(links) + len(odd) > MAX_NAMES:
            raise CheckError(f"{guard._shown(folder)} holds more than {MAX_NAMES:,} files: name the project's own folder")
    tree = Tree(guard._shown(guard._home_as_tilde(root), 200), names, links, _read, odd, gaps, empty=empty)
    for path in gits:
        _git_folder(tree, root, path)
    return tree


def _git_folder(tree: Tree, root: Path, path: Path) -> None:
    """What a folder's own .git holds. A clone brings none of it, but a
    project sent as a zip file can, and editors run git by themselves."""
    rel = path.relative_to(root).as_posix()
    if path.is_symlink():
        tree.gaps.append((rel, "it is a link, and git reads its settings through it"))
        return
    try:
        if path.is_file():  # in a worktree or a submodule
            target = _named_folder(path, "gitdir: ")
            if not target.is_relative_to(root):
                tree.git_elsewhere.append(rel)  # this computer's own, for the project can't have brought it
                return
            path = target
        if not path.is_dir():
            raise CheckError("it names no folder")
        os.listdir(path)
    except (CheckError, OSError):
        tree.gaps.append((rel, "git's settings can't be read from it"))
        return
    _git_store(tree, root, path)


def _git_store(tree: Tree, root: Path, store: Path, depth: int = 0) -> None:
    if store in tree.git_read:
        return
    tree.git_read.add(store)
    try:
        _read_git_store(tree, root, store, depth)
    except OSError:
        tree.gaps.append((store.relative_to(root).as_posix(), "git's settings can't be read from it"))


def _read_git_store(tree: Tree, root: Path, store: Path, depth: int) -> None:
    def name(path: Path) -> str:
        return path.relative_to(root).as_posix()

    # A worktree's store names the main one, and git takes its settings.
    common = store / "commondir"
    if os.path.lexists(common):
        try:
            main = _named_folder(common)
        except CheckError:
            main = Path("/")
        if main.is_dir() and main.is_relative_to(root) and depth < 5:
            _git_store(tree, root, main, depth + 1)
        else:
            tree.gaps.append((name(common), "it takes git's settings from a folder that Legwork can't follow"))
    for config in (store / "config", store / "config.worktree"):
        if config.is_symlink() or (config.exists() and not config.is_file()):
            tree.gaps.append((name(config), "it is a link, or no ordinary file"))
        elif config.exists():
            tree.git.append((name(config), git_settings(_read(config))))
    hooks = store / "hooks"
    if hooks.is_symlink():
        tree.gaps.append((name(hooks), "it is a link, and git runs the files behind it"))
    elif hooks.is_dir():
        try:
            tree.hooks += [name(h) for h in sorted(hooks.iterdir())[:200] if h.suffix != ".sample"]
        except OSError:
            tree.gaps.append((name(hooks), "its files can't be listed"))
    for more in ("modules", "worktrees"):
        inner = store / more
        if inner.is_symlink() or (inner.is_dir() and depth > 3):
            tree.gaps.append((name(inner), "it is a link, or too deep to follow"))
        elif inner.is_dir():
            for child in sorted(inner.iterdir())[:200]:
                if child.is_dir() and not child.is_symlink():
                    _git_store(tree, root, child, depth + 1)


def git_settings(data: bytes | None) -> dict[str, list[str]] | None:
    """A git settings file as git reads it, with nothing it includes. None
    when it is too large or git can't read it."""
    if data is None:
        return None
    try:
        listed = git(["config", "--file", "-", "--no-includes", "--list", "-z"], "the settings", data)
    except CheckError:
        return None
    found: dict[str, list[str]] = {}
    for one in filter(None, listed.decode("utf-8", "replace").split("\0")):
        key, has_value, value = one.partition("\n")
        found.setdefault(key.lower(), []).append(value if has_value else "true")
    return found


# --- a repository --------------------------------------------------------------------


def from_repository(url: str, scratch: Path, wanted: Callable[[str], bool]) -> Tree:
    """A public repository's newest commit, without a checkout: its list of
    names, and the files that `wanted` picks. Any other is fetched when read."""
    ref = repo_fetcher.parse_repo_url(url)
    slug, store = ref.slug, scratch / "store"
    git(["clone", "-q", "--bare", "--depth", "1", "--filter=blob:none", "--", ref.clone_url, str(store)], slug)
    return _from_store(["-C", str(store)], slug, "HEAD", wanted)


def from_commit(folder: Path, name: str, scratch: Path, wanted: Callable[[str], bool]) -> Tree:
    """A folder's own repository as it was at a commit.

    git never starts in that folder: its settings can name programs, and a
    stranger's did run one here, to get an object that was missing (our
    review, 2026-12-27). It works in an empty store of ours, which borrows the
    folder's objects and has a copy of its names for commits."""
    root = folder.expanduser().resolve()
    where = guard._shown(guard._home_as_tilde(root), 200)
    if name.startswith("-") or not name.isprintable() or not name.strip():
        raise CheckError(f"{guard._shown(name)} isn't a commit")
    top = next((at for at in (root, *root.parents) if os.path.lexists(at / ".git")), None)
    if top is None:
        raise CheckError(f"{where} isn't in a git repository")
    store = top / ".git"
    if not store.is_dir():
        store = _named_folder(store, "gitdir: ")
    main = _named_folder(store / "commondir") if (store / "commondir").is_file() else store
    settings = git_settings(_read(main / "config")) or {}
    kind = "sha256" if settings.get("extensions.objectformat", [""])[-1].lower() == "sha256" else "sha1"
    for file in (main / "objects/info/alternates", main / "objects/info/commit-graph"):
        if os.path.lexists(file) and not file.is_file():  # a pipe there would keep git waiting
            raise CheckError(f"{where} has a git store in a form Legwork doesn't know")
    ours = scratch / "store"
    git(["init", "-q", "--bare", "--template=", f"--object-format={kind}", str(ours)], "it")
    (ours / "objects/info").mkdir(parents=True, exist_ok=True)
    if "\n" in str(main) or str(main).startswith('"'):
        raise CheckError(f"{where} has a name that git can't take here")
    (ours / "objects/info/alternates").write_text(f"{main / 'objects'}\n")
    for one in ("packed-refs", "shallow"):
        _copy_text(main / one, ours / one)
    for one in ("HEAD", "ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD"):
        _copy_text(store / one, ours / one)
    copied = 0
    for at, folders, files in os.walk(main / "refs"):
        folders[:] = [f for f in folders if not (Path(at) / f).is_symlink()]
        for one in files:
            copied += 1
            if copied <= 20_000:
                _copy_text(Path(at) / one, ours / "refs" / (Path(at) / one).relative_to(main / "refs"))
    inside = ["-C", str(ours)]
    try:
        commit = git([*inside, "rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}"], "it").decode().strip()
    except CheckError:
        raise CheckError(f"{guard._shown(name)} isn't a commit in {where}. In a shallow clone, fetch it first") from None
    below = root.relative_to(top).as_posix()
    try:
        return _from_store(inside, guard._shown(name), commit if below == "." else f"{commit}:{below}", wanted, commit)
    except CheckError:
        if below == ".":
            raise CheckError(f"{guard._shown(name)} isn't all there in {where}: a partial clone lacks files") from None
        return Tree(guard._shown(name), {}, {}, lambda blob: None, commit=commit)  # the subfolder wasn't there yet


def _named_folder(file: Path, prefix: str = "") -> Path:
    """The folder that one of git's files names, as git finds it."""
    says = (_read(file) or b"").decode("utf-8", "replace").rstrip("\r\n")
    if not says.startswith(prefix) or not says.removeprefix(prefix):
        raise CheckError(f"{guard._shown(file)} is in a form Legwork doesn't know")
    return Path(os.path.realpath(file.parent / says.removeprefix(prefix)))


def _copy_text(source: Path, to: Path) -> None:
    data = _read(source) if not source.is_symlink() else None
    if data is not None:
        to.parent.mkdir(parents=True, exist_ok=True)
        to.write_bytes(data)


def _from_store(inside: list[str], slug: str, at: str, wanted: Callable[[str], bool], commit: str = "") -> Tree:
    remote = not commit
    commit = commit or git([*inside, "rev-parse", at], slug).decode().strip()
    listing = git([*inside, "ls-tree", "-rz", *([] if at == "HEAD" else ["--full-tree"]), at], slug, limit=60_000_000).decode("utf-8", "replace")
    names: dict[str, object] = {}
    links: dict[str, str | None] = {}
    odd: dict[str, str] = {}
    link_blobs: dict[str, str] = {}
    for line in filter(None, listing.split("\0")):
        about, _, name = line.partition("\t")
        mode, kind, blob = about.split()[:3]
        if _skipped(name.split("/")[:-1]):
            continue
        if kind != "blob":
            odd[name] = "it is another repository, which a clone may bring in"
        elif mode == "120000":
            links[name], link_blobs[name] = None, blob
        else:
            names[name] = blob
        if len(names) + len(links) > MAX_NAMES:
            raise CheckError(f"{slug} holds more than {MAX_NAMES:,} files")

    kept: dict[str, bytes | None] = {}

    def load(blob: object) -> bytes | None:
        one = str(blob)
        if one not in kept:
            try:
                size = int(git([*inside, "cat-file", "-s", one], slug))
            except CheckError:
                if remote:
                    raise
                raise CheckError(f"{slug} isn't all there: this is a partial clone, and lacks a file of it") from None
            kept[one] = git([*inside, "cat-file", "blob", one], slug) if size <= MAX_FILE else None
        return kept[one]

    blobs = list(dict.fromkeys([*list(link_blobs.values())[:5000], *[str(b) for n, b in names.items() if wanted(n)][:3000]]))
    if blobs:
        _fetch(inside, slug, blobs, kept, remote)
    for name, blob in link_blobs.items():
        data = kept.get(blob)
        links[name] = data.decode("utf-8", "replace") if data is not None else None

    def fetch(more: list[str]) -> None:
        missing = [str(names[n]) for n in more if n in names and str(names[n]) not in kept]
        if missing:
            _fetch(inside, slug, list(dict.fromkeys(missing))[:3000], kept, remote)

    return Tree(f"{slug} at {commit[:10]}", names, links, load, odd, fetch=fetch, commit=commit)


def _fetch(inside: list[str], slug: str, blobs: list[str], kept: dict[str, bytes | None], remote: bool) -> None:
    """All in one request, as git itself asks for what a store lacks: one by
    one, a large project took minutes. An older git that doesn't know this
    fetches each file when it is read."""
    asked = ("\n".join(blobs) + "\n").encode()
    try:
        if remote:
            git([*inside, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "origin", "--no-tags", "--no-write-fetch-head",
                 "--recurse-submodules=no", "--filter=blob:none", "--stdin"], slug, asked)
        # The sizes first: a small repository can hold gigabytes of nothing.
        small, total = [], 0
        for line in git([*inside, "cat-file", "--batch-check"], slug, asked).decode().splitlines():
            about = line.split()
            if len(about) == 3 and about[2].isdigit():
                size = int(about[2])
                if size > MAX_FILE:
                    kept[about[0]] = None
                elif (total := total + size) <= MAX_READ:
                    small.append(about[0])
        if small:
            kept.update(_from_batch(git([*inside, "cat-file", "--batch"], slug, ("\n".join(small) + "\n").encode())))
    except CheckError:
        pass


def _from_batch(data: bytes) -> dict[str, bytes]:
    """What `git cat-file --batch` wrote: a line with the id, kind and size of
    each file, its bytes, and a line end."""
    found, at = {}, 0
    while (end := data.find(b"\n", at)) > 0:
        about = data[at:end].split()
        if len(about) != 3 or not about[2].isdigit():
            break
        size = int(about[2])
        found[about[0].decode()] = data[end + 1: end + 1 + size]
        at = end + 1 + size + 1
    return found


# Set inside a git hook, they would send git to another repository.
_GIT_PLACES = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX"}


def git(args: list[str], slug: str, given: bytes = b"", limit: int = 2 * MAX_READ) -> bytes:
    """git's output, up to `limit` bytes. It starts in the system's own folder,
    so the settings of the folder Legwork was started in have no part in it."""
    with tempfile.TemporaryFile() as said:
        said.write(given)
        said.seek(0)
        try:
            running = subprocess.Popen(["git", "-c", "core.bigFileThreshold=1m", *args], cwd="/", stdin=said, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       env={**{k: v for k, v in os.environ.items() if k not in _GIT_PLACES}, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"})
        except FileNotFoundError:
            raise CheckError("git isn't installed, and it is needed to read this") from None
        late = threading.Event()

        def stop() -> None:
            late.set()
            running.kill()

        timer = threading.Timer(repo_fetcher.CLONE_TIMEOUT_SECONDS, stop)
        timer.start()
        try:
            with running:
                data = running.stdout.read(limit + 1)  # type: ignore[union-attr]
                if len(data) > limit:
                    running.kill()
        finally:
            timer.cancel()
    if late.is_set():
        raise CheckError(f"reading {slug} took too long")
    if len(data) > limit:
        raise CheckError(f"{slug} is larger than Legwork reads")
    if running.returncode:
        raise CheckError(f"couldn't read {slug}: it doesn't exist, is private, or GitHub can't be reached")
    return data
