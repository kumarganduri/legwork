"""Keeps the registry index: the public repo of entries that the hub reads
(docs/registry-index.md). It downloads nothing and runs no package code.

    uv run python scripts/registry_index.py check INDEX
        Every file is what the hub accepts: each entry, the catalogue made
        from them, and every line of the removal list and the allow file.
    uv run python scripts/registry_index.py merge INDEX --run DIR
        Put the entries of a registry-measure run (its `index` artifact) into
        the index and write the catalogue again. DIR is taken as untrusted.
    uv run python scripts/registry_index.py drop INDEX NAME ...
        Take packages out, for example one that is no longer published.

A removal that must reach installed servers goes into removed.txt; `drop`
only stops a package from being in the next release's index.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from legwork import registry, registry_store  # noqa: E402
from legwork.repo_fetcher import InvalidRepoURLError  # noqa: E402

ALLOW_FILE = "allow.txt"


class IndexProblem(Exception):
    """A file in the index, or in a run's results, that the hub would refuse."""


def _relative(path: Path, folder: Path) -> str:
    return registry_store.clip(path.relative_to(folder).as_posix(), 200)


def read_entries(folder: Path) -> tuple[dict[str, dict], list[str]]:
    """({identifier: entry}, problems) of every file under `folder`/entries."""
    entries: dict[str, dict] = {}
    problems = []
    root = folder / "entries"
    for path in sorted(root.rglob("*")) if root.is_dir() else []:
        if path.is_dir() and not path.is_symlink():
            continue
        where = _relative(path, folder)
        if path.is_symlink() or not path.is_file():
            problems.append(f"{where}: not a plain file")
            continue
        try:
            entry = registry_store.read_entry(path)
        except registry_store.StoreError as exc:
            problems.append(f"{where}: {exc.detail or exc.reason}")
            continue
        ref = registry.parse_identifier(entry["identifier"])
        if path.relative_to(folder).as_posix() != registry.entry_path(ref, entry["version"]):
            problems.append(f"{where}: holds {ref.slug} {entry['version']}")
        elif ref.slug in entries:
            problems.append(f"{where}: {ref.slug} also has version {entries[ref.slug]['version']}, and the index holds one")
        else:
            entries[ref.slug] = entry
    return entries, problems


def _listed(folder: Path) -> tuple[list[registry.Removal], list[str]]:
    """The removal list, and what is wrong with it: here a line that names no
    package, or has no date or reason, is a mistake to put right. The hub
    makes do with what it can read."""
    path = folder / registry_store.REMOVED_FILE
    if not path.is_file():
        return [], [f"{path.name}: missing; an empty one is a list with nothing removed"]
    removals, unread = registry.parse_removals(path.read_text())
    problems = [f"{path.name}: {unread} line(s) name no package"] if unread else []
    problems += [f"{path.name}: {r.slug} has no {'date' if not r.date else 'reason'}" for r in removals if not r.date or not r.reason]
    return removals, problems


def _allowed(folder: Path) -> list[str]:
    path = folder / ALLOW_FILE
    problems = []
    for line in path.read_text().splitlines() if path.is_file() else []:
        text = line.split("#", 1)[0].strip()
        kind, _, rest = text.partition("/")
        name, _, version = rest.rpartition("@")
        try:
            if text:
                registry.check_package(kind, name, version)
        except registry.RuleError:
            problems.append(f"{path.name}: {registry_store.clip(text, 100)!r} is not npm/<name>@<version> or pypi/<name>@<version>")
    return problems


def check(folder: Path) -> tuple[int, list[str]]:
    """(how many entries the index holds, everything wrong with it)."""
    entries, problems = read_entries(folder)
    _, listed = _listed(folder)
    problems += listed + _allowed(folder)
    try:
        catalogue = {item["identifier"]: item for item in registry_store.Index(str(folder)).catalogue()}
    except registry_store.StoreError as exc:
        return len(entries), [*problems, str(exc)]
    expected = {name: registry.catalogue_item(entry) for name, entry in entries.items()}
    for name in sorted(set(catalogue) | set(expected)):
        if catalogue.get(name) != expected.get(name):
            problems.append(f"{registry_store.CATALOGUE_FILE}: {name} is not what its entry says; run `merge` or `drop`, which write it")
    return len(entries), problems


