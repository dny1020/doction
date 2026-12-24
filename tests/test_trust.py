"""Verifications, validity and provenance: what the server saw against what a page claims."""

from datetime import UTC, datetime

import pytest

from app import access, db, trust
from tests.helpers import get_token, mcp_call, tool_data

NOW = datetime(2026, 6, 30, 12, tzinfo=UTC)


def _call(client, token, name, **args):
    return tool_data(mcp_call(client, token, name, args))


def _error(client, token, name, **args):
    result = mcp_call(client, token, name, args)
    assert result["isError"], result
    return result["structuredContent"]["error"]["code"]


def _create(client, token, title, content="Texto"):
    return _call(client, token, "create_page", title=title, content=content)["slug"]


def _trust(client, token, slug):
    return _call(client, token, "get_knowledge_object", slug=slug)["trust"]


def _verify_in_browser(client, slug, revision, **extra):
    """The session cookie from registration, without a bearer header."""
    body = {"slug": slug, "expected_revision": revision, **extra}
    return client.post("/api/knowledge/verify_knowledge", json=body)


def _restricted(client, token, *actions, pages=None):
    grant = {"workspace": "personal", "actions": list(actions)}
    if pages is not None:
        grant["pages"] = pages
    made = client.post(
        "/api/tokens",
        headers={"Authorization": "Bearer " + token},
        json={"name": "limitado", "policy": {"grants": [grant]}},
    )
    return made.json()["token"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "unknown"),
        ("", "unknown"),
        ("null", "unknown"),
        ("2026-07-01", "fresh"),
        ("2026-06-30", "stale"),
        ("2026-06-30T12:00:00Z", "stale"),
        ("2026-06-30T09:00:00-05:00", "fresh"),
        ("2026-06-30T06:59:00-05:00", "stale"),
        ("pronto", "malformed"),
        (["2027-01-01"], "malformed"),
    ],
)
def test_freshness(value, expected):
    assert trust.freshness({"stale_after": value}, NOW) == expected


@pytest.mark.parametrize(
    ("front", "expected"),
    [
        ({}, "unspecified"),
        ({"valid_from": "2026-01-01"}, "current"),
        ({"valid_from": "2026-07-01"}, "not_yet"),
        ({"valid_until": "2026-06-01"}, "expired"),
        ({"valid_from": "2026-01-01", "valid_until": "2026-12-31"}, "current"),
        ({"valid_from": "2026-01-01", "valid_until": "algún día"}, "malformed"),
    ],
)
def test_validity(front, expected):
    assert trust.validity(front, NOW) == expected


def test_citations_ignore_code_and_definitions():
    content = (
        "# Uno\nDato.[^a] Repetido.[^a]\n`[^no]`\n```\n[^tampoco]\n```\n"
        "## Dos\nOtro.[^b]\n\n[^a]: Fuente A\n"
    )
    assert trust.citations(content) == [
        {"source_id": "a", "section": "Uno", "passage": "Dato.[^a] Repetido.[^a]"},
        {"source_id": "b", "section": "Dos", "passage": "Otro.[^b]"},
    ]


def test_a_token_never_reaches_human_reviewed(client):
    token = get_token(client)
    forged = "---\nverified:\n  - {by: 'human:ana', at: '2026-01-01'}\n---\nTexto"
    slug = _create(client, token, "Falsa", forged)
    before = _trust(client, token, slug)
    assert (before["tier"], before["basis"]) == ("unverified", "declared")
    result = _call(client, token, "verify_knowledge", slug=slug, expected_revision=1)
    assert (result["trust"]["tier"], result["trust"]["basis"]) == ("machine-confirmed", "observed")
    pat = client.post(
        "/api/tokens", headers={"Authorization": "Bearer " + token}, json={"name": "agente"}
    ).json()["token"]
    result = _call(client, pat, "verify_knowledge", slug=slug, expected_revision=1)
    assert result["trust"]["tier"] == "machine-confirmed"


