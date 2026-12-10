"""Tests for semantic search (search_knowledge / get_rag_context).

Uses a deterministic stub embedder (EMBED_STUB=1) and a no-op enrichment worker;
embedding is driven explicitly via embeddings.drain_pending() for determinism.
"""

import importlib
import os

import numpy as np
import pytest
from fastapi.testclient import TestClient

from tests.helpers import get_token, mcp_call, tool_data


@pytest.fixture()
def client(main_module, monkeypatch):
    monkeypatch.setenv("SEMANTIC_SEARCH", "1")
    monkeypatch.setenv("EMBED_STUB", "1")

    import app.embeddings as emb_module

    emb_module.reset_embedder()

    async def _noop():  # keep embedding deterministic via drain_pending()
        return

    monkeypatch.setattr(emb_module, "enrichment_worker", _noop)

    with TestClient(main_module.app) as c:
        yield c


def _drain():
    import app.embeddings as emb

    return emb.drain_pending()


def _seed_pages(client, token):
    mcp_call(
        client,
        token,
        "create_page",
        {
            "title": "Kamailio dispatcher",
            "content": "kamailio dispatcher load balancing sip routing failover",
        },
    )
    mcp_call(
        client,
        token,
        "create_page",
        {
            "title": "Coffee recipes",
            "content": "espresso milk foam barista grinder beans",
        },
    )
    _drain()


def test_chunks_created_and_dirty_cleared(client):
    import app.db as db

    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Note", "content": "alpha beta gamma"})
    assert db.pages_to_embed()  # dirty before drain
    _drain()
    assert db.pages_to_embed() == []  # nothing dirty after drain
    # chunks exist for the workspace
    with db.connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM page_chunks").fetchone()
    assert row is not None and row["n"] >= 1


def test_update_marks_dirty_again(client):
    import app.db as db

    token = get_token(client)
    created = tool_data(
        mcp_call(client, token, "create_page", {"title": "Doc", "content": "first"})
    )
    _drain()
    assert db.pages_to_embed() == []
    mcp_call(client, token, "update_page", {"slug": created["slug"], "content": "second version"})
    assert any(r.id for r in db.pages_to_embed())


def test_search_knowledge_ranks_by_meaning(client):
    token = get_token(client)
    _seed_pages(client, token)
    results = tool_data(mcp_call(client, token, "search_knowledge", {"query": "sip routing"}))
    assert results, results
    assert results[0]["slug"] == "kamailio-dispatcher"
    # Found semantically: it carries a cosine score and a rank in that list.
    assert results[0]["score"] is not None
    assert results[0]["vector_rank"] is not None
    # the coffee page should not be the top hit
    assert all(r["slug"] != "coffee-recipes" for r in results[:1])


def test_search_knowledge_reports_which_retrievers_found_a_page(client):
    """Provenance is part of the result: an exact hit and a semantic neighbour differ."""
    token = get_token(client)
    _seed_pages(client, token)
    results = tool_data(mcp_call(client, token, "search_knowledge", {"query": "dispatcher"}))
    top = next(r for r in results if r["slug"] == "kamailio-dispatcher")
    assert top["keyword_match"] is True
    assert top["via"] in ("fts", "both")
    # Each list's ranks travel with the result, so the order can be checked.
    assert top["lexical_rank"] is not None
    assert "parts" not in top, "el troceado del resaltado es cosa de la interfaz"


def test_get_rag_context_returns_chunks_with_provenance(client):
    token = get_token(client)
    _seed_pages(client, token)
    out = tool_data(mcp_call(client, token, "get_rag_context", {"query": "load balancing sip"}))
    assert out["mode"] == "semantic"
    assert out["chunks"], out
    chunk = out["chunks"][0]
    assert {"slug", "title", "ord", "score", "text"} <= set(chunk)
    assert chunk["slug"] == "kamailio-dispatcher"


def test_semantic_falls_back_to_fts_when_disabled(client, monkeypatch):
    """With no vector channel, hybrid is lexical: one channel does not fuse with itself."""
    token = get_token(client)
    _seed_pages(client, token)
    monkeypatch.setenv("SEMANTIC_SEARCH", "0")
    results = tool_data(mcp_call(client, token, "search_knowledge", {"query": "dispatcher"}))
    assert results
    assert all(r["via"] == "fts" for r in results)
    assert all(r["score"] is None for r in results)
    assert all(r["vector_rank"] is None for r in results)


