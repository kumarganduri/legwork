"""scripts/registry_index.py, which keeps the registry index, the format's
document, and the files the index repo starts with."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

from legwork import registry, registry_store
from tests.test_registry_store import NPM_REF, PYPI_REF, home, npm_entry, pypi_entry  # noqa: F401 — home is a fixture

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("registry_index", ROOT / "scripts" / "registry_index.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


@pytest.fixture
def index(tmp_path) -> Path:
    """The index repo as it is created: no entries yet."""
    shutil.copytree(ROOT / "registry-index", tmp_path / "index")
    return tmp_path / "index"


def run_with(tmp_path, *entries) -> Path:
    """A registry-measure run's artifact, as the pipeline writes it."""
    folder = tmp_path / f"run-{len(list(tmp_path.iterdir()))}"
    for entry in entries:
        path = folder / registry.entry_path(registry.parse_identifier(entry["identifier"]), entry["version"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry))
    (folder / "catalogue.json.gz").write_bytes(registry_store.pack_catalogue(list(entries)))
    (folder / "summary.md").write_text("# A run\n")
    return folder


def files(index: Path) -> list[str]:
    return sorted(p.relative_to(index).as_posix() for p in (index / "entries").rglob("*") if p.is_file())


def test_a_first_run_makes_an_index_the_hub_reads(index, tmp_path, capsys):
    run = run_with(tmp_path, npm_entry(), pypi_entry())
    assert tool.main(["merge", str(index), "--run", str(run)]) == 0
    assert "added: 2" in capsys.readouterr().out
    assert files(index) == ["entries/npm/@demo/server/1.0.0.json", "entries/pypi/demo-server/1.0.0.json"]
    hub_sees = registry_store.Index(str(index))
    assert hub_sees.entry(NPM_REF) == npm_entry() and hub_sees.entry(PYPI_REF) == pypi_entry()
    assert sorted(p.name for p in index.iterdir()) == [".github", "LICENSE", "README.md", "allow.txt", "catalogue.json.gz", "entries", "removed.txt"]


def test_a_newer_version_replaces_the_one_there_and_an_older_one_does_not(index, tmp_path):
    tool.merge(index, run_with(tmp_path, npm_entry("1.9.0"), pypi_entry()))
    done = tool.merge(index, run_with(tmp_path, npm_entry("1.10.0")))
    assert done["updated"] == [f"{NPM_REF.slug} 1.9.0 -> 1.10.0"]
    assert files(index) == ["entries/npm/@demo/server/1.10.0.json", "entries/pypi/demo-server/1.0.0.json"]  # one that was not run stays
    done = tool.merge(index, run_with(tmp_path, npm_entry("1.9.0")))
    assert done["older, not taken"] and not done["updated"] and "entries/npm/@demo/server/1.10.0.json" in files(index)
    again = npm_entry("1.10.0")
    again["legwork"] = "9.0.0"
    assert tool.merge(index, run_with(tmp_path, again))["measured again"] == [f"{NPM_REF.slug} 1.10.0"]
    assert not any(tool.merge(index, run_with(tmp_path, again)).values())  # nothing new
    assert tool.check(index) == (2, [])


def test_a_removed_package_is_not_put_back(index, tmp_path):
    with open(index / "removed.txt", "a") as removed:
        removed.write(f"npm/{NPM_REF.name} 2027-01-15 Its author asked.\n")
    done = tool.merge(index, run_with(tmp_path, npm_entry(), pypi_entry()))
    assert done["on the removal list, not taken"] == [f"{NPM_REF.slug} 1.0.0"] and files(index) == ["entries/pypi/demo-server/1.0.0.json"]


def test_drop_takes_a_package_out(index, tmp_path, capsys):
    tool.merge(index, run_with(tmp_path, npm_entry(), pypi_entry()))
    assert tool.main(["drop", str(index), f"npm/{NPM_REF.name}"]) == 0
    assert files(index) == ["entries/pypi/demo-server/1.0.0.json"] and not (index / "entries" / "npm").exists()
    assert tool.main(["drop", str(index), f"npm/{NPM_REF.name}"]) == 1 and "is not in the index" in capsys.readouterr().err


