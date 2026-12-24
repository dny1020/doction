"""Who checked a page, whether it is still current and what it cites.

Two kinds of claim never mix: what a page says about itself in its metadata ("declared")
and what this server saw an authenticated actor do ("observed"). Only the second sets a tier.
"""

import json
import re
from datetime import UTC, datetime

from app import db, frontmatter, meta

TIERS = ["unverified", "machine-confirmed", "human-reviewed"]

_FOOTNOTE_RE = re.compile(r"\[\^([^\]\s]{1,100})\](?!:)")
_FOOTNOTE_DEFINITION_RE = re.compile(r"^[ ]{0,3}\[\^[^\]\s]{1,100}\]:")
_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.+)$")
_FENCE_RE = re.compile(r"^[ ]{0,3}(```|~~~)")
_PASSAGE_CHARS = 300


def _instant(value) -> datetime | None:
    """A date or timestamp in UTC; a bare date is the start of that day. None if unreadable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _is_absent(value) -> bool:
    return not value or value in ("null", "~")


def freshness(front: dict, now: datetime) -> str:
    """Whether the page asked to be checked again by now (`stale_after`)."""
    value = front.get("stale_after")
    if _is_absent(value):
        return "unknown"
    limit = _instant(value)
    if limit is None:
        return "malformed"
    return "stale" if now >= limit else "fresh"


def validity(front: dict, now: datetime) -> str:
    """Whether the facts hold now, according to `valid_from` and `valid_until`."""
    start, end = front.get("valid_from"), front.get("valid_until")
    if _is_absent(start) and _is_absent(end):
        return "unspecified"
    since = until = None
    if not _is_absent(start):
        since = _instant(start)
        if since is None:
            return "malformed"
    if not _is_absent(end):
        until = _instant(end)
        if until is None:
            return "malformed"
    if since and now < since:
        return "not_yet"
    if until and now > until:
        return "expired"
    return "current"


def sources(front: dict) -> list[dict]:
    """The entries of `sources` that name a resource."""
    value = front.get("sources")
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict) and entry.get("resource")]


def citations(content: str) -> list[dict]:
    """Every footnote reference in the text, with its section and the line that carries it."""
    _, body = frontmatter.split(content)
    found = []
    section = ""
    fence = ""
    for line in body.splitlines():
        mark = _FENCE_RE.match(line)
        if mark:
            if not fence:
                fence = mark.group(1)
            elif fence == mark.group(1):
                fence = ""
            continue
        if fence or _FOOTNOTE_DEFINITION_RE.match(line):
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            section = heading.group(1).strip()
        for label in dict.fromkeys(_FOOTNOTE_RE.findall(meta.strip_code(line))):
            found.append(
                {"source_id": label, "section": section, "passage": line.strip()[:_PASSAGE_CHARS]}
            )
    return found


def _tier(verifications: list[dict]) -> tuple[str, str | None]:
    """(tier, date of the latest check that earns it), from checks of the current text."""
    if not verifications:
        return "unverified", None
    people = [v for v in verifications if v["actor_kind"] == "human"]
    tier = "human-reviewed" if people else "machine-confirmed"
    return tier, max(v["created_at"] for v in people or verifications)


def _block(row: dict, verifications: list[dict], now: datetime) -> dict:
    front = json.loads(row["frontmatter_json"] or "{}")
    tier, verified_at = _tier(verifications)
    basis = "none"
    if verifications:
        basis = "observed"
    elif front.get("verified"):
        basis = "declared"
    status = meta.normalize_status(front.get("status"))
    return {
        "tier": tier,
        "basis": basis,
        "verified_at": verified_at,
        "declared_by": row["actor"],
        "declared_by_kind": row["actor_kind"] or "unknown",
        "status": status,
        "archived": status == "archived",
        "validity": validity(front, now),
        "freshness": freshness(front, now),
        "sources": len(sources(front)),
    }


def blocks(workspace_id: int, slugs) -> dict[str, dict]:
    """Slug to {revision, trust} for live pages, in a constant number of queries."""
    slugs = list(slugs)
    if not slugs:
        return {}
    with db.connect() as conn:
        pages = conn.execute(
            "SELECT p.id, p.slug, p.revision, p.content, m.frontmatter_json, r.actor, "
            "r.actor_kind FROM pages p LEFT JOIN page_meta m ON m.page_id = p.id "
            "LEFT JOIN knowledge_revisions r ON r.page_id = p.id AND r.revision = p.revision "
            "WHERE p.workspace_id = %s AND p.deleted_at IS NULL AND p.slug = ANY(%s)",
            (workspace_id, slugs),
        ).fetchall()
        rows = conn.execute(
            "SELECT page_id, content_hash, actor_kind, created_at FROM knowledge_verifications "
            "WHERE page_id = ANY(%s) AND withdrawn_at IS NULL",
            ([p["id"] for p in pages],),
        ).fetchall()
    by_page: dict[int, list[dict]] = {}
    for row in rows:
        by_page.setdefault(row["page_id"], []).append(row)

    now = datetime.now(UTC)
    result = {}
    for page in pages:
        checks = by_page.get(page["id"], [])
        if checks:
            current = db.content_hash(page["content"])
            checks = [c for c in checks if c["content_hash"] == current]
        result[page["slug"]] = {
            "revision": page["revision"],
            "trust": _block(page, checks, now),
        }
    return result


def attach(workspace_id: int, items: list[dict]) -> list[dict]:
    """Add revision and trust to results that carry a `slug`."""
    found = blocks(workspace_id, {item["slug"] for item in items})
    return [{**item, **found.get(item["slug"], {})} for item in items]


def verify(user_id: int, args: dict) -> dict:
    """Record, or withdraw, the caller's check of the text they read."""
    from app import access
    from app.knowledge import page_for

    ws, page = page_for(user_id, args)
    expected = args.get("expected_revision")
    if type(expected) is not int:
        raise ValueError("expected_revision is required: verify the revision you read")
    note = args.get("note", "")
    if not isinstance(note, str) or len(note) > 2000:
        raise ValueError("note must be text of at most 2000 characters")
    withdraw = args.get("withdraw", False)
    if not isinstance(withdraw, bool):
        raise ValueError("withdraw must be a boolean")
    actor = access.actor.get() or f"user:{user_id}"
    with db.connect() as conn:
        row = conn.execute(
            "SELECT revision, content FROM pages WHERE id = %s AND deleted_at IS NULL FOR UPDATE",
            (page.id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Page not found: {page.slug}")
        if row["revision"] != expected:
            raise db.RevisionConflict("Page changed; read it again before verifying")
        current = db.content_hash(row["content"])
        if withdraw:
            withdrawn = conn.execute(
                "UPDATE knowledge_verifications SET withdrawn_at = %s WHERE page_id = %s "
                "AND content_hash = %s AND actor = %s AND withdrawn_at IS NULL",
                (db._now(), page.id, current, actor),
            )
            if withdrawn.rowcount == 0:
                raise ValueError("You have no verification of this text to withdraw")
        else:
            conn.execute(
                "INSERT INTO knowledge_verifications "
                "(page_id, revision, content_hash, actor, actor_kind, note, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (page.id, expected, current, actor, access.actor_kind.get(), note, db._now()),
            )
    return {"slug": page.slug, **blocks(int(ws.id), [page.slug])[page.slug]}


def provenance(user_id: int, args: dict) -> dict:
    """Where a page comes from: authorship, checks, files, sources and derivations."""
    from app.knowledge import bounded, page_for, relations

    ws, page = page_for(user_id, args)
    limit = bounded(args.get("limit"), 50, 100)
    front, _ = meta.parse_frontmatter(page.content)
    current = db.content_hash(page.content)
    with db.connect() as conn:
        checks = conn.execute(
            "SELECT revision, content_hash, actor, actor_kind, note, created_at, withdrawn_at "
            "FROM knowledge_verifications WHERE page_id = %s ORDER BY id DESC LIMIT %s",
            (page.id, limit),
        ).fetchall()
    for check in checks:
        check["current"] = check.pop("content_hash") == current and check["withdrawn_at"] is None

    declared = sources(front)
    known = {entry.get("id") for entry in declared if isinstance(entry.get("id"), str)}
    cited = citations(page.content)
    for citation in cited:
        citation["resolved"] = citation["source_id"] in known

    derivations = [r for r in relations(int(ws.id), page.id) if r["kind"] == "derived_from"]
    return {
        "slug": page.slug,
        **blocks(int(ws.id), [page.slug])[page.slug],
        "verifications": checks,
        "origins": db.page_origins(page.id),
        "sources": declared,
        "citations": cited[:limit],
        "citations_truncated": len(cited) > limit,
        # Written by whoever edited the page; this server cannot vouch for it.
        "declared": {
            key: front[key] for key in ("source", "generated", "verified") if front.get(key)
        },
        "derived_from": [r["target"] for r in derivations if r["source_id"] == page.id],
        "derivatives": [r["source"] for r in derivations if r["target_id"] == page.id],
    }
