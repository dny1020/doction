"""Tests for the native MCP endpoint (JSON-RPC 2.0 over POST /api/mcp)."""

from app.meta import extract_links
from tests.helpers import get_token, mcp_call, tool_data


def _rpc(
    client,
    method: str,
    params: dict | None = None,
    *,
    token: str | None = None,
    msg_id: int | None = 1,
):
    msg: dict = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        msg["id"] = msg_id
    if params is not None:
        msg["params"] = params
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/mcp", json=msg, headers=headers)


def test_initialize_unauthenticated(client):
    r = _rpc(
        client,
        "initialize",
        {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test", "version": "0"}},
    )
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"]["name"] == "doction"
    assert "tools" in result["capabilities"]


def test_initialize_teaches_linking(client):
    # An agent must learn wikilink syntax from the server itself, and the syntax it is
    # taught must be the one the parser reads.
    result = _rpc(client, "initialize", {"protocolVersion": "2025-03-26"}).json()["result"]
    assert "[[slug|label]]" in result["instructions"]
    assert extract_links("see [[slug|label]]") == ["slug"]
    tools = {t["name"]: t for t in _rpc(client, "tools/list").json()["result"]["tools"]}
    for name in ("create_page", "update_page", "upsert_page_section"):
        assert "[[slug]]" in tools[name]["description"]


def test_initialize_unknown_protocol_falls_back(client):
    # The specification asks for the latest one the server speaks.
    r = _rpc(client, "initialize", {"protocolVersion": "1999-01-01"})
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"


def test_notification_returns_202(client):
    r = _rpc(client, "notifications/initialized", msg_id=None)
    assert r.status_code == 202
    assert not r.content


def test_ping(client):
    r = _rpc(client, "ping")
    assert r.json()["result"] == {}


def test_tools_list(client):
    r = _rpc(client, "tools/list")
    tools = {t["name"] for t in r.json()["result"]["tools"]}
    assert tools == {
        "get_knowledge_subgraph",
        "get_relation_catalogue",
        "propose_knowledge_relation",
        "list_knowledge_relation_proposals",
        "resolve_knowledge_relation_proposal",
        "update_knowledge_relation",
        "get_knowledge_relation_history",
        "get_reminder_history",
        "create_reminder",
        "list_reminders",
        "update_reminder",
        "get_knowledge_history",
        "get_knowledge_object",
        "get_provenance",
        "verify_knowledge",
        "read_page_sections",
        "set_knowledge_metadata",
        "relate_knowledge",
        "remove_knowledge_relation",
        "add_entity_alias",
        "query_knowledge_context",
        "retry_page_version",
        # The five in the agent contract.
        "search_knowledge",
        "get_rag_context",
        "get_workspace_tree",
        "read_page_raw",
        "upsert_page_section",
        "list_workspaces",
        "list_members",
        "list_pages",
        "get_page",
        "search_pages",
        "create_page",
        "move_page",
        "rename_page",
        "delete_page",
        "list_children",
        "update_page",
        "get_page_history",
        "get_page_diff",
        "restore_page_version",
        "list_trash",
        "restore_page",
        "list_tags",
        "list_recent_changes",
        "suggest_type",
        "extract",
        "list_backlinks",
        "get_linked_knowledge",
        "related_pages",
        "suggest_links",
        "suggest_tags",
        "summarize_page",
        "workspace_insights",
    }
    for tool in r.json()["result"]["tools"]:
        assert tool["inputSchema"]["type"] == "object"


def test_unknown_method(client):
    r = _rpc(client, "resources/list")
    assert r.json()["error"]["code"] == -32601


def test_invalid_request(client):
    r = client.post("/api/mcp", json={"hello": "world"})
    assert r.json()["error"]["code"] == -32600


def test_parse_error(client):
    r = client.post("/api/mcp", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32700


def test_tools_call_requires_auth(client):
    r = _rpc(client, "tools/call", {"name": "list_workspaces", "arguments": {}})
    assert r.status_code == 401


def test_unknown_tool(client):
    token = get_token(client)
    r = _rpc(client, "tools/call", {"name": "drop_tables", "arguments": {}}, token=token)
    assert r.json()["error"]["code"] == -32602


def test_tools_call_logs_the_tool_name(client, caplog):
    # Which tools agents actually call is only measurable if the server says so.
    token = get_token(client)
    with caplog.at_level("INFO", logger="app.mcp"):
        mcp_call(client, token, "list_workspaces")
    assert any("tool=list_workspaces" in r.getMessage() for r in caplog.records)


def test_list_workspaces(client):
    token = get_token(client)
    data = tool_data(mcp_call(client, token, "list_workspaces"))
    assert data[0]["slug"] == "personal"


def test_create_get_roundtrip(client):
    token = get_token(client)
    created = tool_data(
        mcp_call(
            client, token, "create_page", {"title": "Runbook SBC", "content": "# Failover\nkamctl"}
        )
    )
    page = tool_data(mcp_call(client, token, "get_page", {"slug": created["slug"]}))
    assert page["title"] == "Runbook SBC"
    assert "kamctl" in page["content"]


def test_create_without_title_derives_it(client):
    """The title is optional: it is derived from the first line of the text."""
    token = get_token(client)
    data = tool_data(mcp_call(client, token, "create_page", {"content": "orphan"}))
    assert data["title"] == "orphan"


def test_search_pages(client):
    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Kamailio tips", "content": "dispatcher list"})
    data = tool_data(mcp_call(client, token, "search_pages", {"query": "dispatcher"}))
    assert any(r["slug"] == "kamailio-tips" for r in data)


def test_update_page(client):
    token = get_token(client)
    created = tool_data(mcp_call(client, token, "create_page", {"title": "Draft", "content": "v1"}))
    tool_data(mcp_call(client, token, "update_page", {"slug": created["slug"], "content": "v2"}))
    page = tool_data(mcp_call(client, token, "get_page", {"slug": created["slug"]}))
    assert page["content"] == "v2"
    assert page["title"] == "Draft"


def test_restore_page_version_undoes_a_change_and_diff_shows_it(client):
    token = get_token(client)
    slug = tool_data(mcp_call(client, token, "create_page", {"title": "Undo", "content": "uno"}))[
        "slug"
    ]
    tool_data(mcp_call(client, token, "update_page", {"slug": slug, "content": "dos"}))
    history = tool_data(mcp_call(client, token, "get_page_history", {"slug": slug}))
    primero, ultimo = history[-1]["sha"], history[0]["sha"]
    diff = tool_data(mcp_call(client, token, "get_page_diff", {"slug": slug, "sha": ultimo}))
    assert "+dos" in diff["diff"]
    tool_data(mcp_call(client, token, "restore_page_version", {"slug": slug, "sha": primero}))
    page = tool_data(mcp_call(client, token, "get_page", {"slug": slug}))
    assert page["content"].strip() == "uno"


def test_trash_can_be_listed_and_restored(client):
    token = get_token(client)
    slug = tool_data(mcp_call(client, token, "create_page", {"title": "Gone", "content": "x"}))[
        "slug"
    ]
    tool_data(mcp_call(client, token, "delete_page", {"slug": slug}))
    assert slug in [p["slug"] for p in tool_data(mcp_call(client, token, "list_trash", {}))]
    tool_data(mcp_call(client, token, "restore_page", {"slug": slug}))
    assert tool_data(mcp_call(client, token, "list_trash", {})) == []


def test_suggest_type_reads_the_clues_and_shows_them(client):
    token = get_token(client)
    mcp_call(
        client,
        token,
        "create_page",
        {"title": "Incidente 2026-12-03", "content": "## Impacto\nCausa raíz: disco lleno."},
    )
    r = tool_data(mcp_call(client, token, "suggest_type", {"slug": "incidente-2026-12-03"}))
    assert r["mode"] == "rules"
    assert r["type"] == "Incident"
    assert "incidente" in r["candidates"][0]["clues"]


def test_suggest_type_has_no_opinion_when_two_types_are_close(client):
    token = get_token(client)
    contenido = (
        "incidente incidente incidente runbook runbook runbook troubleshooting x3 "
        + "troubleshooting " * 3
    )
    mcp_call(client, token, "create_page", {"title": "Indice", "content": contenido})
    r = tool_data(mcp_call(client, token, "suggest_type", {"slug": "indice"}))
    assert r["type"] is None
    assert {c["type"] for c in r["candidates"]} == {"Incident", "Runbook"}


def test_suggest_type_has_no_opinion_without_clues_and_respects_a_declared_type(client):
    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Notas", "content": "nada relevante"})
    mcp_call(
        client, token, "create_page", {"title": "Ya tipada", "content": "---\ntype: Person\n---\nx"}
    )
    neutra = tool_data(mcp_call(client, token, "suggest_type", {"slug": "notas"}))
    assert neutra["type"] is None and neutra["candidates"] == []
    tipada = tool_data(mcp_call(client, token, "suggest_type", {"slug": "ya-tipada"}))
    assert (tipada["mode"], tipada["type"]) == ("frontmatter", "Person")


def test_stale_pages_flags_a_page_its_neighbours_left_behind(client):
    from app import db

    token = get_token(client)
    contenido = "vive en [[nueva]] y [[otra]]"
    mcp_call(client, token, "create_page", {"title": "Vieja", "content": contenido})
    mcp_call(client, token, "create_page", {"title": "Nueva", "content": "reciente"})
    mcp_call(client, token, "create_page", {"title": "Otra", "content": "tambien"})
    with db.connect() as conn:
        conn.execute(
            "UPDATE pages SET updated_at = '2026-01-01T00:00:00+00:00' WHERE slug = 'vieja'"
        )
    stale = tool_data(mcp_call(client, token, "workspace_insights", {}))["stale"]
    assert [p["slug"] for p in stale if p["slug"] in {"vieja", "nueva"}] == ["vieja"]
    assert stale[0]["days_behind"] >= 30
    assert stale[0]["newer_neighbours"] == 2


def test_stale_pages_needs_two_newer_neighbours(client):
    from app import db

    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Sola", "content": "vive en [[reciente]]"})
    mcp_call(client, token, "create_page", {"title": "Reciente", "content": "x"})
    with db.connect() as conn:
        conn.execute(
            "UPDATE pages SET updated_at = '2026-01-01T00:00:00+00:00' WHERE slug = 'sola'"
        )
    stale = tool_data(mcp_call(client, token, "workspace_insights", {}))["stale"]
    assert "sola" not in {p["slug"] for p in stale}


def test_stale_pages_ignores_a_hub_that_cites_many_pages(client):
    from app import db

    token = get_token(client)
    destinos = [f"p{i}" for i in range(9)]
    for slug in destinos:
        mcp_call(client, token, "create_page", {"title": slug, "content": "antigua"})
    enlaces = " ".join(f"[[{slug}]]" for slug in destinos)
    mcp_call(client, token, "create_page", {"title": "Informe", "content": enlaces})
    with db.connect() as conn:
        conn.execute(
            "UPDATE pages SET updated_at = '2026-01-01T00:00:00+00:00' WHERE slug = ANY(%s)",
            (destinos,),
        )
    stale = tool_data(mcp_call(client, token, "workspace_insights", {}))["stale"]
    assert not {p["slug"] for p in stale} & set(destinos)


def test_list_tags_counts_pages(client):
    token = get_token(client)
    for titulo in ("A", "B"):
        mcp_call(client, token, "create_page", {"title": titulo, "content": "hola #redes"})
    tags = tool_data(mcp_call(client, token, "list_tags", {}))
    assert {"tag": "redes", "pages": 2} in tags


def test_recent_changes_cursor_returns_only_what_is_new(client):
    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Uno", "content": "a"})
    primera = tool_data(mcp_call(client, token, "list_recent_changes", {}))
    assert "uno" in [c["slug"] for c in primera["changes"]]
    mcp_call(client, token, "create_page", {"title": "Dos", "content": "b"})
    nueva = tool_data(mcp_call(client, token, "list_recent_changes", {"since": primera["cursor"]}))
    assert "dos" in [c["slug"] for c in nueva["changes"]]
    # Inclusive cursor: nothing is skipped, the last change may repeat.
    repetida = tool_data(mcp_call(client, token, "list_recent_changes", {"since": nueva["cursor"]}))
    assert "dos" in [c["slug"] for c in repetida["changes"]]


def test_get_page_history(client):
    token = get_token(client)
    created = tool_data(mcp_call(client, token, "create_page", {"title": "Hist", "content": "a"}))
    tool_data(mcp_call(client, token, "update_page", {"slug": created["slug"], "content": "b"}))
    history = tool_data(mcp_call(client, token, "get_page_history", {"slug": created["slug"]}))
    assert len(history) >= 2
    assert {"sha", "timestamp", "message"} <= set(history[0])


def test_page_not_found_is_tool_error(client):
    token = get_token(client)
    result = mcp_call(client, token, "get_page", {"slug": "nope"})
    assert result["isError"] is True


def test_unknown_workspace_is_tool_error(client):
    token = get_token(client)
    result = mcp_call(client, token, "list_pages", {"workspace": "ghost"})
    assert result["isError"] is True


def test_batch_request(client):
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    r = client.post("/api/mcp", json=msgs)
    assert r.status_code == 200
    out = r.json()
    assert isinstance(out, list) and len(out) == 2
    assert {m["id"] for m in out} == {1, 2}
