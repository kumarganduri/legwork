# Build one tool from the command line

You need **macOS or Linux** and [uv](https://docs.astral.sh/uv/). Tools in
the [public cache](../cache/) need nothing else. For any other repo you also
need a model key for an OpenAI-compatible chat-completions endpoint (see
[Model providers](model-providers.md)). Legwork itself is free; the only cost
is your own model usage, which is 1–3 calls per build.

A repo in the [public cache](../cache/) needs no model and no API key:

```sh
uvx legwork-mcp@latest jsvine/pdfplumber
```

It installs and tests the cached wrapper in about a minute, then prints the
line to connect it:

```
Installed the cached MCP wrapper for jsvine/pdfplumber; it passed its self-test here.
  What it wraps: Extract text, tables, and low-level page objects from local PDFs using pdfplumber's Python API

Connect it to Claude Code:
  claude mcp add pdfplumber -- ~/.local/bin/uvx legwork-mcp serve jsvine/pdfplumber
```

For any other repo, Legwork has a model write the wrapper (1–5 minutes,
1–3 model calls on your own key; see [Model providers](model-providers.md)):

```sh
export LEGWORK_LLM_ENDPOINT=https://api.openai.com/v1
export LEGWORK_LLM_API_KEY=...        # your own key; never a CLI flag
export LEGWORK_LLM_MODEL=gpt-5

uvx legwork-mcp@latest owner/repo
```

It also prints an `mcpServers` block for Claude Desktop, Cursor and other
clients. For Claude Desktop, add it to `claude_desktop_config.json` **while
the app is quit**: the running app writes its settings back on exit and
drops edits it didn't make. For a permanent `legwork` command: `uv tool
install legwork-mcp`.

**Upgrading:** `uvx` keeps using the version it first downloaded. To get
fixes (and the cache that ships with them), use `uvx legwork-mcp@latest`
once, or `uv cache clean legwork-mcp`. `legwork doctor` warns when a client
is pinned to an old version.

**The name:** the package is `legwork-mcp`. `pip install legwork` and
`uvx legwork` install an unrelated astronomy package.

## What "built" means

The self-test calls the **simplest** documented command and checks the
shape of its result. So "built" means the wrapper starts and its simplest
tool works. It does not mean every tool works. In the trial:

- golive-skill's wrapper exposes its read-only commands, not its deploy
  flow, which needs accounts.
- AnyJev's decision tool needs a running vLLM server, which the self-test
  didn't have.

The same model writes the wrapper and its self-test, so a wrapper that
misread the README can pass its own wrong test. **Cached tools have one
more check:** a known answer, a fixed input and the output a person expects
from it, which must pass before an entry is added or changed
([#3](https://github.com/kumarganduri/legwork/issues/3)).

Tools that must reach the network at run time need `--allow-net`; without
it the network is off.

## Contributing a wrapper

`legwork contribute owner/repo` writes `cache/<owner>__<repo>/` containing
`wrapper.py` and `manifest.json`, and prints a PR description. Before
writing anything, it:

- blocks the entry if the wrapper copies 50+ words in a row from the source repo
- re-runs the self-test in the sandbox
- blocks the write if any output contains something shaped like an API key,
  including your own configured key

A GPL, AGPL, missing or unrecognized source license is flagged in the
manifest and the PR description, but not blocked. If the repo has commits
newer than the build or the existing entry, you get a warning. Open the PR
yourself; a bad entry is removed with a plain `git revert`.