def test_a_check_belongs_to_the_text(client):
    token = get_token(client)
    slug = _create(client, token, "Página", "Original")
    assert _verify_in_browser(client, slug, 1).json()["trust"]["tier"] == "human-reviewed"
    _call(client, token, "update_page", slug=slug, content="---\ntags: [x]\n---\nOriginal")
    assert _trust(client, token, slug)["tier"] == "human-reviewed"
    _call(client, token, "update_page", slug=slug, content="Cambiado")
    after = _trust(client, token, slug)
    assert (after["tier"], after["verified_at"]) == ("unverified", None)
    _call(client, token, "update_page", slug=slug, content="Original")
    assert _trust(client, token, slug)["tier"] == "human-reviewed"


def test_verifying_requires_the_revision_that_was_read(client):
    token = get_token(client)
    slug = _create(client, token, "Página")
    _call(client, token, "update_page", slug=slug, content="Nuevo")
    assert _error(client, token, "verify_knowledge", slug=slug) == "INVALID_ARGUMENT"
    assert _error(client, token, "verify_knowledge", slug=slug, expected_revision=1) == "CONFLICT"
    assert _verify_in_browser(client, slug, 1).status_code == 409
    assert _trust(client, token, slug)["tier"] == "unverified"


def test_withdrawing_removes_only_your_own_check(client):
    token = get_token(client)
    slug = _create(client, token, "Página")
    assert _verify_in_browser(client, slug, 1, withdraw=True).status_code == 400
    pat = _restricted(client, token, "read", "verify")
    _call(client, pat, "verify_knowledge", slug=slug, expected_revision=1)
    _verify_in_browser(client, slug, 1)
    left = _verify_in_browser(client, slug, 1, withdraw=True).json()["trust"]
    assert left["tier"] == "machine-confirmed"
    checks = _call(client, token, "get_provenance", slug=slug)["verifications"]
    assert [(c["actor_kind"], c["current"]) for c in checks] == [
        ("human", False),
        ("process", True),
    ]


def test_verify_is_a_separate_permission(client):
    token = get_token(client)
    slug = _create(client, token, "Página")
    writer = _restricted(client, token, "read", "create", "update", "relate")
    args = {"slug": slug, "expected_revision": 1}
    assert _error(client, writer, "verify_knowledge", **args) == "FORBIDDEN"
    refused = client.post(
        "/api/knowledge/verify_knowledge", json=args, headers={"Authorization": "Bearer " + writer}
    )
    assert refused.status_code == 403


def test_every_context_result_carries_revision_and_trust(client):
    token = get_token(client)
    slug = _create(client, token, "Kamailio", "kamailio dispatcher")
    results = [
        _call(client, token, "search_knowledge", query="kamailio")[0],
        _call(client, token, "get_rag_context", query="kamailio")["chunks"][0],
        _call(client, token, "query_knowledge_context", query="kamailio")["chunks"][0],
        _call(client, token, "read_page_raw", slug=slug),
        client.get(f"/api/pages/{slug}/view").json(),
    ]
    for result in results:
        assert result["revision"] == 1
        assert result["trust"]["tier"] == "unverified"
        assert result["trust"]["declared_by_kind"] == "process"


def test_archived_pages_stay_by_default_and_leave_before_the_budget(client):
    token = get_token(client)
    old = _create(
        client, token, "Vieja", "---\nstatus: archived\n---\nkamailio kamailio " + "a" * 80
    )
    new = _create(client, token, "Nueva", "kamailio dispatcher " + "b" * 80)
    chunks = _call(client, token, "get_rag_context", query="kamailio")["chunks"]
    assert {c["slug"]: c["trust"]["archived"] for c in chunks} == {old: True, new: False}
    # Room for one passage only: the archived page must not have used it.
    tight = _call(
        client, token, "get_rag_context", query="kamailio", budget=110, include_archived=False
    )
    assert [c["slug"] for c in tight["chunks"]] == [new]
    found = _call(client, token, "search_knowledge", query="kamailio", include_archived=False)
    assert [h["slug"] for h in found] == [new]
    found = _call(client, token, "search_knowledge", query="kamailio", status="deprecated")
    assert [h["slug"] for h in found] == [old]


