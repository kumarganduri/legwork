# Releasing and rolling back

## Release

1. `uv run pytest -q` and `uv run python scripts/e2e_hub.py` pass locally.
2. Bump the version in `pyproject.toml`, `server.json` (twice),
   `mcpb/manifest.json` and `mcpb/pyproject.toml` (also the `legwork-mcp==`
   pin; `tests/test_mcpb.py` checks they match), commit, push to main, and
   wait for CI to pass on every OS. Leave `plugin/` alone until step 8.
3. Tag that commit and push the tag: `git tag -a v0.7.9 -m "..." && git push origin v0.7.9`.
   The `publish` workflow tests again, builds, and publishes to PyPI with
   trusted publishing.
4. Check it's live: `uvx --refresh legwork-mcp@latest --version`.
5. `gh release create v0.7.9 --verify-tag --notes-file notes.md`. Credit
   anyone who reported an escape.
6. The Claude Desktop extension: `scripts/build_mcpb.sh` (it needs the
   release on PyPI), then `gh release upload v0.7.9 dist/legwork.mcpb`. The
   README links to `releases/latest/download/legwork.mcpb`, so every
   release needs one.
7. The official MCP registry: `mcp-publisher login github`, then at once
   `mcp-publisher publish` (the login expires within minutes).
8. The Claude plugin, only after step 4 shows the release live: bump the
   version in `plugin/.claude-plugin/plugin.json` and the `legwork-mcp==`
   pin in `plugin/.mcp.json`, commit (`plugin: 0.7.9`) and push.
   Anthropic's directory reads main about every 6 hours, so a pin bumped
   before PyPI has the release would publish a plugin that can't start.
   `tests/test_plugin.py` lets the plugin trail the release but not lead
   it. A reviewer approves each version on
   [the plugin's page](https://claude.ai/directory/manage).

The tag also fixes the cache that release reads
(`raw.githubusercontent.com/kumarganduri/legwork/v0.7.9/cache`). A tool
added to `cache/` on main reaches users with the next release, not before.
So **never move or delete a release tag**: it would change what installed
copies of that release install.

## Roll back

**A bad release.** Yank it on PyPI (project → Manage → the release →
Options → Yank), with the reason. `uvx legwork-mcp@latest` and new
installs skip a yanked version; anyone who pinned it keeps it. Then fix
forward: revert on main, bump the version, release. Never re-upload the
same version number; PyPI refuses it.

**A bad cache entry** (a compromised upstream, a wrapper that misbehaves).
Add it to `cache/revoked.json` on main, with the reason and date:

```json
{ "owner/repo": "upstream release 1.2.3 compromised, 2026-10-10" }
```

0.7.9 and later read this file from main, so within about ten minutes
they stop installing that entry from the cache or listing it as cached. It
can only remove entries. 0.7.8 and earlier read the whole cache from main
and don't know this file, so also delete the entry's folder on main (a
normal PR) to pull it from them. It isn't retroactive: a tool someone already installed
stays installed until they remove it, so say so in the advisory.

**The whole cache.** Users can turn it off with `LEGWORK_CACHE_URL=off` in
their MCP config's `env`; builds then need a model key.

**A sandbox escape in a released version.** Fix, release, yank the
affected versions, and publish a GitHub security advisory naming the
affected and fixed versions. Set `SOUND_SINCE` in `legwork/protect.py` to the
fixed version in the same release: `legwork audit` warns about older ones. Add it to the table in
[THREAT_MODEL.md](../THREAT_MODEL.md).
