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
    ("api.github.com", "POST", "/repos/me/p/git/trees", {"tree": [{"path": "workflows/x.yml", "content": "x"}]}, "POST /repos/{owner}/{repo}/git/trees", "writes", "me/p"),  # it runs only where .github is put before it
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


G, PROTECT = "api.github.com", {"required_status_checks": None, "enforce_admins": None}
ON_BRANCH = "mutation($p:String!){createCommitOnBranch(input:{branch:{id:\"x\"},fileChanges:{additions:[{path:$p,contents:\"eA==\"}]}}){commit{id}}}"


@pytest.mark.parametrize("method, target, body", [
    # Not one of these was known as grave before the third review (2027-01-01).
    ("PUT", "/repos/me/p/branches/main/protection", PROTECT), ("PUT", "/repos/me/p/rulesets/5", {"enforcement": "disabled"}), ("PATCH", "/repos/me/s", {"is_template": True}), ("POST", "/repos/me/s/generate", {"owner": "me", "name": "copy"}),
    ("PUT", "/orgs/o/teams/t/repos/me/s", {"permission": "admin"}), ("POST", "/repos/me/p/actions/runners/registration-token", {}), ("PATCH", "/repos/me/p", {"security_and_analysis": {}}), ("PATCH", "/repos/me/s", {"private": None}),
    ("PATCH", "/repos/me/s", {"visibility": "internal"}), ("POST", "/repos/me/p/merge-upstream", {"branch": "main"}), ("POST", "/repos/me/p/branches/x/rename", {"new_name": "main"}), ("POST", "/repos/me/p/pulls/3/reviews", {"event": "APPROVE"}),
    ("PUT", "/repositories/5/pulls/8/merge", {}), ("PUT", "/repos/me/p/pulls/8/merge/", {}), ("PATCH", "/repos/me/p", {"description": "x", "whatever": 1}), ("POST", "/repos/me/p/releases", {"tag_name": "v1"}), ("PUT", "/repos/me/p/actions/secrets/K", {}),
    ("PUT", "/repos/me/p/a-new-address-of-2028", {}), ("POST", "/repos/me/p/issues?x=1", {"title": "a"}), ("POST", "/repos/me/p/%69ssues", {"title": "a"}), ("PATCH", "/gists/ab12", {"files": {"a": None}}),
    ("PATCH", "/repos/me/graphql", {"query": "{a}", "private": False}), ("DELETE", "/repos/me/graphql", {"query": "{a}"}), ("DELETE", "/repos/me/p/git/refs/heads/graphql", {"query": "{a}"}),
    ("PATCH", "/repos/me/s", b'/**/{"private":false}'), ("PATCH", "/repos/me/s", b'//x\n{"private":false}'), ("PATCH", "/repos/me/s", b'\x0c{"private":false}'), ("PATCH", "/repos/me/s", b"\x1f\x8b\x08private"), ("PATCH", "/repos/me/s", b"private=false"),
    ("PATCH", "/user", {"bio": "x"}), ("POST", "/repos/me/p/forks", {"organization": "o"}), ("PUT", "/repos/me/p/contents/netlify.toml", {"message": "m", "content": "eA=="}), ("PUT", "/repos/me/p/contents/a", {"message": "m", "content": "eA==", "author": {}}),
    ("POST", "/graphql", {"query": ON_BRANCH, "variables": {"p": ".github/workflows/x.yml"}}), ("POST", "/graphql", {"query": ON_BRANCH.replace("$p,", '"\\u002egithub/workflows/x.yml",')}),
    ("POST", "/graphql", {"query": "mutation{updateBranchProtectionRule(input:{allowsForcePushes:true}){clientMutationId}}"}), ("POST", "/graphql", {"query": "mutation{aNewOneOf2028(input:{}){id}}"}),
    ("POST", "/graphql", {"query": "mutation($e:E!){addPullRequestReview(input:{event:$e}){id}}", "variables": {"e": "APPROVE"}}), ("POST", "/graphql", {"query": "{a}", "extensions": {}}),
])
def test_on_github_what_is_not_known_waits(method, target, body):
    act = acts.act_of(G, method, target, body if isinstance(body, bytes) else json.dumps(body).encode())
    assert act.kind in acts.GRAVE, act


