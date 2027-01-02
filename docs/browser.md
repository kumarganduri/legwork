# A browser for your AI, and none of yours

With `uvx`, write `uvx legwork-mcp@latest` where this page says `legwork`.

[Microsoft's Playwright server](https://github.com/microsoft/playwright-mcp) lets an AI open web pages, click and read. [Google's Chrome DevTools server](https://github.com/ChromeDevTools/chrome-devtools-mcp) also measures how fast a page is and what it loads. Both normally run with your full access. That is a bad mix: what a page says reaches your AI, and a page can say "now run this". One of Playwright's tools, `browser_run_code_unsafe`, runs code that the AI writes, and from there it can read every file that you can.

```sh
legwork protect playwright            # what would change
legwork protect playwright --apply
```

(`playwright` is the name in your config. `legwork audit` shows yours.) Legwork gives it a browser of its own and puts both in the sandbox:

| | |
|---|---|
| Your files | ✗, but for folders you name with `--allow-read` |
| Your cookies, sign-ins, history and open pages | ✗ |
| Clipboard, keychain, your other apps | ✗ |
| The internet | ✓, and sites you run on this computer, such as `localhost:3000` |
| Pictures of a page, reading, clicking, typing, and with Chrome DevTools recordings of its speed | ✓ |

`protect` downloads the browser (110 to 140 MB, from Microsoft's address for Playwright), opens an empty page with it, and only then changes your config.

## What is different from before

- **You don't see it.** The browser has no window.
- **It is signed in nowhere.** To give Playwright one sign-in, save it with Playwright (`npx playwright open --save-storage=login.json example.com`, sign in, close the window) and add `"--storage-state", "/full/path/login.json"` to the server's arguments. Then run `legwork protect playwright --allow-read /full/path/login.json --apply`. It then has that sign-in, and so has everything that talks it into something.
- **It forgets.** Cookies go when your app closes it. What it wrote down of the pages, in Legwork's folder, is deleted at its next start, and so are the cookies if it didn't end in the ordinary way.
- **Only Chromium.** An entry that asks for Firefox or WebKit is left alone.
- **Files it makes**, such as a PDF, are in Legwork's folder for the server until its next start. Playwright names them in full. Chrome DevTools can't save one into your project.

## What it doesn't do

- It doesn't make a page's words true or harmless. An AI that is talked into something can still do it on the web, with the sign-ins you gave.
- It can reach programs that listen on your computer: a database without a password, or your own browser if you started it with a debugging port.
- An entry that uses your own browser (`--extension`, `--cdp-endpoint`, `--browserUrl`, `--autoConnect`, `--user-data-dir`) is left as it is. There is no sandbox for that: your browser is what it is meant to use.
- The browser itself isn't scanned: it is a compiled program, as Google and Microsoft hand it out. And it is downloaded with the internet on, also with `--no-net`, which is about the time after.
- On Linux the browser needs some libraries of the system. If one is missing, `protect` says so, and how to install them: `sudo npx playwright install-deps chromium` on Ubuntu and Debian. Elsewhere your system's own Chromium package brings them, such as `sudo dnf install chromium` on Fedora.
- Puppeteer's old server and browser-use are still left alone.
