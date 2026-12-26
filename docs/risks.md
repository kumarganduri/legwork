# Risks, stated plainly

For MCP servers you already had and moved with `legwork protect`, see
[the threat model](../THREAT_MODEL.md#servers-you-already-had). This page is
about tools Legwork installs from GitHub.

Legwork runs code you didn't write: the target repo's install steps and a
wrapper an LLM wrote from a README a stranger wrote. What contains it:

- **Install time is the biggest risk.** Package installs and `install.sh`
  scripts run with network on, because they have to. The sandbox limits
  them to their own working folder: no access to your home directory (SSH
  keys, cloud credentials, dotfiles; system locations such as `/tmp` stay
  readable), no writes outside the folder, and an
  environment with none of your variables (including your model key). A
  malicious package can still misbehave inside that folder and reach the
  network during install. Legwork records which hosts it reached
  (`legwork log owner/repo`); see [THREAT_MODEL.md](../THREAT_MODEL.md#what-is-recorded)
  for what that record can miss.
- **The scan covers the repo's source, not what installers download.**
  magpie, for example, installs with the vendor's `curl … | sh`. For
  downloaded code, the sandbox is the protection.
- **Prompt injection is not mitigated.** A README can steer the model into
  writing a wrapper that does something other than what you asked for. The
  wrapper still runs sandboxed with network off, which bounds the damage;
  it doesn't prevent a wrong or misleading tool.
- **Linux on architectures other than x86-64 and ARM64:** install code
  can reach "abstract" Unix sockets (such as an X11 display), because the
  seccomp filter that blocks Unix sockets during install only covers those
  two. The run phase has no network and isn't affected.
- **macOS can't stop a process that detaches itself.** Each install and
  self-test is cleaned up when it finishes, but on macOS code that
  deliberately detaches (`setsid`) can keep running afterwards. It stays in
  the sandbox (no home folder, no writes outside its own folder) but keeps
  the install step's network access until you log out. Linux's sandbox
  stops these too.
- **Keep your key file in your home folder** (`~/.legwork.env`, the
  default). Sandboxed code can't read your home folder, but it can read
  most places outside it.
- **Installs on Linux can reach services on this machine** (`localhost`
  databases, dev servers): bubblewrap shares the host's network during
  install. macOS blocks them. Unix sockets are blocked on both.
- **Not yet:** `legwork serve` used on its own passes along anything a tool
  prints by mistake, which can confuse a client (the hub filters it out).
- **The scan is an obfuscation tripwire, not a malware scanner.** It
  catches the hiding patterns seen in real payloads so far, and a
  determined author can get past it. The sandbox is the protection.

The sandbox is `sandbox-exec` on macOS and bubblewrap on Linux, with the
same rules on both: the system read-only, your home directory hidden,
writes only in the build's own folder, no local sockets (SSH agent, Docker,
display servers), only the system services builds need, and network only
during install. If the sandbox isn't available, Legwork
refuses to run. It never falls back to running unsandboxed.

[THREAT_MODEL.md](../THREAT_MODEL.md) has the full table of what a tool can
reach in each phase, a comparison with Docker and VMs, and every escape
found so far with the test that keeps it fixed.
