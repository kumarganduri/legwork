"""The `legwork` command.

    legwork <repo>          build an MCP wrapper for a GitHub repo
    legwork build <repo>    same, spelled out
    legwork serve <repo>    run the built wrapper as an MCP server over stdio
    legwork find "<what you need>"
                            search GitHub for tools that do it, with facts to choose by
    legwork hub [--allow-read PATH]... [--allow-net]
                            one MCP server through which your AI finds, installs
                            and uses tools on demand, within the limits you set
    legwork clean [<repo>] [--all] [--dry-run]
                            free disk space: old and failed builds (a build
                            with PyTorch is several GB)
    legwork contribute <repo> [--out DIR]
                            write the built wrapper + manifest as a public-cache
                            entry (default DIR: ./cache), ready for a PR
    legwork scan <repo> [--commit SHA] [--json]
                            what the pre-install scan finds in a repo, as a
                            receipt; installs and runs nothing
    legwork audit [--json]  what every MCP server set up on this computer can reach
    legwork protect NAME [--apply]
                            move one of them into the sandbox (unprotect undoes it)
    legwork run [--allow-read PATH]... -- COMMAND
                            start any local MCP server in the sandbox

`build` needs LEGWORK_LLM_ENDPOINT / LEGWORK_LLM_API_KEY / LEGWORK_LLM_MODEL
set (an OpenAI-compatible endpoint). `serve` needs no model at all — it's
what an MCP client (Claude Code, Cursor, Claude Desktop) launches.

`serve` never writes to stdout itself: stdout is the MCP transport, and a
stray line would corrupt the client's stream. Errors go to stderr.
"""

from __future__ import annotations

import argparse
import difflib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import textwrap
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from legwork import (  # noqa: F401 — cache_reader/repo_fetcher kept as patch points for tests
    builder,
    cache_reader,
    cache_writer,
    local_store,
    receipts,
    repo_fetcher,
    retry_loop,
    sandbox_runner,
)
from legwork.repo_fetcher import (
    InvalidRepoURLError,
    RepoAccessError,
    RepoNotFoundError,
    RepoRef,
    parse_repo_url,
)

# Runs inside the sandbox with the wrapper's own venv Python. Legwork's
# code, not the model's: it loads wrapper.py WITHOUT running its __main__
# self-test, finds the FastMCP server object, and runs it on stdio. So
# serving works without the model having written any startup code.
_SERVE_LAUNCHER = """\
import importlib.util, sys
from mcp.server.fastmcp import FastMCP
path = sys.argv[1]
spec = importlib.util.spec_from_file_location("legwork_wrapper", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
servers = [v for v in vars(module).values() if isinstance(v, FastMCP)]
if len(servers) != 1:
    sys.exit(f"legwork serve: expected one FastMCP server in {path}, found {len(servers)}")
servers[0].run()
"""

def _err(message: str) -> None:
    print(f"legwork: {message}", file=sys.stderr)


# The PyPI name. `legwork` there is an unrelated astrophysics package.
DIST_NAME = "legwork-mcp"


def _in_uvx_env() -> bool:
    # uvx runs tools from a throwaway environment in uv's cache, which
    # `uv cache clean` deletes: never hand that path to an MCP client.
    return "archive-v0" in Path(sys.prefix).parts


def _install_source() -> str | None:
    """Where this install came from (PEP 610 direct_url.json) in a form
    `uvx --from` accepts, or None when it came from PyPI."""
    try:
        raw = importlib.metadata.distribution(DIST_NAME).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None
    if not raw:
        return None
    info = json.loads(raw)
    url = info["url"]
    if "vcs_info" in info:
        revision = info["vcs_info"].get("requested_revision")
        return f"{info['vcs_info']['vcs']}+{url}" + (f"@{revision}" if revision else "")
    if url.startswith("file://"):
        return urllib.parse.unquote(urllib.parse.urlparse(url).path)
    return url


def _self_command() -> list[str]:
    """How an MCP client should launch this same legwork install."""
    if _in_uvx_env():
        uvx = shutil.which("uvx") or "uvx"
        source = _install_source()
        return [uvx, "--from", source, "legwork"] if source else [uvx, DIST_NAME]
    argv0 = sys.argv[0]
    if argv0.endswith(".py"):  # python -m legwork.cli, or the file directly
        return [sys.executable, "-m", "legwork.cli"]
    # Absolute, since MCP clients launch from their own working directory.
    # abspath, not resolve(): keep ~/.local/bin/legwork rather than
    # following its symlink into uv's tool folder.
    return [os.path.abspath(shutil.which(argv0) or argv0)]


def _server_name(ref: RepoRef) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", ref.repo.lower()).strip("-") or "legwork-tool"


def _print_connect_instructions(ref: RepoRef) -> None:
    # With no grant every file in your home folder reads as "not found", so
    # the example grants one folder (fresh QA, 2026-10-03).
    launch = [*_self_command(), "serve", ref.slug]
    downloads = str(Path.home() / "Downloads")
    name = _server_name(ref)
    config = {"mcpServers": {name: {"command": launch[0], "args": [*launch[1:], "--allow-read", downloads]}}}
    print("\nConnect it to Claude Code (it can read only the folder you name, read-only; add --allow-net if it needs the internet):")
    print(f"  claude mcp add {name} -- {shlex.join(launch)} --allow-read ~/Downloads")
    print("\nOr add this to any MCP client's config (Claude Desktop, Cursor):")
    print(json.dumps(config, indent=2))


