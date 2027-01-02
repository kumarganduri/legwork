# You're back: what waits for you?

*New.*

You work with three AIs in four folders, and went for lunch. Which one is waiting for you? What did the others do?

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork back --all          # every folder, those that wait for you first
legwork back                # only this one
legwork back --all --since 1d   # the whole day, for a stand-up or the next morning
```

```
~/shop: WAITS FOR YOU, 42 min ago
  ? Shall I merge it?
  You said: fix the login
  Files:    2 changed, +31 -8: login.py, test_login.py
  Tests:    ✓ 43 passed, when they last ran
  Commits:  abc1234 fix: the login
  Opened:   https://github.com/me/shop/pull/7
```

There is nothing to set up. Claude Code writes down its work on your computer, and this reads it.

- **It is no summary by an AI.** Commits, files, tests and pull requests are read from what the commands answered. If your AI says "all tests pass" and the last run had three failures, it says three.
- **It never leaves your computer**, and Legwork keeps no copy.
- Keys in the usual forms that you typed into a message are blanked out. A password that looks like any other word isn't known as one.

## What it can't do

- It knows Claude Code, in the terminal and in the desktop app, and no other AI app yet. Sessions in the cloud aren't on your computer.
- Tests are counted for the usual programs, such as pytest, jest, vitest, cargo and go, when one is run by its name. A script of your own that prints its own words isn't counted.
- What a helper of your AI did by itself isn't counted.
- Files that a command changed are known only where Claude Code noted them.
- One that worked last more than 15 minutes ago, and didn't finish, is called stopped. A long command can look like that.
