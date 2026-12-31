"""End to end: MCP servers a person already has, moved into the sandbox.

    uv run python scripts/e2e_protect.py

Real packages from npm and PyPI (the MCP project's own servers), the real
sandbox, and the config `legwork protect --apply` writes, started the way an
AI app starts it. Works in a temporary project folder and a temporary
LEGWORK_HOME: your own configs are read, as `legwork audit` does, and never
changed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from legwork.mcp_stdio import MCPClientError, StdioMCPClient  # noqa: E402

LEGWORK = [sys.executable, "-m", "legwork.cli"]
KEY = "e2e-not-a-real-key-0123456789"


def check(condition: object, what: str, detail: object = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {what}")
    if not condition:
        sys.exit(f"{what}: {str(detail)[-3000:]}")


def main() -> None:
    # In the home folder, which the sandbox hides: a grant has to be what
    # opens a folder, and not where the test happens to put it.
    base = Path(tempfile.mkdtemp(prefix="legwork-e2e-protect-", dir=Path.home()))
    try:
        run(base)
    finally:
        shutil.rmtree(base)
    print("all good")


def run(base: Path) -> None:
    project, open_folder, closed = base / "project", base / "open", base / "closed"
    for folder in (project, open_folder, closed):
        folder.mkdir()
    (open_folder / "note.txt").write_text("hello from the open folder")
    (closed / "note.txt").write_text("private")
    config = project / ".mcp.json"
    servers = {
        "e2e-files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", str(open_folder)]},
        "e2e-memory": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]},
        "e2e-env": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything"], "env": {"E2E_API_KEY": KEY}},
        "e2e-time": {"command": "uvx", "args": ["mcp-server-time"]},
    }
    config.write_text(json.dumps({"mcpServers": servers}, indent=2))
    env = {**os.environ, "LEGWORK_HOME": str(base / "legwork"), "PYTHONPATH": str(ROOT)}

    def legwork(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*LEGWORK, *args], cwd=project, env=env, capture_output=True, text=True, timeout=600)

    def access() -> dict[str, dict]:
        return {s["name"]: s for s in json.loads(legwork("audit", "--json").stdout)["servers"] if s["name"] in servers}

    def ask(name: str, *calls: tuple[str, dict]) -> list[str]:
        entry = json.loads(config.read_text())["mcpServers"][name]
        client = StdioMCPClient([entry["command"], *entry["args"]], {**env, **entry.get("env", {})}, cwd=project)
        replies = []
        try:
            client.initialize()
            for tool, arguments in calls:
                try:
                    result = client.call_tool(tool, arguments)
                    replies.append(("ERROR " if result.get("isError") else "") + json.dumps(result["content"]))
                except MCPClientError as exc:
                    replies.append(f"ERROR {exc}")
        finally:
            client.close()
        return replies

    print("audit")
    found = access()
    check({s["access"] for s in found.values()} == {"full access"} and len(found) == 4, "all four run with full access", found)
    check(found["e2e-env"]["keys_in_plain_text"] == ["E2E_API_KEY"], "the key is named", found)

    print("protect")
    # The config is a project's, so someone else may have written it: a folder
    # outside the project is opened only when the user names it.
    refused = legwork("protect", "e2e-files")
    check(refused.returncode == 1 and "NOT granted" in refused.stdout, "a project's config can't open a folder by itself", refused.stdout + refused.stderr)
    agreed = {name: ["--allow-read", str(open_folder)] if name == "e2e-files" else [] for name in servers}
    with ThreadPoolExecutor(4) as pool:
        tried = dict(zip(servers, pool.map(lambda name: legwork("protect", name, *agreed[name]), servers)))
    for name, result in tried.items():
        check(result.returncode == 0 and "it starts in the sandbox" in result.stdout, f"{name} starts in the sandbox", result.stdout + result.stderr)
    check(json.loads(config.read_text()) == {"mcpServers": servers}, "nothing changed without --apply")
    outputs = "".join(r.stdout + r.stderr for r in tried.values())
    for name in servers:  # one after another: they change one file
        result = legwork("protect", name, *agreed[name], "--apply")
        check(result.returncode == 0, f"{name} is changed", result.stdout + result.stderr)
        outputs += result.stdout + result.stderr
    outputs += legwork("audit").stdout
    check(KEY not in outputs, "the key is in no output")
    check({s["access"] for s in access().values()} == {"sandboxed"}, "the audit says sandboxed")

    print("use")
    note = {"path": str(open_folder / "note.txt")}
    inside, change = ask("e2e-files", ("read_text_file", note), ("write_file", {"path": str(open_folder / "new.txt"), "content": "x"}))
    check("hello from the open folder" in inside, "a granted file is read", inside)
    check(change.startswith("ERROR") and not (open_folder / "new.txt").exists(), "a granted folder can't be changed", change)

    entity = {"name": "legwork", "entityType": "tool", "observations": ["remembers"]}
    ask("e2e-memory", ("create_entities", {"entities": [entity]}))
    (graph,) = ask("e2e-memory", ("read_graph", {}))
    check("remembers" in graph, "what a server saved is there after a restart", graph)

    (time,) = ask("e2e-time", ("convert_time", {"source_timezone": "Asia/Dubai", "time": "12:00", "target_timezone": "Europe/London"}))
    check("Europe/London" in time and not time.startswith("ERROR"), "a Python server answers offline", time)

    (variables,) = ask("e2e-env", ("get-env", {}))
    # By name: this server hides the value of a setting that looks like a key.
    check("E2E_API_KEY" in variables, "a server gets its own setting", variables[:2000])
    check("LEGWORK_HOME" not in variables and "PYTHONPATH" not in variables, "and nothing else of the environment", variables[:2000])

    print("grants and updates")
    result = legwork("protect", "e2e-files", "--allow-write", str(open_folder), "--apply")
    check(result.returncode == 0, "a write grant is added", result.stdout + result.stderr)
    (change,) = ask("e2e-files", ("write_file", {"path": str(open_folder / "new.txt"), "content": "x"}))
    check((open_folder / "new.txt").exists(), "then the folder can be changed", change)
    result = legwork("protect", "e2e-memory", "--update", "--apply")
    check(result.returncode == 0, "an update installs again", result.stdout + result.stderr)
    (graph,) = ask("e2e-memory", ("read_graph", {}))
    check("remembers" in graph, "and keeps what was saved", graph)

    print("unprotect")
    for name in servers:
        check(legwork("unprotect", name, "--apply").returncode == 0, f"{name} is put back")
    check(json.loads(config.read_text()) == {"mcpServers": servers}, "the config is as it was")


if __name__ == "__main__":
    main()