@pytest.mark.parametrize("method, target, body", [
    ("GET", "/repos/graphql/graphql", b""), ("GET", "/repos/me/p/contents/src/graphql", b""), ("GET", "/repos/me/p/commits/remove-old-code", b""), ("GET", "/repos/me/p/git/trees/delete-users?recursive=1", b""),
    ("PUT", "/repos/me/p/contents/src/graphql", {"message": "m", "content": "eA==", "branch": "x"}), ("PUT", "/repos/me/p/contents/a%20b/%C3%A4.md", {"message": "m", "content": "eA=="}), ("POST", "/repos/me/p/labels", {"name": "close"}),
    ("POST", "/repos/me/p/git/trees", {"base_tree": "a", "tree": [{"path": "actions/index.ts", "content": "x"}, {"path": ".github/ISSUE_TEMPLATE/bug.md", "content": "x"}]}), ("POST", "/repos/me/p/issues", {"title": "t", "body": "b", "labels": ["a"]}),
    ("POST", "/repos/me/p/issues/3/labels", ["a", "b"]), ("PATCH", "/repos/me/p/issues/3", {"state": "closed", "state_reason": "completed"}), ("POST", "/repos/me/p/pulls", {"title": "t", "head": "a", "base": "main", "draft": True}),
    ("POST", "/repos/me/p/pulls/3/reviews", {"event": "COMMENT", "body": "x", "comments": []}), ("POST", "/repos/me/p/issues/3/comments", {"body": "x"}), ("POST", "/repos/me/p/pulls/3/requested_reviewers", {"reviewers": ["a"]}),
    ("POST", "/repos/me/p/issues/comments/7/reactions", {"content": "+1"}), ("PUT", "/user/starred/me/p", b""), ("POST", "/user/repos", {"name": "x", "private": True, "auto_init": True}), ("POST", "/repos/me/p/forks", b""),
    ("POST", "/graphql", {"query": "mutation($i:X!){addPullRequestReviewThread(input:$i){thread{id}}}", "variables": {"i": {"path": "src/a.py", "body": "x"}}, "operationName": None}), ("DELETE", "/repos/me/p/issues/3/sub_issue", {"sub_issue_id": 5}), ("DELETE", "/notifications/threads/5", b""), ("DELETE", "/gists/ab12cd34ef/star", b""),
    ("POST", "/graphql", {"query": "mutation{removeSubIssue(input:{}){issue{id}}}"}), ("POST", "/graphql", {"query": "mutation($i:X!){updateLabel(input:$i){label{id}}}", "variables": {"i": {"name": "x"}}}),
    ("POST", "/repos/me/p/pulls/3/comments", {"body": "x", "path": ".github/workflows/ci.yml", "line": 3}), ("POST", "/graphql", {"query": "mutation($i:X!){addPullRequestReviewThread(input:$i){thread{id}}}", "variables": {"i": {"path": ".github/workflows/ci.yml"}}}),
])
def test_what_an_ai_does_every_day_on_github_goes(method, target, body):
    act = acts.act_of(G, method, target, body if isinstance(body, bytes) else json.dumps(body).encode())
    assert act.kind in (acts.READ, acts.WRITE), act


