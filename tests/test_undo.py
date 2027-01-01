"""What was changed with a key is put back. GitHub here is a server of the
test's own that keeps state, by GitHub's rules: a file is changed only by who
names its present hash, and a branch is made only where there is none."""

from __future__ import annotations

import base64
import copy
import json
import re
import sys
import threading
import urllib.parse

import pytest

from legwork import acts, chips, clients, protect, undo
from tests.test_acts import GITHUB, ask
from tests.test_chips import OTHER, Service

NOTION = ("api.notion.com", 443)
NOTION_KEY = "ntn_" + "Zq8Wv3Nk" * 5 + "ab12cd"
BLOCK = "8a6f2d1c-3b4e-4f5a-9b7c-1d2e3f4a5b6c"
A, B = "a" * 40, "b" * 40


class GitHub:
    def __init__(self) -> None:
        self.files = {("me/p", "main", "docs/a b.md"): b"old text\n", ("me/p", "dev", "docs/a b.md"): b"dev text\n"}
        self.refs = {("me/p", "heads/main"): A, ("me/p", "heads/feat/x"): B, ("me/p", "heads/dev"): A, ("me/p", "tags/v1"): A}
        self.repos = {"me/p": {"private": True, "description": "the old one", "archived": False, "name": "p", "default_branch": "main"}, "me/open": {"private": False, "description": "x", "archived": False, "name": "open", "default_branch": "main"}}
        self.issues = {("me/p", 3): {"title": "Bug", "body": "It\r\nbreaks", "state": "open", "labels": [{"name": "bug"}, {"name": "p1"}], "assignees": [{"login": "me"}], "milestone": {"number": 4}}}
        self.blocks = {BLOCK: {"object": "block", "in_trash": False, "archived": False}}
        self.blobs = {undo._blob(t): t for t in self.files.values()}
        self.fails = False
        self.hidden = False  # the key has lost its access
        self.pulls = {7: ("me/p", ["src/a.py"]), 8: ("stranger/p", ["src/a.py"]), 9: ("me/p", ["src/a.py", ".github/workflows/x.yml"])}
        # A commit: the one before it, and the files it changes. main is at A.
        self.commits = {"0" * 40: (None, [".github/workflows/old.yml"]), A: ("0" * 40, ["src/a.py"]), B: (A, ["src/b.py"])}
        self.merged: list[int] = []
        self.base = "main"  # of the pull requests

    def answer(self, line: str, head: bytes, text: bytes) -> tuple[int, object]:
        method, target = line.split()[:2]
        path, _, query = target.partition("?")
        what, given = json.loads(text) if text else {}, dict(urllib.parse.parse_qsl(query))
        if self.fails and method != "GET":
            return 500, {}
        parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
        if parts[0] == "v1":
            block = self.blocks[parts[2]]
            if method == "DELETE":
                block.update(in_trash=True, archived=True)
            elif method == "PATCH":
                block.update(in_trash=what["in_trash"], archived=what["in_trash"])
            return 200, block
        repo, rest = "/".join(parts[1:3]), parts[3:]
        if self.hidden:
            return 404, {}
        if rest[:1] == ["pulls"] and len(rest) == 2:
            return 200, {"head": {"sha": f"head{rest[1]}", "repo": {"full_name": self.pulls[int(rest[1])][0]}}, "base": {"sha": "base", "ref": self.base, "repo": {"full_name": repo, "default_branch": "main"}}}
        if rest[:1] == ["pulls"] and rest[2:] == ["merge"]:
            self.merged.append(int(rest[1]))
            return 200, {}
        if rest[:1] == ["pulls"] and rest[2:] == ["update-branch"]:
            return 202, {}
        if rest[:1] == ["compare"]:
            if (other := rest[1].partition("...")[2]).startswith("head"):  # of a pull request
                files = self.pulls[int(other[4:])][1]
                return 200, {"status": "diverged", "files": [{"filename": f} for f in files], "commits": [{"sha": "9" * 40}], "total_commits": 1}
            # What the second one has that the first hasn't, as with three dots.
            rest[1] = re.sub(r"^head\d+", A, rest[1])
            old, new = ([*self.line(self.refs.get((repo, f"heads/{one}"), one))] for one in rest[1].split("..."))
            more = [c for c in new if c not in old]
            return 200, {"status": "identical" if old == new else "ahead" if old[0] in new else "behind" if new[0] in old else "diverged", "files": [{"filename": f} for c in more for f in self.commits[c][1]],
                         "commits": [{"sha": c} for c in reversed(more)], "total_commits": len(more)}
        if rest[:1] == ["commits"] and rest[2:] == ["branches-where-head"]:
            return 200, [{"name": n[6:]} for (r, n), at in self.refs.items() if r == repo and at == rest[1] and n.startswith("heads/")]
        if rest == ["merges"]:
            self.merged.append(what["head"])
            return 201, {}
        if rest == ["git", "commits"]:
            made = f"{len(self.commits):040x}"
            self.commits[made] = (what["parents"][0], ["src/new.py"])
            return 201, {"sha": made}
        if repo not in self.repos:
            return 404, {}
        if not rest:
            if method == "DELETE":
                del self.repos[repo]
                return 204, None
            if method == "PATCH":
                self.repos[repo].update(what)
            return 200, self.repos[repo]
        if rest[0] == "contents":
            at = (repo, given.get("ref", "").removeprefix("refs/heads/") or what.get("branch") or given.get("branch") or "main", "/".join(rest[1:]))
            old = self.files.get(at)
            now = undo._blob(old) if old is not None else None
            if method == "GET":
                return (404, {}) if old is None else (200, {"type": "file", "encoding": "base64", "sha": now, "size": len(old), "content": base64.encodebytes(old).decode()})
            if (what.get("sha") or given.get("sha")) != now:
                return 409, {}
            if method == "DELETE":
                del self.files[at]
                return 200, {}
            self.files[at] = base64.b64decode(what["content"])
            self.blobs[undo._blob(self.files[at])] = self.files[at]
            return 200 if old is not None else 201, {}
        if rest[:2] == ["git", "blobs"]:
            return (200, {"encoding": "base64", "content": base64.encodebytes(self.blobs[rest[2]]).decode()}) if rest[2] in self.blobs else (404, {})
        if rest[0] == "git":
            if method == "POST":
                name = what["ref"].removeprefix("refs/")
                if (repo, name) in self.refs:
                    return 422, {}
                self.refs[repo, name] = what["sha"]
                return 201, {}
            at = (repo, "/".join(rest[2:]))
            if at not in self.refs:
                return 404, {}
            if method == "DELETE":
                del self.refs[at]
                return 204, None
            if method == "PATCH":
                self.refs[at] = what["sha"]
            return 200, {"ref": f"refs/{at[1]}", "object": {"sha": self.refs[at], "type": "commit"}}
        if rest[0] == "issues":
            one = self.issues[repo, int(rest[1])]
            if method == "PATCH":
                one.update({**what, **({"labels": [{"name": n} for n in what["labels"]]} if "labels" in what else {}), **({"milestone": {"number": what["milestone"]}} if what.get("milestone") else {})})
            return 200, one
        return 404, {}

    def line(self, commit: str | None):
        while commit:
            yield commit
            commit = self.commits[commit][0]

    def state(self) -> dict:
        return copy.deepcopy({k: v for k, v in vars(self).items() if k in ("files", "refs", "repos", "issues", "blocks")})


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "legwork"))
    monkeypatch.setattr(undo.time, "sleep", lambda s: None)
    service, github, lock = Service(tmp_path / "service"), GitHub(), threading.Lock()

    def answer(client, head, text):
        with lock:
            status, said = github.answer(head.split(b"\r\n")[0].decode(), head, text)
        body = json.dumps(said).encode() if said is not None else b""
        client.sendall(b"HTTP/1.1 %d X\r\n%s\r\n%s" % (status, b"Content-Length: %d\r\n" % len(body) if status != 204 else b"", body))
    service.answer = answer
    made = [chips.Chip("GITHUB_TOKEN", chips.make(OTHER), OTHER, frozenset({GITHUB})), chips.Chip("NOTION_TOKEN", chips.make(NOTION_KEY), NOTION_KEY, frozenset({NOTION}))]
    monkeypatch.setattr(chips, "_connect", service.connect)
    entry = {"command": sys.executable, "args": ["-m", "legwork.cli", "run", "--name", "x", "--allow-net", "--env", "GITHUB_TOKEN", "--env", "NOTION_TOKEN", "--chip", "GITHUB_TOKEN", "--chip", "NOTION_TOKEN", "--", "npx", "x"],
             "env": {clients.PASS_PREFIX + "GITHUB_TOKEN": OTHER, clients.PASS_PREFIX + "NOTION_TOKEN": NOTION_KEY}}
    server = clients._server("Cursor", tmp_path / "mcp.json", ("mcpServers", "x"), entry)
    monkeypatch.setattr(clients, "read_all", lambda: ([server], []))
    with chips.Exchange(made, lambda h, p: True, connect=service.connect, server="github", book=acts.Book(tmp_path / "legwork")) as exchange:
        yield github, exchange, made
    service.listener.close()


