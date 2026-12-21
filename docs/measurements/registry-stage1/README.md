# Registry index, stage 1: inputs

Stage 1 of `docs/designs/legwork-registry-installs.md` runs the 257 packages
that worked offline in the measurement of 2026-12-14
(`../registry-2026-12-13/`) through the pipeline that builds index entries.
The results are not here yet.

- `packages.json`: the 257 packages (228 npm, 29 PyPI), at the versions
  measured on 2026-12-14, with the start arguments each registry entry
  declares. The descriptions are the registry's, read on 2026-12-21; they
  were written by the packages' publishers, not by Legwork.
- `allow.txt`: entries the description rules held that the maintainer has
  read and allows by name. Empty until the first run is read.

The run is the `registry-measure` workflow (`scripts/measure_registry.py`).
It measures on Node 22, 24 and 26, the long-term-support lines maintained on
2026-12-21 (`github.com/nodejs/Release`, `schedule.json`), and on Python 3.10
to 3.15.
