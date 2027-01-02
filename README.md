# Legwork

<!-- mcp-name: io.github.kumarganduri/legwork -->

[![PyPI](https://img.shields.io/pypi/v/legwork-mcp)](https://pypi.org/project/legwork-mcp/)
[![CI](https://github.com/kumarganduri/legwork/actions/workflows/ci.yml/badge.svg)](https://github.com/kumarganduri/legwork/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/kumarganduri/legwork)

**See what your MCP servers can reach. Then put them in a sandbox.**

An [MCP](https://modelcontextprotocol.io) server you add to Claude, Cursor or VS Code normally runs with your
full access: your files, your SSH keys, the internet. Check yours:

```sh
uvx legwork-mcp@latest audit
```

It only reads config files. It starts nothing and sends nothing.

```
Cursor  (~/.cursor/mcp.json)
  ✗ files: runs with your full access
      no fixed version: @modelcontextprotocol/server-filesystem is whatever npm hands out
      → uvx legwork-mcp protect files
  ✗ github: runs with your full access
      no fixed version: @modelcontextprotocol/server-github is whatever npm hands out
      holds a key in plain text: GITHUB_PERSONAL_ACCESS_TOKEN
      → uvx legwork-mcp protect github
```

Try one in the sandbox. Your config stays as it is until you add `--apply`:

```sh
uvx legwork-mcp@latest protect files
```

**Need a new tool?** Legwork also lets your AI find one on GitHub, scan it and
install it in a sandbox, with your approval: [set up the hub](#let-your-ai-find-its-own-tools-hub).

You need macOS or Linux, and [uv](https://docs.astral.sh/uv/). Linux also
needs [bubblewrap](docs/linux.md), and Ubuntu 24.04 or later one more step.
Free, MIT. [What it can't stop](#risks-stated-plainly).

Where this page says `legwork`, type `uvx legwork-mcp@latest`, or install it once with
`uv tool install legwork-mcp`. (`uvx legwork` is [another package](#more).)

## Check: `audit`

It reads the configs of Claude Desktop, Claude Code, Cursor, VS Code, GitHub Copilot,
Windsurf (now Devin), Gemini CLI, Codex and opencode, the project configs of the folder
you run it in, and Claude Desktop's extensions. For each server it says:

- whether it runs with your full access, in a sandbox, in a container or on
  someone else's computer;
- whether its version is fixed, or can change under you;
- which settings hold a key in plain text, by name and never by value.

**About to open a project you cloned?** [`check`](#someone-elses-project-check) it first: an AI
app may start the project's own servers.

Plugins and connectors are not covered, and it doesn't judge whether a server
is malicious. Claude Code's own sandbox [covers shell commands, not MCP
servers](https://code.claude.com/docs/en/sandboxing).

## Repair: `why`

Your app says "failed" or "Connection closed" and nothing more? `legwork why` finds
the reason in the app's own log and says what to do: a program the app can't find, a
missing key, a file that is gone, a comma too many. It starts nothing. [More](docs/why.md)

## Fix: `protect`

`protect NAME` installs the server in the sandbox, starts it there, and shows
what it would reach. For the `files` server above (part of the output):

```
  package:  @modelcontextprotocol/server-filesystem 2.6.0, 13 packages in all
  scan:     no hidden code found in 1888 analysed files
  reads:    ~/notes
  changes:  only its own folder
  internet: no
  ✓ it starts in the sandbox and has 18 tools (about 5,911 tokens of your AI's context)
  ! it may only read ~/notes: write_file, append_file, edit_file, create_directory, move_file, delete_file will fail there. Add --allow-write ~/notes to allow it.
```

- **Its package is installed without your keys and with install scripts
  off**, then scanned before any of its code has run.
- **It gets only what its config entry shows it needs:** the folders it names,
  read-only, and its own settings. An entry that holds a key or names an
  address also gets the internet, unless you add `--no-net`. A config that came with a project you
  cloned gets nothing outside the project, and no internet, until you say so.
- **It is started and asked for its tools before your config changes.** If
  that fails, nothing is changed. A tool can still need more once you use it:
  add `--allow-write FOLDER` or `--allow-net` and run `protect` again.
- **Its version stays the same** until you run `protect NAME --update`, which
  names the tools that changed.

| | |
|---|---|
| `--apply` | make the change; the old config is copied first |
| `--all` | every server that runs with your full access |
| `--app Cursor` | when two apps have a server of the same name |
| `unprotect NAME --apply` | put the entry back as it was |

Legwork can't edit a config in TOML (Codex) or one with comments without
losing them. For those it prints what to change, and you do it by hand. Quit
Claude Desktop or Claude Code before you use `--apply` on its config: both
write that file themselves.

**Too many tools?** `legwork tools files` shows which of a server's tools you
used and what the others cost in context. `--used --apply` switches the rest off:
they are neither shown to your AI nor run. [How](docs/tools.md).

It works with servers started by `npx`, `uvx`, `uv run`, `node`, `python` or a
program of their own. Servers in Docker and on the internet are left alone, and
so are ones that use your own browser or control your whole computer.

**Playwright and Chrome DevTools** work too, with a browser of their own: no window,
and none of your cookies, sign-ins or files. A web page can try to talk your AI into
something, and one of Playwright's tools runs any code the AI writes. In the sandbox
that code can't read your computer. [More](docs/browser.md)

## Keep the key: `protect --chips`

A GitHub server needs your GitHub key, and then it has it. With `--chips` it gets a
made-up one. Legwork puts the real key in on the way out, and only to GitHub.

```sh
uvx legwork-mcp@latest protect github --chips --allow-net --apply
```

From then on `legwork acts` shows what was done with your key. What can be put back
goes, and `legwork undo` puts it back, such as a deleted branch. What can't, such as
deleting a repository, waits for your yes, and so does a copy of private text on its
way into a public repository. Keys that only sign, such as Amazon's, can't be
chips. [Chips](docs/chips.md) · [Acts](docs/acts.md) · [Undo](docs/undo.md)

## Someone else's project: `check`

Opening a folder can run code: an editor task, a hook, an MCP server. This tells you
what would start, and runs nothing:

```sh
uvx legwork-mcp@latest check owner/repo
```

No warning sign does not mean safe: it covers what starts by itself.
[More](docs/check.md). To run a project among made-up secrets, use `legwork try`. To hold
your own project to what it did before, [`legwork lock`](docs/lock.md).

## Let your AI find its own tools (hub)

Add one MCP server, and when you ask for something your AI has no tool for, it
searches GitHub, picks a repo and asks you to approve installing it. Legwork
checks the code for hidden payloads, builds a working tool in a sandbox, tests
it and hands it over. In your home folder it can only read the folders you allow.

```sh
claude mcp add legwork -- uvx legwork-mcp hub --allow-read ~/Downloads
```

- **Claude Desktop (macOS):** download
  [legwork.mcpb](https://github.com/kumarganduri/legwork/releases/latest/download/legwork.mcpb)
  and double-click it.
- **Claude Code, as a plugin:** `claude plugin marketplace add kumarganduri/legwork`,
  then `claude plugin install legwork@legwork`.
- **Cursor, Codex, opencode, Goose, OpenClaw and others:** [the setup for each](docs/hub.md#other-mcp-clients),
  and whether it asks you before an install. Not all do by default.

Then just ask. Four to try first:

- *"Use Legwork to transcribe ~/Downloads/memo.m4a."*
- *"Use Legwork to remove the background from ~/Downloads/photo.jpg."*
- *"Use Legwork to pull the tables out of ~/Downloads/report.pdf."*
- *"Use Legwork to make a QR code for https://github.com/kumarganduri/legwork."*

The 47 tools in the [public cache](cache/), these four among them, install in
about a minute with no API key. For any other repo a model writes the wrapper,
on [your own key](docs/model-providers.md), and you approve the install command
before it runs. Files a tool makes are copied to `~/Legwork/outputs/`.

https://github.com/user-attachments/assets/9e9b80b5-99ff-4d21-b689-74655418f23d

<p align="center"><sub>A real run in Claude Desktop. The 25-second install is sped up; the malware repos' names are masked.</sub></p>

Three of the first 18 GitHub repos we tried while building it carried hidden
malware. [The story](https://dev.to/kumarganduri/three-of-the-first-18-github-repos-i-tested-were-malware-4gco),
and [what Legwork did on 32 trending repos](docs/trials.md).

[More about the hub](docs/hub.md): permissions, network, search limits, faster
starts.

## Risks, stated plainly

- **The sandbox limits what a server or tool can reach, not what it does with
  it.** One with a folder and the internet can send that folder away. A
  granted folder is readable in full, including any key inside it. Grant
  `~/Downloads`, not your code folder.
- **`--allow-net` includes programs listening on this computer** (`localhost`).
  A folder granted with `--allow-write` can hold files other programs run later.
- **Installs run with the network on**, inside their own folder, with none of
  your files or keys. On Linux they can reach services on this computer. On
  macOS, code that detaches itself can keep running until you log out, still in
  the sandbox.
- **Outside your home folder** the sandbox can read system folders, and on
  macOS `/tmp`, shared folders and external drives. Don't keep secrets there.
- **The scan looks for hidden code in Python and JavaScript/TypeScript.** It is
  not a malware scanner, and a determined author can get past it. The sandbox
  is the protection.
- **Prompt injection is not mitigated.** A README can steer the model that
  writes a wrapper, and a server's output can try to steer your AI.
- **If the sandbox isn't available, Legwork refuses to run.** It never falls
  back to running unsandboxed.

The full list is in [docs/risks.md](docs/risks.md). [THREAT_MODEL.md](THREAT_MODEL.md)
has what each phase can reach, [servers you already had](THREAT_MODEL.md#servers-you-already-had),
a comparison with Docker and VMs, and every escape found so far with the test
that keeps it fixed.

## More

- **Something doesn't work?** `uvx legwork-mcp@latest doctor` checks your setup.
- **Check a repo without installing it:** `uvx legwork-mcp@latest scan owner/repo`.
- [All commands](docs/commands.md) · [Linux setup and tested systems](docs/linux.md) · [How it works, and permissions](docs/how-it-works.md)
- [Build one tool from the command line, and contribute a wrapper](docs/build.md) · [Model providers](docs/model-providers.md)
- **Updating:** `uvx` keeps using the version it first downloaded. Run
  `uvx legwork-mcp@latest --version` once and restart your AI app. Don't put
  `@latest` in an app's config: the hub then won't start without the internet.
- **Removing it:** run `unprotect NAME --apply` for each protected server and
  `claude mcp remove legwork`, then delete `~/.legwork` (builds, records and
  copies of your configs) and, if you like, `~/Legwork/outputs`.
- **The name:** the package is `legwork-mcp`. `pip install legwork` and
  `uvx legwork` install an unrelated astronomy package.

[CONTRIBUTING.md](CONTRIBUTING.md) · Security reports: [SECURITY.md](SECURITY.md) · MIT license
