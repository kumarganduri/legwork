# Legwork's registry index

What happened when [Legwork](https://github.com/kumarganduri/legwork) ran
servers from the official [MCP registry](https://registry.modelcontextprotocol.io)
in its sandbox, and the exact files each one was installed from. Legwork reads
this to offer those servers and to install the same files.

## What an entry means

- Legwork's CI installed this version of the package from the files listed,
  with install scripts off.
- It started the server with the network off, listed its tools, and called
  each one once with sample arguments.
- At least one tool returned a result, and no attempt to use the network was
  seen.

## What it does not mean

- **Not that the server is safe.** Nobody has read its code. A scan for hidden
  payloads found nothing it blocks, and that scan can be got past.
- **Not that its results are right.** The arguments were generic and nobody
  checked the answers.
- **Not an endorsement.** Names, descriptions and tool definitions are the
  publishers' own words.

A package that is not here may simply not have been run, may need a key or the
network, or may have been left out by a rule. Its absence says nothing about it.

## Files

| File | What it is |
|---|---|
| `entries/npm/<name>/<version>.json`, `entries/pypi/<name>/<version>.json` | One entry for each package: the newest version that passed |
| `catalogue.json.gz` | A summary of every entry, which Legwork searches |
| `removed.txt` | Packages taken out, with the date and the reason |
| `allow.txt` | Entries whose text a rule held, that a person has read and allows |

The format is described in
[docs/registry-index.md](https://github.com/kumarganduri/legwork/blob/main/docs/registry-index.md).
Entries and the catalogue are written by a program, so please don't edit them
by hand.

Each Legwork release reads one commit of this repo, named in the release.
`removed.txt` is the exception: every Legwork reads it from the main branch
about every ten minutes while it runs, so a removal also reaches servers that
are already installed. It can only remove.

## Your package

- **To have it taken out**, open an issue with the package's name. You don't
  have to give a reason.
- **If something here is wrong**, open an issue with the package and version.
- **To report that a listed server does something harmful**, open an issue, or
  use this repo's private security report if it should not be public yet.

## Licence

Legwork's measurements and the files that hold them are in the public domain
under [CC0 1.0](LICENSE): use them for anything. That does not cover what is
not Legwork's. The packages belong to their publishers and have their own
licences, and so do the names, descriptions and tool definitions quoted here.
No entry contains a package's code: it holds addresses and hashes of files on
npm and PyPI.
