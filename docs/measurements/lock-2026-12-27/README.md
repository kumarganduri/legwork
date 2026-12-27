# How often does an honest update do something its lock doesn't say?

27 December 2026, on four throwaway Macs of GitHub's. [`scripts/measure_lock.py`](../../../scripts/measure_lock.py), [`lock-updates.yml`](../../../.github/workflows/lock-updates.yml), and all [results](results.json).

**In 10 of 348 real updates: 2.9%.** The limit, set before the run, was 5%: with more, `legwork.lock` would have been dropped.

89 npm packages, chosen by a rule before the run: all 49 of a sample of popular ones that run something when they are installed, and 40 that don't. The newest five versions of each were installed and loaded one after the other in the sandbox, and each was compared with the one before.

| | |
|---|---|
| Alarms: it started a program or reached an address that the version before didn't | 10 of 348 (2.9%) |
| Also counting updates that did what no lock allows (2 packages, not named here: it can be a false alarm) | 17 of 348 (4.9%) |
| Only packages that run something on install | 9 of 184 (4.9%) |
| Only packages that don't | 0 of 156 |
| Only updates where nothing failed or was refused | 7 of 258 (2.7%) |

Every alarm whose step can be shown was about an install script. Four of the ten came from comparing by date, where an older line follows a newer one.

## What it doesn't show

- **Of the packages with install scripts, 40% of the updates wanted something the sandbox refused**, mostly a download. So for these a user has to name an address once (`legwork lock --reach`). That was not part of this run.
- Packages were loaded, and not used. What a program does when it is really worked with was not measured.
- Five versions of each, all recent. No attack was among them, so this says nothing about how many would be caught.
