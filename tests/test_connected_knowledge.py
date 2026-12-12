"""One graph for humans, coding agents and read-only consumers."""

import io
import json
import zipfile

from app import access, db, graph_archive
from tests.helpers import get_token, mcp_call, tool_data


def create(client, token, title, text="Evidence: documented dependency"):
    return tool_data(mcp_call(client, token, "create_page", {"title": title, "content": text}))[
        "slug"
    ]


def call(client, token, name, **args):
    return tool_data(mcp_call(client, token, name, args))


def test_typed_graph_roundtrip_and_paths(client):
    token = get_token(client)
    a = create(client, token, "Repository")
    b = create(client, token, "Service")
    c = create(client, token, "Database")
    call(
        client,
        token,
        "relate_knowledge",
        slug=a,
        target=b,
        kind="implements",
        evidence="repo implements service",
        provenance={"reference": "repo@abc:README.md"},
    )
    call(
        client,
        token,
        "relate_knowledge",
        slug=b,
        target=c,
        kind="depends_on",
        evidence="documented dependency",
    )
    graph = call(client, token, "get_knowledge_subgraph", slug=a, depth=2)
    node = next(p for p in graph["nodes"] if p["slug"] == c)
    assert node["path"] == [a, b, c]
    assert [s["kind"] for s in node["steps"]] == ["implements", "depends_on"]
    assert len(call(client, token, "get_knowledge_subgraph", slug=a, limit=1)["nodes"]) == 1
    assert call(client, token, "get_knowledge_subgraph", slug=a, limit=1)["truncated"]
    headers = {"Authorization": "Bearer " + token}
    drawn = client.get("/api/graph", headers=headers).json()
    assert any(e.get("kind") == "implements" for e in drawn["edges"])
    view = client.get("/api/pages/" + a + "/view", headers=headers).json()
    assert view["revision"] == 1 and view["graph_context"]["relations"]
    context = call(client, token, "query_knowledge_context", query="dependency", entity=a, depth=2)
    assert any(p["slug"] == c for p in context["chunks"])
    assert (
        len(
            json.dumps(
                call(
                    client,
                    token,
                    "query_knowledge_context",
                    query="dependency",
                    entity=a,
                    depth=2,
                    response_budget=1000,
                ),
                ensure_ascii=False,
            )
        )
        <= 1000
    )
    raw = client.get("/api/workspaces/personal/export", headers=headers).content
    restored = client.post(
        "/api/workspaces/import",
        headers=headers,
        data={"name": "Restored"},
        files={"file": ("archive.zip", raw, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    new = call(
        client, token, "get_knowledge_subgraph", workspace=restored.json()["slug"], slug=a, depth=2
    )
    assert len(new["edges"]) == 2
    edge = next(e for e in new["edges"] if e["kind"] == "implements")
    assert edge["provenance"]["reference"] == "repo@abc:README.md"
    assert edge["provenance"]["page_id"] == next(n["id"] for n in new["nodes"] if n["slug"] == a)


def test_proposals_idempotent_resolution_and_history(client):
    token = get_token(client)
    a = create(client, token, "A")
    b = create(client, token, "B")
    args = dict(slug=a, target=b, kind="related_to", evidence="Possible documented connection")
    first = call(client, token, "propose_knowledge_relation", **args)["proposal"]
    assert (
        call(client, token, "propose_knowledge_relation", **args)["proposal"]["id"] == first["id"]
    )
    call(
        client,
        token,
        "resolve_knowledge_relation_proposal",
        proposal_id=first["id"],
        status="accepted",
    )
    call(
        client,
        token,
        "resolve_knowledge_relation_proposal",
        proposal_id=first["id"],
        status="accepted",
    )
    edges = call(client, token, "get_knowledge_object", slug=a)["relations"]
    assert len(edges) == 1
    h = call(client, token, "get_knowledge_relation_history", slug=a)["history"]
    assert [e["action"] for e in h] == ["accepted", "created", "proposed"]
    assert (
        mcp_call(
            client,
            token,
            "resolve_knowledge_relation_proposal",
            {"proposal_id": first["id"], "status": "rejected"},
        )["structuredContent"]["error"]["code"]
        == "CONFLICT"
    )
    call(
        client,
        token,
        "update_knowledge_relation",
        slug=a,
        relation_id=edges[0]["id"],
        target=b,
        kind="depends_on",
        evidence="Confirmed",
        expected_revision=edges[0]["revision"],
    )
    assert (
        mcp_call(
            client,
            token,
            "update_knowledge_relation",
            {
                "slug": a,
                "relation_id": edges[0]["id"],
                "target": b,
                "kind": "affects",
                "expected_revision": 1,
            },
        )["structuredContent"]["error"]["code"]
        == "CONFLICT"
    )


def test_readonly_consumer_cannot_change_graph(client):
    token = get_token(client)
    a = create(client, token, "A")
    b = create(client, token, "B")
    proposal = call(
        client,
        token,
        "propose_knowledge_relation",
        slug=a,
        target=b,
        kind="related_to",
        evidence="Maybe",
    )["proposal"]
    r = client.post(
        "/api/tokens",
        headers={"Authorization": "Bearer " + token},
        json={
            "name": "Dot",
            "policy": {"grants": [{"workspace": "personal", "actions": ["read"]}]},
        },
    ).json()["token"]
    assert call(client, r, "get_knowledge_subgraph", workspace="personal", slug=a)["nodes"]
    for name, args in [
        (
            "propose_knowledge_relation",
            {"slug": a, "target": b, "kind": "related_to", "evidence": "x"},
        ),
        (
            "resolve_knowledge_relation_proposal",
            {"proposal_id": proposal["id"], "status": "accepted"},
        ),
        (
            "update_knowledge_relation",
            {
                "slug": a,
                "relation_id": 1,
                "target": b,
                "kind": "related_to",
                "expected_revision": 1,
            },
        ),
    ]:
        result = mcp_call(client, r, name, {"workspace": "personal", **args})
        assert result["structuredContent"]["error"]["code"] == "FORBIDDEN"


def test_rejected_proposals_remain_rejected(client):
    token = get_token(client)
    a = create(client, token, "A")
    b = create(client, token, "B")
    args = {"slug": a, "target": b, "kind": "related_to", "evidence": "Uncertain"}
    p = call(client, token, "propose_knowledge_relation", **args)["proposal"]
    call(
        client, token, "resolve_knowledge_relation_proposal", proposal_id=p["id"], status="rejected"
    )
    assert (
        call(client, token, "propose_knowledge_relation", **args)["proposal"]["status"]
        == "rejected"
    )
    assert not call(client, token, "list_knowledge_relation_proposals")["proposals"]


def test_graph_filters_private_evidence_and_hidden_paths(client):
    token = get_token(client)
    a = create(client, token, "Public")
    b = create(client, token, "Also public")
    secret = create(client, token, "Secret")
    call(
        client,
        token,
        "relate_knowledge",
        slug=a,
        target=b,
        kind="depends_on",
        evidence="secret evidence",
        provenance={"page": secret},
    )
    ws = db.list_workspaces(db.get_user_by_email("u@test.com").id)[0]
    reset = access.policy.set(
        {"grants": [{"workspace": ws.slug, "actions": ["read"], "pages": [a, b]}]}
    )
    try:
        from app import knowledge_graph

        assert not knowledge_graph.snapshot(ws.id)["edges"]
    finally:
        access.policy.reset(reset)


def test_corrupt_archive_is_rejected_before_creating_workspace(client):
    token = get_token(client)
    create(client, token, "A")
    headers = {"Authorization": "Bearer " + token}
    raw = client.get("/api/workspaces/personal/export", headers=headers).content
    z = zipfile.ZipFile(io.BytesIO(raw))
    items = {n: z.read(n) for n in z.namelist()}
    manifest = json.loads(items["personal/graph.json"])
    manifest["pages"][0]["parent_id"] = 9999
    items["personal/graph.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in items.items():
            archive.writestr(name, body)
    before = client.get("/api/workspaces", headers=headers).json()
    result = client.post(
        "/api/workspaces/import",
        headers=headers,
        files={"file": ("bad.zip", out.getvalue(), "application/zip")},
    )
    assert result.status_code == 400
    assert client.get("/api/workspaces", headers=headers).json() == before
    try:
        graph_archive.validate_archive(b"invalid")
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid zip accepted")