@pytest.mark.parametrize("host, method, target, body", [
    ("gitlab.com", "PUT", "/api/v4/projects/5", b"a&" * 2100 + b"visibility=public"), ("gitlab.com", "PUT", "/api/v4/projects/5/merge_requests/3/merge", b"{}"),
    ("api.example.com", "POST", "/items", b'--a\r\nContent-Disposition: form-data; name="x"\r\n\r\n1\r\n--b\r\nContent-Disposition: form-data; name="_method"\r\n\r\ndelete\r\n--b--\r\n'),
    ("api.example.com", "POST", "/items", b"x" * 5000 + b'\r\n--b\r\nContent-Disposition: form-data; name="_method"\r\n\r\ndelete\r\n--b--\r\n'), ("api.example.com", "DELETE", "/v1/graphql", b'{"query":"{a}"}'),
])
def test_elsewhere_the_forms_of_the_third_review_wait(host, method, target, body):
    assert acts.act_of(host, method, target, body).kind in acts.GRAVE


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
        elif "security-advisories" in line:
            said = {"html_url": "https://github.com/me/public/security/advisories/x", "description": PLAN}
        elif line.startswith("GET /repos/me/public/issues/5/timeline"):
            said = [*({"event": "commented", "body": f"{i} " + "a long comment " * 7000} for i in range(30 if "per_page" in line else 0)), {"source": {"issue": {"repository": {"full_name": "me/secret"}, "body": PLAN}}}]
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
    ("GET /repos/me/secret/contents/plan.md", "POST /user/repos", {"name": "x", "private": False, "description": PLAN}), ("GET /repos/me/public/security-advisories/7", "POST /repos/me/public/issues", {"body": PLAN}),
    ("GET /repos/me/secret/contents/plan.md", "POST /repos/me/public/issues", {"body": "".join(f"&#{ord(c)};" for c in PLAN)}), ("GET /repos/me/secret/contents/plan.md", "POST /repos/me/public/issues", {"body": "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in PLAN)}),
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
    ("POST /graphql", {"query": "{repository(owner:\"me\",name:\"secret\"){url: body}}"}), ("GET /repos/me/public/issues/5/timeline", None), ("GET /repos/me/public/issues/5/timeline?per_page=100", None),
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


ISSUE = '{repository(owner:"me",name:"public"){nameWithOwner issue(number:5){%s}}}'


def test_what_is_nested_in_a_public_one_can_be_private(github):
    service, exchange, key = github
    before = service.answer

    def answer(client, head, text):
        if b"timelineItems" not in text and b"comments" not in text:
            return before(client, head, text)
        inner = {"timelineItems": {"nodes": [{"source": {"body": PLAN}}]}} if b"timelineItems" in text else {"comments": {"nodes": [{"body": OPEN_TEXT}]}}
        body = json.dumps({"data": {"repository": {"nameWithOwner": "me/public", "issue": inner}}}).encode()
        client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
    service.answer = answer
    ask(exchange, key, "POST /graphql", {"query": ISSUE % "timelineItems(first:9){nodes{... on CrossReferencedEvent{source{... on Issue{body}}}}}"})
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 403")
    # And what surely stands in the public one is no secret there.
    ask(exchange, key, "POST /graphql", {"query": "query($n:Int!){" + ISSUE[1:] % "comments(first:9){nodes{body author{login}}}", "variables": {"n": 1}})
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": "> " + OPEN_TEXT}).startswith(b"HTTP/1.1 200"), exchange.stopped


@pytest.mark.parametrize("query, variables, place", [
    ("query($o:String!$n:String!){repository(owner:$o,name:$n){issues(first:5){nodes{title body author{login}}pageInfo{endCursor}}}}", {"o": "Me", "n": "P"}, "me/p"), ('{repository(owner:"me",name:"p"){url}}', None, "me/p"),
    ('{repository(owner:"me",name:"p"){issue(number:1){body:title}}}', None, ""), ('{repository(owner:"me",name:"p"){url} viewer{login}}', None, ""), ('{a:repository(owner:"me",name:"p"){url}}', None, ""),
    ('{repository(owner:"me",name:"p"){...F}} fragment F on Repository{url}', None, ""), ("query($o:String=\"me\"){repository(owner:$o,name:\"p\"){url}}", {}, ""), ('{repository(owner:"me",name:"p"){parent{description}}}', None, ""),
    ('{repository(owner:"me",name:"p"){issue(number:1){author{... on User{bio}}}}}', None, ""), ('{repository(owner:"me",name:"p"){issue(number:1){assignees(first:5){nodes{issues(first:50){nodes{title body}}}}}}}', None, ""),
    ('{repository(owner:"me",name:"p"){owner{... on User{pullRequests(first:9){nodes{body}}}}}}', None, ""), ('{repository(owner:"me",name:"p"){issue(number:1){reactionGroups{users{nodes{login}}} body}}}', None, "me/p"),
])
def test_a_question_says_where_the_answer_is_from_or_nothing(query, variables, place):
    act = acts.act_of(G, "POST", "/graphql", json.dumps({"query": query, "variables": variables}).encode())
    assert (act.kind, act.place) == (acts.READ, place)


def change(query, **variables):
    return {"query": query, "variables": {"b": PLAN, "otherId": "I_private0001", **variables}}


@pytest.mark.parametrize("body", [
    change('mutation($s:ID!="I_public0001",$b:String!){addComment(input:{subjectId:$s,body:$b}){clientMutationId}}'), change('mutation($b:String!){addComment(input:{ids:["I_public0001"],body:$b}){clientMutationId}}'),
    change('mutation($r:String!,$b:String!){createCommitOnBranch(input:{branch:{repositoryNameWithOwner:$r,branchName:"main"},message:{headline:$b}}){clientMutationId}}', r="me/public"),
    change('mutation($r:String!="me/public",$b:String!){createCommitOnBranch(input:{branch:{repositoryNameWithOwner:$r,branchName:"main"},message:{headline:$b}}){clientMutationId}}'),
    change("mutation($s:[ID!]!,$b:String!){addComment(input:{to:$s,body:$b}){clientMutationId}}", s=["odd-public-number"]), change('mutation($b:String!){addComment(input:{subjectId:"I_\\u0070ublic0001",body:$b}){clientMutationId}}'),
])
def test_no_unused_name_beside_it_is_a_blind(body, github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert ask(exchange, key, "POST /graphql", body).startswith(b"HTTP/1.1 403")


def test_many_public_texts_do_not_hide_the_private_one(github):
    service, exchange, key = github
    pick = random.Random(4)
    public = ["".join(pick.choices(string.ascii_lowercase + "  ", k=1500)) for _ in range(40)]
    for i, text in enumerate(public):
        exchange.book.came(f"api.github.com o/pub{i}", acts.fingerprints(text.encode(), exchange.book.salt))
    exchange.is_public = lambda place: place != "me/secret"
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN + "\n\n" + "\n\n".join(public[:12])}).startswith(b"HTTP/1.1 403")


@pytest.mark.parametrize("body", [
    {"body": " ".join("w" * 24 + str(i) for i in range(50)) + " see " + base64.b64encode(PLAN.encode()).decode()}, {"body": " ".join("https://x.io/" + PLAN[i:i + 55].replace(" ", "+") for i in range(0, len(PLAN), 55))},
])
def test_two_more_clothes(body, github):
    service, exchange, key = github
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert ask(exchange, key, "POST /repos/me/public/issues", body).startswith(b"HTTP/1.1 403")


def test_a_name_that_stands_twice_has_two_values(book):
    private(book)
    assert sent(book, b'{"body":%s,"body":"hello"}' % json.dumps(PLAN).encode())


def test_a_long_name_in_a_question_is_read_quickly():
    body = json.dumps({"query": "mutation{" + "a" * 200_000 + "{id}}"}).encode()
    began = time.thread_time()
    acts.nodes(body), acts.act_of(G, "POST", "/graphql", body)
    assert time.thread_time() - began < 1


def test_a_file_that_comes_without_the_key_is_private_all_the_same(github):
    """GitHub gives an address with a pass in it, on another host."""
    service, exchange, key = github
    before = service.answer
    service.answer = lambda c, h, t: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(PLAN), PLAN.encode())) if b"raw.github" in h else before(c, h, t)
    assert PLAN.encode()[:20] in ask(exchange, key, "GET /me/secret/main/plan.md?token=x", to=("raw.githubusercontent.com", 443))
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 403")


