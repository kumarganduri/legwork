# MCP registry measurement

600 packages, a random sample of the 14818 npm or PyPI stdio packages in the official MCP registry whose entry declares no environment variables. Each was scanned, installed in Legwork's sandbox with network on, then started with network off and had every tool called once with sample arguments.

| Outcome | Packages | npm | PyPI |
|---|---:|---:|---:|
| Blocked by the scan | 0 | 0 | 0 |
| Failed to install or start | 169 | 110 | 59 |
| Started, but no tool could be called with sample arguments | 5 | 4 | 1 |
| At least one tool was called, and every call failed or tried the network | 107 | 92 | 15 |
| A tool call worked offline, but the server tried the network at another point | 62 | 37 | 25 |
| At least one tool call worked, with no network attempt at any point | 257 | 228 | 29 |

Only the row "At least one tool call worked, with no network attempt at any point" counts as working offline.

Estimated across all 14818 packages: about 6347 work offline (95% interval 5768 to 6939), from the 600 measured.

Why packages failed to install or start:

- did not answer initialize: 144
- no executable: 11
- install failed: 11
- did not list its tools: 3

Of these, 14 tried the network before they stopped.

Servers that started but had no tool to call:

- listed no tools: 1
- every call was refused, timed out or ended the server: 4

Tool calls made: 7661. Tools not reached within the time allowed: 108.

How the packages were chosen:

- servers: 89837
- servers with an npm or PyPI stdio package: 27973
- of those, declaring no environment variables: 14885
- distinct packages to measure: 14818
- random sample measured: 600
- sample seed: 20261213
