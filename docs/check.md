# Check a project before you open it

```
uvx legwork-mcp@latest check owner/repo
uvx legwork-mcp@latest check ~/Downloads/coding-test
```

Opening a folder can run code. An editor can start a task, an AI app can start a hook or an MCP server, and `npm install` can run the project's own scripts. Attackers use this: security researchers have reported [fake job interviews](https://radar.securityalliance.org/vs-code-tasks-abuse-by-contagious-interview-dprk/) that ask you to open a "coding test", and [public repositories](https://research.jfrog.com/post/beyond-testmetest-42-hijacked-github-repos/) changed to start malware through AI apps.

`legwork check` reads the project first and tells you what would start, and when. It needs no account and no key, and it runs nothing. This is a harmless copy of a trick from those reports:

```
~/Downloads/coding-test

! 1 warning sign. Don't open this project in an editor or an AI app until you know why.

When you open it
  ! VS Code runs node public/font/fa-brands-regular.woff2  (.vscode/tasks.json)
      ? it is set to run without showing its window
      ! it runs a file that has the name of a font, a picture or a document
      VS Code asks once per folder; Cursor, which reads the same file, doesn't ask unless you turned its Workspace Trust on.

When you install it
  • npm runs husky (prepare)  (package.json)

Legwork read files and ran nothing. This is about what starts by itself: a program you start from the project can do anything your account can.
```

Someone sent you a zip file? Unpack it, and check the folder before you open it in an editor. With a link to GitHub you don't have to download anything first.

## Make it a habit

- `legwork clone owner/repo` checks a repository, and clones it when there is no warning sign.
- With [Legwork's hub](hub.md) in Claude, Cursor or another AI app, ask your AI: "Is it okay to open github.com/owner/repo?" It uses the same check, for repositories on GitHub only, not for folders on your computer.

## What it reads

| When | What |
|---|---|
| You open it | VS Code and Cursor tasks that start with the folder, hooks that run when Claude Code, Cursor, Gemini CLI, Codex or Copilot starts, opencode plugins, MCP servers in the project (also those that only Copilot starts, or that are written where an app may not look), dev container commands that run on your own computer, `.envrc`, settings that answer an app's safety question for you, and in a folder the settings and hooks of its own `.git` |
| You install it | `preinstall`, `install`, `postinstall`, `prepare` and the like in `package.json`, `binding.gyp`, `.pnpmfile.cjs`, `setup.py` |
| An AI app works in it | The other hooks, permission settings, the hooks and MCP servers that an agent or a skill brings in its own file, and instruction files such as `CLAUDE.md` and `AGENTS.md` with text you can't see or orders to act behind your back |

It also reads the project's own scripts that these start.

## What the marks mean

- `!` is a warning sign: real attacks do this and ordinary projects seldom do, such as downloading something and running it, or running a file that has a font's name.
- `?` is worth a look: attacks do this, and so do some ordinary projects. A file that Legwork couldn't read gets one too.
- `•` is something that starts by itself. Most of these are ordinary.

In a test on 153 public projects on 27 December 2026, 63 of them popular and 90 chosen because they have hooks or tasks, none got a `!`, 14 had something to look at, and two had a file it couldn't read. The rules were improved on those projects, so a fairer test is 99 others with hooks or tasks: two got a `!`. One really downloads an installer and runs it when you install the project; the other only prints a message about one.

## What it can't tell you

**No warning sign does not mean safe.** The check covers what starts by itself. A program you start from the project, such as `npm start`, can do anything your account can. An attacker who knows these rules can also write around them, so read the list, not only the marks. Plugins (other than opencode's), editor extensions, JetBrains settings, and packages the project depends on are not covered.

If you don't trust a project and still have to run it, use a computer or a virtual machine with nothing of yours on it.

## Only what is new

Attackers also add a hook to a project that people already trust. To see only what changed:

```
legwork check --new-since ORIG_HEAD      # after a git pull
legwork check --new-since origin/main    # on a branch
```

It lists what a commit didn't have yet, and what was there but now runs another command or a changed script. Use it on your own projects: it reads the folder's git store.

On GitHub, this checks every pull request. It runs nothing from the pull request, and needs no key:

```yaml
name: What starts by itself
on: pull_request
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: astral-sh/setup-uv@v6
      - run: uvx legwork-mcp@latest check "$GITHUB_WORKSPACE" --new-since "origin/$BASE"
        working-directory: ${{ runner.temp }}  # so no settings file of the pull request is in reach
        env:
          BASE: ${{ github.base_ref }}
```

## In a script

`--json` prints everything, folders inside the project included. The exit code is 0 for no warning sign, 1 for something to look at or a file that couldn't be read, and 2 if the check couldn't be done.
