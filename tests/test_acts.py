"""What is done with a key, and where private text goes. GitHub here is a
server of the test's own, and every key and text is made up."""

from __future__ import annotations

import base64
import json
import random
import string

import pytest

from legwork import acts, chips
from tests.test_chips import OTHER, Service, request, say

GITHUB = ("api.github.com", 443)
PLAN = ("The launch is on the third of March. Revenue last quarter was four point two million, and the board does not know yet that Anna is leaving in April. "
        "Until then nobody outside the team may hear about the offer from the other company, which ends on Friday at noon.")


@pytest.mark.parametrize("host, method, target, body, says, kind, place", [
    ("api.github.com", "GET", "/repos/me/secret/contents/src/a.py?ref=x", {}, "GET /repos/{owner}/{repo}/contents/{path}", "reads", "me/secret"),
    ("api.github.com", "GET", "/repos/me/secret", {}, "GET /repos/{owner}/{repo}", "reads", "me/secret"),
    ("api.github.com", "DELETE", "/repos/me/secret", {}, "DELETE /repos/{owner}/{repo}", "destroys", "me/secret"),
    ("api.github.com", "POST", "/repos/me/pub/issues/12/comments", {"body": "x"}, "POST /repos/{owner}/{repo}/issues/{id}/comments", "writes", "me/pub"),
    ("api.github.com", "PATCH", "/repos/me/secret", {"private": False}, "PATCH /repos/{owner}/{repo}", "destroys", "me/secret"),
    ("api.github.com", "PATCH", "/repos/me/secret", {"description": "x"}, "PATCH /repos/{owner}/{repo}", "writes", "me/secret"),
    ("api.github.com", "PATCH", "/repos/me/p/git/refs/heads/main", {"sha": "a", "force": True}, "PATCH /repos/{owner}/{repo}/git/refs/{ref}", "destroys", "me/p"),
    ("api.github.com", "PUT", "/repos/me/p/collaborators/someone", {}, "PUT /repos/{owner}/{repo}/collaborators/{user}", "writes", "me/p/someone"),
    ("api.github.com", "POST", "/graphql", {"query": "{ viewer { login } }"}, "QUERY /graphql", "reads", ""),
    ("api.github.com", "POST", "/graphql", {"query": 'mutation M($x: ID!) { a: deleteRef(input: {refId: $x, y: "}"}) { clientMutationId } addStar(input: {z: {q: 1}}) { id } }'}, "MUTATION addStar, deleteRef", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"query": 'mutation { addComment(input: {body: "mutation { deleteRepository }"}) { id } }'}, "MUTATION addComment", "writes", ""),
    ("api.github.com", "POST", "/graphql", {"query": "mutation { ...F } fragment F on Mutation { deleteRef { id } }"}, "MUTATION something that can't be read", "destroys", ""),
    ("api.github.com", "POST", "/graphql", {"id": "saved-query"}, "MUTATION something that can't be read", "destroys", ""),
    ("api.stripe.com", "POST", "/v1/refunds", {}, "POST /v1/refunds", "destroys", ""),
    ("api.stripe.com", "GET", "/v1/customers/cus_Ab12Cd34Ef", {}, "GET /v1/customers/{id}", "reads", ""),
    ("api.openai.com", "POST", "/v1/chat/completions", {}, "POST /v1/chat/completions", "reads", ""),
    ("slack.com", "POST", "/api/chat.postMessage", {}, "POST /api/chat.postMessage", "writes", ""),
    ("slack.com", "GET", "/api/chat.delete", {}, "GET /api/chat.delete", "writes", ""),
    ("api.linear.app", "GET", "/a/%2e%2e/b", {}, "GET /…/", "destroys", ""),
    ("gitlab.com", "DELETE", "/api/v4/projects/12/issues/3", {}, "DELETE /api/v4/projects/{project}/issues/{id}", "destroys", "12"),
])
def test_what_a_request_does(host, method, target, body, says, kind, place):
    act = acts.act_of(host, method, target, json.dumps(body).encode())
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
    return acts.leaving(book, acts.act_of("api.github.com", method, target, data), data, target)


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
        else:
            said = {"id": 1}
        body = json.dumps(said).encode()
        client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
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
    assert said.startswith(b"HTTP/1.1 403") and b"in public after reading in private" in said
    exchange.book.allow("github", "POST /repos/{owner}/{repo}/issues in public after reading in private")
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
    assert exchange.stopped == ["github sent text that came from api.github.com me/secret to api.notion.com"]


def test_a_repository_is_not_deleted_until_you_say_so(github):
    service, exchange, key = github
    said = ask(exchange, key, "DELETE /repos/me/secret")
    assert said.startswith(b"HTTP/1.1 403") and b"legwork allow github 'DELETE /repos/{owner}/{repo}'" in said and not service.got
    exchange.book.allow("github", "DELETE /repos/{owner}/{repo}")
    assert ask(exchange, key, "DELETE /repos/me/secret").startswith(b"HTTP/1.1 200") and OTHER.encode() in service.got[-1][0]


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
