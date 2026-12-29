"""What MCP promises a client: writes that happen, honest annotations and checked arguments."""

import threading
import time

import pytest

from app import db, git_repo, knowledge, mcp, tool_args
from tests.helpers import get_token, mcp_call, tool_data


def _call(client, token, name, **args):
    return tool_data(mcp_call(client, token, name, args))


def _error(client, token, name, **args):
    result = mcp_call(client, token, name, args)
    assert result.get("isError"), result
    return result["structuredContent"]["error"]


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def _renamed_page(client, token):
    """A page called `omega` that still answers to `alpha`."""
    _call(client, token, "create_page", title="Alpha", content="uno")
    _call(client, token, "rename_page", slug="alpha", new_slug="omega")


# ── Writing through a former slug ────────────────────────────────────────────


def test_update_through_an_alias_saves_and_commits(client):
    token = get_token(client)
    _renamed_page(client, token)
    out = _call(client, token, "update_page", slug="alpha", content="dos")
    assert out["slug"] == "omega"
    page = _call(client, token, "get_page", slug="omega")
    assert (page["content"], page["revision"], page["git_status"]) == ("dos", 2, "synced")


def test_update_through_an_alias_still_checks_the_revision(client):
    token = get_token(client)
    _renamed_page(client, token)
    error = _error(client, token, "update_page", slug="alpha", content="dos", expected_revision=9)
    assert error["code"] == "CONFLICT"
    assert _call(client, token, "get_page", slug="omega")["content"] == "uno"


def test_restore_version_through_an_alias_saves(client):
    token = get_token(client)
    _renamed_page(client, token)
    before_rename = _call(client, token, "get_page_history", slug="omega")[-1]["sha"]
    _call(client, token, "update_page", slug="omega", content="dos")
    after_rename = _call(client, token, "get_page_history", slug="omega")[0]["sha"]

    out = _call(client, token, "restore_page_version", slug="alpha", sha=before_rename)
    assert out["slug"] == "omega"
    assert _call(client, token, "get_page", slug="omega")["content"] == "uno"
    _call(client, token, "restore_page_version", slug="alpha", sha=after_rename)
    assert _call(client, token, "get_page", slug="omega")["content"] == "dos"


def test_upsert_section_through_an_alias_saves(client):
    token = get_token(client)
    _renamed_page(client, token)
    out = _call(client, token, "upsert_page_section", slug="alpha", heading="Notas", body="tres")
    assert out["slug"] == "omega"
    assert "tres" in _call(client, token, "get_page", slug="omega")["content"]


def test_rest_writes_through_an_alias_save(client):
    token = get_token(client)
    _renamed_page(client, token)
    sha = _call(client, token, "get_page_history", slug="omega")[-1]["sha"]
    r = client.put("/api/pages/alpha", json={"content": "dos"}, headers=_headers(token))
    assert (r.status_code, r.json()["slug"]) == (200, "omega")
    assert _call(client, token, "get_page", slug="omega")["content"] == "dos"
    r = client.post(f"/api/pages/alpha/restore/{sha}", headers=_headers(token))
    assert (r.status_code, r.json()["slug"]) == (200, "omega")
    assert _call(client, token, "get_page", slug="omega")["content"] == "uno"


def test_a_write_that_saves_nothing_is_an_error(client, monkeypatch):
    """The page can go between the read and the write."""
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    monkeypatch.setattr(db, "update_page", lambda *args, **kwargs: None)
    assert _error(client, token, "update_page", slug="alpha", content="x")["code"] == "NOT_FOUND"
    r = client.put("/api/pages/alpha", json={"content": "x"}, headers=_headers(token))
    assert r.status_code == 404


def _token_for(client, token, page):
    grants = [
        {"workspace": "personal", "actions": ["read"]},
        {
            "workspace": "personal",
            "actions": ["update", "delete", "relate", "verify"],
            "pages": [page],
        },
    ]
    r = client.post(
        "/api/tokens", json={"name": "t", "policy": {"grants": grants}}, headers=_headers(token)
    )
    return r.json()["token"]


def test_a_grant_on_a_former_slug_cannot_write_the_page(client):
    token = get_token(client)
    _renamed_page(client, token)
    _call(client, token, "create_page", title="Dos", content="x")
    relation = {"target": "dos", "kind": "related_to", "evidence": "e"}
    made = _call(client, token, "relate_knowledge", slug="omega", **relation)["relations"][0]
    sha = _call(client, token, "get_page_history", slug="omega")[0]["sha"]
    calls = {
        "add_entity_alias": {"alias": "otra"},
        "delete_page": {},
        "move_page": {"parent_slug": "dos"},
        "propose_knowledge_relation": relation,
        "relate_knowledge": relation,
        "remove_knowledge_relation": {"relation_id": made["id"]},
        "rename_page": {"new_slug": "zeta"},
        "restore_page_version": {"sha": sha},
        "retry_page_version": {},
        "set_knowledge_metadata": {"properties": {"source": "s"}},
        "update_knowledge_relation": {
            **relation,
            "relation_id": made["id"],
            "expected_revision": made["revision"],
        },
        "update_page": {"content": "dos"},
        "upsert_page_section": {"heading": "H", "body": "dos"},
        "verify_knowledge": {"expected_revision": 1},
    }
    # The rest do not write to a live page named by `slug`.
    others = {"create_page", "restore_page", "resolve_knowledge_relation_proposal"}
    assert calls.keys() == knowledge.WRITE_TOOLS.keys() - others

    before = _stored()
    former = _token_for(client, token, "alpha")
    current = _token_for(client, token, "omega")
    for name, args in calls.items():
        for limited in (former, current):
            assert _error(client, limited, name, slug="alpha", **args)["code"] == "FORBIDDEN", name
    r = client.put("/api/pages/alpha", json={"content": "dos"}, headers=_headers(former))
    assert r.status_code == 403
    r = client.post(
        "/api/knowledge/set_knowledge_metadata",
        json={"slug": "alpha", "properties": {"source": "s"}},
        headers=_headers(former),
    )
    assert r.status_code == 403
    after = _stored()
    assert {t for t in before if before[t] != after[t]} == {"api_tokens"}
    # The current name does work with its own grant.
    _call(client, current, "update_page", slug="omega", content="dos")


