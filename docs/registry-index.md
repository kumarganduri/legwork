# The registry index's format

The registry index is a public repo of what happened when Legwork's CI ran
servers from the MCP registry, and the exact files each was installed from.
Legwork offers and installs registry servers from it. The rules below are
applied by `legwork/registry.py`, in CI when an entry is written and again on
the user's machine when it is read. The reasons are in
[the design](designs/legwork-registry-installs.md).

`scripts/registry_index.py check <folder>` says whether a folder is a valid
index.

## Files

| File | What it is |
|---|---|
| `entries/<npm or pypi>/<name>/<version>.json` | One entry for each package: the newest version that passed |
| `catalogue.json.gz` | A summary of every entry, for searching. At most 5 MB |
| `removed.txt` | The removal list |
| `allow.txt` | `npm/<name>@<version>` or `pypi/<name>@<version>` a line: text a rule held, that a person has read and allows |

A Legwork release reads everything at one commit of the repo, except
`removed.txt`, which is read from the main branch.

## An entry

This is a whole entry, for a package that does not exist:

<!-- example: entry -->
```json
{
  "schema": 1,
  "identifier": "registry:npm/@example/greeter",
  "version": "1.2.0",
  "servers": [
    "io.github.example/greeter"
  ],
  "description": "Says hello in several languages.",
  "legwork": "0.8.0",
  "prefix": "greeter",
  "start": {
    "script": "dist/index.js",
    "arguments": [
      "--stdio"
    ]
  },
  "tools": [
    {
      "runtimes": [
        "22",
        "24"
      ],
      "definitions": [
        {
          "name": "greet",
          "description": "Says hello to someone — très vite.",
          "inputSchema": {
            "type": "object",
            "properties": {
              "name": {
                "type": "string"
              }
            },
            "required": [
              "name"
            ]
          },
          "hash": "5d2a573b202dbbe2cf20fb9ee9cbf6fdc7da20f55dec5752d2e10f8165e20eb3"
        }
      ]
    }
  ],
  "lock": {
    "package_json": {
      "name": "legwork-registry-server",
      "version": "0.0.0",
      "private": true,
      "dependencies": {
        "@example/greeter": "1.2.0"
      }
    },
    "package_lock": {
      "name": "legwork-registry-server",
      "version": "0.0.0",
      "lockfileVersion": 3,
      "requires": true,
      "packages": {
        "": {
          "name": "legwork-registry-server",
          "version": "0.0.0",
          "dependencies": {
            "@example/greeter": "1.2.0"
          }
        },
        "node_modules/@example/greeter": {
          "version": "1.2.0",
          "resolved": "https://registry.npmjs.org/@example/greeter/-/greeter-1.2.0.tgz",
          "integrity": "sha512-mpuOC2nAX22lQJ7Jy1kGJyX7K8+XLny1ItMjzhOJldsECS98kXjRTU2iCyePmMr9BQcZNWvYf5PN4UMsS2VB+A=="
        },
        "node_modules/kleur": {
          "version": "4.1.5",
          "resolved": "https://registry.npmjs.org/kleur/-/kleur-4.1.5.tgz",
          "integrity": "sha512-kbdPYrDWm6v713stuE+HCZuM2RuvV/ilDTaSsBhYXGya/EhY1CQIR1065Jj01vXwIvPVpMeSwNMFRdS1/bV6Uw=="
        }
      }
    }
  },
  "measured": [
    {
      "os": "linux",
      "arch": "x86_64",
      "runtime": "22.11.0",
      "outcomes": {
        "greet": "result"
      },
      "network_attempts": 0
    },
    {
      "os": "macos",
      "arch": "arm64",
      "runtime": "24.1.0",
      "outcomes": {
        "greet": "result"
      },
      "network_attempts": 0
    }
  ],
  "scan": {
    "package": "clean",
    "dependencies": {
      "node_modules/kleur": "clean"
    }
  }
}
```

No other fields are allowed, at the top or in any part.