def test_search_endpoint_semantic_mode(client):
    token = get_token(client)
    _seed_pages(client, token)
    r = client.get(
        "/api/search",
        params={"q": "sip routing", "mode": "semantic"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body and body[0]["slug"] == "kamailio-dispatcher"


def test_min_score_filters_weak_hits(client):
    import app.embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    wid = 1

    todos = emb.semantic_search(wid, "sip routing")
    assert len(todos) > 1  # with no floor, the whole workspace comes back in order

    corte = max(r["score"] for r in todos)
    filtrados = emb.semantic_search(wid, "sip routing", min_score=corte)
    assert [r["slug"] for r in filtrados] == [todos[0]["slug"]]
    assert all(r["score"] >= corte for r in filtrados)


def test_min_score_does_not_break_fts_fallback(client, monkeypatch):
    """In the FTS fallback the score is None, so filtering by number would blow up."""
    import app.embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    monkeypatch.setenv("SEMANTIC_SEARCH", "0")

    results = emb.semantic_search(1, "dispatcher", min_score=0.9)
    assert results
    assert all(r["via"] == "fts" and r["score"] is None for r in results)


def test_search_endpoint_applies_min_score(client):
    token = get_token(client)
    _seed_pages(client, token)
    r = client.get(
        "/api/search",
        params={"q": "sip routing", "mode": "semantic"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    import app.embeddings as emb

    assert all(x["score"] >= emb.SEARCH_MIN_SCORE for x in r.json())


def _search(client, token: str, q: str, mode: str) -> list[dict]:
    r = client.get(
        "/api/search",
        params={"q": q, "mode": mode},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    return r.json()


def test_hybrid_puts_exact_matches_first_without_duplicates(client):
    token = get_token(client)
    _seed_pages(client, token)

    results = _search(client, token, "dispatcher", "hybrid")
    slugs = [r["slug"] for r in results]
    assert slugs[0] == "kamailio-dispatcher"
    assert results[0]["via"] == "both", "sale por las dos listas"
    # FTS highlights the exact term in `parts`; the snippet itself is plain text.
    assert "<mark>" not in results[0]["snippet"]
    assert any(part["match"] for part in results[0]["parts"])
    assert len(slugs) == len(set(slugs)), slugs
    # What semantics adds comes after the exact hits, never interleaved.
    vias = [r["via"] for r in results]
    assert vias == sorted(vias, key=lambda v: v != "fts")


def test_one_extra_word_does_not_hide_a_page(client):
    """`_fts_query` ORs its terms, so a word the page lacks only lowers its rank."""
    token = get_token(client)
    mcp_call(client, token, "create_page", {"title": "Espresso", "content": "espresso"})
    _drain()

    assert [r["slug"] for r in _search(client, token, "espresso cappuccino", "keyword")] == [
        "espresso"
    ]


def test_hybrid_degrades_to_fts_when_semantic_off(client, monkeypatch):
    token = get_token(client)
    _seed_pages(client, token)
    monkeypatch.setenv("SEMANTIC_SEARCH", "0")

    results = _search(client, token, "dispatcher", "hybrid")
    slugs = [r["slug"] for r in results]
    assert slugs == ["kamailio-dispatcher"]
    assert len(slugs) == len(set(slugs))  # the FTS fallback does not duplicate itself


@pytest.mark.skipif(
    not os.path.exists(os.environ.get("REAL_MODEL_PATH", "/nonexistent")),
    reason="real ONNX model not present (set REAL_MODEL_PATH to run)",
)
def test_real_onnx_embedder_similarity():
    """Opt-in integration test against the real ONNX encoder."""
    import app.embeddings as emb

    emb.reset_embedder()
    os.environ.pop("EMBED_STUB", None)
    os.environ["MODEL_DIR"] = os.path.dirname(os.environ["REAL_MODEL_PATH"])
    importlib.reload(emb)
    vecs = emb.get_embedder().encode(
        [
            "kamailio sip routing failover",
            "espresso coffee barista",
            "sip proxy routing setup",
        ]
    )
    sims = vecs @ vecs[0]
    assert sims[2] > sims[1]  # sip-related closer than coffee


@pytest.mark.skipif(
    not os.path.exists(os.environ.get("REAL_MODEL_PATH", "/nonexistent")),
    reason="real ONNX model not present (set REAL_MODEL_PATH to run)",
)
def test_real_onnx_encode_por_lotes_equivale_a_uno_solo():
    """Partir un batch grande en lotes conserva el orden y el significado de los vectores.

    No son idénticos bit a bit: el modelo es int8 y el padding del batch afecta la escala.
    """
    import app.embeddings as emb

    os.environ["MODEL_DIR"] = os.path.dirname(os.environ["REAL_MODEL_PATH"])
    importlib.reload(emb)
    textos = [
        f"sip proxy routing numero {i} " * (1 + i % 5) for i in range(emb.TAMANO_LOTE * 2 + 3)
    ]
    embedder = emb._OnnxEmbedder()
    juntos = embedder.encode(textos)
    sueltos = np.concatenate([embedder.encode([t]) for t in textos])
    assert juntos.shape == (len(textos), emb.EMBED_DIM)
    assert (juntos * sueltos).sum(axis=1).min() > 0.97


# ── Reciprocal rank fusion ───────────────────────────────────────────────────
# The two lists combine by rank, so neither leads on position rather than merit.


def test_rrf_combines_positions_not_scores():
    """The formula alone: 1/(60 + position), summed over every list it appears in."""
    from app import embeddings as emb

    scores = emb._rrf([(1.0, ["a", "b", "c"]), (1.0, ["c", "a"])])
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["c"] == pytest.approx(1 / 63 + 1 / 61)
    assert scores["b"] == pytest.approx(1 / 62)
    # Appearing in both lists beats being first in one.
    assert scores["a"] > scores["c"] > scores["b"]


def test_rrf_with_one_empty_list_is_the_other_list():
    """A channel that returns nothing breaks neither the fusion nor the other's order."""
    from app import embeddings as emb

    scores = emb._rrf([(1.0, []), (1.0, ["x", "y"])])
    assert scores == {"x": pytest.approx(1 / 61), "y": pytest.approx(1 / 62)}
    assert emb._rrf([(1.0, []), (1.0, [])]) == {}


def test_hybrid_is_deterministic(client):
    """The same query on the same data always gives the same order."""
    from app import embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    first = [h["slug"] for h in emb.search(1, "sip routing", mode="hybrid")]
    second = [h["slug"] for h in emb.search(1, "sip routing", mode="hybrid")]
    assert first == second


def test_hybrid_carries_both_ranks(client):
    """The order can be checked rather than believed: every hit carries its rank."""
    from app import embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    hits = emb.search(1, "dispatcher", mode="hybrid")
    assert hits
    for hit in hits:
        assert hit["rrf"] > 0
        assert (hit["lexical_rank"] is not None) == (hit["via"] in ("fts", "both"))
        assert (hit["vector_rank"] is not None) == (hit["via"] in ("semantic", "both"))


def test_hybrid_never_scores_a_cosine_against_a_ts_rank(client):
    """Order comes from positions only: two different scales are never added."""
    from app import embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    hits = emb.search(1, "sip routing", mode="hybrid")
    expected = sorted(hits, key=lambda h: (-h["rrf"], h["slug"]))
    assert [h["slug"] for h in hits] == [h["slug"] for h in expected]
    # And the fusion score can be recomputed from the two ranks alone.
    for hit in hits:
        total = 0.0
        if hit["lexical_rank"]:
            total += 1 / (emb.RRF_K + hit["lexical_rank"])
        if hit["vector_rank"]:
            total += emb.RRF_VECTOR_WEIGHT / (emb.RRF_K + hit["vector_rank"])
        assert hit["rrf"] == pytest.approx(total, abs=1e-6)


def test_ui_api_and_mcp_agree(client):
    """One query, one order: the sidebar, /api/search and search_knowledge never diverge."""
    from app import embeddings as emb

    token = get_token(client)
    _seed_pages(client, token)
    direct = [h["slug"] for h in emb.search(1, "dispatcher", mode="hybrid")]
    api = client.get(
        "/api/search?mode=hybrid&q=dispatcher", headers={"Authorization": f"Bearer {token}"}
    ).json()
    mcp = tool_data(
        mcp_call(client, token, "search_knowledge", {"query": "dispatcher", "limit": 50})
    )
    assert [h["slug"] for h in api] == direct
    assert [h["slug"] for h in mcp] == direct