# ── Reading through a former slug ────────────────────────────────────────────


def _linked_page(client, token):
    """`omega`, formerly `alpha`, linked from `cita`, edited after the rename."""
    _call(client, token, "create_page", title="Alpha", content="uno, como Destino #redes")
    _call(client, token, "create_page", title="Destino", content="x #redes")
    _call(client, token, "create_page", title="Cita", content="ver [[alpha]]")
    _call(client, token, "rename_page", slug="alpha", new_slug="omega")
    claim = {"slug": "omega", "target": "destino", "kind": "depends_on", "evidence": "e"}
    _call(client, token, "propose_knowledge_relation", **claim)
    _call(client, token, "update_page", slug="omega", content="dos, como Destino #redes")


def test_reads_through_an_alias_answer_like_the_current_slug(client):
    token = get_token(client)
    _linked_page(client, token)
    history = _call(client, token, "get_page_history", slug="omega")
    assert [h["message"] for h in history] == [
        "Save: Alpha",
        "Rename: alpha -> omega",
        "Save: Alpha",
    ]
    calls = [
        ("get_page_history", {}),
        ("list_backlinks", {}),
        ("list_knowledge_relation_proposals", {}),
        ("suggest_links", {}),
        *(("get_page_diff", {"sha": h["sha"]}) for h in history),
    ]
    for name, args in calls:
        current = _call(client, token, name, slug="omega", **args)
        assert _call(client, token, name, slug="alpha", **args) == current, name
    backlinks = _call(client, token, "list_backlinks", slug="alpha")
    assert [b["slug"] for b in backlinks] == ["cita"]
    proposals = _call(client, token, "list_knowledge_relation_proposals", slug="alpha")
    assert len(proposals["proposals"]) == 1
    suggested = _call(client, token, "suggest_links", slug="alpha")["suggestions"]
    assert [p["slug"] for p in suggested] == ["destino"]

    shas = [h["sha"] for h in history]
    paths = ["view", "history", "suggest-links"]
    paths += [f"history/{sha}{end}" for sha in shas for end in ("", "/diff")]
    for path in paths:
        current = client.get(f"/api/pages/omega/{path}", headers=_headers(token))
        former = client.get(f"/api/pages/alpha/{path}", headers=_headers(token))
        assert (current.status_code, former.json()) == (200, current.json()), path


def test_a_change_from_before_the_rename_has_its_diff(client):
    token = get_token(client)
    _linked_page(client, token)
    sha = _call(client, token, "get_page_history", slug="omega")[-1]["sha"]
    assert "+uno, como" in _call(client, token, "get_page_diff", slug="omega", sha=sha)["diff"]


def _purged_page(client, token, title, content):
    slug = _call(client, token, "create_page", title=title, content=content)["slug"]
    sha = _call(client, token, "get_page_history", slug=slug)[0]["sha"]
    _call(client, token, "delete_page", slug=slug)
    assert client.post(f"/api/trash/{slug}/purge", headers=_headers(token)).status_code == 204
    return sha


def test_an_alias_never_shows_the_text_of_another_page(client):
    token = get_token(client)
    sha = _purged_page(client, token, "Secreto", "de otra página")
    _call(client, token, "create_page", title="Mía", content="mía")
    _call(client, token, "add_entity_alias", slug="mia", alias="secreto")
    for slug in ("mia", "secreto"):
        assert _call(client, token, "get_page_diff", slug=slug, sha=sha)["diff"] == ""
        r = client.get(f"/api/pages/{slug}/history/{sha}", headers=_headers(token))
        assert r.status_code == 404


def test_a_grant_on_a_former_slug_cannot_read_the_page(client):
    token = get_token(client)
    _renamed_page(client, token)
    sha = _call(client, token, "get_page_history", slug="omega")[0]["sha"]

    def limited(page):
        grants = [{"workspace": "personal", "actions": ["read"], "pages": [page]}]
        body = {"name": "t", "policy": {"grants": grants}}
        return client.post("/api/tokens", json=body, headers=_headers(token)).json()["token"]

    former, current = limited("alpha"), limited("omega")
    reads = {
        "get_page": {},
        "read_page_raw": {},
        "read_page_sections": {},
        "get_page_history": {},
        "get_page_diff": {"sha": sha},
        "get_provenance": {},
    }
    paths = ["", "/raw", "/history", f"/history/{sha}", f"/history/{sha}/diff"]
    for name, args in reads.items():
        for slug in ("alpha", "omega"):
            assert _error(client, former, name, slug=slug, **args)["code"] == "FORBIDDEN", name
        _call(client, current, name, slug="omega", **args)
    for path in paths:
        for slug in ("alpha", "omega"):
            r = client.get(f"/api/pages/{slug}{path}", headers=_headers(former))
            assert r.status_code == 403, path
        r = client.get(f"/api/pages/omega{path}", headers=_headers(current))
        assert r.status_code == 200, path
    # Nor the tools that need to read the whole workspace, whatever the slug.
    for name in ("list_backlinks", "suggest_links", "list_knowledge_relation_proposals"):
        for limited_token in (former, current):
            assert _error(client, limited_token, name, slug="alpha")["code"] == "FORBIDDEN"
    r = client.post(
        "/api/knowledge/read_page_sections", json={"slug": "alpha"}, headers=_headers(former)
    )
    assert r.status_code == 403