def _progress(message: str) -> None:
    print(f"  {message}", file=sys.stderr)


def _ask_in_terminal(ref: RepoRef) -> Callable[[str], None]:
    """Shows the install command a model wrote and runs it only on a yes
    typed in the terminal (issue #4)."""
    def approve(command: str) -> None:
        print(f"\nThe model wrote this install command for {ref.slug}. None of it has run yet. It runs in the "
              "sandbox, with network on to download packages and none of your files:\n", file=sys.stderr)
        for line in command.splitlines():
            print(f"    {line}", file=sys.stderr)
        # A typed or piped "y" (`echo y | legwork build ...`) is a yes; no
        # input at all is a no.
        try:
            answer = input("\nRun it? [y/N] ")
        except (EOFError, OSError):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            raise retry_loop.InstallNotApproved("you declined it")
        builder.record_approval(ref, command, "legwork build")
    return approve


def cmd_build(repo: str, use_cache: bool = True) -> int:
    try:
        ref = parse_repo_url(repo)
    except InvalidRepoURLError as exc:
        _err(str(exc))
        return 1
    outcome = builder.build(ref, use_cache=use_cache, progress=_progress, approve=_ask_in_terminal(ref))
    if not outcome.ok:
        _err(outcome.error)
        for line in outcome.attempt_lines:
            print(f"  {line}", file=sys.stderr)
        if outcome.log_path:
            print(f"  Full error output: {outcome.log_path}", file=sys.stderr)
        return 1
    record = outcome.record
    if outcome.from_cache:
        print(f"\nInstalled the cached MCP wrapper for {ref.slug}; it passed its self-test here.")
    else:
        print(f"\nBuilt an MCP wrapper for {ref.slug} on attempt {outcome.attempts} of {retry_loop.MAX_WRAPPER_ATTEMPTS}.")
    print(f"  What it wraps: {record.entrypoint}")
    size = local_store.human_size(local_store.disk_usage(Path(record.attempt_dir).parent))
    print(f"  Saved to: {record.attempt_dir} ({size})")
    _print_connect_instructions(ref)
    return 0


def cmd_serve(repo: str, allow_read: list[str] | None = None, allow_net: bool = False) -> int:
    try:
        ref = parse_repo_url(repo)
        record = local_store.load_current(ref)
        grants = sandbox_runner.check_read_grants(allow_read or [])
    except (InvalidRepoURLError, local_store.NoBuildError, sandbox_runner.SandboxGrantError) as exc:
        _err(str(exc))
        return 1
    python = Path(record.python_path)
    env = {"PATH": f"{python.parent}:{sandbox_runner.MINIMAL_PATH}"}
    try:
        sandbox_runner.exec_serve(
            [str(python), "-c", _SERVE_LAUNCHER, record.wrapper_path],
            Path(record.attempt_dir),
            env,
            allow_read=grants,
            allow_network=allow_net,
            notify_fd=_notify_fd(),
        )
    except sandbox_runner.SandboxUnavailableError as exc:
        _err(str(exc))
        return 1
    return 0  # pragma: no cover — exec_serve replaces this process


