# Threat model

Legwork runs code nobody reviewed: a repo's install steps, and a wrapper a
model wrote from a README a stranger wrote. This page says what that code
can and can't reach, how that compares with Docker or a VM, and which
escapes have been found and fixed so far. The short version is in the
README's [Risks](README.md#risks-stated-plainly).

## What a tool can and can't do

A tool goes through three phases. **Install** runs the repo's install
steps, with network on because package installs need it. **Self-test**
runs the wrapper once, with network off. **Serve** runs it for your AI, by
default with no network and none of your files.

| | Install | Self-test | Serve | Serve with `--allow-net` |
|---|---|---|---|---|
| Your home folder | ✗ | ✗ | only folders you grant, read-only | same |
| Secret folders (`~/.ssh`, `~/.aws`, keychains, shell startup files, AI client configs, `~/.legwork.env`) | ✗ | ✗ | ✗, can't be granted | ✗ |
| System folders (`/usr`, `/opt`, `/etc`) | read | read | read | read |
| `/tmp`, macOS's per-user temp folder, `/Volumes` (external drives) | macOS: read; Linux: an empty private `/tmp` | same | same | same |
| Writing files | its own folder only | its own folder only | its own folder only | its own folder only |
| The internet | ✓ | ✗ | ✗ | ✓ |
| Services on this machine over TCP (`localhost`: databases, dev servers, debug ports) | macOS: ✗; **Linux: ✓** (see below) | ✗ | ✗ | ✓ |
| Unix sockets (SSH agent, Docker, password managers, X11) | ✗ | ✗ | ✗ | ✗ |
| macOS system services (clipboard, opening or scripting apps) | ✗ (the 13 that builds and tools need are allowed) | same | same | same |
| Your environment variables, model key, GitHub token | ✗ (it gets `PATH`, `HOME` and `TMPDIR` pointing into its own folder) | ✗ | ✗ | ✗ |
| Other processes | only the ones it started | same | same | same |
| What your AI sees | the install's result | the self-test's result | the tool's replies, labelled as untrusted and size-capped | same |

"Its own folder" is the build folder under `~/.legwork` (or
`LEGWORK_HOME`). Files a tool makes there are copied by the hub to
`~/Legwork/outputs/<tool>/`, outside the sandbox: never through a link,
never a hard-linked file, never executable, and on macOS marked with the
quarantine flag that downloaded files get.

**A granted folder is readable in full**, including any `.env` file or key
inside it, and a tool with both a folder and network could upload what it
reads. The refused places are a list of known credential locations, so it
can miss one your setup uses.