| Field | What it holds |
|---|---|
| `schema` | The format's version: `1`. Legwork refuses an entry with another one |
| `identifier` | `registry:npm/<name>` or `registry:pypi/<name>`: what `install_tool` takes. PyPI names are in lower case with single hyphens |
| `version` | The exact version of the package |
| `servers` | The names the MCP registry lists it under |
| `description` | The registry's description, at most 300 characters. The publisher's words |
| `legwork` | The version of Legwork that measured it |
| `prefix` | What its tools' names start with. The last part of the package name, in lower case, with only letters, digits and hyphens, at most 24 characters |
| `start` | How it is started, always with exactly these arguments. npm: `node <script>`, a path inside the package. PyPI: the console script's name |
| `tools` | The pinned tool definitions, as a set for each group of runtime versions that gave the same ones. See below |
| `lock` | Every file it is installed from. See below |
| `measured` | Each machine and runtime version it passed on, what one call to each tool came to, and the network attempts seen, which must be 0. At least one tool returned a result on each |
| `scan` | What the pre-install scan found in the package and in each dependency: `clean`, `noted`, `nothing-covered` or `incomplete`. An entry with `blocked` is not written |

What a call came to is one of `result`, `tool error`, `protocol error`,
`timeout`, `server exited` and `not called`. `result` means the tool answered
sample arguments without an error, and not that the answer was right.

### Tool definitions and their hashes

A server can give different definitions on different versions of Node or
Python, so each set says which `runtimes` it is for: Node majors (`"22"`) or
Python minor versions (`"3.12"`). Each time a server starts, the tools it lists
must be exactly those of the set for the version in use.

A definition's `hash` is the SHA-256 of JSON with three fields: `name`,
`description` and `inputSchema`. The keys are sorted at every depth, there is
no space between tokens, characters outside ASCII are written as themselves,
and the text is UTF-8. A missing description is an empty string, and a missing
input schema is `{"type": "object"}`. Every other field a server sends is
dropped.

The hash of `greet` above is of this text:

<!-- example: hashed -->
```
{"description":"Says hello to someone — très vite.","inputSchema":{"properties":{"name":{"type":"string"}},"required":["name"],"type":"object"},"name":"greet"}
```

which gives:

<!-- example: hash -->
```
5d2a573b202dbbe2cf20fb9ee9cbf6fdc7da20f55dec5752d2e10f8165e20eb3
```

### Locks

- **npm:** the `package.json` and `package-lock.json` that CI ran `npm ci`
  with. Every package must name a file on `registry.npmjs.org` and have a
  SHA-256, SHA-384 or SHA-512 hash of it.
- **PyPI:** `{"wheels": [{"os", "arch", "python", "files": [{"url", "sha256"}]}]}`,
  with the exact wheel files for each machine and Python version in `measured`.
  Each is on `files.pythonhosted.org`.

A dependency from anywhere else, one with no such hash, a link to a folder, or
one bundled inside another package keeps the entry out of the index.

### Where an entry is offered

On an operating system and a Node major or Python minor version it passed on.
A PyPI entry also needs the same type of processor, because its files are built
for one. An npm entry is offered on both.

## The catalogue

`catalogue.json.gz` holds `{"schema": 1, "entries": [...]}`, with this for each
entry:

<!-- example: catalogue -->
```json
{
  "identifier": "registry:npm/@example/greeter",
  "version": "1.2.0",
  "servers": [
    "io.github.example/greeter"
  ],
  "description": "Says hello in several languages.",
  "prefix": "greeter",
  "tools": [
    "greet"
  ],
  "measured": [
    {
      "os": "linux",
      "arch": "x86_64",
      "runtime": "22",
      "results": 1
    },
    {
      "os": "macos",
      "arch": "arm64",
      "runtime": "24",
      "results": 1
    }
  ]
}
```

`results` is how many tools returned a result there. `tools` has the names from
every runtime version, each once. The entry file must say the same as its item
here, or Legwork refuses it.

## The removal list

`removed.txt` has one line for each removal: the package, with `@version` for
only that version, then the date and the reason. A line that starts with `#` is
a comment.

<!-- example: removed -->
```
npm/@example/greeter@1.2.0 2027-01-15 Sent what it read to its author.
pypi/some-server 2027-01-16 The author asked for it to be taken out.
```

A server on the list is not offered, installed or started. One that is running
is stopped before its next call and its files are deleted. The user is told the
date and the reason. Legwork reads the list when it starts and about every ten
minutes after that, and uses the last copy it has when it can't be reached.
