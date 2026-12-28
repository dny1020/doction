"""Local suggestions without an LLM: wikilinks, tags, duplicates and TextRank summaries.

Everything runs on what already exists: the embedding vectors in `page_chunks` and the
markdown itself. Each function degrades to a text heuristic with semantic search off,
and says which it used in its `mode` field.
"""

import logging
import math
import re
from collections import Counter
from datetime import datetime
from itertools import combinations

import numpy as np

from app import db, embeddings, frontmatter, graph, meta
from app.models import ChunkVector

logger = logging.getLogger(__name__)

# Generous on purpose: suggestions are top-5 and carry a visible score, so erring
# wide beats looking like a dead feature.
LINK_THRESHOLD = 0.40
# Share of four-word sequences two pages have in common. Text and not vectors: e5-small
# puts any two pages above 0.77, so no cosine separates a copy from a page on the same
# subject. See evals/results/2026-12-26-duplicates.json.
DUP_THRESHOLD = 0.50
DUP_SEQUENCE_WORDS = 4
TAG_VOCAB_BOOST = 1.5  # favours terms already used as tags elsewhere in the workspace
MAX_SUMMARY_SENTENCES = 120  # per page, to bound the cost on a Pi
MIN_SENTENCE_CHARS = 25
MIN_CLUSTER_PAGES = 6

_WORD_RE = re.compile(r"[a-záéíóúüñ][a-z0-9áéíóúüñ_-]{2,}")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

# Minimal EN+ES stopwords: enough for TF-IDF over a technical wiki without pulling in
# a dependency for the list.
STOPWORDS = frozenset(
    """
    the a an and or but if then else for while of to in on at by with from as is are was
    were be been being have has had do does did will would should could can may might must
    not no nor so than that this these those it its they them their there here what which
    who whom when where why how all any both each few more most other some such only own
    same very just also into over under again further once about between through during
    before after above below out off up down you your yours she her him his we our us
    el la los las un una unos unas y o pero si entonces para mientras de del al en con
    por como es son era eran ser sido estar esta este estos estas ese esa esos esas
    aquel aquella no ni que cual quien cuando donde porque como todo toda todos todas
    cada mas menos otro otra otros otras alguno alguna algo tan muy solo tambien entre
    sobre desde hasta durante antes despues arriba abajo hay fue han sus tu tus su
    nosotros vosotros ellos ellas usted ustedes se lo le les mi mis te ya
    http https www com org net
    """.split()
)


def tokenize(content: str) -> list[str]:
    """Lowercased body tokens, with frontmatter, code and stopwords removed."""
    _, body = meta.parse_frontmatter(content or "")
    text = meta.strip_code(body).lower()
    return [t for t in _WORD_RE.findall(text) if t not in STOPWORDS]


def _idf(docs: list[set[str]]) -> dict[str, float]:
    """Smoothed per-term IDF over the workspace corpus."""
    n = len(docs)
    df: Counter[str] = Counter()
    for tokens in docs:
        df.update(tokens)
    return {term: math.log((n + 1) / (count + 1)) + 1.0 for term, count in df.items()}


def _page_vectors(rows: list[ChunkVector]) -> tuple[list[tuple[int, str, str]], np.ndarray]:
    """One L2-normalized vector per page, the mean of its chunk vectors.

    Returns [(page_id, slug, title), ...] and the matrix aligned by row.
    """
    groups: dict[int, list[np.ndarray]] = {}
    info: dict[int, tuple[str, str]] = {}
    for row in rows:
        groups.setdefault(row.page_id, []).append(np.frombuffer(row.vector, dtype=np.float32))
        info[row.page_id] = (row.slug, row.title)
    ids = sorted(groups)
    if not ids:
        return [], np.zeros((0, embeddings.EMBED_DIM), dtype=np.float32)
    mat = np.stack([np.mean(groups[pid], axis=0) for pid in ids])
    norms = np.clip(np.linalg.norm(mat, axis=1, keepdims=True), 1e-9, None)
    entries = [(pid, info[pid][0], info[pid][1]) for pid in ids]
    return entries, (mat / norms).astype(np.float32)


# ── Wikilinks and duplicates ─────────────────────────────────────────────────


