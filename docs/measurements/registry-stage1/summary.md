# Registry index run

257 packages. 250 were locked and scanned with nothing left out; 143 have an entry (143 for Linux, 136 for macOS, 136 for both), from 94 registry namespace(s). 3 held by the description rules.

An entry says what happened when a server was run: at least one tool returned a result with the network off, and no network attempt was seen. It does not say a server is safe.

12 of the entries hold more than one set of tool definitions, because the server's definitions were not the same on every runtime version.

## Left out before any package code ran

| Why | Packages |
|---|---:|
| A start argument needs a value the registry entry does not give | 5 |
| The scan blocks a dependency | 2 |

## Runs

| Machine | Runtime | Packages | Passed | Seconds each |
|---|---:|---:|---:|---:|
| macos-15 (comparison) | Node 22 | 220 | 213 | 7.0 |
| macos-15 (comparison) | Python 3.12 | 25 | 24 | 16.5 |
| macos-26 | Node 22 | 220 | 213 | 7.5 |
| macos-26 | Node 24 | 220 | 213 | 7.3 |
| macos-26 | Node 26 | 220 | 213 | 7.6 |
| macos-26 | Python 3.10 | 25 | 16 | 12.4 |
| macos-26 | Python 3.11 | 25 | 22 | 15.0 |
| macos-26 | Python 3.12 | 25 | 24 | 13.6 |
| macos-26 | Python 3.13 | 25 | 24 | 19.4 |
| macos-26 | Python 3.14 | 25 | 24 | 20.0 |
| macos-26 | Python 3.15 | 25 | 24 | 18.4 |
| macos-26-intel (comparison) | Node 22 | 220 | 213 | 12.7 |
| macos-26-intel (comparison) | Python 3.12 | 25 | 3 | 9.0 |
| ubuntu-22.04 (comparison) | Node 22 | 223 | 218 | 24.5 |
| ubuntu-22.04 (comparison) | Python 3.12 | 27 | 25 | 33.1 |
| ubuntu-26.04 | Node 22 | 223 | 220 | 24.2 |
| ubuntu-26.04 | Node 24 | 223 | 219 | 24.4 |
| ubuntu-26.04 | Node 26 | 223 | 219 | 24.6 |
| ubuntu-26.04 | Python 3.10 | 27 | 16 | 19.9 |
| ubuntu-26.04 | Python 3.11 | 27 | 22 | 31.8 |
| ubuntu-26.04 | Python 3.12 | 27 | 25 | 34.8 |
| ubuntu-26.04 | Python 3.13 | 27 | 25 | 35.0 |
| ubuntu-26.04 | Python 3.14 | 27 | 25 | 33.5 |
| ubuntu-26.04 | Python 3.15 | 27 | 25 | 33.5 |
| ubuntu-26.04-arm (comparison) | Node 22 | 223 | 219 | 24.4 |
| ubuntu-26.04-arm (comparison) | Python 3.12 | 27 | 3 | 5.4 |

Preparing a package (download, scan, lock, scan of every dependency) took 5.2 seconds on average.

## Prepared, and no entry

| Why | Packages |
|---|---:|
| An exported tool name could be longer than 64 characters | 98 |
| Did not pass on a primary image | 5 |
| Held by the description rules | 3 |
| A tool name has a character some model APIs refuse | 1 |

Of those that did not pass on a primary image, the most common result of their runs:

- Did not answer initialize: 2
- The tool definitions are larger than 64 KB: 2
- No lock for this platform and runtime: 1

## Comparisons

The same lock, installed on another machine with the same runtime.

| Machine | Against | Runtime | Passed on both | On the primary only | On this one only | On neither |
|---|---:|---:|---:|---:|---:|---:|
| macos-15 | macos-26 | Node 22 | 213 | 0 | 0 | 7 |
| macos-15 | macos-26 | Python 3.12 | 24 | 0 | 0 | 1 |
| macos-26-intel | macos-26 | Node 22 | 213 | 0 | 0 | 7 |
| macos-26-intel | macos-26 | Python 3.12 | 3 | 21 | 0 | 1 |
| ubuntu-22.04 | ubuntu-26.04 | Node 22 | 218 | 2 | 0 | 3 |
| ubuntu-22.04 | ubuntu-26.04 | Python 3.12 | 25 | 0 | 0 | 2 |
| ubuntu-26.04-arm | ubuntu-26.04 | Node 22 | 219 | 1 | 0 | 3 |
| ubuntu-26.04-arm | ubuntu-26.04 | Python 3.12 | 3 | 22 | 0 | 2 |

## Entries added