def test_a_grant_on_a_former_slug_cannot_relate_to_the_page(client):
    token = get_token(client)
    _renamed_page(client, token)
    grants = [
        {"workspace": "personal", "actions": ["create", "relate", "read"], "pages": ["mia"]},
        {"workspace": "personal", "actions": ["read"], "pages": ["alpha"]},
    ]
    body = {"name": "t", "policy": {"grants": grants}}
    limited = client.post("/api/tokens", json=body, headers=_headers(token)).json()["token"]
    page = {"title": "Mia", "slug": "mia", "content": "x"}
    relations = [{"kind": "related_to", "target": "alpha"}]
    error = _error(client, limited, "create_page", **page, relations=relations)
    assert error["code"] == "FORBIDDEN"
    _call(client, limited, "create_page", **page)


# ── Slugs in use ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("taken", ["omega", "alpha", "papelera"])
def test_a_requested_slug_in_use_is_a_conflict(client, taken):
    """In use by a page, by a former slug and by a page in the trash."""
    token = get_token(client)
    _renamed_page(client, token)
    for title in ("Papelera", "Otra"):
        _call(client, token, "create_page", title=title, content="x")
    _call(client, token, "delete_page", slug="papelera")
    before = _stored()

    error = _error(client, token, "create_page", title="X", content="x", slug=taken)
    assert error["code"] == "CONFLICT" and taken in error["message"]
    error = _error(client, token, "rename_page", slug="otra", new_slug=taken)
    assert error["code"] == "CONFLICT"
    page = {"title": "X", "content": "x", "slug": taken}
    assert client.post("/api/pages", json=page, headers=_headers(token)).status_code == 409
    r = client.post("/api/pages/otra/rename", json={"slug": taken}, headers=_headers(token))
    assert r.status_code == 409
    assert _stored() == before


def test_a_slug_numbered_from_the_title_is_reported(client):
    token = get_token(client)
    first = _call(client, token, "create_page", title="Alpha", content="x")
    second = _call(client, token, "create_page", title="Alpha", content="x")
    assert second["slug"] == "alpha-2"
    assert {"code": "slug_taken", "detail": "alpha"} in second["warnings"]
    assert "slug_taken" not in [w["code"] for w in first["warnings"]]


def test_a_page_can_take_back_its_former_slug(client):
    token = get_token(client)
    _renamed_page(client, token)
    assert _call(client, token, "rename_page", slug="omega", new_slug="alpha")["slug"] == "alpha"


# ── Versions from before a rename ────────────────────────────────────────────


def test_a_version_from_before_a_rename_is_restored_by_the_current_slug(client):
    token = get_token(client)
    _renamed_page(client, token)
    sha = _call(client, token, "get_page_history", slug="omega")[-1]["sha"]
    _call(client, token, "update_page", slug="omega", content="dos")
    _call(client, token, "restore_page_version", slug="omega", sha=sha)
    assert _call(client, token, "get_page", slug="omega")["content"] == "uno"


