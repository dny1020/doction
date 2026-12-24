"""Metadata convergence, revision authorship and evidence that was deleted."""

import pytest

from app import access, db, knowledge_graph
from tests.helpers import get_token, mcp_call, tool_data

HEADERS = "Authorization"


def _call(client, token, name, **args):
    return tool_data(mcp_call(client, token, name, args))


def _create(client, token, title, content="Texto"):
    return _call(client, token, "create_page", title=title, content=content)["slug"]


def _revisions(slug):
    with db.connect() as conn:
        return conn.execute(
            "SELECT r.revision, r.actor_kind, r.content_hash FROM knowledge_revisions r "
            "JOIN pages p ON p.id = r.page_id WHERE p.slug = %s ORDER BY r.revision",
            (slug,),
        ).fetchall()


def test_boot_rereads_metadata_without_queueing_embeddings(client):
    token = get_token(client)
    slug = _create(client, token, "Vieja", "---\ntags:\n  - sip\ntype: Service\n---\n[[otra]]")
    with db.connect() as conn:
        conn.execute("UPDATE page_meta SET parser = '', type = 'mal', frontmatter_json = '{}'")
        conn.execute("DELETE FROM page_tags")
        conn.execute("UPDATE pages SET embed_dirty = 0")
        links = conn.execute("SELECT id FROM page_links ORDER BY id").fetchall()
    db.init_db()
    page = next(p for p in _call(client, token, "extract") if p["slug"] == slug)
    assert page["type"] == "Service" and page["tags"] == ["sip"]
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM pages WHERE embed_dirty = 1").fetchall()
        assert conn.execute("SELECT id FROM page_links ORDER BY id").fetchall() == links


def test_saving_still_queues_the_embedding(client):
    token = get_token(client)
    slug = _create(client, token, "Página")
    with db.connect() as conn:
        conn.execute("UPDATE pages SET embed_dirty = 0")
    _call(client, token, "update_page", slug=slug, content="Otro")
    with db.connect() as conn:
        assert conn.execute("SELECT slug FROM pages WHERE embed_dirty = 1").fetchall() == [
            {"slug": slug}
        ]


def test_only_a_browser_session_counts_as_human(client):
    jwt = get_token(client)
    bearer = {HEADERS: "Bearer " + jwt}
    pat = client.post("/api/tokens", headers=bearer, json={"name": "agente"}).json()["token"]
    with_jwt = _create(client, jwt, "Con JWT")
    with_pat = _create(client, pat, "Con PAT")
    # The session cookie from registration is still in the client.
    made = client.post("/api/pages", json={"title": "Navegador", "content": "x"})
    assert made.status_code == 201
    assert _revisions(with_jwt)[0]["actor_kind"] == "process"
    assert _revisions(with_pat)[0]["actor_kind"] == "process"
    assert _revisions(made.json()["slug"])[0]["actor_kind"] == "human"
    assert access.actor_kind.get() == "unknown"
    history = _call(client, jwt, "get_knowledge_history", slug=with_pat)
    assert history["revisions"][0]["actor_kind"] == "process"


def test_content_hash_follows_the_text_not_the_metadata(client):
    token = get_token(client)
    slug = _create(client, token, "Hash", "Uno\n\n    código\n")
    for content in [
        "---\ntags: [a]\n---\nUno  \r\n\r\n    código",
        "Uno\n\ncódigo",
        "Uno\n\n    código",
    ]:
        _call(client, token, "update_page", slug=slug, content=content)
    hashes = [r["content_hash"] for r in _revisions(slug)]
    assert hashes[0] == hashes[1] == hashes[3]
    assert hashes[2] != hashes[0]


def test_stable_pages_reach_the_default_context(client):
    token = get_token(client)
    stable = _create(client, token, "Estable", "---\nstatus: stable\n---\nkamailio dispatcher")
    old = _create(client, token, "Vieja", "---\nstatus: deprecated\n---\nkamailio dispatcher viejo")
    chunks = _call(client, token, "query_knowledge_context", query="kamailio")["chunks"]
    assert [c["slug"] for c in chunks] == [stable]
    archived = _call(client, token, "query_knowledge_context", query="kamailio", status="archived")[
        "chunks"
    ]
    assert [c["slug"] for c in archived] == [old]


def test_metadata_edit_keeps_nested_keys(client):
    token = get_token(client)
    content = "---\ntype: Concept\nsources:\n  - id: a\n    status: live\n---\nx"
    slug = _create(client, token, "Anidada", content)
    page = _call(client, token, "set_knowledge_metadata", slug=slug, properties={"status": "draft"})
    assert page["markdown"] == content.replace("\n---\nx", '\nstatus: "draft"\n---\nx')


def test_insights_list_unreadable_metadata(client):
    token = get_token(client)
    slug = _create(client, token, "Rota", "---\ntitle: a: b\n---\nx")
    _create(client, token, "Bien", "---\ntitle: a\n---\nx")
    report = client.get("/api/insights", headers={HEADERS: "Bearer " + token}).json()
    assert [p["slug"] for p in report["invalid_metadata"]] == [slug]


@pytest.mark.parametrize("purge", [False, True])
def test_deleted_evidence_is_reported_and_exportable(client, purge):
    token = get_token(client)
    headers = {HEADERS: "Bearer " + token}
    a, b = _create(client, token, "A"), _create(client, token, "B")
    proof = _create(client, token, "Prueba")
    _call(
        client,
        token,
        "relate_knowledge",
        slug=a,
        target=b,
        kind="depends_on",
        evidence="cita",
        provenance={"page": proof},
    )
    graph = _call(client, token, "get_knowledge_subgraph", slug=a)
    assert graph["edges"][0]["evidence_missing"] is False
    _call(client, token, "delete_page", slug=proof)
    if purge:
        assert client.post(f"/api/trash/{proof}/purge", headers=headers).status_code == 204

    edge = _call(client, token, "get_knowledge_subgraph", slug=a)["edges"][0]
    assert edge["evidence_missing"] is True and edge["evidence"] == "cita"
    drawn = client.get("/api/graph", headers=headers).json()["edges"]
    assert [e["evidence_missing"] for e in drawn if e.get("origin") == "typed"] == [True]

    ws = db.list_workspaces(db.get_user_by_email("u@test.com").id)[0]
    grant = {"workspace": ws.slug, "actions": ["read"], "pages": [a, b]}
    reset = access.policy.set({"grants": [grant]})
    try:
        assert not knowledge_graph.snapshot(ws.id)["edges"]
    finally:
        access.policy.reset(reset)

    raw = client.get("/api/workspaces/personal/export", headers=headers)
    assert raw.status_code == 200
    restored = client.post(
        "/api/workspaces/import",
        headers=headers,
        data={"name": "Copia"},
        files={"file": ("a.zip", raw.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    copied = _call(
        client, token, "get_knowledge_subgraph", slug=a, workspace=restored.json()["slug"]
    )
    assert copied["edges"][0]["evidence_missing"] is True
    assert copied["edges"][0]["provenance"] == {"page": proof}
