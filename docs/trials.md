# What it did on real repos

On 2026-09-26 we ran Legwork against **the 10 most-starred AI repos created
on GitHub in the previous week**, taken exactly as search ranked them, with
nothing skipped for being hard:

| Outcome | Repos |
|---|---|
| ✅ Built a working MCP server | **3** — an npm CLI, a Python library, a Go binary |
| ↩️ Refused, with the right reason | **5** — two Android/macOS apps, a desktop app, a repo with no usage docs, a tool that needs its own API keys |
| 🛑 Blocked before install (malware) | **2** |

Two of those top-10 "AI tools", about 700 stars each and three days old
at the time, carried the same byte-identical obfuscated dropper under different
file names. Legwork's pre-install scan refused both in about a second.
Nothing from them was installed or run. Stars are not a trust signal.

Four days earlier, before the scan existed, one of the first eight repos
tried by hand had run a hidden payload from the same template on the
author's Mac. That makes three of the first 18: [the story](https://dev.to/kumarganduri/three-of-the-first-18-github-repos-i-tested-were-malware-4gco).

To check a repo yourself, with nothing installed and none of its code run:

```sh
uvx legwork-mcp@latest scan owner/repo
```

It prints which files it analysed, which it couldn't, and each file and
pattern it found. A result with no findings means no covered patterns were
found, not that the repo is safe.

The scan has to stay quiet on ordinary code too. Run over the 150
most-starred Python, JavaScript and TypeScript repos on GitHub
(2026-10-01), it blocks one: lodash, for a vendored 2009 debugging script
that really does run `eval(unescape(...))`.

Full write-up, including what failed along the way and what we fixed:
[designs/legwork-trending-trial-2026-09-26.md](designs/legwork-trending-trial-2026-09-26.md).

**A second, larger run** on the next 22 new trending repos, with two
models: **gpt-5 built 12 and refused 10 with reasons, with no crashes**;
OpenRouter's free Nemotron built 4. That run also caught two false malware
alarms and a gap where only published packages could be installed, both
fixed. [Write-up](designs/legwork-trending-trial-2-2026-09-27.md).
