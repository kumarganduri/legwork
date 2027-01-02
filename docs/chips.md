# Give programs a chip, not your key

*New, and still under review.*

An MCP server that talks to GitHub needs your GitHub key. So it has it, and so does every package it is built from, and whoever takes over one of them. With Legwork it doesn't have to.

In a casino you play with chips. Outside they are worth nothing. Legwork gives a program a **chip**: a made-up key that looks like yours. When the program calls the service the key is for, Legwork puts the real key in its place, on the way out. Anywhere else the chip is just letters.

```
the program:  Authorization: Bearer ghp_x7Kq…   (a chip)
      │
   Legwork    is this going to api.github.com?  yes: put the real key in
      │
the service:  Authorization: Bearer ghp_…       (your key)
```

- **The program never sees the key.** Not in its settings and not in a file. If the service itself shows a piece of your key in an answer, Legwork cuts that answer off.
- **The key goes in one place only:** the header in which that service takes keys. In a text, a title or any other header a chip stays a chip, so a program can't have the service publish your key.
- **A stolen chip is worth nothing.**
- **A theft is certain, not a guess.** Nobody else knows the chip. When one goes to another address, something took it, and `legwork audit` tells you which server and where to.

## For an MCP server

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork audit                                  # which servers hold a key
legwork protect github --chips --allow-net     # what would change
legwork protect github --chips --allow-net --apply
```

It moves the server into the sandbox and takes its key away: from then on it gets a chip. `legwork unprotect github --apply` puts everything back. For the keys of well-known services Legwork knows the address. For another, say it: `--chip MY_API_KEY=api.example.com`.

Your key itself stays where it was, in your AI app's config. The server can't read that.

## For a project

`legwork dev` does it by itself for the keys in `.env`: the project gets chips, and the files with the real ones are closed to it: `.env` and others like it, `*.pem` and `credentials.json`. A secret that can't be a chip is kept back, and Legwork says which and why. The [lock](lock.md) says where each key may go, by name and never with its value:

```json
"keys": {
  "MY_API_KEY": ["api.example.com:443"]
}
```

Say it with `legwork lock --key MY_API_KEY=api.example.com`.

## What it can't do

- **While it runs, a program can still use your key**, through Legwork, for whatever the key allows. It can't take it along. Give keys as few rights as you can.
- **Some keys only sign, and are never sent**, such as Amazon's secret access key. They can't be chips, and Legwork says so. The same goes for database passwords.
- **A program has to accept Legwork's certificate for the run.** Node 24, curl, and most Python programs do. Apple's own `/usr/bin/python3` and programs written in Go on a Mac don't, and then their requests fail.
- **If an answer ever shows a piece of your key, the key is off** until the server starts again. Otherwise many answers could be used to try out keys.
- **An answer that comes packed is refused** when it is from the key's own service. Legwork asks for plain ones, and nearly every service sends them.
- **Beside a VPN app in "fake IP" mode** (Clash, Surge and others), a server with a chip reaches only the addresses its keys are for and well-known services. Of any other, Legwork can't see whether it is on the internet or in your home.
- On Linux a program can go around Legwork's proxy. It then has a chip, which gets it nowhere.
