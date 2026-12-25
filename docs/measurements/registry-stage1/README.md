# Registry index, stage 1

Stage 1 of `docs/designs/legwork-registry-installs.md` ran the 257 packages
that worked offline in the measurement of 2026-12-14
(`../registry-2026-12-13/`) through the pipeline that builds index entries.

An entry says what happened when a server was run: at least one tool returned
a result with the network off, and no network attempt was seen. It does not
say a server is safe.

## Result

Run on 2026-12-21, at commit `88761d8`, with Legwork 0.7.23.

| | Packages |
|---|---:|
| In the run | 257 |
| Locked and scanned with nothing left out | 250 |
| Have an entry | 143 (118 npm, 25 PyPI) |
| Have an entry for both Linux and macOS | 136 (112 npm, 24 PyPI) |
| Registry namespaces among those 136 | 87 |

The design's bar for stage 1 was 100 servers that pass on both Linux and
macOS, from 30 namespaces. Both are met.

One publisher has 42 of the 136. The same publisher has all 98 of the packages
left out for the length of their tool names (below).

All 143 entries and the catalogue pass `legwork.registry`'s own checks
(`validate_entry`, `validate_catalogue`).

## Left out

| Why | Packages |
|---|---:|
| An exported tool name could be longer than 64 characters | 98 |
| A start argument needs a value the registry entry does not give | 5 |
| Did not pass on a primary image | 5 |
| Held by the description rules | 3 |
| The scan blocks a dependency | 2 |
| A tool name has a character some model APIs refuse | 1 |

- All 98 with a name that could be too long passed on every machine and
  runtime. Without that rule, 234 packages would have an entry for both
  systems.
- No package was left out for its lock: no dependency without a hash, from
  another host, or bundled inside another package.
- Of the 5 that did not pass: 2 did not answer `initialize`, 2 have tool
  definitions over 64 KB, and 1 has no lock on Python 3.10 to 3.13 and
  definitions over 64 KB on 3.14 and 3.15.
- The 3 held by the description rules and the 2 with a blocked dependency are
  counted here and not named. The rules that held the 3: a credentials file,
  another tool, download and run.

## Linux only

7 entries are for Linux only.

- 4 npm packages and 1 PyPI package had no network attempt on Linux and
  between 3 and 384 on macOS, with the same tool results on both. On Linux a
  connection to the machine itself is not counted. The macOS sandbox log gives
  a port and no address, so every refused connection is counted. That is the
  likely cause; it is not confirmed, because the run keeps the count of
  attempts and not where they went.
- 1 npm package listens on a local port, which the macOS sandbox refuses.
- 1 npm package gave tool definitions that differed between two starts on
  macOS, on the older Ubuntu image, on arm64 Linux, and on Node 24 and 26. It
  has an entry for Linux with Node 22, where its two starts happened to match.
  The pipeline was changed after this run to leave such a package out, which
  makes the count 142 entries. The 136 for both systems do not change.

## Runtime versions

npm: 213 of 220 passed on each of Node 22, 24 and 26 on macOS, and 220, 219
and 219 of 223 on Linux. Every npm entry has one set of tool definitions.

PyPI, packages that passed on each Python version:

| Python | Linux (of 27) | macOS (of 25) |
|---|---:|---:|
| 3.10 | 16 | 16 |
| 3.11 | 22 | 22 |
| 3.12 | 25 | 24 |
| 3.13 | 25 | 24 |
| 3.14 | 25 | 24 |
| 3.15 | 25 | 24 |

Nearly all the packages missing on 3.10 and 3.11 have no lock there: pip found
no set of prebuilt files for that version. Of the 25 PyPI entries, 13 hold one
set of tool definitions, 9 hold two and 3 hold three, because the definitions
were not the same on every Python version.

## Other machines

The same lock, installed on another machine with the same runtime (Node 22,
Python 3.12).

| Machine | Against | npm passed on both | npm on the primary only | PyPI passed on both | PyPI on the primary only |
|---|---|---:|---:|---:|---:|
| macos-15 | macos-26 | 213 | 0 | 24 | 0 |
| ubuntu-22.04 | ubuntu-26.04 | 218 | 2 | 25 | 0 |
| macos-26-intel | macos-26 (arm64) | 213 | 0 | 3 | 21 |
| ubuntu-26.04-arm | ubuntu-26.04 (x86_64) | 219 | 1 | 3 | 22 |

- Older system: the 2 npm packages that passed on Ubuntu 26.04 only are the
  one with unstable definitions (above) and one that did not answer
  `initialize` on Ubuntu 22.04.
- Other processor: an npm lock carries over. A PyPI lock does not, unless
  every file in it is pure Python: it pins compiled files built for one
  processor, and the install refuses them on the other.

## Time

| | Seconds per package |
|---|---:|
| Prepare (download, scan, lock, scan of every dependency) | 5.2 |
| Run, Linux, npm | 24 |
| Run, Linux, PyPI | 20 to 35 |
| Run, macOS, npm | 7 to 8 (13 on Intel) |
| Run, macOS, PyPI | 12 to 20 |

The run was 64 jobs and took 2 hours 10 minutes, including time spent waiting
for runners. One macOS job was never given a runner and was run again afterwards.

## Files

- `summary.md`, `summary.json`: the run's own summary, with every machine and
  runtime and the list of entries.
- `packages.json`: the 257 packages (228 npm, 29 PyPI), at the versions
  measured on 2026-12-14, with the start arguments each registry entry
  declares. The descriptions are the registry's, read on 2026-12-21; they
  were written by the packages' publishers, not by Legwork.
- `allow.txt`: entries the description rules held that the maintainer has
  read and allows by name. Empty.

The run is the `registry-measure` workflow (`scripts/measure_registry.py`),
run 50780560341. It measures on Node 22, 24 and 26, the long-term-support
lines maintained on 2026-12-21 (`github.com/nodejs/Release`, `schedule.json`),
and on Python 3.10 to 3.15. The entries themselves are not in this repo; they
go to the index repo.