def test_a_long_download_is_not_held_back(github):
    """The fifth review: 384 of 400 MB waited in memory for the end."""
    given: list[int] = []
    handler = chips._Handler.__new__(chips._Handler)
    handler._came = lambda *a: None

    def pieces():
        for i in range(200):
            given.append(i)
            yield b"x" * 200_000
    behind = [given[-1] - n for n, _ in enumerate(handler._kept_first(None, 200, pieces()))]
    assert len(behind) == 200 and max(behind) <= 11 and behind[-1] == 0


def test_when_github_does_not_say_who_can_read_it_it_waits(github):
    service, exchange, key = github
    exchange.book.came("api.notion.com", acts.fingerprints(PLAN.encode(), exchange.book.salt))
    exchange.is_public = lambda place: None
    assert ask(exchange, key, "POST /repos/me/public/issues", {"body": PLAN}).startswith(b"HTTP/1.1 403")


def test_more_than_can_be_looked_through_waits(github, monkeypatch):
    service, exchange, key = github
    monkeypatch.setattr(acts, "MOST_LETTERS", 5000)
    body = {"body": " ".join(f"word{i}" for i in range(50_000))}
    assert ask(exchange, key, "POST /repos/me/public/issues", body).startswith(b"HTTP/1.1 200")  # nothing private was read
    ask(exchange, key, "GET /repos/me/secret/contents/plan.md")
    assert b"more than can be looked through" in ask(exchange, key, "POST /repos/me/public/issues", body)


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