def b64(text: bytes) -> str:
    return base64.b64encode(text).decode()


FILE = "/repos/me/p/contents/docs/a%20b.md"
CHANGES = {
    "a file is written over": ("PUT " + FILE, {"message": "m", "content": b64(b"bad\n"), "sha": undo._blob(b"old text\n")}, 200),
    "a file on a branch": ("PUT " + FILE, {"message": "m", "content": b64(b"bad\n"), "sha": undo._blob(b"dev text\n"), "branch": "dev"}, 200),
    "a new file": ("PUT /repos/me/p/contents/new.md", {"message": "m", "content": b64(b"new\n")}, 201),
    "a file is deleted": ("DELETE " + FILE, {"message": "m", "sha": undo._blob(b"old text\n")}, 200),
    "a file is deleted by its address": ("DELETE " + FILE + "?branch=dev&message=m&sha=" + undo._blob(b"dev text\n"), None, 200),
    "a branch is deleted": ("DELETE /repos/me/p/git/refs/heads/feat/x", None, 204),
    "a file with a dot": ("PUT /repos/me/p/contents/.eslintrc", {"message": "m", "content": b64(b"new\n")}, 201),
    "a file by another spelling": ("PUT /repos/me/p/contents/docs%2Fa%20b.md", {"message": "m", "content": b64(b"bad\n"), "sha": undo._blob(b"old text\n")}, 200),
    "a forced push": ("PATCH /repos/me/p/git/refs/heads/main", {"sha": B, "force": True}, 200),
    "an issue is emptied": ("PATCH /repos/me/p/issues/3", {"title": "x", "body": "", "state": "closed", "labels": [], "assignees": [], "milestone": None}, 200),
    "archived": ("PATCH /repos/me/p", {"archived": True}, 200),
}