def _write(folder: Path, entries: dict[str, dict]) -> None:
    """The entries, their catalogue, and nothing left of an older version."""
    wanted = {folder / registry.entry_path(registry.parse_identifier(name), entry["version"]): entry for name, entry in entries.items()}
    catalogue = registry_store.pack_catalogue(list(entries.values()))  # refused before anything is changed
    root = folder / "entries"
    for path in sorted(root.rglob("*.json")) if root.is_dir() else []:
        if path not in wanted:
            path.unlink()
    for path, entry in wanted.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    for path in sorted(root.rglob("*"), reverse=True) if root.is_dir() else []:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    (folder / registry_store.CATALOGUE_FILE).write_bytes(catalogue)


def _read_or_fail(folder: Path) -> dict[str, dict]:
    entries, problems = read_entries(folder)
    if problems:
        raise IndexProblem("\n".join(problems))
    return entries


def merge(folder: Path, run: Path) -> dict[str, list[str]]:
    """Put a run's entries into the index. A newer version replaces the one
    there and an older one does not; the same version measured again replaces
    it. A package the run did not pass stays as it was. One on the removal
    list is not put back."""
    entries, new = _read_or_fail(folder), _read_or_fail(run)
    removals, problems = _listed(folder)
    if problems:
        raise IndexProblem("\n".join(problems))
    done: dict[str, list[str]] = {"added": [], "updated": [], "measured again": [], "older, not taken": [], "on the removal list, not taken": []}
    for name, entry in sorted(new.items()):
        ref, version, there = registry.parse_identifier(name), entry["version"], entries.get(name)
        if registry.removal_of(removals, ref, version):
            done["on the removal list, not taken"].append(f"{name} {version}")
            continue
        if there is None:
            done["added"].append(f"{name} {version}")
        elif there["version"] == version:
            if there == entry:
                continue
            done["measured again"].append(f"{name} {version}")
        elif registry.version_order(version) > registry.version_order(there["version"]):
            done["updated"].append(f"{name} {there['version']} -> {version}")
        else:
            done["older, not taken"].append(f"{name} {version}, the index has {there['version']}")
            continue
        entries[name] = entry
    _write(folder, entries)
    return done


def drop(folder: Path, names: list[str]) -> list[str]:
    entries = _read_or_fail(folder)
    dropped = []
    for name in names:
        ref = registry.parse_identifier(name if name.startswith(registry.IDENTIFIER_PREFIX) else registry.IDENTIFIER_PREFIX + name)
        if ref.slug not in entries:
            raise IndexProblem(f"{ref.slug} is not in the index")
        dropped.append(f"{ref.slug} {entries.pop(ref.slug)['version']}")
    _write(folder, entries)
    return dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "merge", "drop"):
        command = commands.add_parser(name)
        command.add_argument("index", type=Path)
        if name == "merge":
            command.add_argument("--run", type=Path, required=True)
        if name == "drop":
            command.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    if not args.index.is_dir():
        print(f"no folder {args.index}", file=sys.stderr)
        return 2
    try:
        if args.command == "merge":
            for what, names in merge(args.index, args.run).items():
                if names:
                    print(f"{what}: {len(names)}\n" + "\n".join(f"  {name}" for name in names))
        elif args.command == "drop":
            print("dropped:\n" + "\n".join(f"  {name}" for name in drop(args.index, args.names)))
    except (IndexProblem, registry_store.StoreError, InvalidRepoURLError) as exc:
        print(f"nothing was changed:\n{exc}", file=sys.stderr)
        return 1
    count, problems = check(args.index)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print(f"{len(problems)} problem(s) in an index of {count} entries", file=sys.stderr)
        return 1
    print(f"{count} entries, and every file is what the hub accepts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
