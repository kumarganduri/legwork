"""What is known of GitHub: which changes are everyday ones.

acts.py knows many forms by which something is destroyed or opened. Three
reviews each found others that it didn't know, and there will always be more:
GitHub has about a thousand addresses. So here it is the other way round. A
change goes when it is one of those below, at exactly such an address, with
no field that isn't named. All else waits for the user, also what is
harmless: that costs one question, and the other mistake costs a repository.
"""

from __future__ import annotations

import json
import re
import urllib.parse

HOST = "api.github.com"
UNREAD = "with a text that can't be read"

_REPO = r"/repos/[\w.-]+/[\w.-]+"
_N, _ONE = r"\d+", r"[^/]+"
_ISSUE = "title body state state_reason milestone labels assignee assignees type"
_FILE = "message content sha branch"
_NEW_REPO = ("name description homepage private visibility has_issues has_projects has_wiki has_discussions auto_init gitignore_template license_template delete_branch_on_merge "
             "allow_squash_merge allow_merge_commit allow_rebase_merge allow_auto_merge")
_A_REACTION = rf"(?:issues|pulls)/(?:comments/)?{_N}/reactions|comments/{_N}/reactions"

# (method, the rest of the address, the fields that may be in it)
_IN_A_REPOSITORY = [
    ("POST", r"issues", _ISSUE),
    ("PATCH", rf"issues/{_N}", _ISSUE),
    ("POST", rf"(?:issues|pulls)/{_N}/comments", "body commit_id path side line start_line start_side in_reply_to subject_type position"),
    ("PATCH", rf"(?:issues|pulls)/comments/{_N}|comments/{_N}", "body"),
    ("POST", rf"pulls/{_N}/comments/{_N}/replies|commits/[0-9a-f]+/comments", "body path position line"),
    ("POST|PUT|DELETE", rf"issues/{_N}/labels", "labels"),
    ("DELETE", rf"issues/{_N}/labels/{_ONE}", ""),
    ("POST|DELETE", rf"issues/{_N}/assignees", "assignees"),
    ("PUT|DELETE", rf"issues/{_N}/lock", "lock_reason"),
    ("POST|DELETE", rf"issues/{_N}/sub_issues?", "sub_issue_id replace_parent"),
    ("PATCH", rf"issues/{_N}/sub_issues/priority", "sub_issue_id after_id before_id"),
    ("POST", _A_REACTION, "content"),
    ("DELETE", rf"(?:{_A_REACTION})/{_N}", ""),
    ("POST", r"labels", "name color description"),
    ("PATCH", rf"labels/{_ONE}", "new_name color description"),
    ("POST", r"milestones", "title state description due_on"),
    ("PATCH", rf"milestones/{_N}", "title state description due_on"),
    ("POST", r"pulls", "title head head_repo base body draft maintainer_can_modify issue"),
    ("PATCH", rf"pulls/{_N}", "title body state base maintainer_can_modify"),
    ("POST", rf"pulls/{_N}/reviews", "commit_id body event comments"),
    ("PUT", rf"pulls/{_N}/reviews/{_N}", "body"),
    ("POST", rf"pulls/{_N}/reviews/{_N}/events", "body event"),
    ("POST|DELETE", rf"pulls/{_N}/requested_reviewers", "reviewers team_reviewers"),
    ("PUT", rf"pulls/{_N}/merge", "commit_title commit_message sha merge_method"),  # and what it brings is looked at: undo.brings
    ("PUT", rf"pulls/{_N}/update-branch", "expected_head_sha"),
    ("POST", r"merges", "base head commit_message"),
    ("PUT|DELETE", r"contents/.+", _FILE),
    ("POST", r"git/blobs", "content encoding"),
    ("POST", r"git/trees", "tree base_tree"),
    ("POST", r"git/commits", "message tree parents"),
    ("POST", r"git/refs", "ref sha"),
    ("PATCH|DELETE", r"git/refs/heads/.+", "sha force"),
    ("PUT", r"topics", "names"),
    ("PUT|DELETE", r"subscription", "subscribed ignored"),
    ("POST", r"forks", "name default_branch_only"),
    ("PATCH", r"", "description homepage has_issues has_projects has_wiki has_discussions archived delete_branch_on_merge allow_squash_merge allow_merge_commit allow_rebase_merge allow_update_branch"),
]
_ELSEWHERE = [
    ("POST", r"/user/repos|/orgs/[\w.-]+/repos", _NEW_REPO),
    ("POST", r"/gists", "files description public"),
    ("PATCH", r"/gists/[0-9a-f]+", "files description"),
    ("POST", r"/gists/[0-9a-f]+/comments", "body"),
    ("PATCH", rf"/gists/[0-9a-f]+/comments/{_N}", "body"),
    ("PUT|DELETE", r"/gists/[0-9a-f]+/star", ""),
    ("PUT|DELETE", r"/user/starred/[\w.-]+/[\w.-]+", ""),
    ("PATCH|DELETE", rf"/notifications/threads/{_N}", ""),
    ("PUT|DELETE", rf"/notifications/threads/{_N}/subscription", "ignored"),
]
_DAILY = [(re.compile(method), re.compile(address), frozenset(fields.split()))
          for method, address, fields in [*((m, f"{_REPO}/(?:{a})" if a else _REPO, f) for m, a, f in _IN_A_REPOSITORY), *_ELSEWHERE]]


