"""MCP 2026-07-28, which has no `initialize`: the hub answers clients of
either kind, and Legwork's own client talks to servers of either kind.
https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning"""

from __future__ import annotations

import sys

import pytest

from legwork import hub
from legwork.mcp_stdio import MCPClientError, StdioMCPClient

P = "io.modelcontextprotocol/"
MODERN = "2026-07-28"


def ask(h: hub.Hub, method: str, msg_id=1, version=MODERN, **params):
    return h.handle({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": {
        **params, "_meta": {P + "protocolVersion": version, P + "clientCapabilities": {}}}})


@pytest.fixture
def sent():
    return []


@pytest.fixture
def h(sent, tmp_path, monkeypatch):
    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path))
    return hub.Hub((), False, write=sent.append)


def test_a_modern_client_needs_no_handshake(h):
    found = ask(h, "server/discover")["result"]
    assert found["supportedVersions"][0] == MODERN and found["capabilities"]["tools"] == {"listChanged": True}
    assert found["resultType"] == "complete" and found["cacheScope"] == "private" and found["instructions"]
    assert found["_meta"][P + "serverInfo"]["name"] == "legwork"
    listed = ask(h, "tools/list")["result"]
    assert "install_tool" in [t["name"] for t in listed["tools"]] and listed["ttlMs"] == 0
    called = ask(h, "tools/call", name="list_installed_tools", arguments={})["result"]
    assert called["resultType"] == "complete" and called["isError"] is False and "ttlMs" not in called


def test_versions_and_methods_it_does_not_have(h):
    error = ask(h, "tools/list", version="2099-01-01")["error"]
    assert error["code"] == -32022 and MODERN in error["data"]["supported"] and error["data"]["requested"] == "2099-01-01"
    assert ask(h, "ping")["error"]["code"] == -32601  # gone from this version
    # A legacy client's own _meta is not a version.
    old = h.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {"progressToken": 1}}})
    assert "resultType" not in old["result"]
    assert h.handle({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})["error"]["code"] == -32601


def test_a_modern_client_hears_only_what_it_asked_for(h, sent):
    ask(h, "tools/list")
    h._notify("notifications/tools/list_changed")
    assert sent == []
    assert ask(h, "subscriptions/listen", msg_id="a", notifications={"toolsListChanged": True, "promptsListChanged": True}) is None
    assert ask(h, "subscriptions/listen", msg_id=7, notifications={}) is None
    h._notify("notifications/tools/list_changed")
    assert [(m["method"], m["params"]["_meta"][P + "subscriptionId"]) for m in sent] == [
        ("notifications/subscriptions/acknowledged", "a"), ("notifications/subscriptions/acknowledged", 7),
        ("notifications/tools/list_changed", "a")]
    assert sent[0]["params"]["notifications"] == {"toolsListChanged": True} and sent[1]["params"]["notifications"] == {}
    h.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "a"}})
    h._notify("notifications/tools/list_changed")
    assert len(sent) == 3


def test_a_client_can_t_pile_up_subscriptions(h, sent):
    h.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "early"}})
    ask(h, "subscriptions/listen", msg_id="early", notifications={"toolsListChanged": True})  # cancelled before it was handled
    for i in range(500):
        ask(h, "subscriptions/listen", msg_id=i, notifications={"toolsListChanged": True})
    assert len(h._listeners) == hub.MAX_LISTENERS and "early" not in h._listeners
    h.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    sent.clear()
    h._notify("notifications/tools/list_changed")
    assert len(sent) == 1


def test_a_client_with_a_handshake_is_served_as_before(h, sent):
    reply = h.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert reply["result"]["protocolVersion"] == "2025-06-18" and "resultType" not in reply["result"]
    h._notify("notifications/tools/list_changed")
    assert sent == [{"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}]


MODERN_ONLY = '''
import json, sys
P = "io.modelcontextprotocol/"
versions = sys.argv[1].split(",")
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    version = ((m.get("params") or {}).get("_meta") or {}).get(P + "protocolVersion")
    say = lambda **k: print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **k}), flush=True)
    if version is None: say(error={"code": -32602, "message": "missing _meta; this server speaks " + sys.argv[1]})
    elif version not in versions: say(error={"code": -32022, "message": "Unsupported protocol version", "data": {"supported": versions}})
    elif m["method"] == "server/discover": say(result={"resultType": "complete", "supportedVersions": versions, "capabilities": {"tools": {}}})
    elif m["method"] == "tools/list": say(result={"resultType": "complete", "tools": [{"name": "t", "inputSchema": {"type": "object"}}], "ttlMs": 0, "cacheScope": "public"})
    elif m["params"]["name"] == "asks": say(result={"resultType": "input_required", "inputRequests": {}})
    else: say(result={"resultType": "complete", "content": [{"type": "text", "text": "hi"}]})
'''


def _client(versions: str) -> StdioMCPClient:
    return StdioMCPClient([sys.executable, "-c", MODERN_ONLY, versions])


def test_a_server_without_a_handshake_is_spoken_to_the_new_way():
    client = _client(MODERN)
    try:
        client.initialize(timeout=10)
        assert [t["name"] for t in client.list_tools(timeout=10)] == ["t"]
        assert client.call_tool("t", {}, timeout=10) == {"content": [{"type": "text", "text": "hi"}]}
        with pytest.raises(MCPClientError, match="more input"):
            client.call_tool("asks", {}, timeout=10)
    finally:
        client.close()


def test_a_server_with_only_other_versions_says_which():
    client = _client("2027-01-01")
    try:
        with pytest.raises(MCPClientError, match="2027-01-01"):
            client.initialize(timeout=10)
    finally:
        client.close()


def test_an_old_server_s_own_refusal_is_the_one_reported():
    refuses = "import json, sys\nfor l in sys.stdin: print(json.dumps({'jsonrpc': '2.0', 'id': json.loads(l)['id'], 'error': {'code': -32000, 'message': 'no license'}}), flush=True)"
    client = StdioMCPClient([sys.executable, "-c", refuses])
    try:
        with pytest.raises(MCPClientError, match="no license"):
            client.initialize(timeout=10)
    finally:
        client.close()


def test_the_hub_speaks_of_the_registry_only_when_it_has_one(tmp_path, monkeypatch):
    """0.8.0 ships with registry servers off. The hub still told every AI to
    search the MCP registry (found 2026-12-26)."""
    import json

    monkeypatch.setenv("LEGWORK_HOME", str(tmp_path))
    said = {}
    for name, url in (("off", "off"), ("on", str(tmp_path))):
        monkeypatch.setenv("LEGWORK_INDEX_URL", url)
        h = hub.Hub((), False, write=lambda m: None)
        said[name] = json.dumps([ask(h, m)["result"] for m in ("server/discover", "tools/list")], ensure_ascii=False)
    assert "registry" in said["on"] and "registry" not in said["off"].lower()
    assert "in the MCP registry" in said["on"]
    # Nothing but those words differs: the same tools with the same parameters.
    assert said["off"].count('"name"') == said["on"].count('"name"') and "find_tools" in said["off"]