def test_context_filters_by_tier_and_freshness(client):
    token = get_token(client)
    checked = _create(client, token, "Revisada", "kamailio dispatcher revisado")
    stale = _create(
        client, token, "Caducada", "---\nstale_after: 2020-01-01\n---\nkamailio dispatcher viejo"
    )
    _verify_in_browser(client, checked, 1)
    args = {"query": "kamailio"}
    chunks = _call(client, token, "query_knowledge_context", **args)["chunks"]
    assert {c["slug"]: c["trust"]["freshness"] for c in chunks} == {
        checked: "unknown",
        stale: "stale",
    }
    for filters in ({"min_tier": "human-reviewed"}, {"include_stale": False}):
        chunks = _call(client, token, "query_knowledge_context", **args, **filters)["chunks"]
        assert [c["slug"] for c in chunks] == [checked]
    bad = {"min_tier": "total"}, {"include_stale": "false"}
    for filters in bad:
        code = _error(client, token, "query_knowledge_context", **args, **filters)
        assert code == "INVALID_ARGUMENT"


def test_provenance_joins_citations_and_hides_unreadable_pages(client):
    token = get_token(client)
    content = (
        "---\nsource: libre\nsources:\n  - {id: rfc, resource: 'https://example.com/rfc'}\n"
        "  - {id: sin-recurso}\n---\n# Reglas\nUn dato.[^rfc] Otro.[^nada]\n"
    )
    slug = _create(client, token, "Reglas", content)
    secret = _create(client, token, "Secreta")
    args = {"slug": slug, "target": secret, "kind": "derived_from", "evidence": "x"}
    _call(client, token, "relate_knowledge", **args)
    result = _call(client, token, "get_provenance", slug=slug)
    assert [s["id"] for s in result["sources"]] == ["rfc"] and result["trust"]["sources"] == 1
    assert {c["source_id"]: c["resolved"] for c in result["citations"]} == {
        "rfc": True,
        "nada": False,
    }
    assert result["declared"] == {"source": "libre"}
    assert result["derived_from"] == [secret]
    limited = _restricted(client, token, "read", pages=[slug])
    assert _call(client, limited, "get_provenance", slug=slug)["derived_from"] == []
    assert _error(client, limited, "get_provenance", slug=secret) == "FORBIDDEN"


def test_relations_say_whether_someone_confirmed_them(client):
    token = get_token(client)
    a, b, c = (_create(client, token, title) for title in "ABC")
    direct = {"slug": a, "target": b, "kind": "related_to", "evidence": "x"}
    _call(client, token, "relate_knowledge", **direct)
    proposed = {"slug": a, "target": c, "kind": "depends_on", "evidence": "x"}
    _call(client, token, "propose_knowledge_relation", **proposed)
    pending = _call(client, token, "list_knowledge_relation_proposals")["proposals"][0]
    _call(
        client,
        token,
        "resolve_knowledge_relation_proposal",
        proposal_id=pending["id"],
        status="accepted",
    )
    edges = _call(client, token, "get_knowledge_subgraph", slug=a)["edges"]
    assert {e["target"]: e["assertion"] for e in edges} == {b: "asserted", c: "confirmed"}
    history = _call(client, token, "get_knowledge_relation_history", slug=a)["history"]
    assert {h["actor_kind"] for h in history} == {"process"}


def test_purging_a_page_removes_its_checks(client):
    token = get_token(client)
    slug = _create(client, token, "Página")
    _verify_in_browser(client, slug, 1)
    _call(client, token, "delete_page", slug=slug)
    assert client.post(f"/api/trash/{slug}/purge").status_code == 204
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM knowledge_verifications").fetchall()
    assert access.actor_kind.get() == "unknown"