def test_an_alias_never_restores_the_text_of_another_page(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Secreto", content="de otra página")
    sha = _call(client, token, "get_page_history", slug="secreto")[0]["sha"]
    _call(client, token, "delete_page", slug="secreto")
    assert client.post("/api/trash/secreto/purge", headers=_headers(token)).status_code == 204
    _call(client, token, "create_page", title="Mía", content="mía")
    _call(client, token, "add_entity_alias", slug="mia", alias="secreto")
    args = {"slug": "secreto", "sha": sha}
    assert _error(client, token, "restore_page_version", **args)["code"] == "NOT_FOUND"
    r = client.post(f"/api/pages/secreto/restore/{sha}", headers=_headers(token))
    assert r.status_code == 404
    assert _call(client, token, "get_page", slug="mia")["content"] == "mía"


# ── Annotations ──────────────────────────────────────────────────────────────


def test_every_tool_declares_the_four_hints():
    for tool in mcp.TOOLS:
        assert set(tool["annotations"]) == {
            "readOnlyHint",
            "destructiveHint",
            "idempotentHint",
            "openWorldHint",
        }, tool["name"]


def test_every_tool_that_needs_a_write_grant_is_declared_a_write():
    writes = {t["name"] for t in mcp.TOOLS if not t["annotations"]["readOnlyHint"]}
    assert writes == {*knowledge.WRITE_TOOLS, "create_reminder", "update_reminder"}
    # Nothing left over in the tables for a tool that no longer exists.
    assert mcp._READ_TOOLS | mcp._WRITE_TOOLS.keys() == {t["name"] for t in mcp.TOOLS}


def test_tools_that_replace_or_remove_are_destructive():
    destructive = {t["name"] for t in mcp.TOOLS if t["annotations"]["destructiveHint"]}
    assert destructive == {
        "delete_page",
        "move_page",
        "remove_knowledge_relation",
        "resolve_knowledge_relation_proposal",
        "restore_page_version",
        "set_knowledge_metadata",
        "update_knowledge_relation",
        "update_page",
        "update_reminder",
        "upsert_page_section",
        "verify_knowledge",
    }


def _stored() -> dict:
    """Everything in the database, to tell whether a call changed something."""
    with db.connect() as conn:
        tables = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
        return {
            t["table_name"]: sorted(
                str(row) for row in conn.execute(f'SELECT * FROM "{t["table_name"]}"').fetchall()
            )
            for t in tables
        }


def _sample_workspace(client, token):
    for title in ("Uno", "Dos", "Tres"):
        _call(client, token, "create_page", title=title, content=f"# {title}\n\nhola #redes")
    claim = {"slug": "uno", "target": "dos", "evidence": "e"}
    _call(client, token, "relate_knowledge", **claim, kind="related_to")
    _call(client, token, "propose_knowledge_relation", **claim, kind="depends_on")
    _call(client, token, "create_reminder", workspace="personal", title="R", due_date="2030-01-01")
    return {
        "slug": "uno",
        "query": "hola",
        "sha": _call(client, token, "get_page_history", slug="uno")[0]["sha"],
        "workspace": "personal",
        "id": 1,
    }


def test_read_tools_write_nothing(client):
    token = get_token(client)
    values = _sample_workspace(client, token)
    before = _stored()
    for tool in mcp.TOOLS:
        if tool["annotations"]["readOnlyHint"]:
            required = tool["inputSchema"].get("required", [])
            _call(client, token, tool["name"], **{name: values[name] for name in required})
            assert _stored() == before, tool["name"]


def test_repeating_an_idempotent_tool_changes_nothing_more(client, monkeypatch):
    token = get_token(client)
    _sample_workspace(client, token)
    ticks = iter(range(100000))
    # Every write gets its own time, so rewriting the same values does not go unnoticed.
    monkeypatch.setattr(db, "_now", lambda: f"2031-01-01T00:00:00.{next(ticks):06d}+00:00")
    claim = {"slug": "uno", "target": "tres", "evidence": "e"}
    relation = _call(client, token, "get_knowledge_object", slug="uno")["relations"][0]["id"]
    calls = [
        ("add_entity_alias", {"slug": "uno", "alias": "primero"}),
        ("propose_knowledge_relation", {**claim, "kind": "affects"}),
        ("relate_knowledge", {**claim, "kind": "affects"}),
        ("resolve_knowledge_relation_proposal", {"proposal_id": 1, "status": "accepted"}),
        (
            "update_knowledge_relation",
            {
                "slug": "uno",
                "relation_id": relation,
                "target": "dos",
                "kind": "related_to",
                "evidence": "otra",
                "expected_revision": 1,
            },
        ),
        ("remove_knowledge_relation", {"slug": "uno", "relation_id": relation}),
        ("retry_page_version", {"slug": "uno"}),
        (
            "update_reminder",
            {"workspace": "personal", "id": 1, "expected_revision": 1, "title": "Otro"},
        ),
        ("rename_page", {"slug": "tres", "new_slug": "trece"}),
        ("delete_page", {"slug": "trece"}),
        ("restore_page", {"slug": "trece"}),
    ]
    declared = {t["name"] for t in mcp.TOOLS if t["annotations"]["idempotentHint"]}
    assert {name for name, _ in calls} == declared - mcp._READ_TOOLS
    for name, args in calls:
        _call(client, token, name, **args)
        after = _stored()
        mcp_call(client, token, name, args)
        assert _stored() == after, name


# ── Arguments ────────────────────────────────────────────────────────────────


def test_an_unknown_argument_is_refused_before_writing(client):
    token = get_token(client)
    error = _error(client, token, "create_page", title="Alpha", workspce="otro")
    assert error["code"] == "INVALID_ARGUMENT"
    assert "workspce" in error["message"] and "workspace" in error["message"]
    assert "alpha" not in [p["slug"] for p in _call(client, token, "list_pages")]


def test_every_schema_says_unknown_arguments_are_refused():
    assert all(t["inputSchema"]["additionalProperties"] is False for t in mcp.TOOLS)


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("list_pages", {"workspace": {"a": 1}}, "workspace"),
        ("get_knowledge_object", {}, "slug"),
        ("remove_knowledge_relation", {"slug": "a"}, "relation_id"),
        ("search_knowledge", {"query": "a", "limit": "abc"}, "limit"),
        ("search_knowledge", {"query": "a", "limit": -1}, "limit"),
        ("search_knowledge", {"query": "a", "tags": {"x": 1}}, "tags"),
        ("list_recent_changes", {"limit": -1}, "limit"),
        ("resolve_knowledge_relation_proposal", {"proposal_id": 1, "status": "ok"}, "accepted"),
        ("set_knowledge_metadata", {"slug": "a", "properties": {"owner": "x"}}, "owner"),
        ("set_knowledge_metadata", {"slug": "a", "properties": {"type": "X"}}, "Runbook"),
        ("update_reminder", {"workspace": "personal", "expected_revision": 1}, "id"),
    ],
)
def test_a_bad_argument_is_named_not_an_internal_error(client, name, args, expected):
    error = _error(client, get_token(client), name, **args)
    assert error["code"] == "INVALID_ARGUMENT"
    assert expected in error["message"]


def test_values_that_were_accepted_before_the_check_still_are(client):
    """Loose clients quote numbers, send one tag as text and null for an omitted option."""
    token = get_token(client)
    _call(client, token, "create_page", title=2026, content="hola #redes", parent_slug=None)
    for args in (
        {"limit": "5"},
        {"limit": 5.0},
        {"limit": 0},
        {"tags": "redes"},
        {"workspace": None, "limit": None},
        {"tags": "", "limit": ""},
    ):
        hits = _call(client, token, "search_knowledge", query="hola", **args)
        assert "2026" in [h["slug"] for h in hits], args
    assert _call(client, token, "list_recent_changes", limit=9999)["changes"]
    assert _call(client, token, "get_linked_knowledge", slug="2026", depth=9)["depth"] == 3
    # Except the revision: leaving it out would switch off the check.
    args = {"slug": "2026", "content": "dos", "expected_revision": ""}
    assert _error(client, token, "update_page", **args)["code"] == "INVALID_ARGUMENT"
    # A quoted revision used to be reported as a conflict.
    _call(client, token, "update_page", slug="2026", content="dos", expected_revision="1")


