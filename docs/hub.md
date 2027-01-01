# The hub: your AI finds and installs its own tools

`legwork hub` is one MCP server that gives your AI seven tools: `check_project`, which says
what a GitHub project would run on your computer [before you open it](check.md),
`why_server_fails`, which says [why another server doesn't start](why.md), and `find_tools`,
`install_tool`, `install_status`, `list_installed_tools` and `use_tool`.

```sh
claude mcp add legwork -- uvx legwork-mcp hub --allow-read ~/Downloads
```

For Claude Desktop (macOS), download
[legwork.mcpb](https://github.com/kumarganduri/legwork/releases/latest/download/legwork.mcpb)
and double-click it. Desktop installs it as an extension and lets you
pick the folders tools may read (Downloads by default) and whether they
may use the internet, under Settings → Extensions → Legwork → Configure.
It runs the released `legwork-mcp` from PyPI, pinned to that release.

For Claude Code, you can instead install it as a plugin from this
repository, which asks for the folder tools may read and keeps the pinned
release current as new ones come out:

```sh
claude plugin marketplace add kumarganduri/legwork
claude plugin install legwork@legwork
```

Or, for Cursor or Claude Desktop without the extension, add this to the
MCP config (for Claude Desktop, while the app is quit), with your own user
name in the path: a folder that doesn't exist stops the hub from starting.

```json
{ "mcpServers": { "legwork": { "command": "uvx",
  "args": ["legwork-mcp", "hub", "--allow-read", "/Users/you/Downloads"] } } }
```

For [opencode](https://opencode.ai), add this to `~/.config/opencode/opencode.json`.
opencode runs MCP tools without asking by default, so the `permission` line
is what makes it ask you before an install:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": { "legwork": { "type": "local",
    "command": ["uvx", "legwork-mcp", "hub", "--allow-read", "~/Downloads"] } },
  "permission": { "legwork_install_tool": "ask" }
}
```

- **You approve every install:** your client shows the repo and the
  folders it asks for. For a repo that isn't in the cache, a model writes
  the install command during the build, and the build stops to show you
  that exact command before any of it runs: you approve it in a second
  call (`legwork build` asks y/N in the terminal).
- **The hub's flags are the ceiling.** An install can ask for the folders
  you allowed or less, never more, and no network unless you started the
  hub with `--allow-net`. Secret folders (`~/.ssh`, `~/.aws`, ...) are
  refused outright.
- **Installed tools appear by name** (`pdfplumber__extract_tables`), and
  `use_tool` works in clients that don't refresh their tool list. Installs
  are remembered across restarts.
- **Search results tell your AI what matters:** stars, license, how recently
  the repo was updated, whether it's in the Legwork cache, whether it
  already has an MCP server, and a warning on very new repos (the malware
  we caught was three days old). Descriptions are marked as untrusted text.

**47 tools are in the [public cache](../cache/) and install in about a minute
with no API key**: speech-to-text, OCR, background removal, PDFs and
Office files, e-books, photo metadata, 7z archives, video, YouTube transcripts,
charts, pandas, DuckDB and CSV tools, dates, phone numbers, spelling, maths
and units, and linters and formatters. Each was built, reviewed by hand and
tried with a real call before it was added, and pins the version of the
package it wraps (its dependencies resolve at install). The cache a
release reads is the one tagged with that release, so a change to the cache
reaches you only with an upgrade. Others need a model key, and building takes 1–5 minutes. Put the key
in `~/.legwork.env` ([three lines](model-providers.md), `chmod 600`) and the
hub reads it when it needs to build, so the key never goes in your MCP
config, where it would sit in plain text.

`legwork find "extract tables pdf"` runs the same search from your terminal.

- **Tools that use the internet** (YouTube transcripts and downloads, web
  pages) need the hub started with `--allow-net`; without it they install,
  then can't connect.
- **Files a tool makes** (a trimmed video, a chart, a QR code) are copied
  to `~/Legwork/outputs/<tool>/`, and the reply says where; images also
  come back inline. Your granted folders stay read-only, so a tool can't
  write next to your files. The copies are never executable, and on macOS
  they get the same quarantine flag as downloads. `--outputs DIR` puts
  them elsewhere, `--outputs off` turns copying off.
- **GitHub allows 10 searches a minute without a token**, and each
  `find_tools` uses 2 to 4. Cached tools still show up when GitHub says no.
  For 30 a minute, add `GITHUB_TOKEN=<a GitHub token with no scopes>` to
  `~/.legwork.env`.

## Using it

Four to try first: transcribe an audio or video file (offline; best in English
and other widely spoken languages, with
[faster-whisper](https://github.com/SYSTRAN/faster-whisper)), remove an image
background ([rembg](https://github.com/danielgatis/rembg)), pull the tables out
of a PDF ([pdfplumber](https://github.com/jsvine/pdfplumber)), make a QR code
([qrcode](https://github.com/lincolnloop/python-qrcode)).

- **In Claude Desktop, say "use Legwork".** Without it, Claude may reach
  for its own cloud code sandbox, which can't see the files on your
  computer unless you attach them.
- **On macOS**, the first time a tool reads Downloads, macOS asks whether
  `uvx` may access it; allow it once.
- **If something doesn't work**, `uvx legwork-mcp@latest doctor` checks your setup.

## Other MCP clients

Legwork is a standard MCP server over stdio, so any client that runs local
MCP servers can use it. What differs is whether the client asks you before
it calls a tool. Legwork labels its tools (searching only reads; installing
acts), and the clients marked "asks" use those labels.

| Client | Tested | Add Legwork | Before an install |
|---|---|---|---|
| Claude Code | ✅ | `claude mcp add legwork -- uvx legwork-mcp hub --allow-read ~/Downloads` | asks |
| Claude Desktop | ✅ | [legwork.mcpb](https://github.com/kumarganduri/legwork/releases/latest/download/legwork.mcpb) (double-click), or the JSON above | asks |
| Cursor | ✅ | JSON above | its default Auto-review mode lets an AI decide, and ran installs without asking in our test; to approve every install, set Settings → Agents → Approvals & Execution to Allowlist and leave `install_tool` off the list |
| opencode | ✅ 1.18 | JSON above | asks only with the `permission` line above |
| Codex CLI | ✅ 0.159 | `codex mcp add legwork -- uvx legwork-mcp hub --allow-read ~/Downloads` | asks |
| Goose | ✅ 1.52 | `goose session --with-extension "uvx legwork-mcp hub --allow-read ~/Downloads"` | asks with `GOOSE_MODE=smart_approve`; the default mode doesn't |
| OpenClaw | ✅ 2026.9 | `openclaw mcp add legwork --command uvx --arg legwork-mcp --arg hub --arg --allow-read --arg ~/Downloads` | its default full-permission mode doesn't ask |
| Gemini CLI, Cline, Zed, Continue, ... | not yet | the same command in the client's MCP config | check the client's settings |

In every client, the folders and network you start the hub with stay the
ceiling, whether or not the client asks.

**Faster starts:** `uvx` downloads Legwork on the first run, which can be
slower than some clients wait (Codex allows 10 seconds; add
`startup_timeout_sec = 60` under `[mcp_servers.legwork]` in
`~/.codex/config.toml`). Or install it once with `uv tool install
legwork-mcp` and use the full path that `which legwork` prints, plus
`hub ...`, as the command (desktop apps don't see your shell's `PATH`);
`uv tool upgrade legwork-mcp` updates it.

## Why not just ask your AI to install it?

- **Most repos have no MCP server to install.** Your AI would have to write
  one on the spot, untested, every time. Legwork writes it once, proves it
  works with a self-test, and caches it so the next person doesn't pay for it.
- **Whatever your AI installs runs with full access to your machine:** your
  SSH keys, your files, your environment variables. That's how the two
  malware repos in [the trial](trials.md) would have got in. Legwork checks the code for
  obfuscated payloads first, and every tool it installs runs sandboxed: in your home folder it sees only
  the folders you grant.
- **It works across your tools:** the same install works in Claude Code,
  Claude Desktop, Cursor, opencode, Codex CLI, Goose and OpenClaw.
