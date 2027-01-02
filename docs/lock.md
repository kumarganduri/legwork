# Hold a project to what it did before

*New. On macOS and [Linux](linux.md). On Linux, `legwork dev` needs Linux 5.13 or later.*

A scanner asks whether code looks bad, and an attacker can rewrite code for ever. `legwork.lock` asks something else: **does this project do anything it didn't do before?**

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

```sh
legwork lock          # run it in a sandbox and write down what it does
legwork dev           # work on it, held to that
```

## What is written down

```json
{
  "schema": 1,
  "steps": {
    "get the packages": {
      "starts": ["env", "node", "npm-cli.js"],
      "reaches": ["registry.npmjs.org:443"]
    },
    "npm run dev": {
      "starts": ["bash", "env", "node", "npm-cli.js", "sh"]
    }
  }
}
```

The programs each step starts, and the addresses it reaches. Keep the file with the code. When an update does something new, `legwork lock` says so and changes nothing until you add `--accept`, and then it is one new line in a pull request.

## What can't be written down

Opening a secret, a file of yours outside the project, the clipboard, the keychain, or another app. The file has no word for these. So a tired yes, or a change to the file, can't allow them. While a project is recorded and while you work, it sees a made-up home folder with bait in it, and never your own.

## A lock that came with a project

Someone else's lock says what they saw, or what they want you to allow. So Legwork shows it and starts nothing until you decide. `legwork lock` records the project on your computer and drops every line it didn't see. `legwork dev --trust` takes the lock as it is.

## Why waiting doesn't help an attacker

Malware often waits for days, so that nobody sees it in a test. Here that is no use. What it does while it is recorded, it does among fake secrets, and Legwork reports it. What it does later isn't in the lock, and the sandbox refuses it.

## While you work

`legwork dev` starts the project where it is. It can change the project's files, but not those that act outside the sandbox later: `.git`, `.vscode`, `.claude`, `CLAUDE.md`, the lock itself and others like them, at any depth. Files you build by, such as `package.json`, it may change, and Legwork lists those that did. `legwork dev -- npm test` runs another command, if you recorded it with `legwork lock -- npm test`. `legwork dev --install` installs packages under the lock: they are fetched first without running anything, and then their install scripts run without internet.

## What it can't do

- **An allowed program can do anything a program can, inside the sandbox.** With `node` in the lock, any JavaScript runs. It still can't start programs or reach addresses that aren't in the lock, and can't read your files.
- **An allowed address is a way out.** What the project itself holds, such as its own code or a key in its `.env`, could go there. `legwork dev` names the addresses before it starts.
- **Your editor is not in the sandbox.** Check a project you don't know before you open it: [`legwork check`](check.md).
- Install scripts that download something fail for now, for they have no internet.
- A sandbox shares the computer's kernel. If you think a project is malware, use a computer with nothing of yours on it.