def once(pairs: list[tuple[str, object]]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("the same name twice")
    return dict(pairs)


def _no_number(text: str) -> object:
    raise ValueError(text)


def read(body: bytes) -> object:
    """JSON that every reader takes for the same. ValueError for any other."""
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=once, parse_constant=_no_number)
    except RecursionError:
        raise ValueError("too deep") from None


def not_daily(method: str, target: str, body: bytes) -> str | None:
    """None for an everyday change. For another, what is unknown in it: "" for
    the address."""
    path, _, query = target.partition("?")
    fields = next((f for m, a, f in _DAILY if m.fullmatch(method) and a.fullmatch(path)), None)
    if fields is None or not is_plain(path):
        return ""
    try:
        given = read(body) if body.strip() else {}
        if query:
            if given or method != "DELETE" or "/contents/" not in path:
                return "with more in its address"
            pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True)
            given = once(pairs)
    except ValueError:
        return UNREAD
    if isinstance(given, list) and fields in ({"labels"}, {"names"}) and all(isinstance(one, str) for one in given):
        return None  # labels can be sent without their name
    if not isinstance(given, dict):
        return UNREAD
    if more := sorted(set(given) - fields):
        return "with " + ", ".join(n if re.fullmatch(r"[A-Za-z_]{1,40}", n) else "a name that can't be read" for n in more[:6]) + (" and more" if len(more) > 6 else "")
    if path.endswith("/git/refs") and not re.fullmatch(r"refs/heads/.+", str(given.get("ref"))):
        return "that makes a tag"  # many projects publish by one
    if path.endswith("/git/refs") and given["ref"] == "refs/heads/gh-pages":
        return "that can publish a site"
    if "event" in fields and given.get("event") not in (None, "COMMENT", "REQUEST_CHANGES"):
        return "that approves it"
    if path.startswith("/gists/") and isinstance(given.get("files"), dict) and not all(isinstance(f, dict) and f.get("filename", "x") for f in given["files"].values()):
        return "that takes a file away"
    if path.endswith("/git/refs") or "/git/refs/" in path:
        if method != "DELETE" and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", str(given.get("sha"))) or given.get("force", False) not in (True, False):
            return UNREAD
    return None


def is_plain(path: str) -> bool:
    """One spelling of an address, or it could be read in two ways."""
    if not re.fullmatch(r"(?:/[A-Za-z0-9._~!$&'()*+,;=:@%-]+)+", path) or re.search(r"%(?![0-9A-Fa-f]{2})|%00|%0[ad]|%5c", path, re.IGNORECASE):
        return False
    if "/contents/" not in path and re.search("%2f", path, re.IGNORECASE):
        return False
    return not any(part in ("", ".", "..") for part in urllib.parse.unquote(path)[1:].split("/"))


