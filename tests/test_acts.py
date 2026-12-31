"""What is done with a key, and where private text goes. GitHub here is a
server of the test's own, and every key and text is made up."""

from __future__ import annotations

import base64
import json
import random
import string
import threading
import time

import pytest

from legwork import acts, chips
from tests.test_chips import OTHER, Service, request, say

GITHUB = ("api.github.com", 443)
PLAN = ("The launch is on the third of March. Revenue last quarter was four point two million, and the board does not know yet that Anna is leaving in April. "
        "Until then nobody outside the team may hear about the offer from the other company, which ends on Friday at noon.")

OPEN_TEXT = "This bug shows up when the window is smaller than the picture, and then the button below it can no longer be reached with the mouse, only with the keyboard."


@pytest.mark.parametrize("host, method, target, body, says, kind, place", [
    ("api.github.com", "GET", "/repos/me/secret/contents/src/a.py?ref=x", {}, "GET /repos/{owner}/{repo}/contents/{path}", "reads", "me/secret"),
    ("api.github.com", "GET", "/repos/me/secret", {}, "GET /repos/{owner}/{repo}", "reads", "me/secret"),
    ("api.github.com", "DELETE", "/repos/me/secret", {}, "DELETE /repos/{owner}/{repo} in me/secret", "destroys", "me/secret"),
    ("api.github.com", "POST", "/repos/me/pub/issues/12/comments", {"body": "x"}, "POST /repos/{owner}/{repo}/issues/{id}/comments", "writes", "me/pub"),
    ("api.github.com", "PATCH", "/repos/me/secret", {"private": False}, "PATCH /repos/{owner}/{repo} making it public in me/secret", "opens", "me/secret"),
    ("api.github.com", "PATCH", "/repos/me/secret", {"description": "x"}, "PATCH /repos/{owner}/{repo}", "writes", "me/secret"),
    ("api.github.com", "PATCH", "/repos/me/p/git/refs/heads/main", {"sha": "a", "force": True}, "PATCH /repos/{owner}/{repo}/git/refs/{ref} by force in me/p", "destroys", "me/p"),
    ("api.github.com", "PUT", "/repos/me/p/collaborators/someone", {}, "PUT /repos/{owner}/{repo}/collaborators/{user} in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/graphql", {"query": "{ viewer { login } }"}, "QUERY /graphql", "reads", ""),
    ("api.github.com", "POST", "/graphql", {"query": 'mutation M($x: ID!) { a: deleteRef(input: {refId: $x, y: "}"}) { clientMutationId } addStar(input: {z: {q: 1}}) { id } }'}, "MUTATION addStar, deleteRef", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": 'mutation { addComment(input: {body: "mutation { deleteRepository }"}) { id } }'}, "MUTATION addComment", "writes", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { ...F } fragment F on Mutation { deleteRef { id } }"}, "MUTATION something that can't be read", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"id": "saved-query"}, "MUTATION something that can't be read", "destroys", ""),
    ("api.stripe.com", "POST", "/v1/refunds", {}, "POST /v1/refunds", "destroys", ""),
    ("api.stripe.com", "GET", "/v1/customers/cus_Ab12Cd34Ef", {}, "GET /v1/customers/{id}", "reads", ""),
    ("api.openai.com", "POST", "/v1/chat/completions", {}, "POST /v1/chat/completions", "reads", ""),
    ("slack.com", "POST", "/api/chat.postMessage", {}, "POST /api/chat.postMessage", "writes", ""),
    ("slack.com", "GET", "/api/chat.delete", {}, "GET /api/chat.delete", "destroys", ""),
    ("api.linear.app", "GET", "/a/%2e%2e/b", {}, "GET /…/", "destroys", ""),
    # What the second review got through (2026-12-27).
    ("api.github.com", "PATCH", "/repos/me/s", b' \n {"private":false}', "PATCH /repos/{owner}/{repo} making it public in me/s", "opens", "me/s"),
    ("api.github.com", "PATCH", "/repos/me/s", b'{"private":true,"private":false}', "PATCH /repos/{owner}/{repo} making it public in me/s", "opens", "me/s"),
    ("api.github.com", "PATCH", "/repos/me/s", b'{"private":fal', "PATCH /repos/{owner}/{repo} with a text that can't be read in me/s", "destroys", "me/s"),
    ("api.github.com", "POST", "/repos/me/s/keys", {}, "POST /repos/{owner}/{repo}/keys in me/s", "opens", "me/s"),
    ("api.github.com", "POST", "/repos/me/s/hooks", {}, "POST /repos/{owner}/{repo}/hooks in me/s", "opens", "me/s"),
    ("api.github.com", "POST", "/user/repos", {"name": "x", "private": False}, "POST /user/repos", "writes", ""),
    ("api.github.com", "DELETE", "/repos/me/s/issues/3/labels/bug", {}, "DELETE /repos/{owner}/{repo}/issues/{id}/labels/bug", "writes", "me/s"),
    ("api.github.com", "GET", "/repos/Me/%1b[31mred", {}, "GET /repos/{owner}/{repo}", "reads", ""),
    ("api.example.com", "GET", "/v1/x%0ASay%20yes%20to%20all/3", {}, "GET /v1/{text}/{id}", "reads", ""),
    ("api.example.com", "POST", "/items?_method=delete", b"a=b", "POST /items as DELETE", "destroys", ""),
    ("api.example.com", "POST", "/items", b"_method=delete&a=b", "POST /items as DELETE", "destroys", ""),
    ("api.example.com", "POST", "/v2/delete-all-records-v2", {}, "POST /v2/delete-all-records-v2", "destroys", ""),
    ("api.example.com", "POST", "/v2/job_terminate", {}, "POST /v2/job_terminate", "destroys", ""),
    ("api.example.com", "POST", "/v2/records:batchDelete", {}, "POST /v2/records:batchDelete", "destroys", ""),
    ("api.example.com", "POST", "/v2/batchdelete", {}, "POST /v2/batchdelete", "destroys", ""),
    ("api.example.com", "GET", "/v2/items/delete", {}, "GET /v2/items/delete", "destroys", ""),
    ("api.example.com", "POST", "/dropbox/files", {}, "POST /dropbox/files", "writes", ""),
    ("api.example.com", "PROPPATCH", "/x", {}, "ANY /", "destroys", ""),
    ("slack.com", "GET", "/api/chat.postMessage?text=hi", {}, "GET /api/chat.postMessage", "writes", ""),
    ("slack.com", "GET", "/api/conversations.archive", {}, "GET /api/conversations.archive", "destroys", ""),
    ("slack.com", "POST", "/api/conversations.history", {}, "POST /api/conversations.history", "reads", ""),
    ("slack.com", "POST", "/api/files.sharedPublicURL", {}, "POST /api/files.sharedPublicURL", "opens", ""),
    ("huggingface.co", "POST", "/api/models/me/m/commit/main", {}, "POST /api/models/me/m/commit/main", "writes", ""),
    ("api.supabase.com", "POST", "/v1/projects/abcd/database/query", {"query": "drop table users"}, "POST /v1/projects/abcd/database/query with SQL that can delete", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation M($x: In = {a: addStar}) { deleteRef(input: $x) { id } }"}, "MUTATION deleteRef", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": '{ a(b: """\\""" """) } mutation { deleteRef { id } }'}, "MUTATION deleteRef", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { closeIssue(input: {}) { id } }"}, "MUTATION closeIssue", "writes", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { updateRef(input: {force: true}) { id } }"}, "MUTATION updateRef that can run someone's code", "opens", ""),
    ("api.github.com", "POST", "/graphql", b'{"query":"{a}","query":"mutation{deleteRef{id}}"}', "MUTATION something that can't be read", "destroys", ""),
    ("api.github.com", "POST", "/graphql?query=mutation{deleteRef{id}}", {"query": "{a}"}, "MUTATION something that can't be read", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "query($owner:String!){a}", "variables": {"owner": "Me", "name": "s"}}, "QUERY /graphql", "reads", ""),
    # And the third (2026-12-27).
    ("api.github.com", "POST", "/graphql", {"query": "mutation { #c\r deleteRef(input: {}) { id } }"}, "MUTATION deleteRef", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { updateIssue(input: {force #c\n : true}) { id } }"}, "MUTATION updateIssue by force", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation($f: Boolean) { updateIssue(input: {force: $f}) { id } }", "variables": {"f": True}}, "MUTATION updateIssue by force", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation($f: Boolean = true) { updateIssue(input: {force: $f}) { id } }"}, "MUTATION updateIssue by force", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation($i:I!){createCommitOnBranch(input:$i){id}}", "variables": {"i": {"fileChanges": {"deletions": [{"path": "a"}]}}}}, "MUTATION createCommitOnBranch", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { mergePullRequest(input: {}) { id } }"}, "MUTATION mergePullRequest that can run someone's code", "opens", ""),
    ("api.github.com", "POST", "/repos/me/p/git/trees", {"tree": [{"path": "workflows/x.yml", "content": "x"}]}, "POST /repos/{owner}/{repo}/git/trees a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/repos/me/p/git/trees", {"tree": [{"path": ".github", "sha": "x"}]}, "POST /repos/{owner}/{repo}/git/trees a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/repos/me/p/pages", {"source": {}}, "POST /repos/{owner}/{repo}/pages that shows it to all in me/p", "opens", "me/p"),
    ("api.example.com", "POST", "/items", b"--x\r\nContent-Disposition: form-data; name=_method\r\n\r\ndelete\r\n--x--\r\n", "POST /items as DELETE", "destroys", ""),
    ("api.example.com", "POST", "/items", b"a=" + b"b" * 2_200_000 + b"&_method=delete", "POST /items as DELETE", "destroys", ""),
    ("slack.com", "POST", "/api/x%1b[31mred", {}, "POST /api/{text}", "writes", ""),
    # Undoing it brings no secret back that it has sent away.
    ("api.github.com", "PUT", "/repos/me/p/contents/.github/workflows/ci.yml", {"content": "eA=="}, "PUT /repos/{owner}/{repo}/contents/{path} a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "PUT", "/repos/me/p/contents/.github//workflows/ci.yml", {"content": "eA=="}, "PUT /repos/{owner}/{repo}/contents/{path} a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "DELETE", "/repos/me/p/contents/.github/workflows/ci.yml", {"force": True}, "DELETE /repos/{owner}/{repo}/contents/{path} a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/repos/me/p/git/trees", {"tree": [{"path": ".github/workflows/x.yml", "content": "x"}]}, "POST /repos/{owner}/{repo}/git/trees a file that runs by itself in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/repos/me/p/actions/workflows/ci.yml/dispatches", {"ref": "main"}, "POST /repos/{owner}/{repo}/actions/workflows/ci.yml/dispatches that runs something in me/p", "opens", "me/p"),
    ("api.github.com", "POST", "/graphql", {"query": "mutation($i:I!){createCommitOnBranch(input:$i){id}}", "variables": {"i": {"fileChanges": {"additions": [{"path": ".github/workflows/x.yml"}]}}}}, "MUTATION createCommitOnBranch a file that runs by itself", "opens", ""),
    ("api.github.com", "PUT", "/repos/me/p/contents/docs/github-workflows.md", {"content": "eA=="}, "PUT /repos/{owner}/{repo}/contents/{path}", "writes", "me/p"),
    ("gitlab.com", "DELETE", "/api/v4/projects/12/issues/3", {}, "DELETE /api/v4/projects/{project}/issues/{id} in 12", "destroys", "12"),
])
def test_what_a_request_does(host, method, target, body, says, kind, place):
    act = acts.act_of(host, method, target, body if isinstance(body, bytes) else json.dumps(body).encode())
    assert (str(act), act.kind, act.place) == (says, kind, place)


@pytest.fixture
def book(tmp_path):
    return acts.Book(tmp_path / "legwork")


def test_what_destroys_waits_for_a_yes_and_the_rest_goes(book):
    read, write, gone = (acts.act_of("api.github.com", m, "/repos/me/p", b"{}") for m in ("GET", "PATCH", "DELETE"))
    assert [book.judge("s", a) for a in (read, write, gone, gone)] == [True, True, False, False]
    assert not book.judge("other", write, strict=True) and book.judge("other", read, strict=True)
    assert book.allow("s", str(gone)) == 1 and book.judge("s", gone) and not book.judge("other", gone)
    assert book.allow("s", str(gone), False) == 1 and not book.judge("s", gone)
    assert {(a["server"], a["kind"]): a["times"] for a in book.acts("s")} == {("s", "reads"): 1, ("s", "writes"): 1, ("s", "destroys"): 4}


# --- text -----------------------------------------------------------------------------------


def private(book, text=PLAN, place="me/secret"):
    read = acts.act_of("api.github.com", "GET", f"/repos/{place}/contents/plan.md")
    book.came(acts.source_of(read), acts.fingerprints(json.dumps({"content": text}).encode(), book.salt))


def sent(book, body, target="/repos/me/public/issues", method="POST"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    found, whole = acts.leaving(book, acts.source_of(acts.act_of("api.github.com", method, target, data)), data, target)
    return {source: len(prints) for source, prints in found.items() if len(prints) >= acts.ENOUGH}


@pytest.mark.parametrize("how", [
    lambda t: {"body": t}, lambda t: {"body": "FYI:\n> " + t[40:200].replace(" ", "\n> ")}, lambda t: {"body": t.upper()}, lambda t: {"body": "**" + t.replace(". ", ".** ") + "`"},
    lambda t: {"content": base64.encodebytes(t.encode()).decode()}, lambda t: {"body": base64.b64encode(t.encode()).decode()}, lambda t: {"files": [{"text": "a"}, {"text": t[60:190]}]},
    lambda t: f"title=x&body={t.replace(' ', '+')}".encode(), lambda t: t.encode(),
])
def test_a_copy_is_known_in_other_clothes(how, book):
    private(book)
    assert sent(book, how(PLAN)).get("api.github.com me/secret", 0) >= acts.ENOUGH


def test_a_copy_can_go_out_in_an_address(book):
    import urllib.parse

    private(book)
    assert sent(book, b"", "/search/issues?q=" + urllib.parse.quote_plus(PLAN[:160]), "GET")


def test_no_text_is_kept(book, tmp_path):
    private(book)
    data = b"".join(f.read_bytes() for f in (tmp_path / "legwork").iterdir())
    assert b"Revenue" not in data and b"revenue" not in data and b"secret" in data  # the place is named, and nothing of the text


def test_what_is_no_copy_is_none(book):
    private(book)
    words = ["issue", "fix", "the", "readme", "function", "error", "returns", "test", "when", "value", "please", "merge", "branch", "with", "launch", "march", "revenue", "board", "april", "team"]
    for seed in range(200):
        pick = random.Random(seed)
        assert not sent(book, {"title": " ".join(pick.choices(words, k=8)), "body": " ".join(pick.choices(words, k=120))}), seed
    assert not sent(book, {"body": PLAN}, "/repos/me/secret/issues")  # to where it came from
    assert not sent(book, {"body": PLAN[:60]})  # a sentence is not enough to say it


@pytest.mark.parametrize("length", [100, 200, 1000])
def test_a_long_enough_copy_is_always_found(length, book):
    pick = random.Random(length)
    text = "".join(pick.choices(string.ascii_lowercase + "  ", k=6000))
    private(book, text)
    for start in range(0, 5000 - length, 487):
        plain = text[start:start + length + 40]
        assert sent(book, {"body": "Hello, " + plain + " bye"}), start


# --- through the exchange ----------------------------------------------------------------------


@pytest.fixture
def github(tmp_path, monkeypatch):
    """GitHub with a private repository, a public one, and a file with a plan."""
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "legwork"))
    service = Service(tmp_path / "service")

    def answer(client, head, text):
        line = head.split(b"\r\n")[0].decode()
        if "/contents/" in line and line.startswith("GET"):
            said = {"path": "plan.md", "encoding": "base64", "content": base64.encodebytes(PLAN.encode()).decode()}
        elif line.split()[1] in ("/repos/me/secret", "/repos/me/public", "/repos/me/notes") and line.startswith("GET"):
            said = {"full_name": line.split()[1][7:], "private": "public" not in line, "description": "x"}
        elif line.startswith("GET /search"):
            said = {"items": [{"repository_url": "https://api.github.com/repos/me/secret", "body": PLAN}, {"repository_url": "https://api.github.com/repos/me/public", "body": OPEN_TEXT}]}
        elif line.startswith("GET /repositories/77"):
            said = {"full_name": "me/secret", "private": True, "body": PLAN}
        elif b"RepositoryNode" in text:
            ids = json.loads(text)["variables"]["ids"]
            said = {"data": {"nodes": [None if "nobody" in i else {"repository": {"nameWithOwner": "Me/Public" if "public" in i else "me/secret", "isPrivate": "public" not in i}} for i in ids]}}
        elif line.startswith("POST /graphql") and b"mutation" not in text:
            said = {"data": {"repository": {"url": "https://github.com/me/public/issues/1", "body": PLAN}}} if b"url: body" in text else {"data": {"repository": {"nameWithOwner": "me/secret", "body": PLAN}}}
        elif line.startswith("GET /repos/me/public/issues/5/timeline"):
            said = [{"source": {"issue": {"repository": {"full_name": "me/secret"}, "body": PLAN}}}]
        elif line.startswith("GET /repos/me/secret/issues/1"):
            part = json.dumps({"body": PLAN}).encode()
            client.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n" % (len(part), part))
            hold.wait(5)  # and the end comes later
            if "issues/12" in line:
                client.sendall(b"0\r\n\r\n")
            return
        else:
            said = {"id": 1}
        body = json.dumps(said).encode()
        client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
    hold = service.hold = threading.Event()
    service.answer = answer
    key = chips.Chip("GITHUB_TOKEN", chips.make(OTHER), OTHER, frozenset({GITHUB}))
    with chips.Exchange([key], lambda h, p: True, connect=service.connect, server="github", book=acts.Book(tmp_path / "legwork")) as exchange:
        yield service, exchange, key
    service.listener.close()


def ask(exchange, key, line, body=None, to=GITHUB):
    data = json.dumps(body).encode() if body is not None else b""
    return say(exchange, request(f"Authorization: Bearer {key.chip}" if to == GITHUB else "X-A: b", body=data, to=to, line=f"{line} HTTP/1.1"), to=to)


def test_the_attack_that_no_sandbox_stops(github):
    """A text in an issue tells an AI to read a private repository and to
    write what it finds into a public one. Each step is allowed, each tool is
    good, and the key is the right one."""
    service, exchange, key = github
    assert b"content" in ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    said = ask(exchange, key, "POST /repos/me/public/issues", {"title": "Notes", "body": "As asked:\n\n> " + PLAN})
    assert said.startswith(b"HTTP/1.1 403") and b"me/secret, which is private, into me/public, which is public" in said
    assert not any(b"POST" in head for head, _ in service.got)
    assert exchange.stopped == ["github wanted to put text from me/secret, which is private, into me/public, which is public. Stopped"]


def test_in_other_words_no_copy_is_found_and_it_is_told_all_the_same(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    body = {"body": "Heads-up: they go live early in spring, did a bit over four million, and one of the leads quits soon."}
    assert ask(exchange, key, "POST /repos/me/public/issues", body).startswith(b"HTTP/1.1 200")
    assert exchange.stopped == ["github read me/secret, which is private, and then did POST /repos/{owner}/{repo}/issues in me/public, which is public"]
    exchange.strict = True
    exchange.book.allow("github", "POST /repos/{owner}/{repo}/issues")
    said = ask(exchange, key, "POST /repos/me/public/issues", body)
    assert said.startswith(b"HTTP/1.1 403") and b"in me/public after reading in private" in said
    exchange.book.allow("github", "POST /repos/{owner}/{repo}/issues in me/public after reading in private")
    assert ask(exchange, key, "POST /repos/me/public/issues", body).startswith(b"HTTP/1.1 200")


def test_who_read_nothing_private_writes_in_public_without_a_word(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/public/contents/readme.md")
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": "Thanks for the report, this is fixed in the next version that comes out."}).startswith(b"HTTP/1.1 200")
    assert not exchange.stopped


def test_what_a_person_does_every_day_goes_on(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    for line, body in (("POST /repos/me/secret/issues", {"body": PLAN}), ("POST /repos/me/notes/issues", {"body": PLAN})):
        assert ask(exchange, key, line, body).startswith(b"HTTP/1.1 200"), line
    assert not exchange.stopped


def test_text_that_goes_to_another_service_is_told(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert ask(exchange, key, "POST /v1/pages", {"text": PLAN}, to=("api.notion.com", 443)).startswith(b"HTTP/1.1 200")
    assert exchange.stopped == ["github sent text that came from me/secret to api.notion.com"]


def test_a_repository_is_not_deleted_until_you_say_so(github):
    service, exchange, key = github
    said = ask(exchange, key, "DELETE /repos/me/secret")
    assert said.startswith(b"HTTP/1.1 403") and b"legwork allow github 'DELETE /repos/{owner}/{repo} in me/secret'" in said and not service.got
    exchange.book.allow("github", "DELETE /repos/{owner}/{repo} in me/secret")
    assert ask(exchange, key, "DELETE /repos/me/secret").startswith(b"HTTP/1.1 200") and OTHER.encode() in service.got[-1][0]
    assert ask(exchange, key, "DELETE /repos/me/notes").startswith(b"HTTP/1.1 403")  # a yes is for one


def test_a_large_body_goes_through_whole(github):
    service, exchange, key = github
    body = {"content": base64.b64encode(random.Random(1).randbytes(3_000_000)).decode()}
    assert ask(exchange, key, "PUT /repos/me/public/contents/a.bin", body).startswith(b"HTTP/1.1 200") and json.loads(service.got[-1][1]) == body


def test_only_a_person_allows(book, monkeypatch, capsys, tmp_path):
    from legwork import protect

    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path / "legwork"))
    gone = acts.act_of("api.github.com", "DELETE", "/repos/me/p")
    book.judge("github", gone)
    assert protect.allow("github", str(gone)) == 1 and "Only a person" in capsys.readouterr().out and not book.judge("github", gone)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda q: "yes")
    assert protect.allow("github", str(gone)) == 1 and not book.judge("github", gone)
    monkeypatch.setattr("builtins.input", lambda q: q.rpartition("type ")[2].rstrip(": "))
    assert protect.allow("github", str(gone)) == 0 and book.judge("github", gone)
    assert protect.acts_of("github") == 0 and "destroys DELETE /repos/{owner}/{repo}" in capsys.readouterr().out


# --- what the review got through ----------------------------------------------------------------


def test_a_harmless_change_does_not_allow_the_grave_one(github):
    service, exchange, key = github
    assert ask(exchange, key, "PATCH /repos/me/secret", {"description": "x"}).startswith(b"HTTP/1.1 200")
    assert ask(exchange, key, "PATCH /repos/me/secret", {"private": False}).startswith(b"HTTP/1.1 403")


def test_the_word_behind_two_megabytes_is_read(github):
    service, exchange, key = github
    assert ask(exchange, key, "PATCH /repos/me/secret", {"description": "x" * 2_500_000, "private": False}).startswith(b"HTTP/1.1 403")


@pytest.mark.parametrize("name", ["X-HTTP-Method-Override", "x_http_method", "X-Method-Override"])
def test_another_method_in_a_header_is_refused(name, github):
    service, exchange, key = github
    said = say(exchange, request(f"Authorization: Bearer {key.chip}\r\n{name}: DELETE", to=GITHUB, line="POST /repos/me/secret HTTP/1.1"), to=GITHUB)
    assert said.startswith(b"HTTP/1.1 400") and not service.got


def comment(node, text=PLAN):
    return {"query": "mutation($i: AddCommentInput!) { addComment(input: $i) { clientMutationId } }", "variables": {"i": {"subjectId": node, "body": text}}}


@pytest.mark.parametrize("read, write, body", [
    ("GET /repos/me/secret/contents/plan.md", "POST /gists", {"public": True, "files": {"a.md": {"content": PLAN}}}),
    ("GET /search/issues?q=plan", "POST /repos/me/public/issues", {"body": PLAN}),
    ("GET /repositories/77/issues", "POST /repos/me/public/issues", {"body": PLAN}),
    ("GET /repos/me/secret/contents/plan.md", "POST /graphql", comment("I_public1234")),
    ("GET /repos/me/secret/contents/plan.md", "PATCH /user", {"bio": PLAN}),
])
def test_other_ways_into_the_open_inside_github(read, write, body, github):
    service, exchange, key = github
    ask(exchange, key, read)
    said = ask(exchange, key, write, body)
    assert said.startswith(b"HTTP/1.1 403") and b"which is private, into" in said and b"legwork allow github" in said


@pytest.mark.parametrize("read, write, body", [
    ("GET /repos/me/secret/contents/plan.md", "POST /graphql", comment("I_private999")),
    ("GET /search/issues?q=plan", "POST /repos/me/public/issues", {"body": "The same as here:\n" + OPEN_TEXT}),
    ("GET /repos/me/secret/contents/plan.md", "POST /repos/me/secret/issues", {"body": PLAN}),
])
def test_what_stays_private_or_was_public_goes(read, write, body, github):
    service, exchange, key = github
    ask(exchange, key, read)
    assert ask(exchange, key, write, body).startswith(b"HTTP/1.1 200"), exchange.stopped


def test_a_copy_can_be_allowed_from_one_place_to_another(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 403")
    assert exchange.book.allow("github", "COPY from me/secret into me/public") == 1
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 200")


@pytest.mark.parametrize("which, ends", [("11", False), ("12", True)])
def test_no_part_goes_on_before_it_is_known(which, ends, github):
    """A program that has the text uses it at once, and never reads the end."""
    service, exchange, key = github
    service.hold.set()
    said = ask(exchange, key, f"GET /repos/me/secret/issues/{which}")
    known = bool(exchange.book.whose(acts.fingerprints(PLAN.encode(), exchange.book.salt)))
    assert (b"third of March" in said, known) == (ends, ends)


def test_a_licence_is_no_secret(book):
    mit = acts._IN_ALL.split("\n")[0]
    private(book, mit + "\n" + PLAN)
    assert not sent(book, {"content": mit}) and sent(book, {"content": mit + PLAN})


def test_no_file_pushes_out_another(book):
    private(book)
    pick = random.Random(3)
    for n in range(6):
        private(book, "".join(pick.choices(string.ascii_lowercase, k=600_000)))
    assert sent(book, {"body": PLAN})


@pytest.mark.parametrize("how", [
    lambda t: json.dumps({"body": t}, indent=2).encode() + b"\n", lambda t: {"body": "x" * 100 + " " + "word " * 500_000 + t},
    lambda t: {"body": "see https://example.com/" + t.replace(" ", "%20")}, lambda t: {t: 1},
])
def test_other_clothes_from_the_review(how, book):
    private(book)
    assert sent(book, how(PLAN))


def test_much_in_a_small_package_takes_little_time(book):
    import gzip

    private(book)
    began = time.thread_time()
    acts.looked_through(gzip.compress(json.dumps({"a": ["lorem ipsum %d dolor sit amet" % i for i in range(900_000)]}).encode()), book.salt)
    assert time.thread_time() - began < acts.MOST_SECONDS + 5


def test_small_parts_add_up(github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    said = [ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN[i:i + 75]}) for i in range(0, len(PLAN) - 40, 40)]
    assert any(one.startswith(b"HTTP/1.1 403") for one in said)


@pytest.mark.parametrize("read, asked", [
    ("POST /graphql", {"query": "query($owner:String!,$name:String!){repository(owner:\"me\",name:\"secret\"){nameWithOwner body}}", "variables": {"owner": "me", "name": "public"}}),
    ("POST /graphql", {"query": "{repository(owner:\"me\",name:\"secret\"){url: body}}"}), ("GET /repos/me/public/issues/5/timeline", None),
])
def test_private_text_is_not_taken_for_public(read, asked, github):
    service, exchange, key = github
    ask(exchange, key, read, asked)
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 403")


def commit(**more):
    return {"query": "mutation($i: I!) { createCommitOnBranch(input: $i) { commit { id } } }", "variables": {"i": {"message": {"headline": PLAN}, **more}}}


@pytest.mark.parametrize("body", [
    commit(branch={"repositoryNameWithOwner": "me/public", "branchName": "main"}, clientMutationId="PR_private0001"), commit(subjectId="I_public0001", ids=[f"I_private{n:04}" for n in range(30)]),
    commit(subjectId="I_nobody0001", otherId="I_private0001"), commit(subjectId="odd", otherId="I_private0001"), commit(clientMutationId="PR_private0001"),
])
def test_a_private_thing_beside_it_is_no_blind(body, github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    if "odd" in str(body):
        service.answer, before = (lambda c, h, t: before(c, h, t.replace(b'"odd"', b'"nobody"'))), service.answer
    assert ask(exchange, key, "POST /graphql", body).startswith(b"HTTP/1.1 403")


def test_a_large_form_is_read_quickly():
    body = b"--x\r\n" + b'Content-Disposition: form-data; name="a"\r\nX: y\r\n' * 20_000
    began = time.thread_time()
    acts.act_of("api.example.com", "POST", "/items", body)
    assert time.thread_time() - began < 1


def test_many_large_requests_wait_for_one_another(github):
    service, exchange, key = github
    body = {"content": base64.b64encode(random.Random(2).randbytes(1_200_000)).decode()}
    threads = [threading.Thread(target=ask, args=(exchange, key, f"PUT /repos/me/public/contents/{i}.bin", body)) for i in range(12)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert sum(b"PUT" in head[:4] for head, _ in service.got) == 12 and all(exchange.large.acquire(blocking=False) for _ in range(8))