def test_restore_version_declares_and_honours_expected_revision(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    sha = _call(client, token, "get_page_history", slug="alpha")[0]["sha"]
    schema = next(t for t in mcp.TOOLS if t["name"] == "restore_page_version")["inputSchema"]
    assert "expected_revision" in schema["properties"]
    args = {"slug": "alpha", "sha": sha, "expected_revision": 7}
    assert _error(client, token, "restore_page_version", **args)["code"] == "CONFLICT"


def test_update_reminder_schema_only_allows_null_where_it_clears(client):
    schema = next(t for t in mcp.TOOLS if t["name"] == "update_reminder")["inputSchema"]
    nullable = {n for n, p in schema["properties"].items() if "anyOf" in p}
    assert nullable == {"due_date", "due_at"}
    assert not [n for n, p in schema["properties"].items() if "default" in p]

    token = get_token(client)
    made = _call(
        client, token, "create_reminder", workspace="personal", title="R", due_date="2030-01-01"
    )
    moved = _call(
        client,
        token,
        "update_reminder",
        workspace="personal",
        id=made["id"],
        expected_revision=1,
        due_date=None,
        due_at="2030-01-02T09:00:00",
    )
    assert moved["due_date"] is None and moved["due_at"]


def test_the_check_covers_every_keyword_the_schemas_use():
    """A keyword it does not know would be published but never enforced."""
    known = {
        *("type", "properties", "required", "additionalProperties", "items", "anyOf", "enum"),
        *("minimum", "maximum", "exclusiveMinimum", "minLength", "maxLength", "maxItems"),
        *("description", "default", "title"),
        "format",  # left to the reminder models, which parse the dates
    }

    def keywords(schema):
        yield from schema
        for child in schema.get("properties", {}).values():
            yield from keywords(child)
        for child in schema.get("anyOf", []):
            yield from keywords(child)
        if "items" in schema:
            yield from keywords(schema["items"])

    for tool in mcp.TOOLS:
        assert set(keywords(tool["inputSchema"])) <= known, tool["name"]


def test_check_reaches_nested_values():
    schema = next(t for t in mcp.TOOLS if t["name"] == "create_page")["inputSchema"]
    for relation, expected in (
        ({"kind": "nope", "target": "a"}, r"relations\[0\].kind must be one of"),
        ({"kind": "affects"}, r"relations\[0\].target"),
        ({"kind": "affects", "target": "a", "x": 1}, "Unknown field"),
    ):
        with pytest.raises(ValueError, match=expected):
            tool_args.check(schema, {"relations": [relation]})


# ── Transport ────────────────────────────────────────────────────────────────


def _rpc(client, method, params=None, **headers):
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/api/mcp", json=message, headers=headers)


@pytest.mark.parametrize("version", mcp.PROTOCOL_VERSIONS)
def test_every_supported_version_is_agreed_and_then_accepted(client, version):
    r = _rpc(client, "initialize", {"protocolVersion": version})
    assert r.json()["result"]["protocolVersion"] == version
    r = _rpc(client, "tools/list", **{"MCP-Protocol-Version": version})
    assert r.status_code == 200 and r.json()["result"]["tools"]


def test_an_unsupported_version_header_is_a_400(client):
    for version in ("1900-01-01", "2026-07-28"):
        r = _rpc(client, "tools/list", **{"MCP-Protocol-Version": version})
        assert r.status_code == 400
        assert "2025-11-25" in r.json()["error"]["message"]
        # The code reserved for modern servers would stop a client falling back.
        assert r.json()["error"]["code"] == -32600


def test_a_missing_version_header_is_accepted(client):
    assert _rpc(client, "tools/list").status_code == 200


def test_initialize_can_offer_a_newer_version_in_the_header(client):
    headers = {"MCP-Protocol-Version": "2026-07-28"}
    r = _rpc(client, "initialize", {"protocolVersion": "2026-07-28"}, **headers)
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"


def test_a_foreign_origin_is_refused(client, monkeypatch):
    monkeypatch.setenv("DOCTION_PUBLIC_URL", "https://wiki.example.com/")
    monkeypatch.setenv("MCP_ALLOWED_ORIGINS", "https://a.example, https://b.example")
    # The last one is DNS rebinding: Host carries the attacker's name too.
    for origin, host in (
        ("https://evil.example", "testserver"),
        ("null", "testserver"),
        ("http://[bad", "testserver"),
        ("http://localhost.evil.example", "testserver"),
        ("http://evil.example", "evil.example"),
    ):
        assert _rpc(client, "ping", Origin=origin, Host=host).status_code == 403, origin
    for origin in (
        "https://wiki.example.com",
        "https://b.example",
        "http://localhost:6274",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
    ):
        assert _rpc(client, "ping", Origin=origin).status_code == 200, origin
    assert _rpc(client, "ping").status_code == 200


def test_params_that_are_not_an_object_are_invalid(client):
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1]}
    r = client.post("/api/mcp", json=message)
    assert (r.status_code, r.json()["error"]["code"]) == (200, -32602)


# ── Cursor of recent changes ─────────────────────────────────────────────────


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_the_cursor_gets_past_a_second_with_more_changes_than_the_limit(client, limit):
    token = get_token(client)
    for title in ("Uno", "Dos", "Tres", "Cuatro", "Cinco"):
        _call(client, token, "create_page", title=title, content="x")
    with db.connect() as conn:
        conn.execute("UPDATE pages SET updated_at = '2020-01-01T00:00:00+00:00'")
    total = len(_call(client, token, "list_pages"))

    seen, cursor = [], ""
    for _ in range(total + 2):
        out = _call(client, token, "list_recent_changes", since=cursor, limit=limit)
        seen += [c["slug"] for c in out["changes"]]
        if len(out["changes"]) < limit:
            break
        cursor = out["cursor"]
    assert len(seen) == len(set(seen)) == total


