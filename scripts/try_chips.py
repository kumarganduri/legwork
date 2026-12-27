"""Which popular MCP servers still work when they get a chip and not a key.

    uv run python scripts/try_chips.py [--only NAME]... [--out FOLDER]

For each config in chip_servers.json, with a made-up key: `legwork protect
NAME --chips --allow-net --apply` on a config of this script's own, then start
what it wrote, as an AI app would, and call tools that read until one asks the
service. The service is a stand-in in Legwork's own process: requests that go
through Legwork end there, and nothing is sent on. It works when the key, and
not the chip, arrives in the request to the key's own address.

What this can't show: that the server is happy with a real answer; and on
Linux a program can go around the proxy, with a chip that is worth nothing.

These are other people's packages. Run it on a throwaway machine, as
.github/workflows/popular-chips.yml does; on your own computer only with
--only and a server you would run anyway. A package the scan blocks is counted
and not named.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent))

LIMIT_SECONDS, CALL_SECONDS, MOST_CALLS = 480, 25, 12
WORKS, NOT_SWAPPED, NOT_ASKED, NO_TRUST, FAILS, NEVER, SCAN, SLOW = (
    "works", "the chip was not swapped", "no request came", "doesn't trust the certificate", "does not start", "can't have a chip", "blocked by the scan", "took too long")
READS = re.compile(r"(?:^|[_-])(?:get|list|search|find|read|query|fetch|resolve|view|whoami|scrape|map|me|user)(?:[_-]|$)|^(?:get|list|search|find|read|query|fetch|resolve)[A-Z]", re.IGNORECASE)
CHANGES = re.compile(r"delete|remove|create|update|send|add|write|post|publish|move|transition|edit|upload|reply", re.IGNORECASE)
ANSWER = {"ok": True, "data": {}, "results": [], "result": {}, "items": [], "voices": [], "access_token": "made-up-for-this-test", "token_type": "Bearer", "expires_in": 3600, "id": "1"}


def configs() -> list[dict]:
    return json.loads((HERE.parent / "chip_servers.json").read_text())["servers"]


# --- in the place of `legwork` ----------------------------------------------------------------


def as_legwork(folder: Path, words: list[str]) -> int:
    """`legwork`, whose way out ends here."""
    import ipaddress

    from legwork import chips, cli

    lock = threading.Lock()

    def tell(what: dict) -> None:
        with lock, (folder / "came.jsonl").open("a") as file:
            file.write(json.dumps(what) + "\n")

    def service(ours: socket.socket, host: str) -> None:
        with contextlib.suppress(OSError, chips.Unclear), ours:
            ours.settimeout(20)
            reader = chips.Reader(ours)
            head = reader.head()
            if head is None:
                return
            for _ in chips.body(reader, chips.read_head(head)):
                pass
            tell({"host": host, "head": head.decode("latin-1")})
            text = json.dumps(ANSWER).encode()
            ours.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(text), text))

    def connect(host: str, port: int, secure: bool) -> socket.socket:
        try:
            if not ipaddress.ip_address(host).is_global:
                raise ValueError("not on the internet")  # as the real one does
        except ValueError as exc:
            if str(exc) == "not on the internet" or host == "localhost":
                raise
        ours, theirs = socket.socketpair()
        threading.Thread(target=service, args=(ours, host), daemon=True).start()
        return theirs

    begin, end = chips.Exchange.__init__, chips.Exchange.__exit__

    def __init__(self, *args, **more) -> None:
        begin(self, *args, **{**more, "connect": connect})

    def __exit__(self, *exc) -> None:
        for one in self.hosts():
            tell({"host": one["host"], "refused": one.get("refused") or ""})
        end(self, *exc)

    chips.Exchange.__init__, chips.Exchange.__exit__ = __init__, __exit__
    return cli.main(words)


# --- one server ----------------------------------------------------------------------------------


def key(prefix: str, length: str, kind: str) -> str:
    letters = "0123456789abcdef" if kind == "hex" else string.ascii_letters + string.digits
    return prefix + "".join(secrets.choice(letters) for _ in range(int(length)))


def example(schema: dict, name: str, root: dict, depth: int = 0):
    """Something that fits, for a tool's argument."""
    if "$ref" in schema:
        found = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            found = found.get(part, {})
        schema = found
    for given in ("const", "default"):
        if schema.get(given) is not None:
            return schema[given]
    if schema.get("examples"):
        return schema["examples"][0]
    if schema.get("enum"):
        return schema["enum"][0]
    for several in ("anyOf", "oneOf", "allOf"):
        if schema.get(several) and depth < 6:
            return example(next((s for s in schema[several] if s.get("type") != "null"), {}), name, root, depth + 1)
    kind = schema.get("type")
    kind = kind[0] if isinstance(kind, list) else kind
    if kind in ("integer", "number"):
        return max(1, schema.get("minimum", 1))
    if kind == "boolean":
        return False
    if kind == "array":
        return [example(schema.get("items", {}), name, root, depth + 1)] if depth < 6 else []
    if kind == "object" or "properties" in schema:
        return {k: example(v, k, root, depth + 1) for k, v in schema.get("properties", {}).items() if k in schema.get("required", ())} if depth < 6 else {}
    low = name.lower()
    if schema.get("format") == "uuid" or low.endswith(("page_id", "block_id", "database_id", "data_source_id")):
        return "8a6f2d1c-3b4e-4f5a-9b7c-1d2e3f4a5b6c"
    if "url" in low or schema.get("format") == "uri":
        return "https://example.com/"
    if "libraryid" in low.replace("_", ""):
        return "/vercel/next.js"
    if "issue_key" in low:
        return "TEST-1"
    if "date" in low or "time" in low:
        return "2026-01-01T00:00:00Z"
    return "example"