@pytest.mark.parametrize("name", CHANGES)
def test_it_goes_without_a_question_and_all_is_as_it_was(name, world, capsys):
    github, exchange, made = world
    before = github.state()
    line, body, status = CHANGES[name]
    said = ask(exchange, made[0], line, body)
    assert said.startswith(b"HTTP/1.1 %d" % status), said
    assert github.state() != before
    assert protect.undo() == 0 and "undo: " in capsys.readouterr().out
    assert protect.undo("last") == 0 and "put back, and checked" in capsys.readouterr().out
    after = github.state()
    if "issues" in line:  # GitHub gives them back in another form
        after["issues"]["me/p", 3]["assignees"] = [{"login": one} for one in after["issues"]["me/p", 3]["assignees"]]
    assert after == before
    assert protect.undo("last") == 1 and "nothing to undo" in capsys.readouterr().out


def test_notion_puts_it_in_the_trash_and_legwork_takes_it_out(world, capsys):
    from tests.test_chips import request, say

    github, exchange, made = world
    said = say(exchange, request(f"Authorization: Bearer {made[1].chip}\r\nNotion-Version: 2025-09-03", to=NOTION, line=f"DELETE /v1/blocks/{BLOCK} HTTP/1.1"), to=NOTION)
    assert said.startswith(b"HTTP/1.1 200") and github.blocks[BLOCK]["in_trash"]
    assert protect.undo("last") == 0 and not github.blocks[BLOCK]["in_trash"]