def cmd_serve_registry(argv: list[str]) -> int:
    """The hub's own step for starting a registry server: one build, in the
    same sandbox as `legwork serve`, always without network. Not a command
    for people: the hub checks the removal list and the server's tools, and
    this does not, so it isn't in the help."""
    from legwork import registry, registry_store

    parser = argparse.ArgumentParser(prog="legwork serve-registry")
    parser.add_argument("identifier")
    parser.add_argument("build")
    parser.add_argument("--allow-read", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        ref = registry.parse_identifier(args.identifier)
        if not isinstance(ref, registry.RegistryRef):
            raise InvalidRepoURLError(f"{ref.slug} is not a registry server")
        start = registry_store.launch(registry_store.load(ref, args.build), registry_store.Machine())
        grants = sandbox_runner.check_read_grants(args.allow_read)
        sandbox_runner.exec_serve(
            start.command, start.app, {"PATH": start.path}, allow_read=(*grants, *start.read_only), notify_fd=_notify_fd(),
        )
    except (InvalidRepoURLError, registry_store.StoreError, sandbox_runner.SandboxGrantError, sandbox_runner.SandboxUnavailableError) as exc:
        _err(str(exc))
        return 1
    return 0  # pragma: no cover — exec_serve replaces this process


def _registry_server(name: str):
    """The registry package `name` stands for, or None when it is a repo.
    Raises InvalidRepoURLError for a registry name that is malformed."""
    from legwork import registry

    if not name.strip().startswith(registry.IDENTIFIER_PREFIX):
        return None
    return registry.parse_identifier(name)


def _notify_fd() -> int | None:
    """The socket the hub passed for its seccomp listener (Linux), if any:
    a number in the environment, accepted only if it names a socket."""
    import stat

    from legwork import seccomp_notify

    value = os.environ.pop(seccomp_notify.FD_ENV, "")
    try:
        fd = int(value)
        return fd if stat.S_ISSOCK(os.fstat(fd).st_mode) else None
    except (ValueError, OSError):
        return None


_CONTRIBUTE_ERRORS = (
    InvalidRepoURLError,
    RepoAccessError,
    local_store.NoBuildError,
    cache_writer.VerbatimCopyDetectedError,
    cache_writer.SmokeTestFailedError,
    cache_writer.SecretScrubTriggeredError,
    sandbox_runner.SandboxUnavailableError,
)


def cmd_contribute(repo: str, out: Path) -> int:
    try:
        ref = parse_repo_url(repo)
        record = local_store.load_current(ref)
        print(f"Checking the {ref.slug} wrapper and re-running its self-test", file=sys.stderr)
        entry = cache_writer.write_entry(ref, record, out)
    except _CONTRIBUTE_ERRORS as exc:
        _err(f"{type(exc).__name__}: {exc}")
        return 1

    print(f"\nWrote a cache entry for {ref.slug} to {entry.path}/")
    print("  wrapper.py, manifest.json")
    if entry.manifest["license_flag"]:
        print(f"  License flag: {entry.manifest['license_flag']}")
    for warning in entry.warnings:
        print(f"  Warning: {warning}")
    print("\nOpen a PR to the Legwork repo with that folder under cache/. PR description:\n")
    print(entry.pr_description, end="")
    return 0


def cmd_find(query: str) -> int:
    from legwork import discovery

    try:
        print(discovery.describe(discovery.find(query)))
    except discovery.DiscoveryError as exc:
        _err(str(exc))
        return 1
    print(f"\nBuild one with: {local_store.command_name()} owner/repo")
    return 0


def cmd_hub(allow_read: list[str] | None, allow_net: bool, outputs_to: str | None = None, inspect_only: bool = False) -> int:
    from legwork import hub, outputs

    try:
        limits = sandbox_runner.check_read_grants(allow_read or [])
        # Inspect-only (for MCP directories that list a server's tools from a
        # container where the sandbox can't run): the hub starts, but installs
        # nothing, so nothing ever runs unsandboxed.
        if not inspect_only:
            sandbox_runner._check_backend_available()
    except (sandbox_runner.SandboxGrantError, sandbox_runner.SandboxUnavailableError) as exc:
        _err(str(exc))
        return 1
    if outputs_to and outputs_to.strip().lower() == "off":
        outputs_dir = None
    else:
        outputs_dir = Path(outputs_to).expanduser().resolve() if outputs_to else outputs.DEFAULT_DIR
    return hub.run(limits, allow_net, outputs_dir, inspect_only)


def _show_registry(ref) -> int:
    from legwork import registry, registry_store

    try:
        install = registry_store.current(ref)
        entry = install.entry()
    except registry_store.StoreError as exc:
        removal = registry_store.removed(ref)
        _err(str(registry_store.removed_error(ref, removal)) if removal else str(exc))
        return 1
    language = "Node" if ref.kind == registry.NPM else "Python"
    runtime = registry.runtime_key(ref.kind, install.runtime)
    system, _ = registry_store.this_platform()
    outcomes = next((run["outcomes"] for run in entry["measured"]
                     if (run["os"], registry.runtime_key(ref.kind, run["runtime"])) == (system, runtime)), {})
    if ref.kind == registry.NPM:
        locked = [f"{path.rsplit('node_modules/', 1)[-1]} {package.get('version', '?')}"
                  for path, package in entry["lock"]["package_lock"]["packages"].items() if path]
    else:
        locked = [file["url"].rsplit("/", 1)[-1] for file in registry_store.wheels_for(entry["lock"], *registry_store.this_platform(), runtime)]
    # Text from the index is a stranger's: made safe for a terminal.
    plain = registry_store.clip
    print(f"{ref.slug} {install.version}, installed {install.installed_at}")
    print(f"  servers:  {plain(', '.join(entry['servers']))}")
    print(f"  measured: by Legwork {entry['legwork']}; installed with {language} {install.runtime}")
    print(f"  folder:   {str(install.app).replace(str(Path.home()), '~', 1)}")
    print(f"  tools:    {len(registry.definitions_on(entry, runtime))}, with what each came to when CI called it once, offline, with sample arguments")
    for tool in registry.definitions_on(entry, runtime):
        print(f"    {tool['name']}: {outcomes.get(tool['name'], 'not called')}")
    print(f"  files:    {len(locked)} packages, each checked by its hash")
    for package in sorted(map(plain, locked)):
        print(f"    {package}")
    print(f"  install reached: {len(install.hosts)} hosts (npm's or pip's own requests)")
    for host in install.hosts:
        print(f"    {host}")
    print(f"  full history: {local_store.command_name()} log {ref.slug}")
    return 0


def cmd_show(repo: str) -> int:
    """The build record for one tool, to inspect it or compare two builds (issue #4)."""
    try:
        server = _registry_server(repo)
        if server is not None:
            return _show_registry(server)
        ref = parse_repo_url(repo)
        record = local_store.load_current(ref)
    except (InvalidRepoURLError, local_store.NoBuildError) as exc:
        _err(str(exc))
        return 1
    home = str(Path.home())
    print(f"{record.repo}, built {record.built_at}")
    print(f"  commit:   {record.commit_sha or 'not recorded (built before 0.7.12)'}  (cloned and scanned; the install may come from a package index)")
    print(f"  wrapper:  sha256 {record.wrapper_sha256 or 'not recorded'}, by {record.model}")
    print(f"  folder:   {record.attempt_dir.replace(home, '~', 1)}")
    print("  install:")
    for line in record.install_command.splitlines() or ["(none)"]:
        print(f"    {line}")
    print(f"  packages: {len(record.packages)}" + ("" if record.packages else " recorded"))
    for package in record.packages:
        print(f"    {package}")
    complete = "complete" if record.install_hosts_complete else "through Legwork's proxy; code that opens its own connections isn't listed"
    print(f"  install reached: {len(record.install_hosts)} hosts ({complete})")
    for host in record.install_hosts:
        print(f"    {host}")
    print(f"  full history: {local_store.command_name()} log {record.repo}")
    return 0


def cmd_log(repo: str) -> int:
    """A tool's append-only record: every install's hosts, kept outside the
    sandbox (issue #5)."""
    from legwork import netlog, registry_store

    try:
        ref = _registry_server(repo)
        path = registry_store.records_path(ref) if ref is not None else None
        if ref is None:
            ref = parse_repo_url(repo)
            path = local_store.records_path(ref)
    except InvalidRepoURLError as exc:
        _err(str(exc))
        return 1
    entries = netlog.read_records(path)
    if not entries:
        print(f"Nothing recorded for {ref.slug} yet (records start with Legwork 0.7.12).")
        return 0
    for entry in entries:
        if entry.get("event") == "approve":
            print(f"{entry.get('time', '?')}  install command approved ({entry.get('how', '?')}), before it ran:")
            for line in str(entry.get("command", "")).splitlines():
                print(f"    {line}")
            continue
        if entry.get("event") == "serve":
            print(f"{entry.get('time', '?')}  {entry.get('tool', '?')}: the sandbox blocked")
            for item in entry.get("blocked") or []:
                print(f"    {item.get('what', '?')}" + (f" (x{item['count']})" if item.get("count", 1) > 1 else ""))
            continue
        outcome = "succeeded" if entry.get("success") else "failed"
        scope = "complete" if entry.get("complete") else "through Legwork's proxy"
        print(f"{entry.get('time', '?')}  {entry.get('event', '?')} ({entry.get('source', '?')}) {outcome}; hosts reached, {scope}:")
        for host in entry.get("hosts") or []:
            if host.get("refused"):
                print(f"    {host['host']}:{host['port']}  refused: {host['refused']}")
            else:
                print(f"    {host['host']}:{host['port']}  {host.get('connections', 0)} connections, "
                      f"{host.get('bytes_out', 0)} bytes out, {host.get('bytes_in', 0)} in")
        if not entry.get("hosts"):
            print("    none")
    return 0


def cmd_clean(repo: str | None, everything: bool, dry_run: bool) -> int:
    from legwork import registry_store

    ref = server = None
    if repo is not None:
        try:
            server = _registry_server(repo)
            ref = None if server is not None else parse_repo_url(repo)
        except InvalidRepoURLError as exc:
            _err(str(exc))
            return 1
    targets = local_store.cleanup_targets(ref, everything=everything) if server is None else []
    if ref is None:
        targets += registry_store.cleanup_targets(server, everything=everything)
    if repo is None:
        from legwork import guard

        targets += guard.cleanup_targets()
    if not targets:
        print("Nothing to clean.")
        return 0
    total = 0
    for target in targets:
        size = local_store.disk_usage(target)
        total += size
        shown = str(target).replace(str(Path.home()), "~", 1)
        print(f"  {'would remove' if dry_run else 'removed'} {shown} ({local_store.human_size(size)})")
        if not dry_run:
            shutil.rmtree(target)
    verb = "Would free" if dry_run else "Freed"
    print(f"{verb} {local_store.human_size(total)}.")
    if everything and not dry_run:
        # Most people use the hub, where asking again is all it takes (2026-10-10).
        print("Using the hub? Restart your AI client and ask again: the tool is reinstalled when needed. "
              f"Using `{local_store.command_name()} serve`? Rebuild first with `{local_store.command_name()} owner/repo`.")
    return 0


def cmd_scan(repo: str, commit: str | None, as_json: bool) -> int:
    """Clone a repo and print what the pre-install scan finds in it: the
    check an install runs, without installing anything or running any of the
    repo's code. The receipt goes to stdout; see receipts.exit_code."""
    try:
        ref = parse_repo_url(repo)
    except InvalidRepoURLError as exc:
        _err(str(exc))
        return 1
    version, now = _installed_version(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with tempfile.TemporaryDirectory(prefix="legwork-scan-") as work:
        try:
            clone = repo_fetcher.fetch(repo, Path(work) / "repo", commit).path
            receipt = receipts.build(clone, ref.slug, repo_fetcher.head_sha(clone), version, now)
        except (RepoAccessError, RepoNotFoundError, InvalidRepoURLError) as exc:
            receipt = receipts.incomplete(ref.slug, commit, version, now, str(exc))
    print(json.dumps(receipt.to_dict(), indent=2) if as_json else receipts.render_text(receipt))
    return receipts.exit_code(receipt)


def _full_sha(value: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{40}", value):
        raise argparse.ArgumentTypeError("give the full 40-character commit SHA")
    return value.lower()


def _installed_version() -> str:
    try:
        return importlib.metadata.version(DIST_NAME)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _first_words() -> str:
    """For who types the name alone: what to try first, all of it harmless."""
    me = local_store.command_name()
    lines = [("audit", "what your MCP servers can reach on this computer"), ("why", "why one of them doesn't start"), ("tools", "which of their tools you use, and what the others cost"),
             ("back", "which AI waits for you, and what was done meanwhile"), ("protect NAME", "try one in a sandbox; your config changes only with --apply"),
             ("check FOLDER", "what someone else's project would start here; or owner/repo")]
    return ("Legwork looks after the tools of your AI. To try first; none of these changes your settings:\n\n"
            + "\n".join(f"  {me + ' ' + name:{len(me) + 15}} {what}" for name, what in lines)
            + f"\n\nAll commands: {me} --help")


# Every command, in the order of the whole list: by what someone wants to do.
_COMMANDS = (
    ("The MCP servers you already have", ("audit", "why", "tools", "protect", "unprotect", "run")),
    ("What they did with your keys", ("acts", "allow", "undo")),
    ("Your AI at work", ("back",)),
    ("A project someone else wrote", ("check", "clone", "try", "lock", "dev")),
    ("Tools from GitHub for your AI", ("hub", "find", "build", "serve", "scan", "show", "log", "contribute")),
    ("Legwork itself", ("doctor", "clean")),
)


class _Parser(argparse.ArgumentParser):
    """The whole list of commands in groups: one long row is hard to read."""

    commands: dict[str, str] = {}

    def format_help(self) -> str:
        width = max(60, min(shutil.get_terminal_size().columns, 110))
        out = [f"usage: {self.prog} COMMAND ...", "", *textwrap.wrap(self.description or "", width)]
        for title, names in _COMMANDS:
            out += ["", f"{title}:"]
            for name in names:
                out += textwrap.wrap(self.commands[name], width, initial_indent=f"  {name:<12}", subsequent_indent=" " * 14)
        return "\n".join([*out, "", f"More on one of them: {self.prog} COMMAND --help", f"The version: {self.prog} --version", ""])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(_first_words())
        return 0
    if argv and argv[0] == "serve-registry":
        return cmd_serve_registry(argv[1:])
    commands = tuple(name for _, names in _COMMANDS for name in names)
    if argv and argv[0] not in (*commands, "-h", "--help", "-V", "--version"):
        if not argv[0].startswith("-") and "/" not in argv[0]:
            # "legwork doctr" said "Invalid repo URL: 'doctr'" (fresh QA, 2026-10-03)
            close = difflib.get_close_matches(argv[0], commands, n=1)
            hint = f"Did you mean `{local_store.command_name()} {close[0]}`? " if close else ""
            _err(f"unknown command {argv[0]!r}. {hint}Commands: {', '.join(commands)}; or give a repo as owner/repo.")
            return 2
        # `legwork <repo>` and `legwork --no-cache <repo>` shorthands
        argv.insert(0, "build")

    # A registry server is started only by the hub, which checks the removal
    # list and the server's tools first; and there is nothing to build.
    if len(argv) > 1 and argv[0] in ("build", "serve", "contribute", "scan"):
        named = next((arg for arg in argv[1:] if arg.startswith("registry:")), None)
        if named is not None:
            _err(f"{named} is a server from the MCP registry. `{local_store.command_name()} {argv[0]}` is for GitHub repos; ask your AI to install "
                 "it through `legwork hub`.")
            return 1

    # Everything after -- is a command of its own, whatever it looks like.
    server_command: list[str] = []
    if argv and argv[0] in ("run", "try", "lock", "dev") and "--" in argv:
        at = argv.index("--")
        argv, server_command = argv[:at], argv[at + 1:]

    parser = _Parser(
        prog=local_store.command_name(),
        description="See what your MCP servers can reach, and run them in a sandbox. Your AI can also find tools on GitHub and install them there.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"legwork {_installed_version()}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND", parser_class=argparse.ArgumentParser)
    audit = sub.add_parser("audit", help="what every MCP server set up in your AI apps can reach; starts and sends nothing")
    how = audit.add_mutually_exclusive_group()
    how.add_argument("--json", action="store_true", help="print it as JSON")
    how.add_argument("--share", action="store_true", help="print one line to post: counts only, no names")
    check_parser = sub.add_parser("check", help="what a project would run on your computer, before you open it; runs nothing",
                                  description="Reads a folder, or a repository on GitHub without unpacking it, and says what starts by itself when you open, install or work in it. "
                                              "Exit code 0: no warning sign. 1: a warning sign, something to look at, or a file that couldn't be read. 2: it couldn't be checked.")
    check_parser.add_argument("project", nargs="?", default=".", help="a folder, owner/repo or a github.com address (default: this folder)")
    check_parser.add_argument("--json", action="store_true", help="print it as JSON")
    check_parser.add_argument("--new-since", metavar="COMMIT", help="only what is new in a folder since a commit, such as origin/main, or ORIG_HEAD after a git pull")
    clone_parser = sub.add_parser("clone", help="git clone, for a repository that is checked first",
                                  description="Checks a repository on GitHub as `legwork check` does, and clones it when there is no warning sign.")
    clone_parser.add_argument("repo", help="owner/repo or a github.com address")
    clone_parser.add_argument("folder", nargs="?", help="where to put it (default: a folder with the repo's name)")
    clone_parser.add_argument("--anyway", action="store_true", help="clone it with a warning sign too")
    acts_parser = sub.add_parser("acts", help="what your MCP servers have done with their keys, and what was stopped")
    acts_parser.add_argument("server", nargs="?", help="only this one")
    acts_parser.add_argument("--json", action="store_true", help="print it as JSON")
    back_parser = sub.add_parser("back", help="you are back: what waits for you, and what your AI did meanwhile")
    back_parser.add_argument("--since", metavar="TIME", help="all of the last 30m, 2h or 1d, and not only since you last wrote")
    back_parser.add_argument("--all", action="store_true", help="in every folder, and not only in this one")
    back_parser.add_argument("--json", action="store_true", help="print it as JSON")
    undo_parser = sub.add_parser("undo", help="put back what a server changed with your key")
    undo_parser.add_argument("which", nargs="?", help="a number from the list, or `last`; without it, the list")
    undo_parser.add_argument("--since", metavar="TIME", help="all of the last 30m, 2h or 1d, the newest first")
    undo_parser.add_argument("--anyway", action="store_true", help="also where something was changed again since")
    allow_parser = sub.add_parser("allow", help="let a server do something that Legwork stopped")
    allow_parser.add_argument("server", help="as `legwork acts` shows it")
    allow_parser.add_argument("act", help="as `legwork acts` shows it, in quotes")
    allow_parser.add_argument("--not", dest="off", action="store_true", help="stop it from now on")
    lock_parser = sub.add_parser("lock", usage="%(prog)s [FOLDER] [--runs N] [--seconds N] [--reach ADDRESS] [--key NAME=ADDRESS] [--accept] [-- COMMAND]", help="write down what a project does, in legwork.lock",
                                 description="Runs a copy of the project in the sandbox and writes down which programs it starts and which addresses it reaches. Opening a secret can't be written down.")
    lock_parser.add_argument("folder", nargs="?", default=".", help="the project (default: this folder)")
    lock_parser.add_argument("--runs", type=int, default=2, choices=range(1, 11), metavar="N", help="how many recordings (default: 2)")
    lock_parser.add_argument("--seconds", type=float, default=20, help="how long the project runs in each (default: 20)")
    lock_parser.add_argument("--reach", action="append", default=[], metavar="ADDRESS", help="an address the project may reach (repeatable)")
    lock_parser.add_argument("--key", action="append", default=[], metavar="NAME=ADDRESS", help="where a key of its .env may go; for the known ones this isn't needed (repeatable)")
    lock_parser.add_argument("--accept", action="store_true", help="add what is new to the lock")
    dev_parser = sub.add_parser("dev", usage="%(prog)s [FOLDER] [--install] [--trust] [-- COMMAND]", help="work on a project, held to its legwork.lock",
                                description="Starts the project where it is, in the sandbox: it can do what its lock says and nothing else, and sees a made-up home folder.")
    dev_parser.add_argument("folder", nargs="?", default=".", help="the project (default: this folder)")
    dev_parser.add_argument("--install", action="store_true", help="install its packages, held to the lock as well")
    dev_parser.add_argument("--trust", action="store_true", help="accept a lock that came with the project, as it is")
    try_parser = sub.add_parser("try", usage="%(prog)s PROJECT [--seconds N] [--json] [-- COMMAND]", help="run a stranger's project in the sandbox with fake secrets, and see what it does",
                                description="Installs and starts a copy of the project in the sandbox. It sees a made-up home folder, and none of your files.")
    try_parser.add_argument("project", help="a folder, owner/repo or a github.com address")
    try_parser.add_argument("--seconds", type=float, default=60, help="how long the project may run (default: 60)")
    try_parser.add_argument("--json", action="store_true", help="print it as JSON")
    try_parser.add_argument("--replay", metavar="FILE.html", help="also save a web page that plays the run back, to look at or to send")
    protect = sub.add_parser(
        "protect", allow_abbrev=False, help="move an MCP server you already use into the sandbox",
        description="Installs, scans and tries the server in the sandbox, and shows the change. Your config changes only with --apply.",
    )
    protect.add_argument("name", nargs="?", help="the server's name, as `legwork audit` shows it")
    protect.add_argument("--all", action="store_true", help="every server that runs with your full access")
    protect.add_argument("--app", metavar="APP", help="the AI app, when two have a server of that name")
    protect.add_argument("--apply", action="store_true", help="change the config, after keeping a copy")
    protect.add_argument("--update", action="store_true", help="install the newest version its command allows")
    protect.add_argument("--allow-read", action="append", metavar="PATH", default=[], help="a file or folder it may read (repeatable)")
    protect.add_argument("--allow-write", action="append", metavar="PATH", default=[], help="a folder it may read and change (repeatable)")
    network = protect.add_mutually_exclusive_group()
    network.add_argument("--allow-net", action="store_const", const=True, dest="network", help="let it use the internet")
    network.add_argument("--no-net", action="store_const", const=False, dest="network", help="don't, even if it holds a key")
    protect.add_argument("--chips", action="store_true", help="give it chips for its keys: it works, and never sees the keys themselves")
    protect.add_argument("--chip", action="append", metavar="NAME=ADDRESS", default=[], help="a chip for this key, which may go only to ADDRESS (repeatable)")
    protect.add_argument("--strict", action="store_true", help="with chips: also stop every new act that writes, until you allow it")
    protect.add_argument("--install-scripts", action="store_const", const=True, help="run its packages' install scripts, in the sandbox")
    unprotect = sub.add_parser("unprotect", help="undo `legwork protect`")
    unprotect.add_argument("name", help="the server's name, as `legwork audit` shows it")
    unprotect.add_argument("--app", metavar="APP", help="the AI app, when two have a server of that name")
    unprotect.add_argument("--apply", action="store_true", help="change the config, after keeping a copy")
    run_parser = sub.add_parser("run", allow_abbrev=False, usage="%(prog)s [options] -- COMMAND", help="start any local MCP server in the sandbox: legwork run [options] -- COMMAND")
    run_parser.add_argument("--name", help="keeps this server's files apart from another's (default: its package)")
    run_parser.add_argument("--using", metavar="PATH", default="", help="the Node or the program to start it with (default: found on the PATH)")
    run_parser.add_argument("--allow-read", action="append", metavar="PATH", default=[], help="a file or folder it may read (repeatable)")
    run_parser.add_argument("--allow-write", action="append", metavar="PATH", default=[], help="a folder it may read and change (repeatable)")
    run_parser.add_argument("--allow-net", action="store_true", help="let it use the internet (off by default)")
    run_parser.add_argument("--env", action="append", metavar="NAME", default=[], help="pass it this environment variable (repeatable)")
    run_parser.add_argument("--chip", action="append", metavar="NAME[=ADDRESS]", default=[], help="give it a chip for this key and never the key itself; the key goes only to ADDRESS (repeatable)")
    run_parser.add_argument("--strict", action="store_true", help="with a chip: also stop every new act that writes, until you allow it")
    run_parser.add_argument("--only", metavar="NAME,NAME", help="switch on only these of its tools: the others are neither shown to the AI nor run")
    tools_parser = sub.add_parser("tools", allow_abbrev=False, help="which tools of your MCP servers you use, what the others cost, and to switch them off",
                                  description="Without a name: what was used, of every server; starts nothing. With one: starts it in the sandbox and lists its tools. Your config changes only with --apply.")
    tools_parser.add_argument("name", nargs="?", help="the server's name, as `legwork audit` shows it")
    tools_parser.add_argument("--app", metavar="APP", help="the AI app, when two have a server of that name")
    tools_parser.add_argument("--days", type=int, default=30, help="how far back to count (default: 30)")
    tools_parser.add_argument("--used", action="store_true", help="keep those that were used, and switch the others off")
    tools_parser.add_argument("--only", metavar="NAME,NAME", help="keep these, and switch the others off")
    tools_parser.add_argument("--add", action="append", metavar="NAME", default=[], help="switch this one on (repeatable)")
    tools_parser.add_argument("--drop", action="append", metavar="NAME", default=[], help="switch this one off (repeatable)")
    tools_parser.add_argument("--all", action="store_true", help="switch all on again")
    tools_parser.add_argument("--apply", action="store_true", help="change the config, after keeping a copy")
    why_parser = sub.add_parser("why", help="why an MCP server doesn't start, and what to do",
                                description="Reads the configs and what your AI apps wrote down at the last start. Starts nothing, but for --start.")
    why_parser.add_argument("name", nargs="?", help="the server's name (default: all)")
    why_parser.add_argument("--app", metavar="APP", help="the AI app, when two have a server of that name")
    why_parser.add_argument("--start", action="store_true", help="start it as the app does, with the same access, and see what it says")
    why_parser.add_argument("--fix", action="store_true", help="where the app only can't find the program: put its whole path in the config, after keeping a copy")
    build = sub.add_parser("build", help="build an MCP wrapper for a GitHub repo (also: legwork <repo>)")
    build.add_argument("repo", help="github.com URL or owner/repo")
    build.add_argument("--no-cache", action="store_true", help="always write a fresh wrapper, even if the repo is in the Legwork cache")
    serve = sub.add_parser("serve", help="run a built wrapper as an MCP server over stdio")
    serve.add_argument("repo", help="github.com URL or owner/repo")
    serve.add_argument(
        "--allow-read",
        action="append",
        metavar="PATH",
        help="let the tool read this file or folder (read-only; repeatable). By default it sees nothing in your home folder",
    )
    serve.add_argument("--allow-net", action="store_true", help="let the tool use the network (off by default)")
    contribute = sub.add_parser("contribute", help="write a built wrapper + manifest as a public-cache entry")
    contribute.add_argument("repo", help="github.com URL or owner/repo")
    contribute.add_argument(
        "--out", type=Path, default=cache_writer.DEFAULT_CACHE_DIR, help="cache folder to write into (default: ./cache)"
    )
    find = sub.add_parser("find", help="search GitHub for tools that do something")
    find.add_argument("query", nargs="+", help="a few keywords, e.g. extract tables pdf")
    hub_parser = sub.add_parser("hub", help="MCP server: your AI finds, installs and uses tools on demand")
    hub_parser.add_argument("--allow-read", action="append", metavar="PATH", help="the most any installed tool may read (repeatable)")
    hub_parser.add_argument("--allow-net", action="store_true", help="let installed tools use the network if they ask")
    hub_parser.add_argument(
        "--inspect-only", action="store_true",
        help="for MCP directories: start and list the hub's tools even where the sandbox can't run; installs nothing",
    )
    hub_parser.add_argument(
        "--outputs", metavar="DIR",
        help="where files that tools make are copied (default: ~/Legwork/outputs; 'off' to keep them in the tool's folder)",
    )
    sub.add_parser("doctor", help="check this machine is ready (sandbox, key, cache, clients); paste it into bug reports")
    clean = sub.add_parser("clean", help="free disk space: remove old and failed builds")
    clean.add_argument("repo", nargs="?", help="only this repo (default: all)")
    clean.add_argument("--all", action="store_true", help="also remove current builds (rebuild before serving)")
    clean.add_argument("--dry-run", action="store_true", help="show what would be removed")
    show = sub.add_parser("show", help="what a built tool came from: commit, wrapper hash, install command, packages")
    show.add_argument("repo", help="github.com URL or owner/repo")
    log = sub.add_parser("log", help="a tool's record: hosts its installs reached, what the sandbox blocked; kept outside the sandbox")
    log.add_argument("repo", help="github.com URL or owner/repo")
    scan = sub.add_parser(
        "scan", help="what the pre-install scan finds in a repo: a receipt, with nothing installed or run",
        description="Exits 0 unless the scan would block an install (3) or could not complete (1).",
    )
    scan.add_argument("repo", help="github.com URL or owner/repo")
    scan.add_argument("--commit", type=_full_sha, metavar="SHA", help="scan this commit (full SHA) instead of the default branch as it is now")
    scan.add_argument("--json", action="store_true", help="print the receipt as JSON")
    parser.commands = {action.dest: action.help or "" for action in sub._choices_actions}
    args = parser.parse_args(argv)

    if args.command == "check":
        from legwork import check

        return check.check(args.project, args.json, args.new_since)
    if args.command == "back":
        from legwork import back

        return back.back(args.since, args.all, args.json)
    if args.command == "undo":
        from legwork import protect as existing

        return existing.undo(args.which, args.since, args.anyway)
    if args.command in ("acts", "allow"):
        from legwork import protect as existing

        return existing.acts_of(args.server, args.json) if args.command == "acts" else existing.allow(args.server, args.act, not args.off)
    if args.command in ("lock", "dev"):
        from legwork import tryout

        if args.command == "dev":
            return tryout.dev(args.folder, server_command, args.install, args.trust)
        return tryout.lock_project(args.folder, server_command, args.runs, args.seconds, args.accept, args.reach, args.key)
    if args.command == "try":
        from legwork import tryout

        return tryout.try_project(args.project, server_command, args.seconds, args.json, args.replay)
    if args.command == "clone":
        from legwork import check

        return check.clone(args.repo, args.folder, args.anyway)
    if args.command == "why":
        from legwork import why

        return why.why(args.name, args.app, args.start, args.fix)
    if args.command == "tools":
        from legwork import tools

        return tools.tools(args.name, args.app, max(1, args.days), args.only, args.used, args.add, args.drop, args.all, args.apply)
    if args.command in ("audit", "protect", "unprotect", "run"):
        from legwork import protect as existing

        if args.command == "audit":
            return existing.audit(args.json, args.share)
        if args.command == "unprotect":
            return existing.unprotect(args.name, args.app, args.apply)
        if args.command == "run":
            return existing.run(args.name, args.using, args.allow_read, args.allow_write, args.allow_net, args.env, server_command, _notify_fd, args.chip, args.strict, args.only)
        if bool(args.name) == args.all:
            protect.error("name one server, or use --all")
        choices = existing.Choices(tuple(args.allow_read), tuple(args.allow_write), args.network, args.install_scripts, args.update, args.apply, args.chips, tuple(args.chip), args.strict)
        if args.all:
            return existing.protect_all(args.app, choices, _self_command())
        return existing.protect(args.name, args.app, choices, _self_command())
    if args.command == "build":
        return cmd_build(args.repo, use_cache=not args.no_cache)
    if args.command == "doctor":
        from legwork import doctor

        return doctor.run()
    if args.command == "find":
        return cmd_find(" ".join(args.query))
    if args.command == "hub":
        return cmd_hub(args.allow_read, args.allow_net, args.outputs, args.inspect_only)
    if args.command == "clean":
        return cmd_clean(args.repo, args.all, args.dry_run)
    if args.command == "contribute":
        return cmd_contribute(args.repo, args.out)
    if args.command == "show":
        return cmd_show(args.repo)
    if args.command == "log":
        return cmd_log(args.repo)
    if args.command == "scan":
        return cmd_scan(args.repo, args.commit, args.json)
    return cmd_serve(args.repo, args.allow_read, args.allow_net)


if __name__ == "__main__":
    sys.exit(main())
