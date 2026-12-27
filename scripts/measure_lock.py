"""How often does an honest update do something its lock doesn't say?

For each package, its newest versions are installed and loaded one after the
other in `legwork try`'s sandbox. Each one is recorded, and what a version
does that the one before didn't is an alarm: what a user of `legwork lock`
would be asked about. Decided before the run (2026-12-27): with more than 1
alarm in 20 updates, the idea is dropped.

For throwaway machines only: it runs strangers' packages. It refuses to start
elsewhere, unless every package is named by hand with --here.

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


def recording(package: str, version: str, folder: Path) -> tuple[behavior.Lock, int, int, list[str]]:
    """(what it did, how often it went for what no lock allows, how many
    addresses it was refused, the steps that failed)."""
    project = folder / "app"
    project.mkdir()
    (project / "package.json").write_text(json.dumps({"name": "app", "version": "1.0.0", "private": True, "dependencies": {package: version}}))
    # Loaded, and let go on for a moment: much that is bad starts here, not on install.
    (project / "load.mjs").write_text(f"const end = () => process.exit(0); setTimeout(end, 2500); try {{ await import({json.dumps(package)}) }} catch (e) {{ console.log('does not load:', e.code ?? e.name) }}\n")
    run, failed = tryout.Run(project, "app", show=False), []
    try:
        for task in tryout._steps(run.project, ["node", "load.mjs"], 20):
            path, readable = tryout._tools(task.words)
            if run.start(task.name, task.words, min(task.seconds, 240), path, readable, task.hosts) != 0:
                failed.append(task.name)
                if task.needed:
                    break
    finally:
        result = run.finish()
    if not result.lines:
        failed.append("macOS reported nothing")
    lock, never, tried = behavior.record(result, run.project, run.box)
    return lock, len(never), len(tried), failed


def measure(package: str, count: int) -> dict:
    said: dict = {"package": package, "updates": [], "errors": 0}
    before: tuple[str, behavior.Lock] | None = None
    for version in versions(package, count):
        with tempfile.TemporaryDirectory(prefix="measure-") as folder:
            try:
                lock, never, tried, failed = recording(package, version, Path(folder))
            except (tryout.TryError, OSError) as exc:
                said["errors"] += 1
                print(f"{package} {version}: {type(exc).__name__}", flush=True)
                continue
        if "get the packages" in failed or "macOS reported nothing" in failed:
            said["errors"] += 1
            continue
        if before:
            said["updates"].append({"from": before[0], "to": version, "new": behavior.new_in(lock, before[1]), "gone": len(behavior.new_in(before[1], lock)),
                                    "never": never, "refused": tried, "failed": failed})
        before = (version, lock)
    if any(u["never"] for u in said["updates"]):
        return {"package": "(not named)", "updates": [{"never": u["never"], "new": [["", "", "(not shown)"]] * len(u["new"]), "refused": u["refused"], "failed": u["failed"]} for u in said["updates"]], "errors": said["errors"]}
    return said


def total(results: list[dict]) -> dict:
    updates = [u for r in results for u in r["updates"]]
    alarms = [u for u in updates if u["new"]]
    return {"packages": len(results), "updates": len(updates), "alarms": len(alarms), "one_in": round(len(updates) / len(alarms), 1) if alarms else None,
            "went_for_what_no_lock_allows": sum(1 for u in updates if u["never"]), "wanted_an_address_they_did_not_get": sum(1 for u in updates if u["refused"]),
            "had_a_step_that_failed": sum(1 for u in updates if u["failed"]), "errors": sum(r["errors"] for r in results)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=Path, default=Path(__file__).with_name("lock_packages.txt"))
    parser.add_argument("--here", nargs="*", help="these packages only, on this computer")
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
            results.append(measure(name, args.versions))
        except (OSError, ValueError, KeyError) as exc:
            print(f"{name}: {type(exc).__name__}", flush=True)
            continue
        last = results[-1]
        print(f"{last['package']}: {len(last['updates'])} updates, {sum(1 for u in last['updates'] if u['new'])} alarms", flush=True)
        for u in last["updates"]:
            for step, how, what in u["new"]:
                print(f"    {u.get('from', '')} to {u.get('to', '')}: {step} {how} {what}"[:200], flush=True)
        args.out.write_text(json.dumps({"total": total(results), "results": results}, indent=1))
    print(json.dumps(total(results), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