def _change(entry_file: str, change):
    def spoil(folder: Path) -> None:
        path = folder / entry_file
        entry = json.loads(path.read_text())
        change(entry)
        path.write_text(json.dumps(entry))
    return spoil


NPM_FILE = "entries/npm/@demo/server/1.0.0.json"
SPOILED = [
    _change(NPM_FILE, lambda e: e["tools"][0]["definitions"][0].update(description="Changed.")),
    _change(NPM_FILE, lambda e: e["measured"][0].update(network_attempts=1)),
    lambda folder: (folder / NPM_FILE).rename(folder / "entries/npm/@demo/server/2.0.0.json"),
    lambda folder: (folder / "entries/npm/@demo/server/1.1.0.json").write_text(json.dumps(npm_entry("1.1.0"))),  # a second version
    lambda folder: (folder / "entries/npm/notes.txt").write_text("hello"),
    lambda folder: (folder / "entries/npm/link.json").symlink_to("/etc/hosts"),
]


@pytest.mark.parametrize("spoil", SPOILED)
def test_a_run_or_an_index_with_a_bad_file_changes_nothing(index, tmp_path, spoil, capsys):
    good = run_with(tmp_path, npm_entry(), pypi_entry())
    bad = run_with(tmp_path, npm_entry(), pypi_entry())
    spoil(bad)
    assert tool.main(["merge", str(index), "--run", str(bad)]) == 1
    assert "nothing was changed" in capsys.readouterr().err and not (index / "entries").exists()
    tool.merge(index, good)
    spoil(index)
    before = files(index)
    assert tool.main(["check", str(index)]) == 1
    assert tool.main(["merge", str(index), "--run", str(good)]) == 1 and files(index) == before


@pytest.mark.parametrize(("name", "text", "says"), [
    ("removed.txt", "not a package\n", "name no package"),
    ("removed.txt", "npm/some-server\n", "has no date"),
    ("removed.txt", "npm/some-server 2027-01-15\n", "has no reason"),
    ("removed.txt", None, "missing"),
    ("allow.txt", "npm/some-server\n", "is not npm/<name>@<version>"),
])
def test_the_lists_people_write_are_checked_line_by_line(index, tmp_path, name, text, says):
    tool.merge(index, run_with(tmp_path, npm_entry()))
    if text is None:
        (index / name).unlink()
    else:
        (index / name).write_text(text)
    assert any(says in problem for problem in tool.check(index)[1])


def test_a_catalogue_that_is_not_what_the_entries_say_is_found(index, tmp_path):
    tool.merge(index, run_with(tmp_path, npm_entry(), pypi_entry()))
    (index / "catalogue.json.gz").write_bytes(registry_store.pack_catalogue([npm_entry()]))
    assert [p for p in tool.check(index)[1] if PYPI_REF.slug in p]


# --- the document ----------------------------------------------------------------------------


def _example(name: str) -> str:
    text = (ROOT / "docs" / "registry-index.md").read_text()
    return re.search(rf"<!-- example: {name} -->\n```\w*\n(.*?)\n```", text, re.DOTALL)[1]


def test_the_documents_examples_are_what_the_rules_accept():
    entry = json.loads(_example("entry"))
    ref = registry.validate_entry(entry)
    assert registry.catalogue_item(entry) == json.loads(_example("catalogue"))
    (greet,) = entry["tools"][0]["definitions"]
    assert greet["hash"] == _example("hash") == hashlib.sha256(_example("hashed").encode()).hexdigest() == registry.definition_hash(greet)
    removals, unread = registry.parse_removals(_example("removed"))
    assert unread == 0 and registry.removal_of(removals, ref, entry["version"]).date == "2027-01-15"


def test_the_document_and_the_rules_name_the_same_fields():
    text = (ROOT / "docs" / "registry-index.md").read_text()
    table = text.split("No other fields are allowed", 1)[1].split("\n\n", 2)[1]
    assert set(re.findall(r"^\| `(\w+)` \|", table, re.MULTILINE)) == registry._ENTRY_KEYS
    assert all(f"`{status}`" in text for status in registry.CALL_STATUSES)