def test_rest_changes_share_the_cursor(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Uno", content="x")
    with db.connect() as conn:
        conn.execute("UPDATE pages SET updated_at = '2020-01-01T00:00:00+00:00'")
    get = {"url": "/api/changes", "headers": _headers(token)}
    first = client.get(**get, params={"limit": 1}).json()
    second = client.get(**get, params={"limit": 1, "since": first["cursor"]}).json()
    assert first["changes"] != second["changes"]
    # Cursors handed out before this format are plain timestamps, and stay inclusive.
    old = client.get(**get, params={"since": "2020-01-01T00:00:00+00:00"}).json()
    assert len(old["changes"]) >= 2
    assert client.get(**get, params={"since": "2020~x"}).status_code == 400


def test_a_second_still_running_is_never_left_behind(client, monkeypatch):
    """More changes can land in it, so the cursor stays inclusive until it is over."""
    token = get_token(client)
    now = "2031-01-01T00:00:00+00:00"
    monkeypatch.setattr(db, "_now", lambda: now)
    _call(client, token, "create_page", title="Uno", content="x")
    out = _call(client, token, "list_recent_changes", since=now, limit=1)
    assert out["cursor"] == now


# ── Evidence of a repeated relation ──────────────────────────────────────────


def test_new_evidence_for_an_existing_relation_is_not_dropped_silently(client):
    token = get_token(client)
    for title in ("Uno", "Dos"):
        _call(client, token, "create_page", title=title, content="x")
    claim = {"slug": "uno", "target": "dos", "kind": "depends_on"}
    first = _call(client, token, "relate_knowledge", **claim, evidence="A")["relations"][0]

    # Retries, with or without the evidence, still succeed.
    _call(client, token, "relate_knowledge", **claim, evidence="A")
    _call(client, token, "relate_knowledge", **claim)

    for change in ({"evidence": "B"}, {"evidence": "A", "provenance": {"reference": "x.py"}}):
        error = _error(client, token, "relate_knowledge", **claim, **change)
        assert error["code"] == "CONFLICT"
        assert f"relation_id {first['id']}" in error["message"]
    r = client.post(
        "/api/knowledge/relate_knowledge",
        json={**claim, "evidence": "B"},
        headers=_headers(token),
    )
    assert r.status_code == 409

    # The error says how to do it, and that works.
    fixed = _call(
        client,
        token,
        "update_knowledge_relation",
        **claim,
        evidence="B",
        relation_id=first["id"],
        expected_revision=first["revision"],
    )
    assert fixed["relations"][0]["evidence"] == "B"


# ── Concurrency ──────────────────────────────────────────────────────────────


def test_a_slow_tool_does_not_stop_the_server(client, monkeypatch):
    token = get_token(client)
    started, release = threading.Event(), threading.Event()

    def slow(_user_id, _args):
        started.set()
        return {"released": release.wait(10)}

    monkeypatch.setitem(mcp.TOOL_HANDLERS, "list_tags", slow)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(mcp_call(client, token, "list_tags")), daemon=True
    )
    worker.start()
    assert started.wait(5)
    ping = []
    other = threading.Thread(target=lambda: ping.append(_rpc(client, "ping")), daemon=True)
    other.start()
    other.join(5)
    answered_meanwhile = bool(ping)
    release.set()
    worker.join(10)
    other.join(10)
    assert answered_meanwhile
    assert tool_data(results[0]) == {"released": True}


def _edit_just_before_saving(monkeypatch, **changes):
    """Another writer gets in between this call's read and its write."""
    write = db.update_page

    def edited_in_between(user_id, workspace_id, slug, title, content, **kwargs):
        write(user_id, workspace_id, slug, changes.get("title"), changes.get("content"))
        return write(user_id, workspace_id, slug, title, content, **kwargs)

    monkeypatch.setattr(db, "update_page", edited_in_between)


@pytest.mark.parametrize("rest", [False, True])
@pytest.mark.parametrize(
    ("mine", "theirs"), [({"title": "B"}, {"content": "dos"}), ({"content": "dos"}, {"title": "B"})]
)
def test_a_partial_update_keeps_what_someone_else_just_changed(
    client, monkeypatch, mine, theirs, rest
):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    _edit_just_before_saving(monkeypatch, **theirs)
    if rest:
        r = client.put("/api/pages/alpha", json=mine, headers=_headers(token))
        assert (r.status_code, r.json()["title"]) == (200, "B")
    else:
        assert _call(client, token, "update_page", slug="alpha", **mine)["title"] == "B"
    page = _call(client, token, "get_page", slug="alpha")
    assert (page["title"], page["content"], page["git_status"]) == ("B", "dos", "synced")


def test_restoring_a_version_keeps_a_title_changed_meanwhile(client, monkeypatch):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    sha = _call(client, token, "get_page_history", slug="alpha")[0]["sha"]
    _edit_just_before_saving(monkeypatch, title="B")
    _call(client, token, "restore_page_version", slug="alpha", sha=sha)
    assert _call(client, token, "get_page", slug="alpha")["title"] == "B"


@pytest.mark.parametrize("extra", [{}, {"expected_revision": None}])
def test_metadata_never_undoes_a_newer_body(client, monkeypatch, extra):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    _edit_just_before_saving(monkeypatch, content="dos")
    args = {"slug": "alpha", "properties": {"source": "s"}, **extra}
    assert _error(client, token, "set_knowledge_metadata", **args)["code"] == "CONFLICT"
    assert _call(client, token, "get_page", slug="alpha")["content"] == "dos"


def _at_once(calls):
    """Run the calls in parallel, all starting together."""
    start = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(i):
        start.wait()
        results[i] = calls[i]()

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    return results


def test_more_calls_than_connections_all_finish(client):
    """Holding a connection while asking for another blocked the whole server for 30 seconds."""
    token = get_token(client)
    _sample_workspace(client, token)
    args = {"query": "hola", "entity": "uno"}
    results = _at_once([lambda: mcp_call(client, token, "query_knowledge_context", args)] * 24)
    assert all(tool_data(result)["chunks"] for result in results)