# --- GraphQL ------------------------------------------------------------------------------------


DAILY = frozenset("""
addComment updateIssueComment createIssue updateIssue closeIssue reopenIssue pinIssue unpinIssue lockLockable unlockLockable minimizeComment unminimizeComment
addSubIssue removeSubIssue reprioritizeSubIssue addReaction removeReaction addStar removeStar addUpvote removeUpvote updateSubscription
createLabel updateLabel addLabelsToLabelable removeLabelsFromLabelable addAssigneesToAssignable removeAssigneesFromAssignable
createPullRequest updatePullRequest closePullRequest reopenPullRequest convertPullRequestToDraft markPullRequestReadyForReview requestReviews disablePullRequestAutoMerge
addPullRequestReview submitPullRequestReview updatePullRequestReview addPullRequestReviewComment updatePullRequestReviewComment addPullRequestReviewThread addPullRequestReviewThreadReply
resolveReviewThread unresolveReviewThread
createDiscussion updateDiscussion closeDiscussion reopenDiscussion addDiscussionComment updateDiscussionComment markDiscussionCommentAsAnswer unmarkDiscussionCommentAsAnswer
addProjectV2ItemById addProjectV2DraftIssue updateProjectV2DraftIssue updateProjectV2ItemFieldValue clearProjectV2ItemFieldValue updateProjectV2ItemPosition
createCommitOnBranch
""".split())


def written(text: str) -> str:
    """What a string in a GraphQL document stands for."""
    if text.startswith('"""'):
        return text[3:-3].replace('\\"""', '"""').strip()
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError("a text that can't be read") from None


def strings(one: object) -> list[str]:
    found, waiting = [], [one]
    while waiting:
        part = waiting.pop()
        if isinstance(part, dict):
            waiting += [*part, *part.values()]
        elif isinstance(part, list):
            waiting += part
        elif isinstance(part, str):
            found.append(part)
    return found


# Fields by which one never comes from a repository into another. Not those of
# a timeline, of a person or of a search.
_STAYS = frozenset("""
id databaseId fullDatabaseId number title body bodyText bodyHTML state stateReason url resourcePath createdAt updatedAt closedAt mergedAt publishedAt submittedAt closed merged isDraft locked
author login avatarUrl name nameWithOwner owner description color comments totalCount nodes edges node cursor pageInfo hasNextPage hasPreviousPage endCursor startCursor
issue issues issueType pullRequest pullRequests issueOrPullRequest labels milestone assignees dueOn
reviews reviewThreads isResolved isOutdated isCollapsed path line startLine originalLine diffHunk position discussion discussions discussionCategories category slug isAnswerable isAnswered answer
replies isAnswer upvoteCount reactionGroups content users field issueFieldValues value optionId options dataType isPrivate isArchived defaultBranchRef refs target oid object text byteSize isBinary
baseRefName headRefName baseRefOid headRefOid additions deletions changedFiles files changeType mergeable reviewDecision __typename
""".split())

# By a person one comes to everything that person wrote, in any repository.
_PEOPLE = frozenset("author owner assignees users".split())
_OF_A_PERSON = frozenset("id databaseId login name avatarUrl url __typename nodes edges node totalCount pageInfo hasNextPage endCursor".split())