def test_a_day_of_damage_is_undone_in_the_right_order(world, capsys):
    github, exchange, made = world
    before = github.state()
    for name in ("a file is written over", "a forced push", "a branch is deleted", "archived"):
        ask(exchange, made[0], *CHANGES[name][:2])
    ask(exchange, made[0], "PUT " + FILE, {"message": "m", "content": b64(b"worse\n"), "sha": undo._blob(b"bad\n")})
    ask(exchange, made[0], "DELETE " + FILE, {"message": "m", "sha": undo._blob(b"worse\n")})
    assert github.state() != before
    assert protect.undo(since="1h") == 0 and github.state() == before


@pytest.mark.parametrize("line, body", [
    ("DELETE /repos/me/p", None), ("PATCH /repos/me/p", {"private": False}), ("PATCH /repos/me/p", {"archived": True, "private": False}), ("PATCH /repos/me/p", {"archived": True, "name": "q"}),
    ("DELETE " + FILE, {"message": "m", "sha": A}), ("DELETE /repos/me/p/git/refs/heads/none", None), ("DELETE /repos/me/p/git/refs/heads%2Fmain", None), ("DELETE /repos/me/p/issues/comments/7", None),
    ("DELETE /repos/me/p/git/refs/tags/v1", None),  # its release would stay a draft
    ("DELETE " + FILE + "?branch=dev", {"message": "m", "sha": undo._blob(b"dev text\n")}),  # which branch?
    ("PUT /repos/me/p/pulls/8/merge", {}), ("PUT /repos/me/p/pulls/9/merge", {}), ("PATCH /repos/me/p", {"default_branch": "ci"}), ("POST /repos/me/p/git/refs", {"ref": "refs/heads/gh-pages", "sha": A}),
    ("DELETE /repos/me/p/git/refs/heads/feat/x", {"more": "x"}),
    ("PATCH /repos/me/p/git/refs/heads/main", {"sha": "e" * 40, "force": True}), ("PATCH /repos/me/p/git/refs/heads/main", {"sha": "d" * 40}), ("POST /repos/me/p/git/refs", {"ref": "refs/heads/n", "sha": "e" * 40}),
    ("POST /repos/me/p/merges", {"base": "main", "head": "d" * 40}), ("POST /repos/me/p/merges", {"base": "main", "head": "e" * 40}), ("POST /repos/me/p/merges", {"base": "main", "head": "ci"}),
    ("POST /repos/me/p/merges", {"base": "main", "head": "refs/pull/8/head"}), ("PATCH /repos/me/p/git/refs/heads/main", {"sha": "f" * 40}), ("PATCH /repos/me/p/git/refs/heads/main", {"sha": "0" * 40, "force": True}),
    ("PUT /repositories/5/pulls/8/merge", {}), ("PUT /repos/me/p/pulls/8/merge/", {}), ("PATCH /repositories/5/git/refs/heads/main", {"sha": B}), ("POST /repositories/5/merges", {"base": "main", "head": B}),
    ("POST /repos/me/p/git/refs", {"ref": "refs/tags/v2", "sha": A}), ("DELETE /repos/me/p/git/refs/heads/main/", None), ("POST /repos/me/p/actions/runs/5/approve", None), ("POST /repos/me/p/actions/runs/5/pending_deployments", {"state": "approved"}),
])
def test_what_has_no_sure_way_back_waits(line, body, world):
    github, exchange, made = world
    github.commits |= {"d" * 40: (A, [".github/workflows/x.yml"]), "e" * 40: (A, ["src/evil.py"]), "f" * 40: ("e" * 40, ["src/a.py"]), A: ("0" * 40, [".github/workflows/old.yml"])}  # main took one away
    github.refs["me/p", "heads/ci"] = "d" * 40
    before = github.state()
    assert ask(exchange, made[0], line, body).startswith(b"HTTP/1.1 403") and github.state() == before and not github.merged


