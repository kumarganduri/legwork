# Why doesn't my MCP server start?

*New.*

Your app says "failed", or "Connection closed", and nothing more. The reason is usually written down already: the app keeps what the server said before it ended, in a log of its own. This finds it, and says what to do.

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork why             # every server in every app
legwork why weather     # one of them
```

```
  ✗ weather (Claude Code): its setting WEATHER_API_KEY isn't there
      it said: Error: WEATHER_API_KEY environment variable is required
      → put it under "env" in ~/.claude.json, as "WEATHER_API_KEY": "…"
      Claude Code last tried 2 min ago
  ✗ notes (Claude Desktop): Claude Desktop can't find npx, but it is on this computer: ~/.nvm/versions/node/v24.1.0/bin/npx
      it said: spawn npx ENOENT
      → write that path as its command in ~/Library/Application Support/Claude/claude_desktop_config.json
      → or let Legwork do it: legwork why notes --fix
  ✓ files (Cursor): it worked 3 h ago
```

There is nothing to set up. It starts nothing and sends nothing. Every value from your config that could be a key is blanked out in what it shows, in the forms in which programs print one, and so are others that look like keys. Still, read it before you post it anywhere.

## Or ask your AI

With the [hub](hub.md) or Legwork's extension for Claude Desktop, just ask: *"Why doesn't my weather server start?"* It gives the same answer in the chat. Your AI then sees the names of your servers and what they said, with the keys blanked out.

## When no log has the answer

```sh
legwork why weather --start
```

This starts the server here as the app does, **with the same access the app gives it**, asks for its tools, and stops it again. It starts in your home folder, or in the one that the config names, and not in the one you stand in. It doesn't do that for a server whose config came with a project you cloned.

## When the app doesn't show the server at all

Then it is mostly in the wrong place in the config, and the app says nothing about it. Most apps look under `mcpServers`, VS Code's own file has `servers`, and instructions are often written for another app than yours.

```
  ✗ weather (Cursor): Cursor doesn't see it: under "servers", and Cursor looks under "mcpServers"
      → in ~/.cursor/mcp.json: call it "mcpServers" there. Then restart Cursor
```

It also finds servers with no key around them, in a list, in a block that was pasted inside another, and in a key that is there twice, of which only the last one counts.

## What it knows

A config with a comma too many, for which an app can drop all its servers. A command that has its arguments in it, as in `"command": "npx -y some-server"`. A program that isn't installed, or that only your terminal finds. A file that is gone. A key that is missing, empty, or still the example from the instructions. A `~` in an argument, which apps take as it stands. A package that doesn't exist, or a part of one that is missing. A Node or Python that is too old. A port that is taken, a database or Docker that isn't running, no way to the internet, a key that the service refused, text in the place of the protocol, and a start that takes too long.

`--fix` repairs two of these, the program that the app doesn't find and the command with its arguments in it, and keeps the old config. It never takes a program from the folder you stand in. The others need something that only you have.

## What it can't do

- It reads the logs of Claude Code, Claude Desktop and Cursor. Of other apps it sees the config only, and `--start` works for all.
- It knows common reasons by their words, and a server can say one thing and mean another. What only warned is called "perhaps". A reason that it doesn't know is shown as the server said it.
- A program that a server starts in a session of its own can go on after `--start`.
- A server that starts and then does its work badly is fine, as far as this can see.