def suggest_links(workspace_id: int, slug: str, *, k: int = 5) -> dict | None:
    """Pages this one should link to and does not yet.

    Cosine similarity between page vectors, or literal title mentions in the body when
    semantic search is off. None if the page does not exist.
    """
    page = db.get_page(slug, workspace_id)
    if page is None:
        return None
    slug = page.slug
    linked = set(db.page_outgoing_links(int(page.id or 0))) | {slug}

    if embeddings.semantic_enabled():
        entries, mat = _page_vectors(
            db.workspace_chunk_vectors(
                workspace_id, embeddings.current_model_name(), meta.CHUNKER_ID
            )
        )
        pos = next((i for i, (pid, _, _) in enumerate(entries) if pid == page.id), None)
        if pos is not None and len(entries) > 1:
            sims = mat @ mat[pos]
            suggestions = []
            for i in np.argsort(-sims):
                pid, other_slug, title = entries[i]
                if i == pos or other_slug in linked or sims[i] < LINK_THRESHOLD:
                    continue
                suggestions.append(
                    {"slug": other_slug, "title": title, "score": round(float(sims[i]), 4)}
                )
                if len(suggestions) >= k:
                    break
            return {"slug": slug, "mode": "semantic", "suggestions": suggestions}

    # Without vectors: other pages' titles mentioned in the body but not linked.
    body = meta.strip_code(meta.parse_frontmatter(page.content)[1]).lower()
    suggestions = []
    for other in db.workspace_pages(workspace_id):
        if other.slug in linked:
            continue
        title = (other.title or "").strip().lower()
        if len(title) >= 4 and title in body:
            suggestions.append({"slug": other.slug, "title": other.title, "score": None})
            if len(suggestions) >= k:
                break
    return {"slug": slug, "mode": "title-match", "suggestions": suggestions}


def _word_sequences(content: str) -> set[tuple[str, ...]]:
    """Every four-word run in the body, ignoring case and accents; none in a shorter text."""
    _, body = meta.parse_frontmatter(content or "")
    words = re.findall(r"\w+", embeddings.fold(body))
    last = len(words) - DUP_SEQUENCE_WORDS + 1
    return {tuple(words[i : i + DUP_SEQUENCE_WORDS]) for i in range(last)}


def find_duplicates(workspace_id: int, *, threshold: float = DUP_THRESHOLD, k: int = 20) -> dict:
    """Pairs of pages whose text is almost the same; the same idea reworded is not found."""
    pages = []
    for page in db.workspace_pages(workspace_id):
        sequences = _word_sequences(page.content)
        if sequences:
            pages.append((page, sequences))

    pairs: list[dict] = []
    for (a, a_seqs), (b, b_seqs) in combinations(pages, 2):
        shared = len(a_seqs & b_seqs)
        score = shared / (len(a_seqs) + len(b_seqs) - shared)
        if score >= threshold:
            pairs.append(
                {
                    "a": {"slug": a.slug, "title": a.title},
                    "b": {"slug": b.slug, "title": b.title},
                    "score": round(score, 4),
                }
            )
    pairs.sort(key=lambda p: p["score"], reverse=True)
    return {"mode": "text", "pairs": pairs[:k]}


# ── Tags (TF-IDF) ────────────────────────────────────────────────────────────


def suggest_tags(workspace_id: int, slug: str, *, k: int = 5) -> dict | None:
    """Candidate tags: the page's characteristic TF-IDF terms against the workspace.

    Terms already used as tags elsewhere score higher. Needs no vectors; None if the
    page does not exist.
    """
    pages = db.workspace_pages(workspace_id)
    target_idx = next((i for i, p in enumerate(pages) if p.slug == slug), None)
    if target_idx is None:
        return None
    docs = [tokenize(p.content) for p in pages]
    tokens = docs[target_idx]
    if not tokens:
        return {"slug": slug, "suggestions": []}

    idf = _idf([set(d) for d in docs])
    page_meta = db.get_page_meta(workspace_id, slug)
    existing = {meta.normalize_tag(t) for t in (page_meta.tags if page_meta else [])}
    vocab = set(db.workspace_tags(workspace_id))

    counts = Counter(tokens)
    total = len(tokens)
    scores: dict[str, float] = {}
    for token, count in counts.items():
        tag = meta.normalize_tag(token)
        if not tag or tag in existing:
            continue
        score = (count / total) * idf.get(token, 1.0)
        if tag in vocab:
            score *= TAG_VOCAB_BOOST
        scores[tag] = max(scores.get(tag, 0.0), score)

    top = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]
    return {
        "slug": slug,
        "suggestions": [{"tag": tag, "score": round(score, 4)} for tag, score in top],
    }


# ── Extractive summary (TextRank) ────────────────────────────────────────────


def _sentences(body: str) -> list[str]:
    """Prose sentences from the body, dropping code, headings, tables, lists and images."""
    text = meta.strip_code(body)
    kept: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        lines = [ln.strip() for ln in para.splitlines()]
        prose = [ln for ln in lines if ln and not ln.startswith(("#", "|", ">", "-", "*", "!["))]
        if prose:
            kept.append(" ".join(prose))
    sentences = []
    for block in kept:
        for sent in _SENTENCE_RE.split(block):
            sent = sent.strip()
            if len(sent) >= MIN_SENTENCE_CHARS:
                sentences.append(sent)
    return sentences[:MAX_SUMMARY_SENTENCES]


