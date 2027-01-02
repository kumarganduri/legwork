# A browser for your AI, and none of yours

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

[Microsoft's Playwright server](https://github.com/microsoft/playwright-mcp) lets an AI open web pages, click and read. It normally runs with your full access. That is a bad mix: what a page says reaches your AI, and a page can say "now run this". One of the server's tools, `browser_run_code_unsafe`, runs code that the AI writes, and from there it can read every file that you can.

```sh
legwork protect playwright            # what would change
legwork protect playwright --apply
```

Legwork gives it a browser of its own and puts both in the sandbox:

| | |
|---|---|
| Your files | ✗, but for folders you name with `--allow-read` |
| Your cookies, sign-ins, history and open pages | ✗ |
| Clipboard, keychain, your other apps | ✗ |
| The internet | ✓, and sites you run on this computer, such as `localhost:3000` |
| Pictures of a page, reading, clicking, typing | ✓ |

`protect` downloads the browser (about 90 MB, from Microsoft's address for Playwright), opens an empty page with it, and only then changes your config.

## What is different from before

- **You don't see it.** The browser has no window.
- **It is signed in nowhere.** To give it one sign-in, save it with Playwright (`npx playwright open --save-storage=login.json example.com`, sign in, close the window) and add `"--storage-state", "/full/path/login.json"` to the server's arguments. It then has that sign-in, and so has everything that talks it into something.
- **It forgets** when your app closes it.
- **Only Chromium.** An entry that asks for Firefox or WebKit is left alone.
- **Files it makes**, such as a PDF, are in Legwork's folder for the server, and the answer names them in full.

## What it doesn't do

- It doesn't make a page's words true or harmless. An AI that is talked into something can still do it on the web, with the sign-ins you gave.
- It can reach programs that listen on your computer, such as a database without a password.
- An entry that uses your own browser (`--extension`, `--cdp-endpoint`, `--user-data-dir`) is left as it is. There is no sandbox for that: your browser is what it is meant to use.
- Chrome DevTools, Puppeteer's old server and browser-use are still left alone.
