# How it works

0. **Cache.** If the repo is in the [public cache](../cache/), Legwork uses
   that wrapper instead of steps 3–4. It still clones and scans the repo,
   scans the cached wrapper too, and installs and self-tests it locally;
   if the self-test fails, it writes a fresh wrapper. `--no-cache` skips
   the cache.
1. **Fetch.** Checks the repo is public and reachable, then shallow-clones it.
2. **Scan.** Statically scans every Python and JavaScript/TypeScript file
   for obfuscated payloads: XOR-decoded byte arrays, computed imports,
   javascript-obfuscator output, `eval` of decoded strings, code hidden
   off-screen behind whitespace. A hit stops everything before install.
3. **Read.** The README, plus setup docs it links to (`install.md`,
   `docs/getting-started.md`, …), capped at 50KB with install and usage
   sections kept first.
4. **Write.** Your model writes the install command and a Python MCP
   wrapper with a self-test, or refuses with a specific reason: no
   programmatic entrypoint, needs hardware, needs its own credentials,
   needs a toolchain the sandbox doesn't have, and so on.
5. **Install**, sandboxed, network on.
6. **Self-test**, sandboxed, network off. A failure goes back to the model
   and it tries again, up to 3 attempts and 30 minutes. Attempts share one download cache, so a retry doesn't re-download multi-GB dependencies like PyTorch.
7. **Serve.** `legwork serve owner/repo` runs the wrapper as an MCP server
   over stdio, sandboxed, network off.

## Permissions: locked down unless you say so

A served tool **can't read your home folder and has no network** until you
grant them. Grant exactly what a tool needs when you add it to your client:

```sh
# Build it once (cached: no key needed), then let it read one folder (read-only):
uvx legwork-mcp@latest microsoft/markitdown
claude mcp add markitdown -- uvx legwork-mcp serve microsoft/markitdown --allow-read ~/Downloads

# A tool that fetches web pages:
uvx legwork-mcp@latest serve owner/repo --allow-net
```

`--allow-read` is repeatable and always read-only. Some folders can't be
granted even on request: `/`, your whole home folder, and a list of known
credential locations (`~/.ssh`, `~/.aws`, `~/.config`, `~/.gnupg`, macOS
keychains and browser data, Linux keyrings and Firefox profiles,
`~/.npmrc`, `~/.pgpass`, `~/.legwork.env`, shell history and startup files,
AI clients' configs), and any folder that contains one of those (such as
`~/Library`). It's a list, so it can miss a place your setup keeps secrets.

**A granted folder is readable in full**, including any `.env` file or key
inside it: grant `~/Downloads`, not your code folder. A tool with a folder
*and* `--allow-net` could send what it reads to the internet, so grant both
only to a tool that needs both. With `--allow-net`, the tool can reach
services on this machine (`localhost`) but not local sockets such as your
SSH agent or Docker.

Outside your home folder, tools can read system locations such as `/usr`,
`/opt`, `/etc`, `/tmp`, macOS's per-user temporary folder, `/Users/Shared`
and external drives under `/Volumes`, because Python and the libraries they
need live there. Don't keep secrets in those places. (On Linux, `/tmp` is a
private empty one.)

On macOS, the first time a tool reads a protected folder (Downloads,
Documents, Desktop), macOS itself asks whether `uvx` may access it. That's
the operating system's own privacy check, on top of Legwork's grant; allow
it once.
