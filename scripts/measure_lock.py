"""How often does an honest update do something its lock doesn't say?

For each package, its newest versions are installed and loaded one after the
other in `legwork try`'s sandbox. Each one is recorded, and what a version
does that the one before didn't is an alarm: what a user of `legwork lock`
would be asked about. Decided before the run (2026-12-27): with more than 1
alarm in 20 updates, the idea is dropped.

For throwaway machines only: it runs strangers' packages. It refuses to start
elsewhere, unless every package is named by hand with --here.

With --reach a second question: packages that download a part of themselves
need an address in the lock (`legwork lock --reach`). How many work once their
addresses are named, and how often does an update want another one? Each
version is recorded again with the addresses it asked for, up to three times,
for a download often leads on to a second place. Decided before the run
(2027-01-01): naming addresses stays if at least half of the packages that
asked for one work with it, and at most 1 of their updates in 10 wants
another. Else `--reach` is called a way out for the few, and not a feature.

What a package that went for a secret is called is never printed or kept,
only counted: it could be a false alarm, and this output is public.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from legwork import behavior, tryout  # noqa: E402


def versions(package: str, count: int) -> list[str]:
    """The newest `count` plain versions, oldest first."""
    asked = urllib.request.Request(f"https://registry.npmjs.org/{urllib.parse.quote(package, safe='@')}", headers={"User-Agent": "generic-client"})
    with urllib.request.urlopen(asked, timeout=60) as answer:
        data = json.load(answer)
    plain = [v for v in data["versions"] if re.fullmatch(r"\d+\.\d+\.\d+", v) and not data["versions"][v].get("deprecated")]
    return sorted(plain, key=lambda v: data["time"].get(v, ""))[-count:]


ROUNDS = 3


def with_addresses(record, folder: Path):
    """`record` again and again, each time with the addresses that were asked
    for and refused the time before: (the last answer, all addresses named,
    whether nothing more was refused)."""
    named: set[tuple[str, int]] = set()
    for turn in range(ROUNDS + 1):
        place = folder / str(turn)
        place.mkdir()
        said = record(place, frozenset(named))
        more = {a for a in said[4] if a not in named}
        if not more or turn == ROUNDS:
            return said, named, not more
        named |= more


def recording(package: str, version: str, folder: Path, hosts: frozenset[tuple[str, int]] = frozenset()) -> tuple[behavior.Lock, int, int, list[str], set[tuple[str, int]]]:
    """(what it did, how often it went for what no lock allows, how many
    addresses it was refused, the steps that failed, the refused addresses that
    it asked Legwork's proxy for)."""
    project = folder / "app"
    project.mkdir()
    (project / "package.json").write_text(json.dumps({"name": "app", "version": "1.0.0", "private": True, "dependencies": {package: version}}))
    # Loaded, and let go on for a moment: much that is bad starts here, not on install.
    (project / "load.mjs").write_text(f"const end = () => process.exit(0); setTimeout(end, 2500); try {{ await import({json.dumps(package)}) }} catch (e) {{ console.log('does not load:', e.code ?? e.name) }}\n")
    run, failed = tryout.Run(project, "app", show=False), []
    try:
        for task in tryout._steps(run.project, ["node", "load.mjs"], 20):
            path, readable = tryout._tools(task.words)
            if run.start(task.name, task.words, min(task.seconds, 240), path, readable, task.hosts or hosts) != 0:
                failed.append(task.name)
                if task.needed:
                    break
    finally:
        result = run.finish()
    if not result.lines:
        failed.append("macOS reported nothing")
    lock, never, tried = behavior.record(result, run.project, run.box)
    return lock, len(never), len(tried), failed, {(h["host"], int(h["port"])) for h in result.hosts if h["refused"]}


def measure(package: str, count: int, reach: bool = False) -> dict:
    said: dict = {"package": package, "updates": [], "errors": 0}
    before: tuple[str, behavior.Lock, set] | None = None
    for version in versions(package, count):
        with tempfile.TemporaryDirectory(prefix="measure-") as folder:
            try:
                named, all_named = set(), True
                if reach:
                    (lock, never, tried, failed, _), named, all_named = with_addresses(lambda place, hosts: recording(package, version, place, hosts), Path(folder))
                else:
                    lock, never, tried, failed, _ = recording(package, version, Path(folder))
            except (tryout.TryError, OSError) as exc:
                said["errors"] += 1
                print(f"{package} {version}: {type(exc).__name__}", flush=True)
                continue
        if "get the packages" in failed or "macOS reported nothing" in failed:
            said["errors"] += 1
            continue
        if before:
            said["updates"].append({"from": before[0], "to": version, "new": behavior.new_in(lock, before[1]), "gone": len(behavior.new_in(before[1], lock)),
                                    "never": never, "refused": tried, "failed": failed,
                                    **({"named": len(named), "more": sorted(f"{h}:{p}" for h, p in named - before[2]), "all_named": all_named} if reach else {})})
        before = (version, lock, named)
    if any(u["never"] for u in said["updates"]):
        return {"package": "(not named)", "updates": [{"never": u["never"], "new": [["", "", "(not shown)"]] * len(u["new"]), "refused": u["refused"], "failed": u["failed"]} for u in said["updates"]], "errors": said["errors"]}
    return said


def total(results: list[dict]) -> dict:
    updates = [u for r in results for u in r["updates"]]
    alarms = [u for u in updates if u["new"]]
    return {"packages": len(results), "updates": len(updates), "alarms": len(alarms), "one_in": round(len(updates) / len(alarms), 1) if alarms else None,
            "went_for_what_no_lock_allows": sum(1 for u in updates if u["never"]), "wanted_an_address_they_did_not_get": sum(1 for u in updates if u["refused"]),
            "had_a_step_that_failed": sum(1 for u in updates if u["failed"]), "errors": sum(r["errors"] for r in results)}


def total_of_addresses(results: list[dict]) -> dict:
    asked = [r for r in results if any(u.get("named") for u in r["updates"])]
    updates = [u for r in asked for u in r["updates"]]
    return {"packages_that_asked_for_an_address": len(asked), "of_them_work_with_it": sum(1 for r in asked if all(u["all_named"] and not u["failed"] for u in r["updates"])),
            "their_updates": len(updates), "that_want_another_address": sum(1 for u in updates if u["more"])}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=Path, default=Path(__file__).with_name("lock_packages.txt"))
    parser.add_argument("--here", nargs="*", help="these packages only, on this computer")
    parser.add_argument("--reach", action="store_true", help="name the addresses that each asks for, and count how often an update wants another")
    parser.add_argument("--versions", type=int, default=5)
    parser.add_argument("--part", default="1/1", help="2/4: the second of four machines")
    parser.add_argument("--minutes", type=float, default=50)
    parser.add_argument("--out", type=Path, default=Path("lock-updates.json"))
    args = parser.parse_args()
    if not args.here and os.environ.get("GITHUB_ACTIONS") != "true":
        print("This runs strangers' packages: for a throwaway machine only.")
        return 2
    part, parts = map(int, args.part.split("/"))
    names = args.here or [n for n in args.packages.read_text().split() if n][part - 1::parts]
    results, end = [], time.monotonic() + args.minutes * 60
    for name in names:
        if time.monotonic() > end:
            print("out of time")
            break
        try:
            results.append(measure(name, args.versions, args.reach))
        except (OSError, ValueError, KeyError) as exc:
            print(f"{name}: {type(exc).__name__}", flush=True)
            continue
        last = results[-1]
        print(f"{last['package']}: {len(last['updates'])} updates, {sum(1 for u in last['updates'] if u['new'])} alarms", flush=True)
        for u in last["updates"]:
            for step, how, what in u["new"]:
                print(f"    {u.get('from', '')} to {u.get('to', '')}: {step} {how} {what}"[:200], flush=True)
        args.out.write_text(json.dumps({"total": {**total(results), **(total_of_addresses(results) if args.reach else {})}, "results": results}, indent=1))
    print(json.dumps({**total(results), **(total_of_addresses(results) if args.reach else {})}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
