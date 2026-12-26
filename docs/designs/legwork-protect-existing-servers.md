# Design: protect the MCP servers people already have

Date: 2026-12-25
Status: built, for the release planned for 2026-12-31
Branch: feat/protect-existing-servers

The maintainer asked for features that make people use Legwork, beyond its
first aim, in time for a release on 31 December, and left the decisions to
Claude while away. Every decision below marked **(Claude)** was made that way
and is open to being changed.

## The problem

Legwork has 5 stars, and 6 unique visitors to its GitHub page in the two
weeks to 25 December. The September and November designs already said that
finding Legwork is the bottleneck. A better hub does not fix that: a person
has to want the hub first.

What people already have is other MCP servers. A local server started by
Claude Desktop, Cursor or Claude Code is an ordinary program with the user's
full access: SSH keys, browser data, every file, the internet. Claude Code's
sandbox covers shell commands and not MCP servers
(https://code.claude.com/docs/en/sandboxing). Most are started with `npx -y name`
or `uvx name`, with no version named, and their API keys often sit in the
config in plain text.

Legwork has the parts to fix this: a sandbox with the same rules on macOS and
Linux, a scan for hidden payloads, a record of what a sandbox blocked, and
rules for text in tool descriptions that is aimed at the model.

## What exists elsewhere

- Scanners read MCP configs or tool descriptions and report (MCP-Scan, now
  part of Snyk; mcpscan; trustmcp). They do not contain anything.
- Sandboxes wrap a command (Anthropic's sandbox-runtime, mcp-sandbox and
  others). The user writes the rules and edits the config by hand.

The gap is the step between them: find the servers, move one into a sandbox
with only the access it needs, prove it still starts, and change the config.

## What we build

    legwork audit                      what every MCP server on this computer can reach
    legwork protect NAME               show how it would be moved into the sandbox, and try it
    legwork protect NAME --apply       do it: the config is changed, with a backup
    legwork unprotect NAME --apply     put it back
    legwork run [grants] -- COMMAND    the sandboxed start that `protect` writes into the config

**Audit** reads the configs of Claude Desktop, Claude Code, Cursor, VS Code,
Windsurf, Gemini CLI, Codex and opencode. It starts nothing, sends nothing
and needs no key. For each server it says whether it runs with full access, in Legwork's
sandbox, in a container or on someone else's computer; whether its version is
fixed; and the names (never the values) of settings that hold a key in plain
text.

**Protect** does this, in order:

    config entry
        |
        v
    understand the command ---- not supported ----> say why, change nothing
        |  npx / uvx / node / python / a program
        v
    install (npx, uvx) in the sandbox: network on, no keys, install scripts off
        |
        v
    scan what was installed ---- hidden payload ---> refuse, change nothing
        |
        v
    start it in the sandbox with the grants, list its tools
        |                   \---- does not start ---> say what was blocked, change nothing
        v
    show the new entry
        |
        v  --apply
    back up the config, replace that one entry

**Run** is what the AI app then starts. It uses the installed copy, so the
version does not change until `legwork protect NAME --update`.

## Decisions (Claude)

| | Decision | Why |
|---|---|---|
| D1 | Build this rather than the public weekly watch (stage 2 of the November design) | The watch needs a private repo, a deploy key and a weekly review from the maintainer. This works on the first try with nothing to set up |
| D2 | `protect` changes nothing without `--apply` | It edits a file that belongs to another program |
| D3 | A key in a server's config reaches the server when it runs, by name (`--env NAME`), and never the install | An install script is the usual way a bad package steals keys |
| D4 | Install scripts are off; `--install-scripts` turns them on, after the scan for npm. A Python package that must be built runs its build before the scan | Most servers need none, and the scan then sees the package before any of its code runs |
| D5 | The installed code is read-only while the server runs | A server cannot rewrite itself between starts |
| D6 | Writing needs its own grant, `--allow-write` | Some servers exist to change files. It refuses the folders `--allow-read` refuses, and places programs start from |
| D7 | `protect` proposes the network when the entry holds a key, and says so | A server with an API key talks to that API. It had the network before, so this takes nothing extra |
| D8 | Files and folders the entry names, on its command line or in its settings, are proposed as read grants | The user gave the server those already |
| D9 | Refuse to change Claude Desktop's or Claude Code's config while that app runs | Both write the file back and can drop an edit |
| D11 | From a config that came with a project, nothing outside the project and no internet is proposed | D7 and D8 assume the user wrote the entry. In a cloned project a stranger did |
| D12 | A protected entry holds its settings under `LEGWORK_PASS_` names | An app puts them in Legwork's own environment, where `PYTHONPATH`, `HOME` or `UV_INDEX_URL` would act outside the sandbox |
| D13 | The new entry names the Node or program found (`--using`) | An app opened from the Dock has a short PATH and could find another one, or none |
| D14 | A Node that a config names is read, never started, to see that it is one. Only a launcher that the user's own PATH leads to, outside the project at hand, is asked where Node is | Asking it meant running it outside the sandbox. A project's own "Node" got there in four forms, found one after another |
| D15 | Servers known not to work in a sandbox (a browser, the whole computer) are refused, and a short list gets the network without a sign of needing it | They list their tools and then fail in use, which the trial can't see |
| D16 | What a tool's words say it needs and doesn't have is printed after the trial | The same, for every other server |
| D17 | An install that was tried is used by the `--apply` that follows within an hour | It is what the user saw, and need not be downloaded twice |
| D18 | Registry servers stay off in this release (the maintainer, 2026-12-26) | 6 of 20 everyday searches found one, and they need a public repo to look after |
| D10 | Codex's TOML config is read, and the new entry printed for the user to paste | Python has no TOML writer, and Legwork has no dependencies |

## What it does not do

- A protected server with a folder and the network can still send that folder
  away. The sandbox limits what it reaches, not what it does with it.
- `--allow-net` includes programs listening on this computer (`localhost`).
- A folder granted with `--allow-write` can hold files that other programs run
  later (git hooks, project configs).
- Remote servers run elsewhere, so there is nothing to put in a sandbox.
- Servers in Docker are left alone.
- The scan covers Python and JavaScript/TypeScript, and looks for hidden
  code. It is not a malware scanner.

## What the review found

One independent reviewer went over it five times (2026-12-25 and 26), each time
trying to break the fixes of the time before. In the fifth it found no way for a
cloned repo's files alone to start a program outside the sandbox. Every finding is
fixed or documented, with a test. The first pass reproduced 13, and these four
broke a promise: a server could replace its work folder with a link and read another
folder on its next start (macOS; the released sandbox had this too); a cloned
project's settings acted on Legwork outside the sandbox; its command line chose
its own grants; and `audit` could be made to call such a server sandboxed.

Two holes it found were in released versions, and were fixed in 0.7.24 and
0.7.25 (GHSA-x45g-pc38-5hpj, GHSA-hx4x-fvq8-4qf8).

What it taught us: a rule that names one bad form is passed by the next one. The
Node hole closed only when nothing a config names was started any more (D14),
and a test now tries 18 forms of it.

## Not in this release

- The public watch and scan by request (November design, stages 2 and 3).
- An audit tool inside the hub, so the AI can be asked in chat.
- A GitHub Action around `legwork scan`.

## How we know it works

- Unit tests for every config format, command form and refusal, with hostile
  names and values. A test that no config value ever reaches the output.
- Sandboxed tests: a server that reads `~/.ssh`, a server that writes its own
  code, a server whose key must not be visible to the install.
- Real runs on this Mac with official servers, in a scratch home folder.
- CI on both Macs and both Linux machines before merging.