def asked_of(asked: dict, tokens: list[str]) -> str:
    """owner/name, when a question is about one repository and nothing in it
    leads out of that; else "". It is read from the question because most
    answers don't say where they are from."""
    given = asked.get("variables") or {}
    at = 0
    try:
        if tokens[0] == "query":
            at = 1
            if tokens[at] not in "({":
                at += 1
            if tokens[at] == "(":
                at = _over(tokens, at)
        if tokens[at:at + 3] != ["{", "repository", "("]:
            return ""
        end = _over(tokens, at + 2)
        named, i = {}, at + 3
        while i < end - 1:
            name, colon, value = tokens[i:i + 3]
            i += 3
            if colon != ":" or name in named:
                return ""
            if value == "$":
                value, i = given[tokens[i]], i + 1
            elif value[0] == '"':
                value = written(value)
            named[name] = value
        if not {"owner", "name"} <= set(named) <= {"owner", "name", "followRenames"} or tokens[end] != "{" or _over(tokens, end) != len(tokens) - 1 or tokens[-1] != "}":
            return ""
        i, last = end + 1, ""
        inside: list[str] = []  # the fields around this place
        while i < len(tokens) - 2:
            one = tokens[i]
            if one == "(":
                i = _over(tokens, i)
                continue
            if one == "{":
                inside.append(last)
            elif one == "}":
                inside.pop()
            if one == "..." and tokens[i + 1] == "on":
                i += 3
                continue
            if one not in ("{", "}"):
                if one not in (_OF_A_PERSON if _PEOPLE & set(inside) else _STAYS):
                    return ""
                last = one
            i += 1
        place = f"{named['owner']}/{named['name']}".lower()
        return place if re.fullmatch(r"[\w.-]{1,100}/[\w.-]{1,100}", place, re.ASCII) else ""
    except (IndexError, KeyError, TypeError, ValueError):
        return ""


def _over(tokens: list[str], at: int) -> int:
    """From an opening one to behind its end."""
    deep = 0
    while True:
        deep += (tokens[at] in ("(", "[", "{")) - (tokens[at] in (")", "]", "}"))
        at += 1
        if not deep:
            return at


# New ones, such as I_kwDOA1b2, and those from before 2021, which are base64
# of 012:Issue1234567.
_NODE = re.compile(r"[A-Z][A-Za-z0-9]{0,15}_[A-Za-z0-9_-]{4,200}|MD[A-Za-z0-9+/]{8,200}={0,2}")


def named_in(asked: dict, tokens: list[str]) -> tuple[list[str], list[str]]:
    """The things that a change names: by number, and repositories by name.
    One can be there as a blind beside the one it is about, so each place is
    looked at where that can stand: the text itself, its lists, the variables
    and what they are when they aren't given."""
    given = asked.get("variables") or {}
    pairs: list[tuple[str, object]] = list(given.items())
    name = ""  # of what comes next
    else_it_is: dict[str, list[str]] = {}
    for i, one in enumerate(tokens):
        after = tokens[i + 2:i + 3]
        if one == ":":
            if tokens[i - 2:i - 1] == ["$"]:  # a variable is declared: by its type
                name = next((t for t in tokens[i + 1:i + 4] if t != "["), "")
                pairs.append((name, given.get(tokens[i - 1])))
                at = next((j for j in range(i, len(tokens)) if tokens[j] in ("=", "$", ")")), i)
                if tokens[at] == "=":
                    end = _over(tokens, at + 1) if tokens[at + 1] in ("[", "{") else at + 2
                    else_it_is[tokens[i - 1]] = [written(t) for t in tokens[at + 1:end] if t[0] == '"']
            else:
                name = tokens[i - 1]
        elif one[0] == '"':
            pairs.append((name, written(one)))
        elif one == "$" and after != [":"]:
            pairs.append((name, given.get(tokens[i + 1], else_it_is.get(tokens[i + 1]))))
    ids, names = [], []
    while pairs:
        name, value = pairs.pop()
        if name == "clientMutationId":
            continue  # it is only given back
        if isinstance(value, dict):
            pairs += value.items()
        elif isinstance(value, list):
            pairs += [(name, one) for one in value]
        elif isinstance(value, str):
            if name.lower().endswith("namewithowner"):
                names.append(value.lower())
            elif (re.search(r"(?:^i|I)ds?$|^ID$", name) or _NODE.fullmatch(value)) and not re.match(r"(?:U|BOT)_", value):  # a person is no place
                ids.append(value)
    return list(dict.fromkeys(ids)), list(dict.fromkeys(names))