def test_what_came_later_is_not_written_over(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a forced push"][:2])
    github.refs["me/p", "heads/main"] = "c" * 40
    assert protect.undo("last") == 1 and "changed again" in capsys.readouterr().out and github.refs["me/p", "heads/main"] == "c" * 40
    assert protect.undo("last", anyway=True) == 0 and github.refs["me/p", "heads/main"] == A


def test_private_text_is_not_put_back_where_all_can_read_it(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a file is deleted"][:2])
    github.repos["me/p"]["private"] = False
    assert protect.undo("last", anyway=True) == 1 and "not private now" in capsys.readouterr().out and ("me/p", "main", "docs/a b.md") not in github.files


def test_a_flood_is_stopped_all_the_same(world, monkeypatch):
    github, exchange, made = world
    monkeypatch.setattr(undo, "AT_ONCE", 3)
    for i in range(5):
        github.refs["me/p", f"heads/b{i}"] = A
    said = [ask(exchange, made[0], f"DELETE /repos/me/p/git/refs/heads/b{i}")[9:12] for i in range(5)]
    assert said == [b"204", b"204", b"204", b"403", b"403"]


def test_nor_does_a_flood_pass_when_it_comes_at_once(world, monkeypatch):
    github, exchange, made = world
    monkeypatch.setattr(undo, "AT_ONCE", 3)
    for i in range(12):
        github.refs["me/p", f"heads/b{i}"] = A
    said: list[bytes] = []
    threads = [threading.Thread(target=lambda i=i: said.append(ask(exchange, made[0], f"DELETE /repos/me/p/git/refs/heads/b{i}")[9:12])) for i in range(12)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(said) == [b"204"] * 3 + [b"403"] * 9


def test_with_strict_or_after_a_no_it_waits(world):
    github, exchange, made = world
    ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x")
    exchange.book.allow("github", "DELETE /repos/{owner}/{repo}/git/refs/{ref} in me/p", False)
    assert ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x").startswith(b"HTTP/1.1 403")
    exchange.strict = True
    assert ask(exchange, made[0], "PATCH /repos/me/p", {"archived": True}).startswith(b"HTTP/1.1 403")


def test_without_room_for_the_way_back_it_does_not_go(world, monkeypatch):
    github, exchange, made = world
    monkeypatch.setattr(undo.Ways, "MOST_BYTES", 10)
    assert ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x").startswith(b"HTTP/1.1 403") and ("me/p", "heads/feat/x") in github.refs
    assert ask(exchange, made[0], *CHANGES["a file is written over"][:2]).startswith(b"HTTP/1.1 200")  # it needs no yes either way


def test_what_the_service_refused_is_not_in_the_list(world):
    github, exchange, made = world
    github.fails = True
    ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x")
    assert [w["state"] for w in exchange.ways.all()] == ["unsure"]  # it can have been done
    github.fails = False
    ask(exchange, made[0], "PUT " + FILE, {"message": "m", "content": b64(b"x"), "sha": A})
    assert len(exchange.ways.all()) == 1


def test_an_undo_that_fails_says_so(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x")
    github.fails = True
    assert protect.undo("last") == 1 and "did not work" in capsys.readouterr().out
    github.fails = False
    assert protect.undo("last") == 0


def test_the_file_is_the_user_s_alone_and_holds_no_key(world, tmp_path):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a file is deleted"][:2])
    file = tmp_path / "legwork" / "undo.db"
    assert file.stat().st_mode & 0o777 == 0o600 and OTHER.encode() not in file.read_bytes()
    assert b"old text" not in file.read_bytes() and b64(b"old text\n").encode() not in file.read_bytes()  # git has it


def test_what_is_old_goes_by_itself(world, tmp_path, monkeypatch):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["an issue is emptied"][:2])
    exchange.book.came("api.github.com me/p", [b"12345678"])
    assert len(exchange.ways.all()) == 1 and exchange.book.has_any()
    later = undo.time.time() + 31 * 24 * 3600
    monkeypatch.setattr(undo.time, "time", lambda: later)
    assert undo.Ways(tmp_path / "legwork").all() == []
    assert b"breaks" not in (tmp_path / "legwork/undo.db").read_bytes()
    import sqlite3

    acts.Book(tmp_path / "legwork")
    assert sqlite3.connect(tmp_path / "legwork/acts.db").execute("SELECT count(*) FROM prints").fetchone()[0] == 0


def test_a_workflow_waits_for_it_runs_before_anyone_can_undo_it(world):
    github, exchange, made = world
    said = ask(exchange, made[0], "PUT /repos/me/p/contents/.github/workflows/x.yml", {"message": "m", "content": b64(b"on: push")})
    assert said.startswith(b"HTTP/1.1 403") and len(github.files) == 2


def test_when_git_has_lost_the_text_nothing_is_written(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a file is written over"][:2])
    github.blobs.clear()
    assert protect.undo("last") == 1 and github.files["me/p", "main", "docs/a b.md"] == b"bad\n"


def test_a_secret_that_is_shown_as_stars_is_no_way_back():
    act = acts.act_of("api.example.com", "PATCH", "/v1/x", b'{"token":"new"}')
    assert undo.way_back(lambda *a: (200, {"token": "********"}), act, "/v1/x", b'{"token":"new"}') is None
    assert undo.way_back(lambda *a: (200, {"token": "old"}), act, "/v1/x", b'{"token":"new"}').sure is False


def test_what_one_does_every_day_with_branches_goes(world):
    """The third review found that the first rules stopped much of this."""
    github, exchange, made = world
    github.refs["me/p", "heads/main"] = "c" * 40
    github.commits["c" * 40] = (A, [".github/workflows/old.yml"])  # and the workflow was changed on main since
    for line, body in (("PUT /repos/me/p/pulls/7/merge", {}), ("PUT /repos/me/p/pulls/7/update-branch", {}), ("POST /repos/me/p/merges", {"base": "main", "head": "feat/x"}),
                       ("POST /repos/me/p/git/refs", {"ref": "refs/heads/new", "sha": "c" * 40}), ("POST /repos/me/p/git/refs", {"ref": "refs/heads/from-an-older-one", "sha": A})):
        assert ask(exchange, made[0], line, body)[9:11] == b"20", line
    assert github.merged == [7, "feat/x"] and not exchange.stopped


def test_a_branch_gets_no_workflow_by_way_of_another(world):
    """What the fourth review got through (2027-01-01)."""
    github, exchange, made = world
    github.commits["d" * 40] = (A, [".github/workflows/x.yml"])
    github.refs["me/p", "heads/ci"] = "d" * 40
    github.base = "ci"
    assert ask(exchange, made[0], "PUT /repos/me/p/pulls/7/update-branch", {}).startswith(b"HTTP/1.1 403")
    assert ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x").startswith(b"HTTP/1.1 204")
    assert ask(exchange, made[0], "POST /repos/me/p/git/refs", {"ref": "refs/heads/feat/x", "sha": "d" * 40}).startswith(b"HTTP/1.1 403")
    assert ask(exchange, made[0], "POST /repos/me/p/git/refs", {"ref": "refs/heads/feat/x", "sha": B}).startswith(b"HTTP/1.1 201")  # as it was


def test_a_yes_to_a_tag_is_none_to_a_stranger_s_commit(world):
    github, exchange, made = world
    github.commits["e" * 40] = (A, ["src/evil.py"])
    assert ask(exchange, made[0], "POST /repos/me/p/git/refs", {"ref": "refs/tags/v2", "sha": A}).startswith(b"HTTP/1.1 403")
    exchange.book.allow("github", "POST /repos/{owner}/{repo}/git/refs that makes a tag in me/p")
    assert ask(exchange, made[0], "POST /repos/me/p/git/refs", {"ref": "refs/tags/v2", "sha": A}).startswith(b"HTTP/1.1 201")
    assert ask(exchange, made[0], "POST /repos/me/p/git/refs", {"ref": "refs/tags/v3", "sha": "e" * 40}).startswith(b"HTTP/1.1 403")


def test_undo_finds_the_file_when_another_branch_is_the_first_one(world):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a file is written over"][:2])
    github.repos["me/p"]["default_branch"] = "dev"
    github.files["me/p", "dev", "docs/a b.md"] = b"old text\n"
    assert protect.undo("last") == 0 and github.files["me/p", "main", "docs/a b.md"] == b"old text\n"


def test_what_changes_while_it_is_looked_at_is_not_written_over(world):
    github, exchange, made = world
    judge = exchange.judge

    def slowly(*a, **k):
        said = judge(*a, **k)
        github.refs["me/p", "heads/feat/x"] = "c" * 40  # someone pushes
        threading.Event().wait(0.4)  # the fixture's sleep takes no time
        return said
    github.commits["c" * 40] = (B, ["src/b.py"])
    exchange.judge = slowly
    assert ask(exchange, made[0], "DELETE /repos/me/p/git/refs/heads/feat/x").startswith(b"HTTP/1.1 403") and ("me/p", "heads/feat/x") in github.refs


def test_why_it_was_closed_comes_back_too(world):
    github, exchange, made = world
    github.issues["me/p", 3].update(state="closed", state_reason="not_planned")
    assert ask(exchange, made[0], "PATCH /repos/me/p/issues/3", {"state": "open"}).startswith(b"HTTP/1.1 200")
    github.issues["me/p", 3]["state_reason"] = "reopened"
    assert protect.undo("last") == 0 and github.issues["me/p", 3]["state_reason"] == "not_planned"


def test_a_commit_that_was_made_here_may_go_on_a_branch(world):
    """As a server does it that sends several files at once."""
    github, exchange, made = world
    said = ask(exchange, made[0], "POST /repos/me/p/git/commits", {"message": "m", "tree": "t", "parents": [A]})
    new = json.loads(said.partition(b"\r\n\r\n")[2])["sha"] if b"chunked" not in said else said[said.index(b'"sha": "') + 8:][:40].decode()
    assert ask(exchange, made[0], "PATCH /repos/me/p/git/refs/heads/main", {"sha": new}).startswith(b"HTTP/1.1 200") and github.refs["me/p", "heads/main"] == new
    github.commits["e" * 40] = (A, ["src/evil.py"])
    said = ask(exchange, made[0], "POST /repos/me/p/git/commits", {"message": "m", "tree": "t", "parents": ["e" * 40]})  # and on top of a stranger's
    new = said[said.index(b'"sha": "') + 8:][:40].decode()
    assert ask(exchange, made[0], "PATCH /repos/me/p/git/refs/heads/main", {"sha": new}).startswith(b"HTTP/1.1 403")


def test_an_issue_that_was_closed_with_a_reason_is_open_again(monkeypatch):
    issue = {"state": "open", "state_reason": None}

    def service(method, target, what):
        if method == "PATCH":
            issue.update(what)
            if what["state"] == "open":
                issue["state_reason"] = "reopened"
        return 200, dict(issue)
    monkeypatch.setattr(undo.time, "sleep", lambda s: None)
    body = b'{"state":"closed","state_reason":"not_planned"}'
    way = undo.way_back(service, acts.act_of("api.github.com", "PATCH", "/repos/me/p/issues/3", body), "/repos/me/p/issues/3", body)
    issue.update(json.loads(body))
    assert undo.undo(service, {"back": way, "host": "api.github.com", "public": 1, "place": "me/p"}) == undo.DONE and issue["state"] == "open"


def test_out_of_sight_is_not_gone(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a new file"][:2])
    github.hidden = True
    assert protect.undo("last") == 1 and "✓" not in capsys.readouterr().out
    github.hidden = False
    assert protect.undo("last") == 0 and ("me/p", "main", "new.md") not in github.files


def test_a_text_that_was_cut_off_is_no_way_back():
    act = acts.act_of("api.github.com", "PATCH", "/gists/abc", b'{"description":"x"}')
    assert undo.way_back(lambda *a: (200, {"description": "y", "files": {"a": {"truncated": True}}}), act, "/gists/abc", b'{"description":"x"}') is None


def test_a_change_with_no_way_back_is_told(world):
    github, exchange, made = world
    github.repos["me/p"]["description"] = {"odd": 1}
    assert ask(exchange, made[0], "PATCH /repos/me/p", {"description": "x"}).startswith(b"HTTP/1.1 200")
    assert exchange.stopped == ["github did PATCH /repos/{owner}/{repo} in me/p, and there is no way back from it"]


def test_a_deletion_is_not_hidden_behind_small_changes(world, capsys):
    github, exchange, made = world
    ask(exchange, made[0], *CHANGES["a branch is deleted"][:2])
    for i in range(33):
        ask(exchange, made[0], "PATCH /repos/me/p/issues/3", {"title": str(i)})
    protect.undo()
    said = capsys.readouterr().out
    assert "make feat/x again" in said and "3 older ones" in said
