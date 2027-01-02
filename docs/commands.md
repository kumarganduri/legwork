# Commands

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

| Command | What it does |
|---|---|
| `legwork hub [--allow-read PATH] [--allow-net]` | One MCP server through which your AI finds, installs and uses tools, within the limits you set |
| `legwork find "keywords"` | Search GitHub for tools that do something, with facts to choose by |
| `legwork owner/repo` | Build a wrapper (also `legwork build`), from the cache when possible. Accepts `owner/repo` or a github.com URL. `--no-cache` always writes a fresh one |
| `legwork serve owner/repo` | Run the built wrapper as an MCP server over stdio. Needs no model key. `--allow-read PATH`, `--allow-net` grant access ([permissions](how-it-works.md#permissions-locked-down-unless-you-say-so)) |
| `legwork contribute owner/repo [--out DIR]` | Write the build as a public-cache entry, ready for a PR ([how](build.md#contributing-a-wrapper)) |
| `legwork scan owner/repo [--commit SHA] [--json]` | What the pre-install scan finds in a repo, as a receipt: the commit, the files analysed and skipped, and each file and pattern found. Installs and runs nothing, and needs no model key. Exits 3 if an install would be blocked, 1 if the scan couldn't complete |
| `legwork audit [--json] [--share]` | What every MCP server set up in your AI apps can reach, whether its version is fixed, and which keys are in plain text. Reads config files only |
| `legwork check [FOLDER or owner/repo] [--new-since COMMIT] [--json]` | What a project would run on your computer, before you open it ([how](check.md)). Runs nothing. Exits 0 with no warning sign, 1 with something to look at, 2 if it couldn't check |
| `legwork clone owner/repo [FOLDER]` | `git clone`, for a repository that is checked first. With a warning sign, or a file it couldn't read, it clones nothing unless you add `--anyway` |
| `legwork protect NAME [--apply]` | Move one of those servers into the sandbox: installs, scans and tries it, and shows the change. Playwright's and Chrome DevTools' servers get [a browser of their own](browser.md). `--apply` makes it, except in a config in TOML (Codex) or with comments: then it prints what to change by hand. `--all`, `--app APP`, `--update`, `--allow-read PATH`, `--allow-write PATH`, `--allow-net`, `--no-net`, `--install-scripts` |
| `legwork tools [NAME] [--used] [--only NAME,NAME] [--add NAME] [--drop NAME] [--all] [--apply]` | Which tools of your servers you use and what the others cost you, and to switch them off ([how](tools.md)). `--days N` counts further back |
| `legwork why [NAME] [--start] [--fix]` | Why a server doesn't start, and what to do ([how](why.md)). Reads the configs and your apps' own logs; only `--start` starts it |
| `legwork acts [SERVER]` | What your servers did with their keys, and what was stopped ([how](acts.md)). For servers with a [chip](chips.md) |
| `legwork allow SERVER 'ACT' [--not]` | Let a server do something that was stopped. Only a person at a terminal can say yes |
| `legwork undo [NUMBER or last] [--since 2h] [--anyway]` | Put back what a server changed with your key ([how](undo.md)) |
| `legwork back [--since 1d] [--all] [--json]` | You are back: which AI waits for you, and what was done meanwhile ([how](back.md)). Reads Claude Code's records |
| `legwork try PROJECT [-- COMMAND]` | Run a stranger's project in the sandbox with fake secrets, and see what it does |
| `legwork lock [FOLDER] [-- COMMAND]` | Write down what a project does when it runs, as a file to keep beside it ([how](lock.md)) |
| `legwork dev [FOLDER] [-- COMMAND]` | Work on a project, held to what its lock says |
| `legwork unprotect NAME [--apply]` | Put the entry back as it was |
| `legwork run [--name NAME] [--using PATH] [--allow-read PATH] [--allow-write PATH] [--allow-net] [--env NAME] -- COMMAND` | Start any local MCP server in the sandbox: what `protect` writes in the config |
| `legwork doctor` | Check this machine is ready: sandbox, cache, key, search limit, client configs. Read-only; prints no keys. Paste it into bug reports |
| `legwork show owner/repo` | What a built tool came from: the commit that was scanned, the wrapper's hash, the install command and every package it installed |
| `legwork log owner/repo` | A tool's record, written by Legwork outside the sandbox: the hosts each install reached, and what the sandbox blocked while it ran (on Linux, network attempts) |
| `legwork clean [owner/repo]` | Free disk space: remove old and failed builds and old installs of protected servers, keep the ones in use. `--dry-run`, `--all` |

Builds live in `~/.legwork` (override with `LEGWORK_HOME`). A failed build
saves its full error output to `attempts.log` in its build folder. Each
build keeps its own environment, which is several GB for repos that use
PyTorch: `legwork clean` removes old and failed builds and keeps the ones
you serve (`--dry-run` to preview, `--all` to remove those too). The copy a
protected server starts from, and what that server saved, are always kept.
