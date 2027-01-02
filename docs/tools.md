# Switch off the tools you don't use

*New.*

Every MCP server brings all its tools, and most are never used. On the computer Legwork is made on, 340 tools were offered over 25 days and 22 were used. The rest take room in your AI's context, make it choose among more than it needs, and are there for the day a text from a stranger talks it into one.

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork tools                        # what you used, of every server; starts nothing
legwork tools files                  # all tools of one, what each costs, how often you used it
legwork tools files --used --apply   # keep those you used, and switch the others off
```

```
files (Cursor), used in Claude Code in the last 30 days:
    on  read_text_file          9 times     427 tokens
    on  list_directory          4 times     282 tokens
    on  edit_file               3 times     577 tokens
  - off delete_file             0 times     262 tokens
  - off write_file              0 times     270 tokens
  …
Switched on: 18 -> 3 of 18 tools. About 5,905 -> 1,286 tokens
```

A tool that is off is **neither shown to your AI nor run**. That holds in every AI app, and also when the AI asks for the tool by its name. The AI is told that you switched it off, and how you can switch it on.

```sh
legwork tools files --add write_file --apply
legwork tools files --drop edit_file --apply
legwork tools files --only read_text_file,list_directory --apply
legwork tools files --all --apply    # as it was
```

The server has to run through Legwork: `legwork protect files --apply` first. Without `--apply` nothing is changed, and with it the old config is kept.

## Good to know

- **A tool that comes with an update is off** until you add it. `legwork tools files` shows it.
- What you used is counted in the records that Claude Code keeps on your computer. Only the names of the tools are taken from them, and nothing is sent anywhere. Other AI apps write no such record: there you choose with `--only`.
- `legwork tools` also names servers in Claude Code that you didn't use once. In other apps it can't know.
- One you need once a year looks unused. Look at the list before you add `--apply`.
- The number of tokens is an estimate, at four letters to a token. Some apps, such as Claude Code, load many tools only when they are needed. There you gain less room, and the tools you don't want are off all the same.
- It costs one more small process for each server. A message that it can't read for certain is not passed on.

## What it can't do

- It switches tools off by their name. A server with one tool that does everything, such as running any command, is as strong as before.
- A server can do more than its tools say. What it can reach is limited by the [sandbox](../THREAT_MODEL.md), not by this.
