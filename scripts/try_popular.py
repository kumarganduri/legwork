"""Which popular MCP servers start under `legwork protect`.

    uv run python scripts/try_popular.py [--only NAME]... [--out FOLDER]

Takes each config in popular_servers.json as if the user had it, and does what
`legwork protect NAME` does: installs the package in the sandbox with its
install scripts off, scans it, starts it with the access its entry shows, and
lists its tools. The keys are placeholders, so a server that checks its key
before it answers fails here and can work for someone who has one.

These are other people's packages. Run it on a throwaway machine, as
.github/workflows/popular-servers.yml does; on your own computer only with
--only and a server you would run anyway.

A package the scan blocks is counted and not named: a block is a pattern
match, not a judgement, and this output is public.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent))

LIMIT_SECONDS = 420
STARTS, FAILS, LEFT_ALONE, SCAN, SLOW = "starts", "does not start", "left alone", "blocked by the scan", "took too long"


def configs() -> list[dict]:
    return json.loads((HERE.parent / "popular_servers.json").read_text())["servers"]


def filled(value, places: dict[str, str]):
    if isinstance(value, str):
        for name, path in places.items():
            value = value.replace("{" + name + "}", path)
        return value
    if isinstance(value, dict):
        return {key: filled(inner, places) for key, inner in value.items()}
    return [filled(inner, places) for inner in value] if isinstance(value, list) else value


def one(name: str) -> dict:
    """Try one server in this process, with LEGWORK_HOME already its own."""
    from legwork import clients, protect

    base = Path(os.environ["LEGWORK_HOME"]).parent
    places = {key: str(base / key.lower()) for key in ("REPO", "FOLDER", "DB", "FILE", "MEMORY")}
    for key in ("REPO", "FOLDER"):
        Path(places[key]).mkdir()
    subprocess.run(["git", "init", "-q", places["REPO"]], check=True)
    sqlite3.connect(places["DB"]).close()
    Path(places["DB"]).touch()
    for key in ("FILE", "MEMORY"):
        Path(places[key]).write_text("{}" if key == "FILE" else "")
    entry = next(c for c in configs() if c["name"] == name)
    entry = filled({k: entry[k] for k in ("command", "args", "env") if k in entry}, places)
    server = clients._server("Cursor", base / "mcp.json", ("mcpServers", re.sub(r"\W+", "-", name)), entry)
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        protect._protect(server, protect.Choices(), [sys.executable, "-m", "legwork.cli"])
    text = said.getvalue().replace(str(base), "~").replace(str(Path.home()), "~")
    works = re.search(r"✓ it starts in the sandbox and has (\d+) tool", text)
    failed = re.search(r"✗ (.*)", text)
    result = {"name": name, "result": STARTS if works else FAILS, "tools": int(works[1]) if works else None,
              "network": "internet: yes" in text, "says": [line.strip()[2:] for line in text.splitlines() if re.match(r"\s*! (no internet|it may only read)", line)]}
    if not works:
        why = failed[1] if failed else "no result"
        if "the scan found" in why:
            return {"name": name, "result": SCAN}
        if not re.search(r"^it does not work in the sandbox|^the install", why):
            result["result"] = LEFT_ALONE
        blocked = re.search(r"the sandbox blocked: (.*)", text)
        result.update(why=why[-500:], blocked=blocked[1][:300] if blocked else None)
    version = re.search(r"package:\s+\S+ (\S+?),", text)
    result["version"] = version[1] if version else None
    return result


def apart(name: str) -> dict:
    """One server in a process and folders of its own, in the home folder,
    where the sandbox hides everything that is not granted."""
    base = Path(tempfile.mkdtemp(prefix="legwork-popular-", dir=Path.home()))
    env = {**os.environ, "LEGWORK_HOME": str(base / "lw")}
    try:
        done = subprocess.run([sys.executable, str(HERE), "--one", name], capture_output=True, text=True, timeout=LIMIT_SECONDS, env=env, cwd=base)
        last = done.stdout.strip().splitlines()[-1:]
        return json.loads(last[0]) if last and done.returncode == 0 else {"name": name, "result": FAILS, "why": "this script failed: " + done.stderr[-400:]}
    except subprocess.TimeoutExpired:
        return {"name": name, "result": SLOW}
    finally:
        shutil.rmtree(base, ignore_errors=True)


def table(results: list[dict], where: str) -> str:
    shown = [r for r in results if r["result"] != SCAN]
    counts = {kind: sum(1 for r in results if r["result"] == kind) for kind in (STARTS, FAILS, LEFT_ALONE, SLOW, SCAN)}
    cell = lambda text: str(text or "").replace("|", "\\|").replace("\n", " ").replace("`", "'")[:260]  # noqa: E731
    lines = [f"# Popular servers under `legwork protect`, on {where}", "",
             ", ".join(f"{n} {kind}" for kind, n in counts.items() if n) + f"; {len(results)} in all.", "",
             "| Server | Version | Result | Tools | Notes |", "|---|---|---|---:|---|"]
    for r in shown:
        why = r.get("why") or ""  # the end of a long error says what was wrong
        notes = "; ".join(filter(None, ["…" + why[-200:] if len(why) > 200 else why, r.get("blocked") and f"blocked: {r['blocked']}", *(r.get("says") or [])]))
        lines.append(f"| {cell(r['name'])} | {cell(r.get('version'))} | {r['result']} | {r.get('tools') or ''} | {cell(notes)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--one", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.one:
        print(json.dumps(one(args.one)))
        return
    names = [c["name"] for c in configs() if not args.only or c["name"] in args.only]
    unknown = set(args.only or ()) - set(names)
    if unknown:
        parser.error(f"not in popular_servers.json: {', '.join(sorted(unknown))}")
    if not args.only and not os.environ.get("CI"):
        parser.error("this installs and runs other people's packages: use a throwaway machine, or name what to try with --only")
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(apart, names))
    text = table(results, f"{os.uname().sysname} {os.uname().machine}")
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "results.md").write_text(text)
        (args.out / "results.json").write_text(json.dumps([r for r in results if r["result"] != SCAN], indent=1) + "\n")


if __name__ == "__main__":
    main()