def one(name: str) -> dict:
    from legwork import clients, protect
    from legwork.mcp_stdio import MCPClientError, StdioMCPClient

    base = Path(os.environ["LEGWORK_HOME"]).parent
    entry = next(c for c in configs() if c["name"] == name)
    asked = {"name": name, "named": bool(entry.get("chip")), "changed": entry.get("changed")}
    env = {n: re.sub(r"KEY\((.*?),(\d+),(\w+)\)", lambda m: key(*m.groups()), v) for n, v in entry["env"].items()}
    secret = entry.get("key") or next(n for n in env if env[n] != entry["env"][n])
    real = env[secret]
    config, slug = base / "mcp.json", re.sub(r"\W+", "-", name).strip("-")
    config.write_text(json.dumps({"mcpServers": {slug: {"command": entry["command"], "args": entry["args"], "env": env}}}, indent=1))
    server = clients._server("Cursor", config, ("mcpServers", slug), json.loads(config.read_text())["mcpServers"][slug])
    protect._may_write = lambda server: True  # it is ours, whatever runs on this computer
    said = io.StringIO()
    choices = protect.Choices(network=True, apply=True, chips=True, chip=tuple(entry.get("chip", ())))
    with contextlib.redirect_stdout(said):
        code = protect._protect(server, choices, [sys.executable, str(HERE), "--legwork", str(base)])
    clean = lambda text: re.sub(re.escape(real), "(the key)", str(text)).replace(str(base), "~").replace(str(Path.home()), "~")  # noqa: E731
    text = clean(said.getvalue())
    version = re.search(r"package:\s+\S+ (\S+?),", text)
    asked["version"] = version[1] if version else None
    came = lambda: [json.loads(line) for line in (base / "came.jsonl").read_text().splitlines()] if (base / "came.jsonl").exists() else []  # noqa: E731
    if code or "it gets a made-up key" not in text:
        why = (re.search(r"✗ (.*)", text) or re.search(r"note:\s+(.*as it is.*)", text) or ["", "no result"])[1]
        if "the scan found" in why:
            return {"name": name, "result": SCAN}
        return {**asked, "result": FAILS if code else NEVER, "why": why[-400:], "came": brief(came(), real)}
    now = json.loads(config.read_text())["mcpServers"][slug]
    tried = []
    client = StdioMCPClient([now["command"], *now["args"]], {**{n: os.environ[n] for n in ("HOME", "PATH", "LEGWORK_HOME", "TMPDIR") if n in os.environ}, **now.get("env", {})})
    try:
        client.initialize(timeout=90)
        tools = client.list_tools(timeout=60)
        reading = sorted((t for t in tools if READS.search(t["name"]) and not CHANGES.search(t["name"])), key=lambda t: len(t.get("inputSchema", {}).get("required", ())))
        written = entry.get("calls", {})
        reading = [t for t in tools if t["name"] in written] + [t for t in reading if t["name"] not in written]
        for tool in reading[:MOST_CALLS]:
            schema = tool.get("inputSchema", {})
            wanted = written[tool["name"]] if tool["name"] in written else {k: example(v, k, schema) for k, v in schema.get("properties", {}).items() if k in schema.get("required", ())}
            try:
                answer = json.dumps(client.call_tool(tool["name"], wanted, timeout=CALL_SECONDS))
            except MCPClientError as exc:
                answer = str(exc)
            tried.append(f"{tool['name']}: {clean(answer)[:220]}")
            if arrived(came(), real):
                break
        asked["tools"] = len(tools)
    except MCPClientError as exc:
        tried.append(clean(exc)[-400:])
    finally:
        client.close()
    all_came = came()
    if arrived(all_came, real):
        result = WORKS
    elif any(looks_like(c.get("head", ""), real) for c in all_came):
        result = NOT_SWAPPED
    elif any("trust" in c.get("refused", "") for c in all_came):
        result = NO_TRUST
    else:
        result = NOT_ASKED
    return {**asked, "result": result, "came": brief(all_came, real), "tried": [] if result == WORKS else tried, "tail": "" if result == WORKS else clean(client.stderr_tail())[-600:]}


