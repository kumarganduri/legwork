# Undo what an AI did with your key

*New, and still under review.*

Your AI deletes the wrong branch, or a sentence in an issue tells it to. Tools that guard you have to tell good from bad beforehand, or ask you every time. Legwork does neither where it doesn't have to: **what can be put back may go, and one command puts it back.**

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork undo              # what your servers changed, the newest first
legwork undo 12           # put this one back
legwork undo last
legwork undo --since 2h   # all of the last two hours
```

It works for servers with a [chip](chips.md), whose requests go through Legwork. Before one changes something, Legwork reads how it is now, at the same address and with the same key, and writes down which requests would bring that back.

| On GitHub and Notion | |
|---|---|
| A branch that was deleted or moved by force | put back where it was |
| A file that was written over, deleted or made | its old text back, or the file gone, in a new commit |
| An issue or pull request whose title, text, state or labels were changed | as before |
| A repository that was archived | open again |
| A Notion block that was deleted | out of the trash |

For other services it writes a way back down as well, when they show what they let be changed. But there it doesn't let anything go that would have been stopped, for nobody has shown that it works.

## What still waits for you

What can't be undone:

- deleting a repository, making it public or letting someone in
- private text on its way into the open
- a file that runs by itself, such as a GitHub workflow. Its old text could be put back, but not the secrets it sent away meanwhile
- merging a pull request from someone else's fork, any merge or moved branch that brings such a file, making another branch the default one, and approving a run
- deleting a tag, or moving it by force: a release whose tag goes becomes a draft, and stays one

See [acts and flows](acts.md).

So do more than 20 deletions in an hour, and all of it with `--strict`.

## It is careful

- **It never writes over what came later.** If someone changed it again, it is left alone, unless you add `--anyway`.
- **It looks whether it worked**, and says so only then.
- **It puts no private text in a place that became public** in the meantime.
- Your key isn't kept. Undoing takes it from your AI app's config again.

## What it can't do

- **It brings back what was there, not what happened.** Mails that GitHub sent stay sent, a pull request that was closed because its branch went stays closed, and what a deployment did is done.
- A deleted branch can come back for as long as GitHub keeps its last commit.
- The old text of an issue is kept on your computer for 30 days, in `~/.legwork/undo.db`, which only you can read. Of files only git's number is kept.
- Your project's own workflows run its scripts and tests, with its secrets, as soon as a file changes. So an ordinary change can run code at once. Undoing it brings the file back and not what ran.
- An AI can write what a stranger told it, into a file as anywhere else. That is an ordinary change, which you can undo.
- A label or a comment can set off a robot of your project.
- A change to a file, branch, issue or repository on GitHub that has no way back, such as a file that is too large, still goes if it destroys nothing. You are told on the server's log.
- Some files run on *your* computer once you fetch them and open the project or install it: `package.json`, `.vscode/tasks.json`, `.claude/settings.json`. Changing them doesn't wait. Look at what your AI pushed before you run it.
- Changes by GraphQL, and most of Slack, Linear and Jira, have no way back yet.
- A file that could be run as a program may lose that mark when it is put back.