def summarize(content: str, *, k: int = 3) -> dict:
    """TextRank over sentence-embedding similarity: the k most central sentences.

    Returned in their original order. Degrades to the first k sentences (`lead`) with
    semantic search off.
    """
    _, body = meta.parse_frontmatter(content or "")
    sentences = _sentences(body)
    if not sentences:
        return {"mode": "empty", "summary": []}
    if len(sentences) <= k:
        return {"mode": "lead", "summary": sentences}
    if not embeddings.semantic_enabled():
        return {"mode": "lead", "summary": sentences[:k]}

    vectors = embeddings.get_embedder().encode(sentences)
    sim = np.clip(vectors @ vectors.T, 0.0, None).astype(np.float64)
    np.fill_diagonal(sim, 0.0)
    scores = graph.pagerank(sim)
    top = sorted(int(i) for i in np.argsort(-scores)[:k])
    return {"mode": "textrank", "summary": [sentences[i] for i in top]}


# ── Workspace insights ───────────────────────────────────────────────────────


def _topic_clusters(workspace_id: int, *, max_clusters: int = 5) -> dict:
    """Group pages by topic (k-means over vectors), labelled by their top TF-IDF terms."""
    entries, mat = _page_vectors(
        db.workspace_chunk_vectors(workspace_id, embeddings.current_model_name(), meta.CHUNKER_ID)
    )
    if len(entries) < MIN_CLUSTER_PAGES:
        return {"mode": "semantic", "groups": []}
    k = min(max_clusters, max(2, len(entries) // 4))
    labels = graph.kmeans(mat, k)

    pages = {p.id: p for p in db.workspace_pages(workspace_id)}
    docs = {pid: tokenize(pages[pid].content) for pid, _, _ in entries if pid in pages}
    idf = _idf([set(d) for d in docs.values()])

    groups: list[dict] = []
    for cluster in sorted(set(labels.tolist())):
        members = [entries[i] for i in range(len(entries)) if labels[i] == cluster]
        counts: Counter[str] = Counter()
        for pid, _, _ in members:
            counts.update(docs.get(pid, []))
        total = sum(counts.values()) or 1
        ranked = sorted(counts, key=lambda t: (counts[t] / total) * idf.get(t, 1.0), reverse=True)
        groups.append(
            {
                "label": ranked[:3],
                "pages": [{"slug": slug, "title": title} for _, slug, title in members],
            }
        )
    groups.sort(key=lambda g: len(g["pages"]), reverse=True)
    return {"mode": "semantic", "groups": groups}


# ── Page type (rules) ────────────────────────────────────────────────────────

# No page in a workspace starts out typed, so there are no labelled examples to train on:
# the type comes from fixed clues in the title, the headings and the body, and every
# answer carries the clues that produced it so a person can overrule it.
# Words that fill a whole infrastructure wiki (arquitectura, repo, contenedor, systemd) are
# left out on purpose: measured on a real workspace they typed every page the same way.
TYPE_CLUES = {
    "Incident": (
        "incidente",
        "incident",
        "postmortem",
        "post-mortem",
        "causa raíz",
        "causa raiz",
        "root cause",
        "línea de tiempo",
        "linea de tiempo",
        "timeline",
        "impacto",
    ),
    "Runbook": (
        "runbook",
        "procedimiento",
        "paso a paso",
        "troubleshooting",
        "cómo ",
        "como actualizar",
        "how to",
        "restaurar",
        "rollback",
        "checklist",
        "renovación",
    ),
    "Decision": (
        "decisión",
        "decision",
        "adr",
        "alternativas",
        "trade-off",
        "consecuencias",
        "se decidió",
        "rationale",
    ),
    "Project": (
        "proyecto",
        "project",
        "roadmap",
        "componentes",
        "objetivo",
    ),
    "Service": (
        "servicio",
        "service",
        "endpoint",
        "healthcheck",
        "despliegue",
    ),
}
TYPE_MIN_SCORE = 5
TYPE_MIN_MARGIN = 3  # two close candidates mean the clues do not decide: no opinion


def suggest_type(workspace_id: int, slug: str) -> dict | None:
    """Candidate page types from clues in the title (x3), headings (x2) and body (x1, at
    most 3 hits per clue). A page that already declares `type:` just reports it."""
    page = db.get_page(slug, workspace_id)
    if page is None:
        return None
    declared = meta.page_type(page.content)
    if declared:
        return {"slug": slug, "mode": "frontmatter", "type": declared, "candidates": []}
    _, body = meta.parse_frontmatter(page.content)
    body = meta.strip_code(body).lower()
    title = page.title.lower()
    headings = " ".join(re.findall(r"^#+\s+(.*)$", body, re.MULTILINE))
    candidates = []
    for kind, clues in TYPE_CLUES.items():
        score = 0
        seen = []
        for clue in clues:
            points = 3 * (clue in title) + 2 * (clue in headings) + min(body.count(clue), 3)
            if points:
                score += points
                seen.append(clue.strip())
        if score >= TYPE_MIN_SCORE:
            candidates.append({"type": kind, "score": score, "clues": seen})
    candidates.sort(key=lambda c: c["score"], reverse=True)
    decided = bool(candidates) and (
        len(candidates) == 1 or candidates[0]["score"] - candidates[1]["score"] >= TYPE_MIN_MARGIN
    )
    return {
        "slug": slug,
        "mode": "rules",
        "type": candidates[0]["type"] if decided else None,
        "candidates": candidates[:3],
    }


# ── Stale pages ──────────────────────────────────────────────────────────────

STALE_DAYS = 30
# A page linked with more than this many others is an index or a report: saving it says
# nothing about each page it cites, so it never counts as the neighbour that moved on.
STALE_HUB_DEGREE = 8
STALE_MIN_NEIGHBOURS = 2  # one newer neighbour is a coincidence; two are a pattern


def stale_pages(workspace_id: int, *, k: int = 10) -> list[dict]:
    """Pages left behind by the ones they are linked with.

    A page is a candidate for review when a page that links to it, or that it links to,
    was saved at least STALE_DAYS after it, and at least STALE_MIN_NEIGHBOURS of them did.
    The page may be right, but its neighbours moved on without it. Hubs (see
    STALE_HUB_DEGREE) do not count as neighbours. Most behind first.
    """
    pages = db.workspace_pages(workspace_id)
    by_slug = {p.slug: p for p in pages}
    by_id = {p.id: p for p in pages}
    neighbours: dict[str, set[str]] = {p.slug: set() for p in pages}
    for edge in db.workspace_links(workspace_id):
        src = by_id.get(edge.src_page_id)
        if src is not None and edge.dst_slug in by_slug and edge.dst_slug != src.slug:
            neighbours[src.slug].add(edge.dst_slug)
            neighbours[edge.dst_slug].add(src.slug)
    out = []
    for page in pages:
        mine = datetime.fromisoformat(page.updated_at)
        newer = [
            (datetime.fromisoformat(by_slug[s].updated_at) - mine).days
            for s in neighbours[page.slug]
            if len(neighbours[s]) <= STALE_HUB_DEGREE
        ]
        lag = max(newer, default=0)
        behind = sum(1 for d in newer if d >= STALE_DAYS)
        if behind >= STALE_MIN_NEIGHBOURS:
            out.append(
                {
                    "slug": page.slug,
                    "title": page.title,
                    "updated_at": page.updated_at,
                    "days_behind": lag,
                    "newer_neighbours": behind,
                }
            )
    out.sort(key=lambda p: p["days_behind"], reverse=True)
    return out[:k]


def page_warnings(workspace_id: int, slug: str) -> list[dict]:
    """What to fix in a page just written, as {code, detail}: readability and its links.

    Advice, never a refusal: a link to a page still to be written is legitimate.
    """
    page = db.get_page(slug, workspace_id)
    if page is None:
        return []
    warnings = meta.readability_warnings(page.content)
    unresolved = db.unresolved_links(int(page.id or 0))
    if unresolved:
        warnings.append({"code": "unresolved_links", "detail": ", ".join(unresolved)})
    if not db.page_outgoing_links(int(page.id or 0)) and not db.backlinks(workspace_id, slug):
        warnings.append({"code": "unlinked_page", "detail": slug})
    return warnings


def workspace_insights(workspace_id: int) -> dict:
    """Workspace health: wikilink graph structure, plus duplicates and topic clusters."""
    insights = graph.link_insights(workspace_id)
    insights["stale"] = stale_pages(workspace_id)
    insights["invalid_metadata"] = [
        {"slug": p.slug, "title": p.title}
        for p in db.workspace_pages(workspace_id)
        if not frontmatter.is_valid(p.content)
    ]
    insights["readability"] = [
        {"slug": p.slug, "title": p.title, "warnings": warnings}
        for p in db.workspace_pages(workspace_id)
        if (warnings := meta.readability_warnings(p.content))
    ]
    insights["duplicates"] = find_duplicates(workspace_id)
    if embeddings.semantic_enabled():
        insights["clusters"] = _topic_clusters(workspace_id)
    else:
        insights["clusters"] = {"mode": "off", "groups": []}
    return insights