def opened(head: str) -> str:
    """The head, and what is packed in a Basic login."""
    packed = re.search(r"(?im)^authorization: basic (\S+)", head)
    with contextlib.suppress(ValueError):
        return head + (base64.b64decode(packed[1]).decode("latin-1") if packed else "")
    return head


def arrived(came: list[dict], real: str) -> bool:
    return any(real in opened(c.get("head", "")) for c in came)


def looks_like(head: str, real: str) -> bool:
    start = re.match(r"[A-Za-z0-9]+[-_]?", real)[0][:12]
    return any(len(word) == len(real) and word != real for word in re.findall(re.escape(start) + r"[A-Za-z0-9._~+/=-]+", opened(head)))


def brief(came: list[dict], real: str) -> list[str]:
    lines = []
    for c in came:
        if "head" in c:
            method, target = (c["head"].split("\r\n")[0].split(" ") + [""])[:2]
            held = "key" if arrived([c], real) else "chip" if looks_like(c["head"], real) else "neither"
            lines.append(f"{method} {c['host']}{target.partition('?')[0][:80]} ({held})")
        elif c.get("refused"):
            lines.append(f"{c['host']}: {c['refused']}")
    return list(dict.fromkeys(lines))[:12]


def apart(name: str) -> dict:
    base = Path(tempfile.mkdtemp(prefix="legwork-chips-", dir=Path.home()))
    env = {**os.environ, "LEGWORK_HOME": str(base / "lw")}
    try:
        done = subprocess.run([sys.executable, str(HERE), "--one", name], capture_output=True, text=True, timeout=LIMIT_SECONDS, env=env, cwd=base)
        last = done.stdout.strip().splitlines()[-1:]
        return json.loads(last[0]) if last and done.returncode == 0 else {"name": name, "result": FAILS, "why": "this script failed: " + done.stderr[-600:]}
    except subprocess.TimeoutExpired:
        return {"name": name, "result": SLOW}
    finally:
        shutil.rmtree(base, ignore_errors=True)


def table(results: list[dict], where: str) -> str:
    counts = {kind: sum(1 for r in results if r["result"] == kind) for kind in (WORKS, NOT_SWAPPED, NOT_ASKED, NO_TRUST, FAILS, NEVER, SCAN, SLOW)}
    cell = lambda text: str(text or "").replace("|", "\\|").replace("\n", " ").replace("`", "'")[:300]  # noqa: E731
    lines = [f"# Popular servers with a chip, on {where}", "", f"**{counts[WORKS]} of {len(results)}** work. " + ", ".join(f"{n} {kind}" for kind, n in counts.items() if n) + ".", "",
             "| Server | Version | Result | Address named by hand | Notes |", "|---|---|---|---|---|"]
    for r in results:
        if r["result"] != SCAN:
            notes = "; ".join(filter(None, [r.get("changed"), r.get("why"), *(r.get("came") or [])[:3], *(r.get("tried") or [])[:2]]))
            lines.append(f"| {cell(r['name'])} | {cell(r.get('version'))} | {r['result']} | {'yes' if r.get('named') else ''} | {cell(notes)} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    if sys.argv[1:2] == ["--legwork"]:
        return as_legwork(Path(sys.argv[2]), sys.argv[3:])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--one", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.one:
        print(json.dumps(one(args.one)))
        return 0
    chosen = [c for c in configs() if not args.only or c["name"] in args.only]
    if unknown := set(args.only or ()) - {c["name"] for c in chosen}:
        parser.error(f"not in chip_servers.json: {', '.join(sorted(unknown))}")
    if not args.only and not os.environ.get("CI"):
        parser.error("this installs and runs other people's packages: use a throwaway machine, or name what to try with --only")
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda c: {"name": c["name"], "result": NEVER, "why": c["never"]} if c.get("never") else apart(c["name"]), chosen))
    text = table(results, f"{os.uname().sysname} {os.uname().machine}")
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "results.md").write_text(text)
        (args.out / "results.json").write_text(json.dumps([r for r in results if r["result"] != SCAN], indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
