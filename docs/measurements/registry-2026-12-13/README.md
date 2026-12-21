# How many MCP registry servers work offline in Legwork's sandbox

Measured on 2026-12-14. This is stage 4 of
[the scan receipts design](../../designs/legwork-scan-receipts-watch-registry.md).

## What was measured

On 2026-12-13 the official MCP registry listed 89,837 servers. 27,973 of them
have an npm or PyPI package that runs locally over stdio, and 14,885 of those
declare no environment variables: 14,818 distinct packages.

A random sample of 600 of those packages (seed 20261213, listed in
`packages.json`) was measured on throwaway GitHub Actions machines. Each
package was:

1. downloaded and scanned before install (a blocked package is not installed);
2. installed in Legwork's sandbox with the network on;
3. started with the network off, under `strace`;
4. asked for its tools, and each tool was called once with sample arguments
   built from its input schema;
5. checked for connection attempts to anywhere but the machine itself.

## Result

| Outcome | Packages | npm | PyPI |
|---|---:|---:|---:|
| Blocked by the scan | 0 | 0 | 0 |
| Failed to install or start | 169 | 110 | 59 |
| Started, but no tool could be called with sample arguments | 5 | 4 | 1 |
| At least one tool was called, and every call failed or tried the network | 107 | 92 | 15 |
| A tool call worked offline, but the server tried the network at another point | 62 | 37 | 25 |
| At least one tool call worked, with no network attempt at any point | 257 | 228 | 29 |

Only the last row counts as working offline. Scaled to all 14,818 packages,
that is about 6,347 (95% interval 5,768 to 6,939).

The design's rule was that 100 or more justifies designing registry installs.
The lower end of the interval is far above 100, so the rule is met.

## Read the headline number with these in mind

**One publisher is 30% of the sample.** The registry namespace
`io.github.mrfentmen` accounts for 180 of the 600 sampled packages and 140 of
the 257 that worked offline. The other 117 came from 107 namespaces. Counting
only those 117, the estimate is about 2,890 packages (95% interval 2,449 to
3,388).

**"Worked offline" is a low bar.** It means one tool returned a result that
was not an error. 111 of the 257 returned a result from exactly one tool out
of five or more (98 of those are from the namespace above). In 74 of the 257,
at least half the tools returned a result; that scales to about 1,828 packages
(95% interval 1,472 to 2,254).

**A result is not a correct result.** The sample arguments are generic
("test", a small text file, the number 1). Nothing checks that what a tool
returned was right or useful.

All three readings are well above 100.

## Why 169 failed to install or start

144 did not answer `initialize`, 11 had no executable, 11 failed to install
and 3 did not list their tools. 14 of the 169 tried the network before they
stopped.

Grouping the failure messages by keyword (approximate):

- About 32 npm packages have an executable with no `#!` line, so the system
  runs it as a shell script. Starting it with `node` would probably work.
- About 15 PyPI packages crash on `from mcp.server.fastmcp import FastMCP`
  with the `mcp` version pip chose.
- 4 PyPI packages do not support the Python on the CI machines (3.14). This
  is an effect of the setup, not of the packages.
- Most of the rest need a key, a token, a login, a config file or arguments
  that their registry entry does not declare, or a runtime they do not ship
  (`bun`, `tsx`).

Of the 62 servers that worked offline but tried the network at another
point, 59 made only DNS lookups.

## Limits

- A connection made through `io_uring` would not be counted.
- Each server had 60 seconds to start and 300 seconds for all its tool
  calls. 108 tools were not reached in that time; 7,661 were called.
- The 600 packages took 10,337 seconds in all, about 17 seconds each (the
  sum of `seconds` in `results.jsonl`).
- The packages were the latest versions on 2026-12-13. Rerunning later
  installs the same versions, but their dependencies may have moved.
- The scan blocked none of the 600 here. Earlier, the same scan run over
  the same sample blocked one, which was a false alarm that
  [#13](https://github.com/kumarganduri/legwork/pull/13) fixed.

## Files

- `packages.json`: the 600 packages, the registry counts and the seed.
- `summary.md`, `summary.json`: the report as the run produced it.
- `results.jsonl`: one line per package, with its outcome, each tool call's
  status and, for a failure, the last lines the package printed. That text
  was written by the packages, not by Legwork.

The run: <https://github.com/kumarganduri/legwork/actions/runs/49277121556>
(commit 6491ad6).

The `registry-measure` workflow has since been changed to build the registry
index (`docs/designs/legwork-registry-installs.md`), so repeating this
measurement means running the workflow and script as they were at commit
6491ad6. To draw a new sample, run `python scripts/measure_registry.py list --sample 600 --seed N
--out packages.json`; reading the registry takes about 25 minutes.
