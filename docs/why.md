# Why doesn't my MCP server start?

*New.*

Your app says "failed", or "Connection closed", and nothing more. The reason is usually written down already: the app keeps what the server said before it ended, in a log of its own. This finds it, and says what to do.

```sh
legwork why             # every server in every app
legwork why weather     # one of them
```

```
  ✗ weather (Claude Code): its setting WEATHER_API_KEY isn't there
      it said: Error: WEATHER_API_KEY environment variable is required
      → put it under "env" in ~/.claude.json, as "WEATHER_API_KEY": "…"
      Claude Code last tried 2 min ago
  ✗ notes (Claude Desktop): Claude Desktop can't find npx. Your terminal can: it is at ~/.nvm/versions/node/v24.1.0/bin/npx
      it said: spawn npx ENOENT
      → write that path as its command in ~/Library/Application Support/Claude/claude_desktop_config.json
      → or let Legwork do it: legwork why notes --fix
  ✓ files (Cursor): it worked 3 h ago
```

There is nothing to set up. It starts nothing, sends nothing, and shows no key.

## When no log has the answer

```sh
legwork why weather --start
```

This starts the server here as the app does, **with the same access the app gives it**, asks for its tools, and stops it again. It doesn't do that for a server whose config came with a project you cloned.

## What it knows

A config with a comma too many, for which an app can drop all its servers. A program that isn't installed, or that only your terminal finds. A file that is gone. A key that is missing, empty, or still the example from the instructions. A `~` in an argument, which apps take as it stands. A package that doesn't exist, or a part of one that is missing. A Node or Python that is too old. A port that is taken, a database or Docker that isn't running, no way to the internet, a key that the service refused, text in the place of the protocol, and a start that takes too long.

`--fix` repairs one of these, the program that the app doesn't find, and keeps the old config. The others need something that only you have.

## What it can't do

- It reads the logs of Claude Code, Claude Desktop and Cursor. Of other apps it sees the config only, and `--start` works for all.
- It knows common reasons by their words. Another one is shown as the server said it, or as not known.
- A server that starts and then does its work badly is fine, as far as this can see.