**Every grant is yours.** The folders and network you start the hub with
are a ceiling: an install can ask for those or less, and your client
shows you what it asks for before it runs (in clients that ask; see the
README's client table).

## What an approval covers

Approving `install_tool` approves a **repository and the grants** you see
(folders, network). It doesn't approve a commit or exact code:

- Legwork clones the repo's default branch as it is at that moment, scans
  it, and builds. For a cached tool the install command is the one in the
  cache, pinned to a package version. For a fresh build a model writes it,
  usually unpinned, so its dependencies resolve at build time.
- **A fresh build's install command is approved before it runs.** The
  build stops once the model has written it and shows it; nothing of it
  runs until you approve that exact text (`install_tool` with
  `install_command`, so your client's approval prompt shows the command;
  `legwork build` asks y/N). Any other text runs nothing; an empty one
  declines; after 30 minutes with no answer the build stops. A retry that
  only rewrites the wrapper keeps the approved command; a rewritten
  command is asked about again. The approval is appended to the tool's
  record. What you don't review is the wrapper the model writes: it runs
  in the sandbox with the grants you gave, and its hash is recorded.
- Every build records **what it came from**: the commit that was cloned
  and scanned, the wrapper's SHA-256, the install command, and the
  packages the install resolved to. The install reply shows a summary, and
  `legwork show owner/repo` prints it all. The package list is read from
  the packages' own metadata files, which the install wrote, so it's a
  record of what the install says it installed, not proof.
- A built tool is reused. There are no silent rebuilds: new commits
  upstream are never installed until you install again, which is a new
  approval. `list_installed_tools` says when a repo has moved on since its
  build, with a link to exactly what changed (a GitHub compare between the
  built commit and the new one) and the `commit` to install once you've
  read it.
- **Building an exact commit.** `install_tool` with `preview: true`
  installs nothing and says which commit would be built and how it would
  be installed (for a cached tool, its install command). `install_tool`
  with `commit` (a full SHA, or a tag that Legwork resolves to one before
  cloning) builds exactly that, so the call your client asks you to approve
  names the commit. For a tool built from source that's what's installed;
  a cached tool installs its pinned package, and the commit is the source
  that was scanned. Asking for a different commit than the one installed
  builds it; the same commit is reused.

## What is recorded

Legwork keeps a record for each tool in `~/.legwork/records/`, outside every
folder the tool's code can write, so that code can't edit what it's
recorded doing. Legwork writes it from outside the sandbox and only ever
appends to it. `legwork log owner/repo` prints it.

- **The install commands you approved** for fresh builds, with how
  (`install_tool` or `legwork build`), before they ran.
- **Hosts an install reached.** Installs go through a small proxy Legwork
  runs on this machine (`HTTP_PROXY` / `HTTPS_PROXY`, which pip, uv, npm,
  git, curl and common download libraries honour). It records each host
  and port and the bytes each way, never the contents, and it only
  connects to public internet addresses, so it can't be used to reach
  services on this machine or your network. The install reply lists the
  hosts.
- **What the record can miss.** Code that opens its own connections
  instead of using the proxy isn't in the list. With
  `LEGWORK_INSTALL_NETWORK=proxy` (experimental, macOS only), installs can
  reach the internet only through the proxy, so the list is complete; the
  record says which mode it was.
- **What the sandbox blocked while a tool ran.** Added to the call's reply
  and appended to the record. `LEGWORK_RECORD_DENIALS=off` turns it off.
  - **macOS:** the hub watches the kernel's live sandbox log and keeps only
    denials from each tool's own processes: a network attempt (macOS hides
    the destination, so only the port is known), a read or write outside
    what the tool may touch, a signal to another process. The routine
    denials every sandboxed program makes are dropped. It's best effort:
    macOS reports a repeated identical denial once and summarizes the
    duplicates later, and a child process that exits before Legwork looks
    up its parent can't be linked to the tool.
  - **Linux:** there's no such log, so for a tool served without network,
    a few lines that run inside the sandbox before the tool install a
    seccomp filter that pauses every `connect()`, and hand its listener to
    the hub over a socket the hub made. The hub reads each paused call's
    destination (the address and port, which Linux doesn't hide), records
    it, and lets the call continue, so the empty network namespace refuses
    it exactly as before. The tool's own loopback services aren't recorded.
    It covers network attempts only: a read outside the grants just finds
    nothing there, since those files aren't in the sandbox at all. It needs
    Linux 5.5+ on x86-64 or ARM64; with network allowed nothing is paused.

## Servers you already had

`legwork protect` starts an MCP server from your own config in the same
sandbox as a tool Legwork built, with these differences:

| | Its install | While it runs |
|---|---|---|
| Your home folder | ✗ | only what the config entry lists: `--allow-read` folders, and `--allow-write` folders, which it can change. Also, to read, the Node or Python it runs on, if that is in your home folder |
| The settings and keys in its config entry | ✗ | the ones named with `--env` |
| The internet, and services on this machine over TCP | the internet, as any install | only with `--allow-net` |
| Its own code | written here | read-only |
| Its own home folder | – | kept between runs, under `~/.legwork/protected` |

- **Install scripts are off** unless you add `--install-scripts`. The scan
  then reads the package before any of its code has run. With that flag an
  npm package's scripts run after the scan, but a Python package that has to
  be built runs its build before it.
- **The sandbox limits what a server reaches, not what it does with it.** One
  with a folder and the internet can send that folder away. One with your
  GitHub token can do what the token allows.
- **A folder a server can change can hold files other programs run later**
  (git hooks, project settings), outside the sandbox. Grant the folder it
  needs and not a whole code folder. Places programs start from
  (`~/Library`, `~/.local`, `~/bin` and others) are refused.
- **A server that is a program on this computer**, and not a package, is not
  installed or scanned by Legwork, and its version is whatever is there.
- **A config that came with a project was written by someone else.** Nothing
  outside the project and no internet is granted from it unless you add the
  flag, and its settings reach only the server. Legwork's own process never
  sees them under their own names, where one like `PYTHONPATH` would act on it.
- **A Node that a config names is never started outside the sandbox.** Legwork
  reads the file to see that it is one. To find Node itself it starts the one
  on your own `PATH`, and refuses that too if it is inside the project.
- **A project's entry is called safe only when Legwork knows every setting in
  it.** One it doesn't know, or a container the project starts, is counted as
  full access or marked for you to look at.
- **Microsoft's Playwright server and Google's Chrome DevTools server get a
  browser of their own** (Chrome without a window, downloaded in the sandbox by
  Playwright's installer, over HTTPS and not pinned by a hash;
  Legwork's scan reads code, and not this compiled program). The installer runs
  after the scan and can't change what was scanned. Server and browser are in one sandbox. The
  browser's own can't start inside it and is off, so a page that breaks out of
  the browser has what the server has: its folder, your grants and, with
  `--allow-net`, the internet and services on this machine. On macOS one more
  thing is opened for it: registering and finding the name
  `org.chromium.Chromium.MachPortRendezvousServer.<number>`, by which
  Chromium's processes find each other. Another Chromium of yours, started
  outside, uses such a name too, with its own process number. A hostile server
  could take such names, and then a plain Chromium, such as one that your own
  Playwright tests start, can't start while the server runs (tried on
  2027-01-02). It gets nothing from it by this. Chrome, Edge and other apps have
  names of their own, which stay shut. The clipboard, the
  keychain and the window system stay shut too.
- **`legwork audit` reports what a config says.** It lists Claude Desktop's
  extensions but can't protect them, it can't see plugins and connectors, and
  it reads the project configs of the folder it is run in only.

## Projects you didn't write

`check` and `clone` read a stranger's project. `try`, `lock` and `dev` run it,
in a tighter sandbox than the one for tools: this names what may be read, and
all else is shut.

| | `check`, `clone` | `try` and `lock` | `dev` |
|---|---|---|---|
| Runs the project's code | no | a copy of it, without its key files | where it is |
| Your home folder | – | a made-up one with fake secrets | the same |
| The project's own files | read | the copy | it can change them, but not the ones that act outside the sandbox later (`.git`, `.vscode`, `.claude`, `CLAUDE.md`, the lock). Its `.env` is shut, and its keys go in as [chips](docs/chips.md) |
| The internet | git, to fetch a repository | the package registries, in a step that runs none of the packages' code. `lock --reach` adds an address | the addresses in the lock |
| Services on this machine | – | only ports that were free when it began | the same |
| Programs it may start | – | any, and each is written down | the ones in the lock |

- **`check` covers what starts by itself**, and not what a program does once you
  start it. No warning sign does not mean safe. [What it reads](docs/check.md#what-it-reads).
- **One quiet run proves nothing.** Code can wait for days or for a click.
  `lock` and `dev` are the answer to that: what comes later isn't in the lock.
- **An allowed program or address can be misused.** With `node` in the lock any
  JavaScript runs, and the project's own code can go to an address in it.
- **On Linux a file that acts later can't be shut before it exists.** One that
  the project makes is moved out of it when the step ends, and you are told.
  Until then it is there.
- **Your editor is outside the sandbox**, and so is all you start yourself.

## Keys, and what is done with them

These are off unless you use them. The sandbox decides what a server
**reaches**. These decide what it may do with what you gave it.

| | What it holds | What it doesn't |
|---|---|---|
| [A chip for a key](docs/chips.md) (`protect --chips`) | The server never has the key. It goes only to its own service, in the header where that service takes keys | While it runs, the server can use the key through Legwork for all the key allows |
| [Acts](docs/acts.md), on GitHub | Everyday changes go, each at its exact address and with known fields. All else waits for your yes | An everyday change can do harm too: a wrong text, a file your own workflows run |
| Acts, on other services | What deletes, or opens something to others, waits, by its form and its name | A harmful change with a harmless name goes |
| Private text | A copy from a private repository, Slack, Notion and others is stopped on its way into a public repository or gist, also packed or in other letters | The same thing said in other words. Text that came a day ago or more. Text the server got without Legwork |
| [Undo](docs/undo.md) | The old state is read before a change and can be put back | What happened meanwhile: mails that were sent, workflows that ran, people who read it |
| [Tools that are off](docs/tools.md) | They are neither shown to the AI nor run | What another tool of the same server can do as well |

- **A yes needs a person at a terminal.** An AI that can type in your terminal
  could give it. Legwork asks for a word that is only on the screen, and no
  more than that.
- **The certificate for reading the traffic is made new for each run.** Its
  signing key is only in Legwork's memory, and no other program trusts it.
- **What Legwork keeps about you** lies in `~/.legwork`, readable by you only:
  fingerprints of private text for a day (salted, and never the text), the old
  text of changed issues for 30 days, for undo, and the list of what was done.
  What is older goes the next time Legwork looks at them.
  Of files only git's number is kept. Keys are never written down there.
- **`legwork why --start` starts a server with your full access**, as your AI
  app does, and doesn't do it for a config that came with a project.

## Known gaps

- **Installs on Linux can reach `localhost`.** bubblewrap shares the
  host's network namespace during install so packages can download, and
  that includes TCP services listening on this machine. macOS blocks them
  with a profile rule. Unix sockets, including abstract ones, are blocked
  on both.
- **Installs on Linux architectures other than x86-64 and ARM64** can
  reach abstract Unix sockets: the seccomp filter that blocks them covers
  those two.
- **On macOS, a process that detaches itself (`setsid`) can outlive its
  install.** It stays in the sandbox, with the install's network access,
  until you log out. Linux kills it.
- **Installers run with network on.** Malicious install code can do
  anything inside its own folder and send what it finds there to the
  internet. Its own folder holds nothing of yours.
- **Prompt injection isn't mitigated.** A README can steer the model that
  writes the wrapper, and a tool's output can try to steer your AI. Both
  are labelled as untrusted text; neither label is a guarantee.
- **The pre-install scan is an obfuscation tripwire, not a malware
  scanner.** It catches the hiding patterns seen in real payloads and a
  determined author can get past it. It reads the repo's own source, not
  what installers download. The sandbox is the protection; the scan is an
  early warning.
- **Cached wrappers pin their top-level package**, not every dependency.

## Compared with Docker or a VM

| | Legwork | Docker | A VM |
|---|---|---|---|
| Isolation | the OS's own sandbox (`sandbox-exec` on macOS, bubblewrap + seccomp on Linux) | Linux namespaces, inside a VM on macOS | a separate kernel |
| Reads your files | only the folders you grant, read-only | only what you mount | only what you share |
| Startup per call | none (a process) | a container | a machine |
| Native macOS tools (Xcode's Python, system frameworks) | ✓ | ✗ (Linux inside) | with a macOS guest |
| Kernel bugs | exposed, as with any process | exposed (shared kernel) | contained |

A VM is the stronger boundary. Legwork trades that for running each tool
as a native process with no setup. If you need the VM's guarantee, run
Legwork inside one.

## Escapes found and fixed

Each fix has a regression test that fails on the old code.

| Date | Found by | What sandboxed code could do | Test |
|---|---|---|---|
| 2026-09-26 | our review | macOS install: connect to any Unix socket (SSH agent, Docker) | `test_install_cannot_reach_local_unix_sockets` |
| 2026-09-26 | our review | macOS: reach every system service, e.g. read the clipboard | `test_only_allowlisted_system_services_are_reachable` |
| 2026-09-27 | our review | Linux install: connect to abstract Unix sockets (X11) | `test_install_cannot_reach_abstract_unix_sockets` |
| 2026-09-27 | our review | grant `~/.ssh` when it didn't exist yet | `test_grants_refuse_home_and_secret_folders_whether_or_not_they_exist` |
| 2026-10-02 | pre-launch QA | a granted folder whose name looked like profile syntax rewrote the macOS sandbox rules | `test_a_granted_path_cannot_rewrite_the_sandbox_rules` |
| 2026-10-02 | pre-launch QA | rewrite the saved macOS profile before the next launch | `test_the_profile_never_touches_disk` |
| 2026-10-02 | pre-launch QA | read the hub's stdin, the AI client's messages | `test_sandboxed_code_cannot_read_the_callers_stdin` |
| 2026-10-02 | pre-launch QA | grant `~/.SSH` or `/USERS/you` (macOS ignores case) | `test_your_home_folder_is_refused_in_any_letter_case` |
| 2026-10-03 | independent review and Codex | plant a fake `sandbox-exec`/`bwrap` that the next step ran **outside the sandbox** | `test_a_launcher_planted_by_install_code_is_never_run` |
| 2026-10-03 | independent review and Codex | plant a link so Legwork overwrote one of your files | `test_legworks_own_files_in_the_workdir_are_written_without_following_links` |
| 2026-10-03 | independent review | grant shell startup files, AI client configs, or home spelled through `/System/Volumes/Data` | `test_grants_refuse_home_and_secret_folders_whether_or_not_they_exist`, `test_your_home_folder_is_refused_through_the_data_volume` |
| 2026-10-03 | security review | macOS install: connect to `localhost` services | `test_installs_reach_the_internet_but_not_services_on_this_machine` |
| 2026-10-03 | security review | Linux install: open sockets through io_uring, past the Unix-socket filter | `test_filter_turns_io_uring_off` |
| 2026-12-25 | our review | macOS: replace its own folder with a link to one of yours, and read and write that folder from its next start | `test_a_tool_cannot_leave_a_link_in_place_of_its_folder` |
| 2026-12-26 | our review | not a sandboxed tool, but a folder: a file named `ensurepip.py` in the folder Legwork was started in ran **outside the sandbox** when it looked for a Python | `test_a_file_in_the_current_folder_is_not_run` |
| 2026-12-27 | our review | macOS: read the environment of another program of yours that isn't Apple's own, with the API keys in it | `test_another_program_s_environment_cannot_be_read` |
| 2026-12-27 | our review | macOS: read a line typed in an open terminal window | `test_a_line_typed_in_a_terminal_cannot_be_read` |
| 2026-12-27 | our review | macOS: write the cache by which your own `git` and `make` find Apple's tools (closed without trying to use it) | `test_nothing_is_writable_in_the_user_temp_folder` |

Found one? See [SECURITY.md](SECURITY.md). Escapes are credited in the
release notes.