- `@agent-receipts/mcp-server` 0.6.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@aimino/fast-html-mcp-server` 0.1.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@alvinindra/figma-mcp-rust` 0.2.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26
- `@astralchemist/matchstick` 0.1.0-alpha.4: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@backbond/agent-scan` 0.6.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@dotworkout/mcp` 0.8.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@email-love/cli` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@gera-services/mcp-gera-clinic` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@guardbee/mcp-memory-poisoning-scanner` 0.3.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@igniteui/mcp-server` 16.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@immersive-media-technologies/premiere-mcp-imt` 1.3.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@issuecapture/mcp-server` 1.0.4: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@joomshaper/helix-mcp-server` 1.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@keyrook/passhold-cli` 0.6.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@ksystemnotifications/werkbank-mcp` 0.5.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@lyellr88/buddy-mcp` 1.4.4: linux/x86_64/22
- `@metricui/mcp-server` 0.2.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/68000-assembly-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/aiken-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/alpine-abuild-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/asl-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/aspectj-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/autoit-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/awk-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/base58-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/bluespec-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/cairo-zero-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/codeowners-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/coldfusion-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/cql-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/crypttab-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/csharp-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/cypher-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/ecl-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/fantom-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/gentoo-ebuild-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/gff3-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/inform7-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/ini-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/locale-format-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/lsl-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/metapost-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/mill-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/motoko-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/move-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/newlisp-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/parrot-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/pharo-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/quartus-simulation-ip-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/salt-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/snomed-ct-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/textgrid-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/unified-parallel-c-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/unrealscript-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/upf-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/valve-data-format-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/visual-basic-net-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/xcompose-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@mrfentmen/zonnon-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@normahub/1c-copilot-mcp` 2.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@nowline/mcp` 0.15.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@reneturcios/cachemiss` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@reneturcios/deadpath` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@reneturcios/litebase` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@reneturcios/loglens` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@reneturcios/parallelmap` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@schemanix/mcp` 0.6.5: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@scopeblind/verify-mcp` 0.1.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@storyboard-os/mcp` 1.6.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@storylenses/mcp-server` 0.1.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@testivai/mcp` 0.9.5: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@tingyen/agent-cockpit` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@tokcalc/mcp-server` 0.3.4: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@unclick/amber-mcp` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@vargov/mcp` 0.3.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@yujiamei/harmony-mcp` 0.4.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `@zpup/mcp` 0.7.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `agentsocks` 0.4.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `anvil-engineering-workbench` 2.6.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `atom-mcp-server` 1.1.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `auxiliar-mcp` 0.22.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `brightspace-d2l-mcp` 1.4.8: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `calcuris-mcp` 0.1.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `computer-vitals` 0.1.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26
- `coursecode` 0.4.6: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26
- `email-playbook-mcp` 0.8.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `eu-food-regulatory-mcp` 0.1.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `evergreen-deprecation` 0.7.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `ghost-qa` 2.1.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `gif-compressor-mcp` 0.1.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `ip-calc-mcp` 1.0.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `json-mender-mcp` 0.2.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `krusch-context-mcp` 2.0.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `magictex-mcp` 0.1.10: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `mcp-forge-mcp` 1.0.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `mcp-license-audit` 0.1.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `mcp-nervous-system` 1.12.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `mx-fiscal-mcp-server` 1.1.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `n8n-manager-mcp` 0.1.21: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `nelly-elephant-mcp` 1.0.3: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `paraplex-mcp` 0.3.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26
- `pare-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `password-forge-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `plagx-mcp` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `pseudonym-mcp` 0.9.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26
- `quantumguard-mcp` 0.1.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `seller-fees-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `shell-exec-mcp` 2.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `skaut-mcp` 1.0.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `statetakehome-mcp` 0.1.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `stetdoc` 0.9.6: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `time-mcp` 1.0.6: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `tokenhound` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `uap-pulse` 0.4.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `ugc-brief-mcp` 1.0.1: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `utilvo-mcp-server` 1.0.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `wsc-mcp` 2.2.2: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `yaktool-pdf-mcp` 0.7.0: linux/x86_64/22, linux/x86_64/24, linux/x86_64/26, macos/arm64/22, macos/arm64/24, macos/arm64/26
- `automation-auditor-mcp` 0.1.0: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `base64-lite` 1.0.3: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `blea` 0.7.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `bouncer-mcp` 0.1.6: linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `brevio-core` 0.11.2: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `chengyu-coach-mcp` 1.0.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `d2lang` 0.11.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `elfdeckai` 1.1.3: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `forscore-mcp` 1.2.0: linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `fullbleed-mcp` 0.2.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `gsc-mcp-full` 0.2.2: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `iso20022-readiness-suite-mcp` 0.0.6: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `keystash` 0.4.2: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `linebreak-gate` 1.10.3: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `mcp-autocad-lisp-helper` 0.1.1: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `mcp-testbench` 0.4.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `mcpsmith` 0.6.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `ritn3d-mcp` 0.1.2: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `robins-i-mcp` 0.1.0: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `sounio-mcp-server` 0.1.0: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `subtask-mcp` 0.5.9: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `surgical-context-mcp` 0.1.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `toolsmelt` 0.8.0: linux/x86_64/3.10, linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.10, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `usbguard-mcp` 0.1.0: linux/x86_64/3.11, linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15, macos/arm64/3.11, macos/arm64/3.12, macos/arm64/3.13, macos/arm64/3.14, macos/arm64/3.15
- `zenpilot` 0.11.0: linux/x86_64/3.12, linux/x86_64/3.13, linux/x86_64/3.14, linux/x86_64/3.15