def test_only_one_of_many_edits_of_the_same_revision_wins(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    args = {"slug": "alpha", "content": "dos", "expected_revision": 1}
    results = _at_once([lambda: mcp_call(client, token, "update_page", args)] * 12)
    failed = [r["structuredContent"]["error"]["code"] for r in results if r.get("isError")]
    assert failed == ["CONFLICT"] * 11
    assert _call(client, token, "get_page", slug="alpha")["revision"] == 2


def test_crossed_moves_never_close_a_loop(client):
    token = get_token(client)
    for n in range(5):
        for name in ("x", "y"):
            _call(client, token, "create_page", title=f"{name}{n}", content="x")
        pairs = ((f"x{n}", f"y{n}"), (f"y{n}", f"x{n}"))
        moves = [{"slug": slug, "parent_slug": parent} for slug, parent in pairs]
        results = _at_once([lambda a=a: mcp_call(client, token, "move_page", a) for a in moves])
        assert sum(bool(r.get("isError")) for r in results) == 1


def test_an_edit_during_a_rename_is_saved_or_refused(client):
    token = get_token(client)
    for n in range(6):
        _call(client, token, "create_page", title=f"p{n}", content="uno")
        rename = {"slug": f"p{n}", "new_slug": f"q{n}"}
        edit = {"slug": f"p{n}", "content": "dos"}
        _, edited = _at_once(
            [
                lambda a=rename: mcp_call(client, token, "rename_page", a),
                lambda a=edit: mcp_call(client, token, "update_page", a),
            ]
        )
        content = _call(client, token, "get_page", slug=f"q{n}")["content"]
        assert content == ("uno" if edited.get("isError") else "dos")


def test_the_same_slug_requested_at_once_is_given_once(client):
    token = get_token(client)
    args = {"title": "Alpha", "content": "x", "slug": "alpha"}
    results = _at_once([lambda: mcp_call(client, token, "create_page", args)] * 8)
    assert sum(not r.get("isError") for r in results) == 1


def test_concurrent_section_writes_all_survive(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="# Alpha")
    failures = []

    def write(n):
        result = mcp_call(
            client,
            token,
            "upsert_page_section",
            {"slug": "alpha", "heading": f"S{n}", "body": f"cuerpo {n}"},
        )
        if result.get("isError"):
            failures.append(result)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not failures
    page = _call(client, token, "get_page", slug="alpha")
    assert all(f"cuerpo {n}" in page["content"] for n in range(8))
    assert page["git_status"] == "synced"


def test_more_reminders_than_connections_all_finish(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="x")
    args = {
        "workspace": "personal",
        "title": "R",
        "due_date": "2030-01-01",
        "page_slugs": ["alpha"],
    }
    results = _at_once([lambda: mcp_call(client, token, "create_reminder", args)] * 24)
    assert all(tool_data(result)["pages"] for result in results)


# ── Git history when an edit meets a rename ──────────────────────────────────


def _messages(client, token, slug):
    return [h["message"] for h in _call(client, token, "get_page_history", slug=slug)]


def _files():
    return {f.stem for f in (db.data_dir() / "pages" / "personal").glob("*.md")}


def _before_git_step(monkeypatch, wanted, action):
    """Run `action` once, between a write in the database and its Git step."""
    real, pending = git_repo.commit_and_record, [action]

    def wrapped(workspace_id, ws_slug, slug, author, **options):
        if pending and wanted(slug, options):
            pending.pop()()
        return real(workspace_id, ws_slug, slug, author, **options)

    monkeypatch.setattr(git_repo, "commit_and_record", wrapped)


def test_an_edit_saved_before_the_file_is_renamed_keeps_the_history(client, monkeypatch):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    _before_git_step(
        monkeypatch,
        lambda slug, options: options.get("renamed_from"),
        lambda: _call(client, token, "update_page", slug="omega", content="dos"),
    )
    _call(client, token, "rename_page", slug="alpha", new_slug="omega")
    assert _messages(client, token, "omega") == [
        "Save: Alpha",
        "Rename: alpha -> omega",
        "Save: Alpha",
    ]
    assert "omega" in _files() and "alpha" not in _files()
    assert _call(client, token, "get_page", slug="omega")["git_status"] == "synced"


def test_an_edit_whose_file_is_written_after_the_rename_is_not_lost(client, monkeypatch):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    _before_git_step(
        monkeypatch,
        lambda slug, options: slug == "alpha",
        lambda: _call(client, token, "rename_page", slug="alpha", new_slug="omega"),
    )
    _call(client, token, "update_page", slug="alpha", content="dos")
    assert "alpha" not in _files()
    page = _call(client, token, "get_page", slug="omega")
    assert (page["content"], page["git_status"]) == ("dos", "synced")
    assert (db.data_dir() / "pages/personal/omega.md").read_text() == "dos"
    assert _messages(client, token, "omega")[-1] == "Save: Alpha"


def test_two_renames_whose_files_move_in_the_wrong_order(client, monkeypatch):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    _before_git_step(
        monkeypatch,
        lambda slug, options: options.get("renamed_from") == "alpha",
        lambda: _call(client, token, "rename_page", slug="omega", new_slug="zeta"),
    )
    _call(client, token, "rename_page", slug="alpha", new_slug="omega")
    assert "zeta" in _files() and not _files() & {"alpha", "omega"}
    assert _messages(client, token, "zeta") == ["Rename: alpha -> zeta", "Save: Alpha"]


def test_renaming_over_the_file_of_a_purged_page_keeps_the_own_history(client):
    token = get_token(client)
    _purged_page(client, token, "Omega", "de otra página")
    _call(client, token, "create_page", title="Alpha", content="uno")
    _call(client, token, "rename_page", slug="alpha", new_slug="omega")
    assert "alpha" not in _files()
    history = _call(client, token, "get_page_history", slug="omega")
    assert [h["message"] for h in history] == ["Rename: alpha -> omega", "Save: Alpha"]
    # At that commit `omega.md` still held the purged page.
    sha = history[-1]["sha"]
    r = client.get(f"/api/pages/omega/history/{sha}", headers=_headers(token))
    assert r.json()["content"] == "uno"


def test_a_page_keeps_its_file_apart_from_one_left_under_its_alias(client, monkeypatch):
    """The first save has no file yet, and the alias has one that is not the page's."""
    token = get_token(client)
    _purged_page(client, token, "Secreto", "de otra página")
    _before_git_step(
        monkeypatch,
        lambda slug, options: slug == "mia",
        lambda: _call(client, token, "add_entity_alias", slug="mia", alias="secreto"),
    )
    _call(client, token, "create_page", title="Mía", content="mía")
    assert _messages(client, token, "mia") == ["Save: Mía"]


def test_the_history_never_continues_into_a_page_with_the_same_text(client):
    token = get_token(client)
    for title in ("Uno", "Dos"):
        _call(client, token, "create_page", title=title, content="el mismo texto")
    _call(client, token, "rename_page", slug="dos", new_slug="tres")
    assert _messages(client, token, "tres") == ["Rename: dos -> tres", "Save: Dos"]
    limited = _call(client, token, "get_page_history", slug="tres", limit=1)
    assert [h["message"] for h in limited] == ["Rename: dos -> tres"]


def _login(client, email):
    token = get_token(client, email)
    return token, {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("text", ["nuevo", "secreto"])
def test_a_reused_workspace_name_shows_nothing_of_the_deleted_one(client, renamed, text):
    old, old_auth = _login(client, "a@test.com")
    new, new_auth = _login(client, "b@test.com")
    made = client.post("/api/workspaces", json={"name": "Equipo"}, headers=old_auth).json()
    ws = {"workspace": made["slug"]}
    _call(client, old, "create_page", title="Plan", content="secreto uno", **ws)
    _call(client, old, "update_page", slug="plan", content="secreto", **ws)
    if renamed:
        _call(client, old, "rename_page", slug="plan", new_slug="final", **ws)
    past = [h["sha"] for h in _call(client, old, "get_page_history", slug="plan", **ws)]
    client.delete(f"/api/workspaces/{made['slug']}", headers=old_auth)
    time.sleep(1.1)

    again = client.post("/api/workspaces", json={"name": "Equipo"}, headers=new_auth).json()
    assert again["slug"] == made["slug"]
    _call(client, new, "create_page", title="Mio", slug="plan", content=text, **ws)
    slug = "plan"
    if renamed:
        slug = _call(client, new, "rename_page", slug="plan", new_slug="final", **ws)["slug"]

    history = _call(client, new, "get_page_history", slug=slug, **ws)
    expected = ["Rename: plan -> final"] * renamed + ["Save: Mio"]
    assert [h["message"] for h in history] == expected
    first = _call(client, new, "get_page_diff", slug=slug, sha=history[-1]["sha"], **ws)
    assert f"+{text}" in first["diff"] and "\n-" not in first["diff"].split("@@")[-1]
    params = {"ws": made["slug"]}
    for sha in past:
        url = f"/api/pages/{slug}/history/{sha}"
        assert _call(client, new, "get_page_diff", slug=slug, sha=sha, **ws)["diff"] == ""
        assert client.get(f"{url}/diff", params=params, headers=new_auth).json()["diff"] == ""
        assert client.get(url, params=params, headers=new_auth).status_code == 404
        restore = client.post(f"/api/pages/{slug}/restore/{sha}", params=params, headers=new_auth)
        assert restore.status_code == 404
        assert _error(client, new, "restore_page_version", slug=slug, sha=sha, **ws)


def test_a_page_that_already_reused_a_file_hides_the_older_text(client, monkeypatch):
    from app import git_repo

    monkeypatch.setattr(git_repo, "_remove_older_file", lambda *args: None)
    token, auth = _login(client, "a@test.com")
    for text in ("secreto", "nuevo"):
        client.post("/api/workspaces", json={"name": "Equipo"}, headers=auth)
        _call(client, token, "create_page", title="Plan", content=text, workspace="equipo")
        if text == "secreto":
            client.delete("/api/workspaces/equipo", headers=auth)
            time.sleep(1.1)
    history = _call(client, token, "get_page_history", slug="plan", workspace="equipo")
    assert len(history) == 1
    sha = history[0]["sha"]
    diff = _call(client, token, "get_page_diff", slug="plan", sha=sha, workspace="equipo")["diff"]
    assert "+nuevo" in diff and "secreto" not in diff


def test_a_rest_restore_leaves_the_backup_in_sync(client):
    token = get_token(client)
    _call(client, token, "create_page", title="Alpha", content="uno")
    sha = _call(client, token, "get_page_history", slug="alpha")[0]["sha"]
    _call(client, token, "update_page", slug="alpha", content="dos")
    client.post(f"/api/pages/alpha/restore/{sha}", headers=_headers(token))
    assert _messages(client, token, "alpha")[0] == f"Restore {sha}: Alpha"
    assert _call(client, token, "get_page", slug="alpha")["git_status"] == "synced"


def test_renames_and_edits_at_once_keep_one_history(client):
    token = get_token(client)
    for n in range(6):
        old, new = f"p{n}", f"q{n}"
        _call(client, token, "create_page", title=old, content="uno")
        sha = _call(client, token, "get_page_history", slug=old)[0]["sha"]
        rename = {"slug": old, "new_slug": new}
        section = {"slug": old, "heading": "H", "body": "tres"}
        _at_once(
            [
                lambda a=rename: mcp_call(client, token, "rename_page", a),
                lambda a=section: mcp_call(client, token, "upsert_page_section", a),
                lambda s=old: client.put(
                    f"/api/pages/{s}", json={"content": "dos"}, headers=_headers(token)
                ),
                lambda s=old, c=sha: client.post(
                    f"/api/pages/{s}/restore/{c}", headers=_headers(token)
                ),
            ]
        )
        page = _call(client, token, "get_page", slug=new)
        assert page["git_status"] == "synced"
        file = db.data_dir() / "pages" / "personal" / f"{new}.md"
        assert file.read_text() == page["content"]
        assert old not in _files()
        messages = _messages(client, token, new)
        assert messages[-1] == f"Save: {old}" and f"Rename: {old} -> {new}" in messages
