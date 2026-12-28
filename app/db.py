import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import LiteralString
from urllib.parse import urlsplit, urlunsplit

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from app import access, frontmatter, graph_contract, meta
from app.avatar import normalize_color
from app.models import (
    ApiToken,
    ChunkVector,
    Delivery,
    EmbedTarget,
    ExtractedPage,
    LinkEdge,
    Member,
    Mention,
    Page,
    PageMeta,
    PageNode,
    PageRef,
    PendingDelivery,
    RelatedPage,
    SearchHit,
    SnippetPart,
    UploadHit,
    User,
    Webhook,
    Workspace,
)

logger = logging.getLogger(__name__)

DEFAULT_DATABASE_URL = "postgresql://doction:doction@localhost:5432/doction"
DEFAULT_DATA_DIR = "data"
DEFAULT_WORKSPACE_NAME = "Personal"
DEFAULT_WORKSPACE_SLUG = "personal"

_pool: ConnectionPool[Connection[DictRow]] | None = None
_pool_lock = threading.Lock()


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def masked_database_url() -> str:
    """`database_url()` with the credentials stripped, safe to log."""
    parts = urlsplit(database_url())
    if parts.password is None:
        return urlunsplit(parts)
    host = f"{parts.hostname or ''}"
    if parts.port:
        host += f":{parts.port}"
    netloc = f"{parts.username}:***@{host}" if parts.username else f"***@{host}"
    return urlunsplit(parts._replace(netloc=netloc))


def data_dir() -> Path:
    """Where the page git repo and the uploads live; unrelated to the database."""
    d = Path(os.environ.get("DATA_DIR", DEFAULT_DATA_DIR))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get_pool() -> ConnectionPool[Connection[DictRow]]:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(
                    database_url(),
                    min_size=1,
                    max_size=10,
                    # `connection_class` repeats the kwargs row_factory, but it is what
                    # types rows as dicts rather than tuples for the checker.
                    connection_class=Connection[DictRow],
                    kwargs={"row_factory": dict_row},
                    open=True,
                    # Check the connection on checkout, so a Postgres restart
                    # reconnects instead of failing until dead connections recycle.
                    check=ConnectionPool[Connection[DictRow]].check_connection,
                )
    return _pool


def connect():
    """A pooled connection: commits on exit, rolls back on exception."""
    return _get_pool().connection()


def reset_pool() -> None:
    """Close the current pool; the next connect() builds a new one. Tests only."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ── Rows to dataclasses ──────────────────────────────────────────────────────


def _to_user(row: dict) -> User:
    return User(
        id=row["id"],
        email=row["email"],
        password_hash=row["password_hash"],
        created_at=row["created_at"],
        display_name=row.get("display_name"),
        avatar_color=normalize_color(row.get("avatar_color")),
        token_version=row.get("token_version") or 0,
    )


def _to_workspace(row: dict) -> Workspace:
    return Workspace(
        id=row["id"],
        slug=row["slug"],
        name=row["name"],
        role=row.get("role"),
        user_id=row.get("user_id"),
        created_at=row.get("created_at"),
    )


def _to_page(row: dict) -> Page:
    return Page(
        id=row.get("id"),
        slug=row.get("slug", ""),
        title=row.get("title", ""),
        content=row.get("content", ""),
        user_id=row.get("user_id"),
        workspace_id=row.get("workspace_id"),
        parent_id=row.get("parent_id"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
        git_commit=row.get("git_commit"),
        revision=row.get("revision", 1),
        git_revision=row.get("git_revision"),
        embed_dirty=row.get("embed_dirty"),
        updated_by=row.get("updated_by"),
        deleted_at=row.get("deleted_at"),
        parent_slug=row.get("parent_slug"),
        parent_title=row.get("parent_title"),
        updated_by_email=row.get("updated_by_email"),
        updated_by_name=row.get("updated_by_name"),
    )


# ── Schema ───────────────────────────────────────────────────────────────────
# The final shape, with no migration ladder. `search_vector` is a generated column,
# so Postgres keeps it in sync without triggers.
SCHEMA_STATEMENTS: list[LiteralString] = [
    """
    CREATE TABLE IF NOT EXISTS users (
        id            BIGSERIAL PRIMARY KEY,
        email         TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        display_name  TEXT,
        avatar_color  TEXT,
        token_version INTEGER NOT NULL DEFAULT 0
    )
    """,
    # For databases predating token_version.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0",
    """
    CREATE TABLE IF NOT EXISTS workspaces (
        id         BIGSERIAL PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        slug       TEXT NOT NULL UNIQUE,
        name       TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_members (
        workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role         TEXT NOT NULL DEFAULT 'member',
        created_at   TEXT NOT NULL,
        PRIMARY KEY (workspace_id, user_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS workspace_members_user_idx ON workspace_members(user_id)",
    """
    CREATE TABLE IF NOT EXISTS api_tokens (
        id           BIGSERIAL PRIMARY KEY,
        user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name         TEXT NOT NULL,
        token_hash   TEXT NOT NULL UNIQUE,
        created_at   TEXT NOT NULL,
        last_used_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pages (
        id            BIGSERIAL PRIMARY KEY,
        user_id       BIGINT REFERENCES users(id) ON DELETE CASCADE,
        workspace_id  BIGINT REFERENCES workspaces(id) ON DELETE CASCADE,
        parent_id     BIGINT REFERENCES pages(id)
                      ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED,
        slug          TEXT NOT NULL,
        title         TEXT NOT NULL,
        content       TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        updated_at    TEXT NOT NULL,
        git_commit    TEXT,
        embed_dirty   INTEGER NOT NULL DEFAULT 1,
        updated_by    BIGINT REFERENCES users(id),
        deleted_at    TEXT,
        search_vector tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('doction', coalesce(title, '')), 'A') ||
            setweight(to_tsvector('doction', coalesce(content, '')), 'B')
        ) STORED
    )
    """,
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS graph_required BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 1",
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS git_revision BIGINT",
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS idempotency_key TEXT",
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS request_hash TEXT",
    "CREATE UNIQUE INDEX IF NOT EXISTS pages_idempotency_idx "
    "ON pages(workspace_id, idempotency_key)",
    "ALTER TABLE api_tokens ADD COLUMN IF NOT EXISTS policy_json TEXT",
    """CREATE TABLE IF NOT EXISTS knowledge_relations (
        id BIGSERIAL PRIMARY KEY,
        source_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        target_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL,
        created_at TEXT NOT NULL, UNIQUE (source_id, target_id, kind)
    )""",
    "CREATE INDEX IF NOT EXISTS knowledge_relations_target_idx ON knowledge_relations(target_id)",
    "ALTER TABLE knowledge_relations ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 1",
    (
        "ALTER TABLE knowledge_relations ADD COLUMN IF NOT EXISTS provenance_json "
        "TEXT NOT NULL DEFAULT '{}'"
    ),
    """CREATE TABLE IF NOT EXISTS knowledge_relation_history (
        id BIGSERIAL PRIMARY KEY, workspace_id BIGINT NOT NULL REFERENCES workspaces(id),
        source_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        target_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        relation_id BIGINT, action TEXT NOT NULL, snapshot_json TEXT NOT NULL,
        actor TEXT NOT NULL, recorded_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS knowledge_relation_proposals (
        id BIGSERIAL PRIMARY KEY, source_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        target_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, evidence TEXT NOT NULL, provenance_json TEXT NOT NULL DEFAULT '{}',
        actor TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        resolved_by TEXT, resolved_at TEXT, UNIQUE(source_id, target_id, kind)
    )""",
    """CREATE TABLE IF NOT EXISTS knowledge_revisions (
        page_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
        actor TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY (page_id, revision)
    )""",
    (
        "ALTER TABLE knowledge_revisions ADD COLUMN IF NOT EXISTS actor_kind "
        "TEXT NOT NULL DEFAULT 'unknown'"
    ),
    # NULL on revisions written before the column; it can be computed from their content.
    "ALTER TABLE knowledge_revisions ADD COLUMN IF NOT EXISTS content_hash TEXT",
    """CREATE TABLE IF NOT EXISTS knowledge_verifications (
        id BIGSERIAL PRIMARY KEY, page_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL, content_hash TEXT NOT NULL, actor TEXT NOT NULL,
        actor_kind TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
        withdrawn_at TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS idx_knowledge_verifications_page
        ON knowledge_verifications(page_id)""",
    # The imported file itself is not kept: its hash is enough to recognise a copy.
    """CREATE TABLE IF NOT EXISTS source_documents (
        id BIGSERIAL PRIMARY KEY,
        workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        sha256 TEXT NOT NULL, filename TEXT NOT NULL, media_type TEXT NOT NULL,
        size BIGINT NOT NULL, converter TEXT NOT NULL, converter_version TEXT NOT NULL,
        actor TEXT NOT NULL, actor_kind TEXT NOT NULL, imported_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_source_documents_hash
        ON source_documents(workspace_id, sha256)""",
    """CREATE TABLE IF NOT EXISTS page_origins (
        page_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        source_document_id BIGINT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL, PRIMARY KEY (page_id, source_document_id)
    )""",
    # An imported OKF bundle. Pages keep where they were and what they said, to be exported
    # untouched if nobody edits them; everything else is stored whole.
    """CREATE TABLE IF NOT EXISTS okf_files (
        workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        path TEXT NOT NULL, page_id BIGINT UNIQUE REFERENCES pages(id) ON DELETE CASCADE,
        content BYTEA, title TEXT, sha256 TEXT, body_hash TEXT,
        PRIMARY KEY (workspace_id, path)
    )""",
    (
        "ALTER TABLE knowledge_relation_history ADD COLUMN IF NOT EXISTS actor_kind "
        "TEXT NOT NULL DEFAULT 'unknown'"
    ),
    """INSERT INTO knowledge_revisions (page_id, revision, title, content, actor, recorded_at)
        SELECT id, revision, title, content, 'legacy:user:' || COALESCE(updated_by, user_id)::text,
               updated_at FROM pages WHERE COALESCE(updated_by, user_id) IS NOT NULL
        ON CONFLICT DO NOTHING""",
    "CREATE UNIQUE INDEX IF NOT EXISTS pages_workspace_slug_idx ON pages(workspace_id, slug)",
    "CREATE INDEX IF NOT EXISTS pages_user_idx ON pages(user_id)",
    "CREATE INDEX IF NOT EXISTS pages_parent_idx ON pages(parent_id)",
    "CREATE INDEX IF NOT EXISTS pages_search_idx ON pages USING GIN(search_vector)",
    """
    CREATE TABLE IF NOT EXISTS page_meta (
        page_id          BIGINT PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
        type             TEXT,
        frontmatter_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "ALTER TABLE page_meta ADD COLUMN IF NOT EXISTS parser TEXT NOT NULL DEFAULT ''",
    """
    CREATE TABLE IF NOT EXISTS page_tags (
        id      BIGSERIAL PRIMARY KEY,
        page_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        tag     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS page_tags_tag_idx ON page_tags(tag)",
    "CREATE INDEX IF NOT EXISTS page_tags_page_idx ON page_tags(page_id)",
    """
    CREATE TABLE IF NOT EXISTS page_links (
        id           BIGSERIAL PRIMARY KEY,
        src_page_id  BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        dst_slug     TEXT NOT NULL,
        workspace_id BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS page_links_dst_idx ON page_links(workspace_id, dst_slug)",
    # dst_slug is kept alongside the resolved page because it is the only
    # representation a broken link has, and a broken link is information.
    (
        "ALTER TABLE page_links ADD COLUMN IF NOT EXISTS dst_page_id BIGINT "
        "REFERENCES pages(id) ON DELETE SET NULL"
    ),
    "CREATE INDEX IF NOT EXISTS page_links_dst_page_idx ON page_links(dst_page_id)",
    # Idempotent backfill: resolve links that already existed.
    """
    UPDATE page_links l SET dst_page_id = p.id
    FROM pages p
    WHERE l.dst_page_id IS NULL
      AND p.workspace_id = l.workspace_id
      AND p.slug = l.dst_slug
      AND p.deleted_at IS NULL
    """,
    # An old slug resolves forever, so renaming never breaks [[wikilinks]] already
    # written in other pages' markdown.
    """
    CREATE TABLE IF NOT EXISTS page_aliases (
        workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        slug         TEXT   NOT NULL,
        page_id      BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        created_at   TEXT   NOT NULL,
        PRIMARY KEY (workspace_id, slug)
    )
    """,
    "CREATE INDEX IF NOT EXISTS page_aliases_page_idx ON page_aliases(page_id)",
    # Outgoing webhooks. Deliveries queue in a table, not in memory, so a dead
    # receiver or a restart loses no events.
    """
    CREATE TABLE IF NOT EXISTS webhooks (
        id              BIGSERIAL PRIMARY KEY,
        workspace_id    BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        url             TEXT   NOT NULL,
        secret          TEXT   NOT NULL,
        events          TEXT   NOT NULL DEFAULT '',
        active          BOOLEAN NOT NULL DEFAULT TRUE,
        created_at      TEXT   NOT NULL,
        last_status     TEXT,
        last_attempt_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS webhooks_ws_idx ON webhooks(workspace_id)",
    """
    CREATE TABLE IF NOT EXISTS webhook_deliveries (
        id              BIGSERIAL PRIMARY KEY,
        webhook_id      BIGINT NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
        event           TEXT   NOT NULL,
        payload_json    TEXT   NOT NULL,
        attempts        INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT   NOT NULL,
        delivered_at    TEXT,
        last_error      TEXT
    )
    """,
    # The worker looks for pending rows by (delivered_at IS NULL, next_attempt_at).
    (
        "CREATE INDEX IF NOT EXISTS webhook_deliveries_due_idx "
        "ON webhook_deliveries(next_attempt_at) WHERE delivered_at IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS page_links_src_idx ON page_links(src_page_id)",
    """
    CREATE TABLE IF NOT EXISTS page_chunks (
        id           BIGSERIAL PRIMARY KEY,
        page_id      BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        workspace_id BIGINT NOT NULL,
        ord          INTEGER NOT NULL,
        text         TEXT NOT NULL,
        vector       BYTEA NOT NULL,
        model        TEXT NOT NULL,
        created_at   TEXT NOT NULL
    )
    """,
    # ADD COLUMN IF NOT EXISTS because page_chunks already exists on any live
    # deployment, and the CREATE above will not touch a table that is already there.
    "ALTER TABLE page_chunks ADD COLUMN IF NOT EXISTS path TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE page_chunks ADD COLUMN IF NOT EXISTS chunker TEXT NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS page_chunks_ws_idx ON page_chunks(workspace_id)",
    "CREATE INDEX IF NOT EXISTS page_chunks_page_idx ON page_chunks(page_id)",
    """
    CREATE TABLE IF NOT EXISTS upload_texts (
        name          TEXT NOT NULL,
        workspace_id  BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id       BIGINT REFERENCES users(id) ON DELETE SET NULL,
        text          TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        search_vector tsvector GENERATED ALWAYS AS (
            to_tsvector('doction', coalesce(text, ''))
        ) STORED,
        PRIMARY KEY (name, workspace_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS upload_texts_search_idx ON upload_texts USING GIN(search_vector)",
    """CREATE TABLE IF NOT EXISTS reminders (
        id BIGSERIAL PRIMARY KEY,
        workspace_id BIGINT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        title TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
        due_date DATE, due_at TIMESTAMPTZ, timezone TEXT NOT NULL,
        assignee_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
        created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
        actor TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending', 'completed', 'cancelled')),
        revision BIGINT NOT NULL DEFAULT 1,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        idempotency_key TEXT, request_hash TEXT,
        UNIQUE(workspace_id, idempotency_key),
        CHECK ((due_date IS NULL) <> (due_at IS NULL))
    )""",
    "ALTER TABLE reminders ADD COLUMN IF NOT EXISTS notification_generation "
    "BIGINT NOT NULL DEFAULT 1",
    "CREATE INDEX IF NOT EXISTS reminders_notify_assignee_idx "
    "ON reminders(assignee_id) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS reminders_pending_idx "
    "ON reminders(workspace_id, assignee_id, status)",
    """CREATE TABLE IF NOT EXISTS reminder_pages (
        reminder_id BIGINT NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
        page_id BIGINT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        PRIMARY KEY(reminder_id, page_id)
    )""",
    "CREATE INDEX IF NOT EXISTS reminder_pages_page_idx ON reminder_pages(page_id)",
    """CREATE TABLE IF NOT EXISTS notification_settings (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        enabled BOOLEAN NOT NULL DEFAULT FALSE, ntfy_url TEXT NOT NULL DEFAULT '',
        ntfy_token TEXT NOT NULL DEFAULT '', date_only_time TIME NOT NULL DEFAULT '09:00'
    )""",
    """CREATE TABLE IF NOT EXISTS reminder_notifications (
        id BIGSERIAL PRIMARY KEY,
        reminder_id BIGINT NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
        generation BIGINT NOT NULL,
        assignee_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending', 'sent', 'failed', 'cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        delivered_at TIMESTAMPTZ, last_error TEXT, message_id TEXT,
        UNIQUE(reminder_id, generation)
    )""",
    "CREATE INDEX IF NOT EXISTS reminder_notifications_due_idx "
    "ON reminder_notifications(next_attempt_at) WHERE status = 'pending'",
    """CREATE TABLE IF NOT EXISTS reminder_revisions (
        reminder_id BIGINT NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL, payload_json TEXT NOT NULL,
        PRIMARY KEY(reminder_id, revision)
    )""",
]


def _unique_workspace_slug(
    conn,
    base: str,
    *,
    ignore_id: int | None = None,
) -> str:
    """Globally unique slug: it is also the directory name in the git repo."""
    candidate = base
    suffix = 1
    while True:
        row = conn.execute(
            "SELECT id FROM workspaces WHERE slug = %s",
            (candidate,),
        ).fetchone()
        if row is None or row["id"] == ignore_id:
            return candidate
        suffix += 1
        candidate = f"{base}-{suffix}"


def _ensure_default_workspaces(conn) -> None:
    missing = conn.execute("""
        SELECT u.id
        FROM users u
        LEFT JOIN workspaces w ON w.user_id = u.id
        GROUP BY u.id
        HAVING COUNT(w.id) = 0
        """).fetchall()
    for row in missing:
        user_id = int(row["id"])
        slug = _unique_workspace_slug(conn, DEFAULT_WORKSPACE_SLUG)
        conn.execute(
            "INSERT INTO workspaces (user_id, slug, name, created_at) VALUES (%s, %s, %s, %s)",
            (user_id, slug, DEFAULT_WORKSPACE_NAME, _now()),
        )


def _ensure_member_owners(conn) -> None:
    """Idempotent backfill: each workspace's creator becomes its 'owner' member."""
    conn.execute(
        """
        INSERT INTO workspace_members (workspace_id, user_id, role, created_at)
        SELECT w.id, w.user_id, 'owner', %s
        FROM workspaces w
        ON CONFLICT (workspace_id, user_id) DO NOTHING
        """,
        (_now(),),
    )


def _index_frontmatter(conn, page_id: int, content: str) -> None:
    """Rebuild a page's stored metadata and tags. Idempotent per page_id."""
    fm, _ = meta.parse_frontmatter(content)
    conn.execute("DELETE FROM page_meta WHERE page_id = %s", (page_id,))
    conn.execute(
        "INSERT INTO page_meta (page_id, type, frontmatter_json, parser) VALUES (%s, %s, %s, %s)",
        (
            page_id,
            meta.page_type(content),
            json.dumps(fm, ensure_ascii=False),
            frontmatter.PARSER_ID,
        ),
    )

    conn.execute("DELETE FROM page_tags WHERE page_id = %s", (page_id,))
    tags = [(page_id, tag) for tag in meta.extract_tags(content)]
    if tags:
        conn.cursor().executemany("INSERT INTO page_tags (page_id, tag) VALUES (%s, %s)", tags)


_SECTION_LINK_RE = re.compile(r"\[\[[^\]|\[]{0,200}#")


def _reindex_stale_frontmatter(conn) -> None:
    """Re-read pages indexed by another parser. Content and vectors stay as they are, and so
    do links, except on pages with a `[[page#section]]`: they were stored as a broken slug."""
    rows = conn.execute(
        "SELECT p.id, p.workspace_id, p.content "
        "FROM pages p LEFT JOIN page_meta m ON m.page_id = p.id "
        "WHERE m.parser IS DISTINCT FROM %s",
        (frontmatter.PARSER_ID,),
    ).fetchall()
    for row in rows:
        if _SECTION_LINK_RE.search(row["content"]):
            _index_page_meta(conn, int(row["id"]), int(row["workspace_id"]), row["content"])
        else:
            _index_frontmatter(conn, int(row["id"]), row["content"])
    if rows:
        logger.info("metadata re-read on %d pages: parser changed", len(rows))


def _bundle_links(conn, page_id: int, content: str) -> dict[str, str | None]:
    """Markdown links of a page imported from an OKF bundle, and the page each one opens.

    None when it leads to a file that is not a page. Empty for any other page.
    """
    row = conn.execute(
        "SELECT workspace_id, path FROM okf_files WHERE page_id = %s", (page_id,)
    ).fetchone()
    if row is None:
        return {}
    links = meta.extract_paths(content, row["path"])
    rows = conn.execute(
        "SELECT f.path, p.slug FROM okf_files f JOIN pages p ON p.id = f.page_id "
        "WHERE f.workspace_id = %s AND p.deleted_at IS NULL AND f.path = ANY(%s)",
        (row["workspace_id"], list(links.values())),
    ).fetchall()
    slugs = {r["path"]: r["slug"] for r in rows}
    return {target: slugs.get(path) for target, path in links.items()}


def bundle_links(page_id: int, content: str) -> dict[str, str | None]:
    with connect() as conn:
        return _bundle_links(conn, page_id, content)


def _index_page_meta(conn, page_id: int, workspace_id: int, content: str) -> None:
    """Rebuild a page's frontmatter, tags and links. Idempotent per page_id."""
    _index_frontmatter(conn, page_id, content)

    conn.execute("DELETE FROM page_links WHERE src_page_id = %s", (page_id,))
    seen: set[str] = set()
    edges: list[tuple[int, str, int, int, str, int, str]] = []
    imported = [slug for slug in _bundle_links(conn, page_id, content).values() if slug]
    for target in [*meta.extract_links(content), *imported]:
        dst = slugify(target)
        if dst not in seen:
            seen.add(dst)
            # The values repeat because the subquery looks for the target among
            # pages first and then among the aliases.
            edges.append((page_id, dst, workspace_id, workspace_id, dst, workspace_id, dst))
    if edges:
        # NULL when the target does not exist yet; create_page fills it in later.
        conn.cursor().executemany(
            """
            INSERT INTO page_links (src_page_id, dst_slug, workspace_id, dst_page_id)
            VALUES (
                %s, %s, %s,
                (SELECT id FROM pages
                 WHERE workspace_id = %s AND slug = %s AND deleted_at IS NULL
                 UNION ALL
                 SELECT page_id FROM page_aliases
                 WHERE workspace_id = %s AND slug = %s
                 LIMIT 1)
            )
            """,
            edges,
        )


# Accent folding before stemming. unaccent() is STABLE, so a generated column rejects it;
# inside a named configuration it is fine. English stemmer by measurement (evals/results/).
TS_CONFIG = "doction"
_TS_STEMMER = "english_stem"
_TS_WORD_TOKENS = "asciiword, asciihword, hword_asciipart, word, hword, hword_part"


def _ensure_text_search_config(conn) -> bool:
    """Create or update the `doction` configuration; True when its mapping changed.

    Without the `unaccent` extension the configuration falls back to the stemmer alone:
    search loses accent folding but the server still boots.
    """
    unaccent = True
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    except Exception:
        conn.rollback()
        unaccent = False
        logger.warning(
            "could not create the unaccent extension; %s has no accent folding "
            "(unaccented queries against accented pages will miss)",
            TS_CONFIG,
        )

    dictionaries = f"unaccent, {_TS_STEMMER}" if unaccent else _TS_STEMMER
    existing = conn.execute(
        """
        SELECT string_agg(d.dictname, ', ' ORDER BY m.mapseqno) AS dicts
        FROM pg_ts_config c
        JOIN pg_ts_config_map m ON m.mapcfg = c.oid
        JOIN pg_ts_dict d ON d.oid = m.mapdict
        JOIN ts_token_type(c.cfgparser) t ON t.tokid = m.maptokentype
        WHERE c.cfgname = %s AND t.alias = 'word'
        """,
        (TS_CONFIG,),
    ).fetchone()

    if existing is not None and existing["dicts"] == dictionaries:
        return False

    if existing is None or existing["dicts"] is None:
        conn.execute(f"CREATE TEXT SEARCH CONFIGURATION {TS_CONFIG} ( COPY = english )")
    conn.execute(
        f"ALTER TEXT SEARCH CONFIGURATION {TS_CONFIG} "
        f"ALTER MAPPING FOR {_TS_WORD_TOKENS} WITH {dictionaries}"
    )
    logger.info("search configuration %s -> %s", TS_CONFIG, dictionaries)
    return True


# Generated columns are computed on write, so a changed definition or configuration never
# reaches an existing database alone. Converging on boot also makes rollback work.
_SEARCH_VECTOR_COLUMNS = {
    "pages": (
        "setweight(to_tsvector('doction', coalesce(title, '')), 'A') || "
        "setweight(to_tsvector('doction', coalesce(content, '')), 'B')",
        "pages_search_idx",
    ),
    "upload_texts": (
        "to_tsvector('doction', coalesce(text, ''))",
        "upload_texts_search_idx",
    ),
}


def _converge_search_vectors(conn, *, force: bool) -> None:
    """Rebuild any `search_vector` column not built on the current configuration."""
    for table, (expression, index) in _SEARCH_VECTOR_COLUMNS.items():
        row = conn.execute(
            """
            SELECT pg_get_expr(d.adbin, d.adrelid) AS expr
            FROM pg_attrdef d
            JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum
            WHERE d.adrelid = %s::regclass AND a.attname = 'search_vector'
            """,
            (table,),
        ).fetchone()
        current = (row["expr"] if row else None) or ""
        if not force and f"'{TS_CONFIG}'" in current:
            continue
        # DROP COLUMN takes the GIN index with it, so it is recreated below.
        conn.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS search_vector")
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN search_vector tsvector "
            f"GENERATED ALWAYS AS ({expression}) STORED"
        )
        conn.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table} USING GIN(search_vector)")
        logger.info("rebuilt %s.search_vector on %s", table, TS_CONFIG)


def init_db() -> None:
    """Create the schema (idempotent) and run the defensive backfills."""
    with connect() as conn:
        mapping_changed = _ensure_text_search_config(conn)
        for stmt in SCHEMA_STATEMENTS:
            conn.execute(stmt)
        _converge_search_vectors(conn, force=mapping_changed)
        _ensure_default_workspaces(conn)
        _ensure_member_owners(conn)
        _reindex_stale_frontmatter(conn)


# A cost ceiling, not the ReDoS fix (that is meta.py's linear pattern). Here, not in the
# Pydantic models, because MCP calls create_page/update_page directly.
MAX_CONTENT_BYTES = 1024 * 1024


def _check_content_size(content: str) -> None:
    size = len(content.encode("utf-8"))
    if size > MAX_CONTENT_BYTES:
        raise ValueError(
            f"page content is {size:,} bytes, over the {MAX_CONTENT_BYTES:,}-byte limit"
        )


def slugify(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    return slug or "page"


def unique_slug(
    conn,
    base: str,
    *,
    workspace_id: int,
    ignore_id: int | None = None,
) -> str:
    """Unique slug within the workspace; collisions get -2, -3, ..."""
    candidate = base
    suffix = 1
    while True:
        # An alias holds a name as firmly as a live page does; otherwise a rename
        # could steal the slug from an old link that still resolves.
        row = conn.execute(
            """
            SELECT id FROM pages WHERE slug = %s AND workspace_id = %s
            UNION ALL
            SELECT page_id AS id FROM page_aliases WHERE slug = %s AND workspace_id = %s
            """,
            (candidate, workspace_id, candidate, workspace_id),
        ).fetchone()
        if row is None or row["id"] == ignore_id:
            return candidate
        suffix += 1
        candidate = f"{base}-{suffix}"


def create_user(email: str, password_hash: str) -> int:
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (%s, %s, %s) RETURNING id",
            (email, password_hash, _now()),
        ).fetchone()
        assert row is not None
        return int(row["id"])


def has_users() -> bool:
    """Whether any user exists yet, for the first-run flow."""
    with connect() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def get_user_by_email(email: str) -> User | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()
        return _to_user(row) if row else None


def get_user_by_id(user_id: int) -> User | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        return _to_user(row) if row else None


def update_user_profile(user_id: int, display_name: str | None, avatar_color: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE users SET display_name = %s, avatar_color = %s WHERE id = %s",
            (display_name or None, avatar_color or None, user_id),
        )


def update_user_password(user_id: int, password_hash: str) -> int:
    """Change the password and bump token_version, invalidating every JWT issued before.

    Returns the new version, so the current session can be reissued.
    """
    with connect() as conn:
        row = conn.execute(
            "UPDATE users SET password_hash = %s, token_version = token_version + 1 "
            "WHERE id = %s RETURNING token_version",
            (password_hash, user_id),
        ).fetchone()
        return int(row["token_version"]) if row else 0


def list_workspaces(user_id: int) -> list[Workspace]:
    """Workspaces the user is a member of, own and shared, each with their role."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT w.id, w.slug, w.name, m.role
            FROM workspaces w
            JOIN workspace_members m ON m.workspace_id = w.id
            WHERE m.user_id = %s
            ORDER BY w.created_at, w.id
            """,
            (user_id,),
        ).fetchall()
        return [_to_workspace(row) for row in rows]


def get_workspace_by_slug(user_id: int, slug: str) -> Workspace | None:
    """Resolve a workspace by slug, only if the user is a member."""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT w.id, w.slug, w.name, m.role
            FROM workspaces w
            JOIN workspace_members m ON m.workspace_id = w.id
            WHERE m.user_id = %s AND w.slug = %s
            """,
            (user_id, slug),
        ).fetchone()
        return _to_workspace(row) if row else None


def create_workspace(user_id: int, name: str) -> str:
    name = name.strip() or "Workspace"
    base = slugify(name)
    now = _now()
    with connect() as conn:
        slug = _unique_workspace_slug(conn, base)
        row = conn.execute(
            "INSERT INTO workspaces (user_id, slug, name, created_at) VALUES (%s, %s, %s, %s) "
            "RETURNING id",
            (user_id, slug, name, now),
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role, created_at) "
            "VALUES (%s, %s, 'owner', %s) ON CONFLICT (workspace_id, user_id) DO NOTHING",
            (int(row["id"]), user_id, now),
        )
        return slug


def rename_workspace(user_id: int, slug: str, name: str) -> bool:
    name = name.strip()
    if not name:
        return False
    with connect() as conn:
        cur = conn.execute(
            "UPDATE workspaces SET name = %s WHERE user_id = %s AND slug = %s",
            (name, user_id, slug),
        )
        return cur.rowcount > 0


def delete_workspace(user_id: int, slug: str) -> bool:
    """Delete the workspace and its pages; refuses to delete the last one."""
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM workspaces WHERE user_id = %s", (user_id,)
        ).fetchone()
        assert total is not None
        if total["n"] <= 1:
            return False
        ws = conn.execute(
            "SELECT id FROM workspaces WHERE user_id = %s AND slug = %s",
            (user_id, slug),
        ).fetchone()
        if ws is None:
            return False
        conn.execute("DELETE FROM pages WHERE workspace_id = %s", (ws["id"],))
        conn.execute("DELETE FROM workspaces WHERE id = %s", (ws["id"],))
        return True


def get_member_role(user_id: int, workspace_id: int) -> str | None:
    """The user's role in the workspace ('owner' | 'member'), or None if not a member."""
    with connect() as conn:
        row = conn.execute(
            "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
            (workspace_id, user_id),
        ).fetchone()
        return row["role"] if row else None


def add_workspace_member(workspace_id: int, user_id: int, role: str = "member") -> None:
    role = role if role in ("owner", "member") else "member"
    with connect() as conn:
        conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role, created_at) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (workspace_id, user_id) DO NOTHING",
            (workspace_id, user_id, role, _now()),
        )


def remove_workspace_member(workspace_id: int, user_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
            (workspace_id, user_id),
        )
        return cur.rowcount > 0


def list_workspace_members(workspace_id: int) -> list[Member]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT u.id AS user_id, u.email, u.display_name, m.role, m.created_at
            FROM workspace_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.workspace_id = %s
            ORDER BY (m.role = 'owner') DESC, m.created_at, u.id
            """,
            (workspace_id,),
        ).fetchall()
        return [
            Member(
                user_id=row["user_id"],
                email=row["email"],
                display_name=row["display_name"],
                role=row["role"],
                created_at=row["created_at"],
            )
            for row in rows
        ]


def ensure_default_workspace(user_id: int) -> Workspace:
    with connect() as conn:
        workspace = conn.execute(
            "SELECT id, slug, name FROM workspaces WHERE user_id = %s ORDER BY id LIMIT 1",
            (user_id,),
        ).fetchone()
        if workspace is None:
            now = _now()
            slug = _unique_workspace_slug(conn, DEFAULT_WORKSPACE_SLUG)
            row = conn.execute(
                "INSERT INTO workspaces (user_id, slug, name, created_at) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (user_id, slug, DEFAULT_WORKSPACE_NAME, now),
            ).fetchone()
            assert row is not None
            conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role, created_at) "
                "VALUES (%s, %s, 'owner', %s) ON CONFLICT (workspace_id, user_id) DO NOTHING",
                (int(row["id"]), user_id, now),
            )
            workspace = conn.execute(
                "SELECT id, slug, name FROM workspaces WHERE user_id = %s AND slug = %s",
                (user_id, slug),
            ).fetchone()
        if workspace is None:
            raise RuntimeError("Failed to create default workspace")
        conn.execute(
            "UPDATE pages SET workspace_id = %s WHERE user_id = %s AND workspace_id IS NULL",
            (workspace["id"], user_id),
        )
        return _to_workspace(workspace)


def claim_unowned_pages(user_id: int, workspace_id: int) -> int:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE pages SET user_id = %s, workspace_id = %s WHERE user_id IS NULL",
            (user_id, workspace_id),
        )
        return cur.rowcount


def list_pages_tree(workspace_id: int) -> list[PageNode]:
    """Flat DFS list carrying `depth`, for rendering the sidebar tree."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT p.id, p.slug, p.title, p.parent_id FROM pages p "
            "WHERE p.workspace_id = %s AND p.deleted_at IS NULL "
            "ORDER BY p.created_at, p.id",
            (workspace_id,),
        ).fetchall()

    by_id = {}
    for r in rows:
        by_id[r["id"]] = r
    children: dict[int, list] = {}
    roots = []
    for r in rows:
        pid = r["parent_id"]
        if pid is None or pid not in by_id:
            roots.append(r)
        else:
            children.setdefault(int(pid), []).append(r)

    result: list[PageNode] = []

    def _dfs(node, depth: int) -> None:
        result.append(PageNode(slug=node["slug"], title=node["title"], depth=depth))
        for child in children.get(int(node["id"]), []):
            _dfs(child, depth + 1)

    for root in roots:
        _dfs(root, 0)

    return result


def get_page(slug: str, workspace_id: int) -> Page | None:
    with connect() as conn:
        return find_page(conn, slug, workspace_id)


def find_page(conn, slug: str, workspace_id: int) -> Page | None:
    """`get_page` for a caller that already holds a connection."""
    # Membership was checked when the workspace was resolved; workspace_id is enough.
    row = conn.execute(
        """
        SELECT p.*, parent.slug AS parent_slug, parent.title AS parent_title,
               editor.email AS updated_by_email, editor.display_name AS updated_by_name
        FROM pages p
        LEFT JOIN pages parent ON parent.id = p.parent_id
        LEFT JOIN users editor ON editor.id = p.updated_by
        WHERE p.slug = %s AND p.workspace_id = %s AND p.deleted_at IS NULL
        """,
        (slug, workspace_id),
    ).fetchone()
    if row is None:
        # A rename leaves an alias so [[wikilinks]] already written keep resolving.
        alias = conn.execute(
            "SELECT page_id FROM page_aliases WHERE slug = %s AND workspace_id = %s",
            (slug, workspace_id),
        ).fetchone()
        if alias is not None:
            row = conn.execute(
                """
                SELECT p.*, parent.slug AS parent_slug, parent.title AS parent_title,
                       editor.email AS updated_by_email,
                       editor.display_name AS updated_by_name
                FROM pages p
                LEFT JOIN pages parent ON parent.id = p.parent_id
                LEFT JOIN users editor ON editor.id = p.updated_by
                WHERE p.id = %s AND p.deleted_at IS NULL
                """,
                (alias["page_id"],),
            ).fetchone()
    return _to_page(row) if row else None


def former_slugs(page_id: int) -> list[str]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT slug FROM page_aliases WHERE page_id = %s ORDER BY slug", (page_id,)
        ).fetchall()
        return [row["slug"] for row in rows]


def had_content(page_id: int, content: str) -> bool:
    """Whether some recorded revision of the page has exactly this content."""
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM knowledge_revisions WHERE page_id = %s AND content = %s LIMIT 1",
            (page_id, content),
        ).fetchone()
        return row is not None


def get_ancestors(page_id: int, workspace_id: int) -> list[PageRef]:
    """The ancestor chain from the root down to the direct parent, page excluded."""
    chain: list[PageRef] = []
    with connect() as conn:
        row = conn.execute(
            "SELECT parent_id FROM pages WHERE id = %s AND workspace_id = %s",
            (page_id, workspace_id),
        ).fetchone()
        parent_id = row["parent_id"] if row else None
        seen: set[int] = set()
        while parent_id is not None and parent_id not in seen:
            seen.add(parent_id)
            parent = conn.execute(
                "SELECT id, slug, title, parent_id FROM pages "
                "WHERE id = %s AND workspace_id = %s AND deleted_at IS NULL",
                (parent_id, workspace_id),
            ).fetchone()
            if parent is None:
                break
            chain.append(PageRef(slug=parent["slug"], title=parent["title"]))
            parent_id = parent["parent_id"]
    chain.reverse()
    return chain


def _resolve_parent_id(
    conn,
    parent_slug: str | None,
    *,
    workspace_id: int,
    ignore_id: int | None = None,
) -> int | None:
    if not parent_slug:
        return None
    row = conn.execute(
        "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
        (parent_slug, workspace_id),
    ).fetchone()
    if row is None:
        return None
    parent_id = int(row["id"])
    if ignore_id is not None and parent_id == ignore_id:
        return None
    return parent_id


def create_page(
    user_id: int,
    workspace_id: int,
    title: str,
    content: str,
    *,
    parent_slug: str | None = None,
    requested_slug: str | None = None,
    idempotency_key: str | None = None,
    relations: list[dict] | None = None,
    source_documents: list[int] | None = None,
) -> str:
    _check_content_size(content)
    relations = graph_contract.normalize(relations)
    title = title.strip() or meta.derive_title(content)
    # With no requested slug and no title, the slug comes from a timestamp: derived
    # from the title, a hundred untitled notes would be untitled-2 ... -101.
    if requested_slug:
        base_slug = slugify(requested_slug.strip())
    elif title == meta.UNTITLED:
        base_slug = f"nota-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    else:
        base_slug = slugify(title)
    now = _now()

    with connect() as conn:
        payload = [title, content, parent_slug, requested_slug]
        if relations:
            payload.append(relations)
        if source_documents:
            payload.append({"source_documents": source_documents})
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        if idempotency_key:
            if not isinstance(idempotency_key, str) or len(idempotency_key) > 200:
                raise ValueError("Idempotency key too long")
            previous = conn.execute(
                "SELECT slug, request_hash, deleted_at FROM pages "
                "WHERE workspace_id = %s AND idempotency_key = %s",
                (workspace_id, idempotency_key),
            ).fetchone()
            if previous:
                if previous["request_hash"] != fingerprint or previous["deleted_at"]:
                    raise RevisionConflict("Idempotency key already used")
                return previous["slug"]
        parent_id = _resolve_parent_id(
            conn,
            parent_slug,
            workspace_id=workspace_id,
        )
        slug = unique_slug(conn, base_slug, workspace_id=workspace_id)
        if requested_slug and slug != base_slug:
            raise _slug_taken(base_slug)
        row = conn.execute(
            """
            INSERT INTO pages (
                user_id, workspace_id, parent_id, slug, title, content,
                created_at, updated_at, updated_by, idempotency_key, request_hash
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                user_id,
                workspace_id,
                parent_id,
                slug,
                title,
                content,
                now,
                now,
                user_id,
                idempotency_key,
                fingerprint,
            ),
        ).fetchone()
        assert row is not None
        page_id = int(row["id"])
        conn.execute(
            "UPDATE pages SET graph_required = %s WHERE id = %s",
            (graph_contract.page_type(content) in graph_contract.REQUIRED, page_id),
        )
        graph_contract.attach(conn, workspace_id, page_id, slug, relations, user_id, now)
        graph_contract.validate(conn, page_id)
        _record_revision(conn, page_id, user_id)
        _attach_origins(conn, workspace_id, page_id, source_documents)
        _index_page_meta(conn, page_id, workspace_id, content)
        # Forward references: links written before their target existed would stay
        # broken forever otherwise.
        conn.execute(
            """
            UPDATE page_links SET dst_page_id = %s
            WHERE dst_page_id IS NULL AND workspace_id = %s AND dst_slug = %s
            """,
            (page_id, workspace_id, slug),
        )
        emit_event(conn, workspace_id, "page.created", {"page": {"slug": slug, "title": title}})
        return slug


def add_source_document(
    workspace_id: int,
    user_id: int,
    *,
    sha256: str,
    filename: str,
    media_type: str,
    size: int,
    converter: str,
    converter_version: str,
) -> int:
    """Record an imported file. It belongs to no page until one is saved with it."""
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO source_documents (workspace_id, sha256, filename, media_type, size, "
            "converter, converter_version, actor, actor_kind, imported_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                workspace_id,
                sha256,
                filename,
                media_type,
                size,
                converter,
                converter_version,
                access.actor.get() or f"user:{user_id}",
                access.actor_kind.get(),
                _now(),
            ),
        ).fetchone()
        assert row is not None
        return int(row["id"])


def pages_from_document(workspace_id: int, sha256: str) -> list[dict]:
    """Live pages that were made from this same file."""
    with connect() as conn:
        return conn.execute(
            "SELECT DISTINCT p.slug, p.title FROM pages p "
            "JOIN page_origins o ON o.page_id = p.id "
            "JOIN source_documents d ON d.id = o.source_document_id "
            "WHERE d.workspace_id = %s AND d.sha256 = %s AND p.deleted_at IS NULL "
            "ORDER BY p.slug",
            (workspace_id, sha256),
        ).fetchall()


def page_origins(page_id: int) -> list[dict]:
    """The files a page was made from, with the revision that brought each one in."""
    with connect() as conn:
        return conn.execute(
            "SELECT d.id, d.filename, d.sha256, d.media_type, d.size, d.converter, "
            "d.converter_version, d.actor, d.actor_kind, d.imported_at, o.revision "
            "FROM page_origins o JOIN source_documents d ON d.id = o.source_document_id "
            "WHERE o.page_id = %s ORDER BY o.revision, d.id",
            (page_id,),
        ).fetchall()


def _attach_origins(conn, workspace_id, page_id, source_documents) -> None:
    """Link the page's current revision to the files its author imported."""
    if not source_documents:
        return
    wanted = list(set(source_documents))
    known = conn.execute(
        "SELECT id FROM source_documents WHERE workspace_id = %s AND id = ANY(%s)",
        (workspace_id, wanted),
    ).fetchall()
    if len(known) != len(wanted):
        raise ValueError("Unknown source document")
    for row in known:
        conn.execute(
            "INSERT INTO page_origins (page_id, source_document_id, revision) "
            "SELECT id, %s, revision FROM pages WHERE id = %s ON CONFLICT DO NOTHING",
            (row["id"], page_id),
        )


class RelationRequired(ValueError):
    """A typed object is missing a mandatory graph relation."""


class RevisionConflict(ValueError):
    """A retry or edit conflicts with stored knowledge."""


def _slug_taken(slug: str) -> RevisionConflict:
    return RevisionConflict(
        f"Slug already in use: {slug}. A page, one in the trash or a former slug holds it"
    )


def _write_page(conn, user_id, workspace_id, row, title, content):
    _check_content_size(content)
    previous = conn.execute(
        "SELECT content, graph_required FROM pages WHERE id = %s", (row["id"],)
    ).fetchone()
    required = previous["graph_required"] or (
        graph_contract.page_type(content) in graph_contract.REQUIRED
        and graph_contract.page_type(content) != graph_contract.page_type(previous["content"])
    )
    conn.execute(
        "UPDATE pages SET title = %s, content = %s, updated_at = %s, updated_by = %s, "
        "revision = revision + 1, embed_dirty = 1 WHERE id = %s",
        (title, content, _now(), user_id, row["id"]),
    )
    conn.execute("UPDATE pages SET graph_required = %s WHERE id = %s", (required, row["id"]))
    graph_contract.validate(conn, row["id"])
    graph_contract.validate_dependents(conn, row["id"])
    _record_revision(conn, row["id"], user_id)
    _index_page_meta(conn, int(row["id"]), workspace_id, content)
    emit_event(conn, workspace_id, "page.updated", {"page": {"slug": row["slug"], "title": title}})


def update_page(
    user_id: int,
    workspace_id: int,
    slug: str,
    title: str | None,
    content: str | None,
    *,
    expected_revision: int | None = None,
    source_documents: list[int] | None = None,
) -> str | None:
    """Save a page; None keeps the stored title or content, read under the lock."""
    if content is not None:
        _check_content_size(content)
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        row = conn.execute(
            "SELECT id, slug, title, content, revision FROM pages "
            "WHERE slug = %s AND workspace_id = %s "
            "AND deleted_at IS NULL FOR UPDATE",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        if expected_revision is not None and row["revision"] != expected_revision:
            raise RevisionConflict("Revision conflict: read the page again before updating")
        if content is None:
            content = row["content"]
        title = row["title"] if title is None else title.strip() or meta.derive_title(content)
        _write_page(conn, user_id, workspace_id, row, title, content)
        _attach_origins(conn, workspace_id, row["id"], source_documents)
        return slug


def upsert_page_section(
    user_id: int,
    workspace_id: int,
    slug: str,
    heading: str,
    body: str,
    *,
    level: int = 2,
    parent: str | None = None,
) -> str | None:
    """Lock before reading so concurrent section edits never replace each other."""
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        row = conn.execute(
            "SELECT id, slug, title, content FROM pages WHERE slug = %s AND workspace_id = %s "
            "AND deleted_at IS NULL FOR UPDATE",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        content = meta.upsert_section(row["content"], heading, body, level=level, parent=parent)
        if content != row["content"]:
            _write_page(conn, user_id, workspace_id, row, row["title"], content)
        return slug


# ── Outgoing webhooks ────────────────────────────────────────────────────────
# emit_event() runs inside the transaction that made the write, so the event queues in
# the same commit as the change. Delivery is the worker's job; no HTTP happens here.

MAX_DELIVERY_ATTEMPTS = 6


def emit_event(conn, workspace_id: int, event: str, payload: dict) -> None:
    """Queue `event` for the workspace's active webhooks that listen for it."""
    rows = conn.execute(
        "SELECT id, events FROM webhooks WHERE workspace_id = %s AND active",
        (workspace_id,),
    ).fetchall()
    if not rows:
        return
    body = json.dumps({**payload, "event": event, "at": _now()}, ensure_ascii=False)
    now = _now()
    encolar = [
        (r["id"], event, body, now)
        for r in rows
        # Empty events means all; otherwise a comma-separated list.
        if not r["events"] or event in {e.strip() for e in r["events"].split(",")}
    ]
    if encolar:
        conn.cursor().executemany(
            "INSERT INTO webhook_deliveries (webhook_id, event, payload_json, next_attempt_at) "
            "VALUES (%s, %s, %s, %s)",
            encolar,
        )


def list_webhooks(workspace_id: int) -> list[Webhook]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, workspace_id, url, events, active, created_at, last_status, "
            "last_attempt_at FROM webhooks WHERE workspace_id = %s ORDER BY id",
            (workspace_id,),
        ).fetchall()
        return [
            Webhook(
                id=r["id"],
                workspace_id=r["workspace_id"],
                url=r["url"],
                events=r["events"],
                active=r["active"],
                created_at=r["created_at"],
                last_status=r["last_status"],
                last_attempt_at=r["last_attempt_at"],
            )
            for r in rows
        ]


def create_webhook(workspace_id: int, url: str, secret: str, events: str = "") -> int:
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO webhooks (workspace_id, url, secret, events, created_at) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (workspace_id, url, secret, events, _now()),
        ).fetchone()
        assert row is not None
        return int(row["id"])


def delete_webhook(workspace_id: int, webhook_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM webhooks WHERE id = %s AND workspace_id = %s",
            (webhook_id, workspace_id),
        )
        return cur.rowcount > 0


def due_deliveries(limit: int = 10) -> list[PendingDelivery]:
    """Pending deliveries whose retry time has come."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT d.id, d.webhook_id, w.url, w.secret, d.event, d.payload_json, d.attempts
            FROM webhook_deliveries d
            JOIN webhooks w ON w.id = d.webhook_id
            WHERE d.delivered_at IS NULL AND d.next_attempt_at <= %s AND w.active
            ORDER BY d.id
            LIMIT %s
            """,
            (_now(), limit),
        ).fetchall()
        return [
            PendingDelivery(
                id=r["id"],
                webhook_id=r["webhook_id"],
                url=r["url"],
                secret=r["secret"],
                event=r["event"],
                payload_json=r["payload_json"],
                attempts=r["attempts"],
            )
            for r in rows
        ]


def _delivery_status(delivered_at: str | None, last_error: str | None) -> str:
    """`delivered_at` means "no longer retried", not "succeeded".

    The worker also sets it when retries run out, leaving `last_error` behind, so both
    columns have to be read together.
    """
    if delivered_at is None:
        return "pending"
    return "failed" if last_error else "delivered"


def list_deliveries(webhook_id: int, limit: int = 20) -> list[Delivery]:
    """A webhook's recent deliveries, newest first.

    No `payload_json`: the event body carries page content and this is an operational
    view of what went out and what did not.
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, webhook_id, event, attempts, last_error, next_attempt_at, delivered_at "
            "FROM webhook_deliveries WHERE webhook_id = %s ORDER BY id DESC LIMIT %s",
            (webhook_id, limit),
        ).fetchall()
        return [
            Delivery(
                id=r["id"],
                webhook_id=r["webhook_id"],
                event=r["event"],
                status=_delivery_status(r["delivered_at"], r["last_error"]),
                attempts=r["attempts"],
                last_error=r["last_error"],
                next_attempt_at=r["next_attempt_at"],
                delivered_at=r["delivered_at"],
            )
            for r in rows
        ]


def delivery_counts(workspace_id: int) -> dict[int, dict[str, int]]:
    """Pending and failed counts per webhook, aggregated in one query rather than N+1."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT d.webhook_id,
                   COUNT(*) FILTER (WHERE d.delivered_at IS NULL) AS pending,
                   COUNT(*) FILTER (
                       WHERE d.delivered_at IS NOT NULL AND d.last_error IS NOT NULL
                   ) AS failed
            FROM webhook_deliveries d
            JOIN webhooks w ON w.id = d.webhook_id
            WHERE w.workspace_id = %s
            GROUP BY d.webhook_id
            """,
            (workspace_id,),
        ).fetchall()
        return {r["webhook_id"]: {"pending": r["pending"], "failed": r["failed"]} for r in rows}


def mark_delivered(delivery_id: int, webhook_id: int, status: str) -> None:
    now = _now()
    with connect() as conn:
        conn.execute(
            "UPDATE webhook_deliveries SET delivered_at = %s, attempts = attempts + 1, "
            "last_error = NULL WHERE id = %s",
            (now, delivery_id),
        )
        conn.execute(
            "UPDATE webhooks SET last_status = %s, last_attempt_at = %s WHERE id = %s",
            (status, now, webhook_id),
        )


def mark_failed(delivery_id: int, webhook_id: int, error: str, attempts: int) -> None:
    """Reschedule with exponential backoff; marks the delivery once retries run out."""
    now = datetime.now(UTC)
    # 1min, 2, 4, 8, 16...
    wait = timedelta(minutes=2 ** min(attempts, 5))
    next_attempt = (now + wait).isoformat(timespec="seconds")
    exhausted = attempts + 1 >= MAX_DELIVERY_ATTEMPTS
    with connect() as conn:
        conn.execute(
            "UPDATE webhook_deliveries SET attempts = attempts + 1, last_error = %s, "
            "next_attempt_at = %s, delivered_at = %s WHERE id = %s",
            (
                error[:500],
                next_attempt,
                now.isoformat(timespec="seconds") if exhausted else None,
                delivery_id,
            ),
        )
        conn.execute(
            "UPDATE webhooks SET last_status = %s, last_attempt_at = %s WHERE id = %s",
            (error[:200], now.isoformat(timespec="seconds"), webhook_id),
        )


def move_page(workspace_id: int, slug: str, parent_slug: str | None) -> str | None:
    """Reparent a page; returns its slug, or None if it does not exist.

    The git repo is flat (`{workspace}/{slug}.md`), so a move touches no file.
    Raises ValueError when the target is missing or the move would create a cycle.
    """
    with connect() as conn:
        # Two moves at once could each pass the cycle check and close a loop together.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        row = conn.execute(
            "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        page_id = int(row["id"])

        parent_id: int | None = None
        if parent_slug:
            parent = conn.execute(
                "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
                (parent_slug, workspace_id),
            ).fetchone()
            if parent is None:
                raise ValueError(f"parent not found: {parent_slug}")
            parent_id = int(parent["id"])

        # pages.parent_id has no constraint against cycles and list_pages_tree's DFS
        # would hang, so the ancestors are checked first.
        ancestor = parent_id
        seen: set[int] = set()
        while ancestor is not None and ancestor not in seen:
            if ancestor == page_id:
                raise ValueError("a page cannot become its own descendant")
            seen.add(ancestor)
            up = conn.execute("SELECT parent_id FROM pages WHERE id = %s", (ancestor,)).fetchone()
            ancestor = up["parent_id"] if up else None

        conn.execute(
            "UPDATE pages SET parent_id = %s, updated_at = %s WHERE id = %s",
            (parent_id, _now(), page_id),
        )
        emit_event(
            conn,
            workspace_id,
            "page.moved",
            {"page": {"slug": slug}, "parent_slug": parent_slug},
        )
        return slug


def rename_page(workspace_id: int, slug: str, new_slug: str) -> str | None:
    """Change the slug, leaving an alias behind; returns the new one, or None.

    The linking pages' markdown is not rewritten — that would produce git commits on
    pages the user never edited. The alias keeps existing [[wikilinks]] alive.
    """
    base = slugify(new_slug)
    if not base:
        raise ValueError("empty slug")
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        row = conn.execute(
            "SELECT id, slug FROM pages "
            "WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        page_id = int(row["id"])
        previous = str(row["slug"])
        if base == previous:
            return previous

        final = unique_slug(conn, base, workspace_id=workspace_id, ignore_id=page_id)
        if final != base:
            raise _slug_taken(base)
        now = _now()
        conn.execute(
            "UPDATE pages SET slug = %s, updated_at = %s WHERE id = %s", (final, now, page_id)
        )
        conn.execute(
            "INSERT INTO page_aliases (workspace_id, slug, page_id, created_at) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (workspace_id, slug) DO NOTHING",
            (workspace_id, previous, page_id, now),
        )
        # dst_page_id is the truth and does not change; dst_slug is a display cache.
        conn.execute("UPDATE page_links SET dst_slug = %s WHERE dst_page_id = %s", (final, page_id))
        emit_event(
            conn,
            workspace_id,
            "page.renamed",
            {"page": {"slug": final}, "previous_slug": previous},
        )
        return final


def list_children(workspace_id: int, slug: str) -> list[PageRef] | None:
    """A page's direct children, or None if the page does not exist."""
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        rows = conn.execute(
            "SELECT slug, title FROM pages "
            "WHERE parent_id = %s AND deleted_at IS NULL ORDER BY title",
            (row["id"],),
        ).fetchall()
        return [PageRef(slug=r["slug"], title=r["title"]) for r in rows]


def delete_page(workspace_id: int, slug: str) -> bool:
    """Soft delete: move the page to the trash, recoverably.

    Neither the git file nor the derived data is removed; the page just stops appearing
    in listings, search and links.
    """
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        cur = conn.execute(
            "UPDATE pages SET deleted_at = %s WHERE slug = %s AND workspace_id = %s "
            "AND deleted_at IS NULL",
            (_now(), slug, workspace_id),
        )
        if cur.rowcount > 0:
            page_id = conn.execute(
                "SELECT id FROM pages WHERE workspace_id = %s AND slug = %s", (workspace_id, slug)
            ).fetchone()["id"]
            graph_contract.validate_dependents(conn, page_id)
            emit_event(conn, workspace_id, "page.deleted", {"page": {"slug": slug}})
        return cur.rowcount > 0


def list_deleted_pages(workspace_id: int) -> list[Page]:
    """Pages in the workspace trash, most recent first."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT slug, title, deleted_at FROM pages "
            "WHERE workspace_id = %s AND deleted_at IS NOT NULL "
            "ORDER BY deleted_at DESC",
            (workspace_id,),
        ).fetchall()
        return [_to_page(row) for row in rows]


def restore_page(workspace_id: int, slug: str) -> bool:
    """Take a page back out of the trash."""
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (workspace_id,))
        cur = conn.execute(
            "UPDATE pages SET deleted_at = NULL WHERE slug = %s AND workspace_id = %s "
            "AND deleted_at IS NOT NULL",
            (slug, workspace_id),
        )
        if cur.rowcount > 0:
            page_id = conn.execute(
                "SELECT id FROM pages WHERE workspace_id = %s AND slug = %s", (workspace_id, slug)
            ).fetchone()["id"]
            graph_contract.validate(conn, page_id)
        return cur.rowcount > 0


def purge_page(workspace_id: int, slug: str) -> bool:
    """Permanently delete a page already in the trash; CASCADE clears its derived rows."""
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NOT NULL",
            (slug, workspace_id),
        )
        return cur.rowcount > 0


def pages_for_export(workspace_id: int) -> list[Page]:
    """Live pages of a workspace, for the markdown export."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT slug, title, content FROM pages "
            "WHERE workspace_id = %s AND deleted_at IS NULL ORDER BY slug",
            (workspace_id,),
        ).fetchall()
        return [_to_page(row) for row in rows]


def list_child_pages(workspace_id: int, parent_id: int) -> list[Page]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT slug, title, updated_at FROM pages "
            "WHERE workspace_id = %s AND parent_id = %s AND deleted_at IS NULL "
            "ORDER BY updated_at DESC",
            (workspace_id, parent_id),
        ).fetchall()
        return [_to_page(row) for row in rows]


def _fts_query(raw: str) -> str:
    """Turn user input into a safe prefix tsquery.

    The terms are already filtered to \\w+, so `term:*` is always valid tsquery syntax
    and there is nothing to inject. Any term matches and ts_rank orders: against AND it
    lifts MRR 0.46 → 0.61 and zero-result queries 32% → 0%
    (evals/results/2026-11-13-fts-or-vs-and.json).
    """
    terms = re.findall(r"[\w]+", raw, flags=re.UNICODE)
    if not terms:
        return ""
    return " | ".join(f"{term}:*" for term in terms)


# Markdown syntax stripped for ts_headline only: snippets are prose, ranking still uses the
# stored content. Before the headline, because it decides which words get picked. Order
# matters: fences first, wikilinks before `|`, whitespace last.
_SNIP_FRONT: LiteralString = r"regexp_replace(p.content, '^---\n.*?\n---\n', '')"
_SNIP_FENCE: LiteralString = f"regexp_replace({_SNIP_FRONT}, '```.*?```|~~~.*?~~~', ' ', 'g')"
_SNIP_IMG: LiteralString = f"regexp_replace({_SNIP_FENCE}, '!\\[[^]]*\\]\\([^)]*\\)', ' ', 'g')"
_SNIP_LINK: LiteralString = f"regexp_replace({_SNIP_IMG}, '\\[([^]]*)\\]\\([^)]*\\)', '\\1', 'g')"
_SNIP_WIKI_LABEL: LiteralString = (
    f"regexp_replace({_SNIP_LINK}, '\\[\\[[^]|]*\\|([^]]*)\\]\\]', '\\1', 'g')"
)
_SNIP_WIKI: LiteralString = f"regexp_replace({_SNIP_WIKI_LABEL}, '\\[\\[([^]]*)\\]\\]', '\\1', 'g')"
# Headings, blockquote markers and list bullets, each only where it leads a line.
_SNIP_LINE: LiteralString = (
    f"regexp_replace({_SNIP_WIKI}, '^[ \\t]*(#{{1,6}}[ \\t]*|>[ \\t]?|[-*+][ \\t]+)', '', 'gn')"
)
_SNIP_TABLE_RULE: LiteralString = (
    f"regexp_replace({_SNIP_LINE}, '^[ \\t]*\\|?[ \\t]*:?-{{2,}}[-: \\t|]*$', ' ', 'gn')"
)
_SNIP_PIPES: LiteralString = f"regexp_replace({_SNIP_TABLE_RULE}, '\\|', ' ', 'g')"
_SNIP_INLINE: LiteralString = f"regexp_replace({_SNIP_PIPES}, '[*_`~]', '', 'g')"
_SNIPPET_SOURCE: LiteralString = f"regexp_replace({_SNIP_INLINE}, '[[:space:]]+', ' ', 'g')"

# Matches are marked with control characters, not <mark>: translate() strips them from the
# input, so a marked span can only come from the highlighter and content never becomes HTML.
_MARK_OPEN = "\x01"
_MARK_CLOSE = "\x02"
_HEADLINE_OPTS = (
    f"StartSel={_MARK_OPEN}, StopSel={_MARK_CLOSE}, MaxWords=12, MinWords=1, MaxFragments=1"
)


def _split_snippet(marked: str) -> tuple[str, list[SnippetPart]]:
    """Split a ts_headline snippet into (plain text, spans)."""
    parts: list[SnippetPart] = []
    rest = marked or ""
    while rest:
        before, opened, rest = rest.partition(_MARK_OPEN)
        if before:
            parts.append(SnippetPart(text=before, match=False))
        if not opened:
            break
        hit, _, rest = rest.partition(_MARK_CLOSE)
        if hit:
            parts.append(SnippetPart(text=hit, match=True))
    return "".join(part.text for part in parts), parts


def search_pages(
    workspace_id: int,
    query: str,
    limit: int = 20,
    tags: list[str] | None = None,
    allowed_slugs: set[str] | None = None,
) -> list[SearchHit]:
    """Lexical workspace search, optionally narrowed by tags.

    The filter is inside the query, not applied to its result: filtering after the LIMIT
    would return fewer pages than exist.
    """
    match = _fts_query(query)
    if not match:
        return []
    # LiteralString fragments keep the f-string below a LiteralString too, so the
    # checker proves no user input reaches the SQL; its values travel through %s.
    tag_join: LiteralString = ""
    tag_params: list = []
    if tags:
        tag_join = (
            " AND EXISTS (SELECT 1 FROM page_tags t WHERE t.page_id = p.id AND t.tag = ANY(%s))"
        )
        tag_params = [[t.strip().lstrip("#").lower() for t in tags if t.strip()]]
    if allowed_slugs is not None:
        tag_join += " AND p.slug = ANY(%s)"
        tag_params.append(sorted(allowed_slugs))
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT p.slug, p.title,
                   ts_headline(
                       'doction',
                       translate(p.title || ' ' || {_SNIPPET_SOURCE}, %s, ''),
                       to_tsquery('doction', %s), %s
                   ) AS snippet
            FROM pages p
            WHERE p.search_vector @@ to_tsquery('doction', %s) AND p.workspace_id = %s
              AND p.deleted_at IS NULL{tag_join}
            ORDER BY ts_rank(p.search_vector, to_tsquery('doction', %s)) DESC
            LIMIT %s
            """,
            (
                _MARK_OPEN + _MARK_CLOSE,
                match,
                _HEADLINE_OPTS,
                match,
                workspace_id,
                *tag_params,
                match,
                limit,
            ),
        ).fetchall()
        hits = []
        for row in rows:
            text, parts = _split_snippet(row["snippet"])
            hits.append(SearchHit(slug=row["slug"], title=row["title"], snippet=text, parts=parts))
        return hits


def slugs_with_tags(workspace_id: int, tags: list[str]) -> set[str]:
    """Workspace slugs carrying any of the given tags.

    The vector list is filtered in memory and needs this allowed set; the lexical one
    filters in its own SQL.
    """
    wanted = [t.strip().lstrip("#").lower() for t in tags if t.strip()]
    if not wanted:
        return set()
    with connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT p.slug FROM pages p "
            "JOIN page_tags t ON t.page_id = p.id "
            "WHERE p.workspace_id = %s AND p.deleted_at IS NULL AND t.tag = ANY(%s)",
            (workspace_id, wanted),
        ).fetchall()
        return {r["slug"] for r in rows}


def _page_tags(conn, page_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT tag FROM page_tags WHERE page_id = %s ORDER BY id", (page_id,)
    ).fetchall()
    return [r["tag"] for r in rows]


def get_page_meta(workspace_id: int, slug: str) -> PageMeta | None:
    """A page's frontmatter and tags, or None if it does not exist."""
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
            (slug, workspace_id),
        ).fetchone()
        if row is None:
            return None
        meta_row = conn.execute(
            "SELECT type, frontmatter_json FROM page_meta WHERE page_id = %s", (row["id"],)
        ).fetchone()
        fm = json.loads(meta_row["frontmatter_json"]) if meta_row else {}
        return PageMeta(
            slug=slug,
            type=meta_row["type"] if meta_row else None,
            tags=_page_tags(conn, int(row["id"])),
            frontmatter=fm,
        )


def extract_pages(
    workspace_id: int,
    *,
    page_type: str | None = None,
    tag: str | None = None,
    limit: int = 200,
) -> list[ExtractedPage]:
    """Filter pages by frontmatter `type` and/or `tag`: structure without an LLM."""
    # LiteralString fragments keep the f-string below a LiteralString too, so the
    # checker proves no user input reaches the SQL; its values travel through %s.
    joins: LiteralString = ""
    params: list = []
    if tag:
        joins = "JOIN page_tags t ON t.page_id = p.id AND t.tag = %s"
        params.append(meta.normalize_tag(tag))
    where: list[LiteralString] = ["p.workspace_id = %s", "p.deleted_at IS NULL"]
    params.append(workspace_id)
    if page_type:
        where.append("m.type = %s")
        params.append(page_type)
    params.append(limit)
    sql = f"""
        SELECT p.id, p.slug, p.title, p.updated_at,
               m.type AS type, m.frontmatter_json
        FROM pages p
        LEFT JOIN page_meta m ON m.page_id = p.id
        {joins}
        WHERE {" AND ".join(where)}
        ORDER BY p.updated_at DESC
        LIMIT %s
    """
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [
            ExtractedPage(
                slug=r["slug"],
                title=r["title"],
                type=r["type"],
                tags=_page_tags(conn, int(r["id"])),
                frontmatter=json.loads(r["frontmatter_json"] or "{}"),
                updated_at=r["updated_at"],
            )
            for r in rows
        ]


def backlinks(workspace_id: int, slug: str) -> list[PageRef]:
    """Pages linking to `slug`."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT p.slug, p.title
            FROM page_links l
            JOIN pages p ON p.id = l.src_page_id
            LEFT JOIN pages dst ON dst.id = l.dst_page_id
            WHERE l.workspace_id = %s AND p.deleted_at IS NULL
              AND (dst.slug = %s OR (l.dst_page_id IS NULL AND l.dst_slug = %s))
              AND l.dst_page_id IS DISTINCT FROM p.id
            ORDER BY p.title
            """,
            (workspace_id, slug, slug),
        ).fetchall()
        return [PageRef(slug=r["slug"], title=r["title"]) for r in rows]


def mentions(workspace_id: int, slug: str) -> list[Mention]:
    """`backlinks` plus the sentence each link is written in.

    Cut in Python rather than SQL because the cut follows wikilink syntax, not text.
    """
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT p.id, p.slug, p.title, p.content
            FROM page_links l
            JOIN pages p ON p.id = l.src_page_id
            LEFT JOIN pages dst ON dst.id = l.dst_page_id
            WHERE l.workspace_id = %s AND p.deleted_at IS NULL
              AND (dst.slug = %s OR (l.dst_page_id IS NULL AND l.dst_slug = %s))
              AND l.dst_page_id IS DISTINCT FROM p.id
            ORDER BY p.title
            """,
            (workspace_id, slug, slug),
        ).fetchall()

    out: list[Mention] = []
    for row in rows:
        # The link may be written against the current slug or one a rename left behind;
        # when neither matches, the mention is still true and only the sentence is lost.
        found = meta.mention_context(row["content"] or "", slug)
        if found is None:
            for target, destination in bundle_links(row["id"], row["content"]).items():
                if destination == slug and found is None:
                    found = meta.path_link_context(row["content"], target)
        context: list[SnippetPart] = []
        if found:
            before, label, after = found
            if before:
                context.append(SnippetPart(text=before, match=False))
            context.append(SnippetPart(text=label, match=True))
            if after:
                context.append(SnippetPart(text=after, match=False))
        out.append(Mention(slug=row["slug"], title=row["title"], context=context))
    return out


def related_pages(workspace_id: int, slug: str, limit: int = 10) -> list[RelatedPage] | None:
    """Neighbours by shared-tag count, descending, or None if the page does not exist."""
    with connect() as conn:
        page = conn.execute(
            "SELECT id FROM pages WHERE slug = %s AND workspace_id = %s AND deleted_at IS NULL",
            (slug, workspace_id),
        ).fetchone()
        if page is None:
            return None
        rows = conn.execute(
            """
            SELECT p.slug, p.title, COUNT(*) AS shared
            FROM page_tags t1
            JOIN page_tags t2 ON t2.tag = t1.tag AND t2.page_id != t1.page_id
            JOIN pages p ON p.id = t2.page_id
            WHERE t1.page_id = %s AND p.workspace_id = %s AND p.deleted_at IS NULL
            GROUP BY p.id, p.slug, p.title, p.updated_at
            ORDER BY shared DESC, p.updated_at DESC
            LIMIT %s
            """,
            (int(page["id"]), workspace_id, limit),
        ).fetchall()
        return [
            RelatedPage(slug=r["slug"], title=r["title"], shared_tags=int(r["shared"]))
            for r in rows
        ]


def workspace_pages(workspace_id: int) -> list[Page]:
    """Live pages for the local ML functions (TF-IDF, suggestions, insights)."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, slug, title, content, updated_at FROM pages "
            "WHERE workspace_id = %s AND deleted_at IS NULL ORDER BY id",
            (workspace_id,),
        ).fetchall()
        return [_to_page(row) for row in rows]


def page_outgoing_links(page_id: int) -> list[str]:
    """Target slugs of a page's outgoing wikilinks."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT dst_slug FROM page_links WHERE src_page_id = %s", (page_id,)
        ).fetchall()
        return [r["dst_slug"] for r in rows]


def unresolved_links(page_id: int) -> list[str]:
    """Target slugs of a page's wikilinks that no live page answers to."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT l.dst_slug
            FROM page_links l
            LEFT JOIN pages p ON p.id = l.dst_page_id AND p.deleted_at IS NULL
            WHERE l.src_page_id = %s AND p.id IS NULL
            ORDER BY l.dst_slug
            """,
            (page_id,),
        ).fetchall()
        return [r["dst_slug"] for r in rows]


def workspace_links(workspace_id: int) -> list[LinkEdge]:
    """Every wikilink edge in the workspace; the source is live, the target may not exist."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT l.src_page_id, l.dst_slug
            FROM page_links l
            JOIN pages p ON p.id = l.src_page_id
            WHERE l.workspace_id = %s AND p.deleted_at IS NULL
            """,
            (workspace_id,),
        ).fetchall()
        return [LinkEdge(src_page_id=r["src_page_id"], dst_slug=r["dst_slug"]) for r in rows]


def workspace_tags(workspace_id: int) -> list[str]:
    """The workspace's live tag vocabulary, for aligning TF-IDF suggestions."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT t.tag
            FROM page_tags t
            JOIN pages p ON p.id = t.page_id
            WHERE p.workspace_id = %s AND p.deleted_at IS NULL
            """,
            (workspace_id,),
        ).fetchall()
        return [r["tag"] for r in rows]


def tag_counts(workspace_id: int) -> list[dict]:
    """Each tag in use with the number of live pages carrying it, most used first."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT t.tag, count(*) AS pages
            FROM page_tags t
            JOIN pages p ON p.id = t.page_id
            WHERE p.workspace_id = %s AND p.deleted_at IS NULL
            GROUP BY t.tag
            ORDER BY pages DESC, t.tag
            """,
            (workspace_id,),
        ).fetchall()
        return [{"tag": r["tag"], "pages": r["pages"]} for r in rows]


def pages_with_tag(workspace_id: int, tag: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT p.slug, p.title
            FROM page_tags t
            JOIN pages p ON p.id = t.page_id
            WHERE p.workspace_id = %s AND p.deleted_at IS NULL AND t.tag = %s
            ORDER BY p.title
            """,
            (workspace_id, tag.strip().lstrip("#").lower()),
        ).fetchall()
        return [{"slug": r["slug"], "title": r["title"]} for r in rows]


def recent_changes(workspace_id: int, since: str = "", limit: int = 100) -> dict:
    """Pages saved or deleted from the cursor `since` on, oldest first, and the next cursor.

    Timestamps have one-second resolution, so a cursor is a timestamp and is inclusive: the
    last change can come back once more. When a full batch ends inside
    a second that is over, `~<page id>` is added to continue after that page; otherwise a second
    with more changes than `limit` would return the same batch forever. A save that commits
    after its own second was read past is the one case that can be missed.
    """
    changed_at, _, last_id = since.partition("~")
    if last_id and not (last_id.isascii() and last_id.isdigit() and len(last_id) < 19):
        raise ValueError("Invalid cursor")
    # Without an id every page of that second is still to come: ids start at 1.
    after = int(last_id or 0)
    now = _now()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT id, slug, title, COALESCE(deleted_at, updated_at) AS changed_at,
                       deleted_at IS NOT NULL AS deleted
                FROM pages WHERE workspace_id = %s
            ) changes
            WHERE (changed_at, id) > (%s, %s)
            ORDER BY changed_at, id
            LIMIT %s
            """,
            (workspace_id, changed_at, after, limit),
        ).fetchall()
    cursor = since
    if rows:
        last = rows[-1]
        cursor = last["changed_at"]
        if len(rows) == limit and cursor < now:
            cursor = f"{cursor}~{last['id']}"
    return {
        "changes": [
            {
                "slug": r["slug"],
                "title": r["title"],
                "changed_at": r["changed_at"],
                "action": "deleted" if r["deleted"] else "updated",
            }
            for r in rows
        ],
        "cursor": cursor,
    }


def pages_to_embed(limit: int = 10) -> list[EmbedTarget]:
    """Pages marked embed_dirty and waiting to be embedded."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, workspace_id, title, content FROM pages "
            "WHERE embed_dirty = 1 AND workspace_id IS NOT NULL AND deleted_at IS NULL "
            "ORDER BY id LIMIT %s",
            (limit,),
        ).fetchall()
        return [
            EmbedTarget(
                id=r["id"],
                workspace_id=r["workspace_id"],
                title=r["title"] or "",
                content=r["content"],
            )
            for r in rows
        ]


def index_counts(workspace_id: int, model: str, chunker: str) -> tuple[int, int]:
    """(live pages with text, pages chunked by the current pipeline).

    A blank page has nothing to embed, so counting it would leave it pending forever.
    Counts rather than content: `pages_to_embed` returns whole markdown to feed the
    worker, not to report how much is left.
    """
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                count(*) AS total,
                count(*) FILTER (
                    WHERE EXISTS (
                        SELECT 1 FROM page_chunks c
                        WHERE c.page_id = p.id AND c.model = %s AND c.chunker = %s
                    )
                ) AS indexed
            FROM pages p
            WHERE p.workspace_id = %s AND p.deleted_at IS NULL AND p.content ~ '\\S'
            """,
            (model, chunker, workspace_id),
        ).fetchone()
        assert row is not None
        return int(row["total"]), int(row["indexed"])


def store_page_chunks(
    page_id: int,
    workspace_id: int,
    chunks: list[tuple[int, str, str, bytes]],
    model: str,
    chunker: str,
) -> None:
    """Atomically replace a page's chunks and vectors, clearing embed_dirty.

    Each chunk arrives as `(ord, text, path, vector)`.
    """
    now = _now()
    with connect() as conn:
        conn.execute("DELETE FROM page_chunks WHERE page_id = %s", (page_id,))
        if chunks:
            conn.cursor().executemany(
                "INSERT INTO page_chunks "
                "(page_id, workspace_id, ord, text, path, vector, model, chunker, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (page_id, workspace_id, ord_, text, path, vec, model, chunker, now)
                    for ord_, text, path, vec in chunks
                ],
            )
        conn.execute("UPDATE pages SET embed_dirty = 0 WHERE id = %s", (page_id,))


def mark_stale_model_dirty(model: str, chunker: str) -> int:
    """Re-queue pages whose chunks did not come from the current pipeline.

    Two vectors are comparable only if the same encoder *and* the same chunker produced
    them: splitting a page differently changes what is embedded as much as the model does.
    """
    with connect() as conn:
        row = conn.execute(
            """
            WITH stale AS (
                SELECT DISTINCT page_id FROM page_chunks
                WHERE model <> %s OR chunker <> %s
            )
            UPDATE pages SET embed_dirty = 1
            WHERE id IN (SELECT page_id FROM stale)
            RETURNING id
            """,
            (model, chunker),
        ).fetchall()
        return len(row)


def clear_embed_dirty(page_id: int) -> None:
    """Unmark a page that failed to index so it cannot block the queue; editing re-dirties it."""
    with connect() as conn:
        conn.execute("UPDATE pages SET embed_dirty = 0 WHERE id = %s", (page_id,))


def workspace_chunk_vectors(workspace_id: int, model: str, chunker: str) -> list[ChunkVector]:
    """A workspace's chunks and vectors, for the in-memory KNN.

    Filtered by `model` and `chunker`: during a reindex two pipelines' vectors coexist,
    and their cosine means nothing.
    """
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT c.page_id, c.ord, c.text, c.path, c.vector, p.slug, p.title,
                   m.type AS page_type,
                   COALESCE(
                       (SELECT array_agg(t.tag ORDER BY t.id) FROM page_tags t
                        WHERE t.page_id = p.id),
                       ARRAY[]::text[]
                   ) AS tags
            FROM page_chunks c
            JOIN pages p ON p.id = c.page_id
            LEFT JOIN page_meta m ON m.page_id = p.id
            WHERE c.workspace_id = %s AND c.model = %s AND c.chunker = %s
              AND p.deleted_at IS NULL
            """,
            (workspace_id, model, chunker),
        ).fetchall()
        return [
            ChunkVector(
                page_id=r["page_id"],
                ord=r["ord"],
                text=r["text"],
                path=r["path"],
                vector=bytes(r["vector"]),
                page_type=r["page_type"],
                tags=list(r["tags"] or []),
                slug=r["slug"],
                title=r["title"],
            )
            for r in rows
        ]


def store_upload_text(name: str, user_id: int, workspace_id: int, text: str) -> None:
    """Store an upload's OCR text, keyed by (name, workspace_id).

    The name is the file's hash, so the same image can live in several workspaces
    without one seeing the other's text.
    """
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO upload_texts (name, workspace_id, user_id, text, created_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (name, workspace_id)
            DO UPDATE SET text = EXCLUDED.text, user_id = EXCLUDED.user_id
            """,
            (name, workspace_id, user_id, text, _now()),
        )


def search_uploads(workspace_id: int, query: str, limit: int = 5) -> list[UploadHit]:
    """Full-text search over the OCR text of the workspace's uploads."""
    match = _fts_query(query)
    if not match:
        return []
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT name,
                   ts_headline(
                       'doction', translate(text, %s, ''),
                       to_tsquery('doction', %s), %s
                   ) AS snippet
            FROM upload_texts
            WHERE search_vector @@ to_tsquery('doction', %s) AND workspace_id = %s
            ORDER BY ts_rank(search_vector, to_tsquery('doction', %s)) DESC
            LIMIT %s
            """,
            (
                _MARK_OPEN + _MARK_CLOSE,
                match,
                _HEADLINE_OPTS,
                match,
                workspace_id,
                match,
                limit,
            ),
        ).fetchall()
        hits = []
        for r in rows:
            text, parts = _split_snippet(r["snippet"])
            hits.append(UploadHit(name=r["name"], snippet=text, parts=parts))
        return hits


def get_workspace_by_id(workspace_id: int) -> Workspace | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, slug, name FROM workspaces WHERE id = %s",
            (workspace_id,),
        ).fetchone()
        return _to_workspace(row) if row else None


def create_api_token(user_id: int, name: str, token_hash: str, policy: dict | None = None) -> int:
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO api_tokens (user_id, name, token_hash, created_at, policy_json) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (
                user_id,
                name.strip() or "token",
                token_hash,
                _now(),
                json.dumps(policy) if policy is not None else None,
            ),
        ).fetchone()
        assert row is not None
        return int(row["id"])


def list_api_tokens(user_id: int) -> list[ApiToken]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, name, created_at, last_used_at, policy_json FROM api_tokens "
            "WHERE user_id = %s ORDER BY created_at, id",
            (user_id,),
        ).fetchall()
        return [
            ApiToken(
                id=r["id"],
                name=r["name"],
                created_at=r["created_at"],
                last_used_at=r["last_used_at"],
                policy=json.loads(r["policy_json"]) if r["policy_json"] else None,
            )
            for r in rows
        ]


def revoke_api_token(user_id: int, token_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM api_tokens WHERE id = %s AND user_id = %s",
            (token_id, user_id),
        )
        return cur.rowcount > 0


def resolve_api_token(token_hash: str) -> int | None:
    """Return the owning user_id and touch last_used_at; None if the token is unknown.

    last_used_at is written at most hourly: the UI shows only the day, and an agent
    chaining MCP calls would otherwise write on every request.
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT id, user_id, last_used_at FROM api_tokens WHERE token_hash = %s",
            (token_hash,),
        ).fetchone()
        if row is None:
            return None
        # Fixed-format ISO-8601 UTC, so comparing as text is correct.
        hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
        if row["last_used_at"] is None or row["last_used_at"] < hour_ago:
            conn.execute(
                "UPDATE api_tokens SET last_used_at = %s WHERE id = %s",
                (_now(), row["id"]),
            )
        return int(row["user_id"])


def token_access(token_hash: str) -> tuple[str, dict | None] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, policy_json FROM api_tokens WHERE token_hash = %s", (token_hash,)
        ).fetchone()
        if row is None:
            return None
        return f"token:{row['id']}", json.loads(row["policy_json"]) if row["policy_json"] else None


def content_hash(content: str) -> str:
    """Identifies the body's text: metadata, line endings and trailing spaces do not count."""
    _, body = frontmatter.split(content)
    lines = [line.rstrip() for line in body.splitlines()]
    return hashlib.sha256("\n".join(lines).strip().encode()).hexdigest()


def _record_revision(conn, page_id, user_id):
    page = conn.execute("SELECT content FROM pages WHERE id = %s", (page_id,)).fetchone()
    conn.execute(
        "INSERT INTO knowledge_revisions "
        "(page_id, revision, title, content, actor, recorded_at, actor_kind, content_hash) "
        "SELECT id, revision, title, content, %s, %s, %s, %s FROM pages WHERE id = %s "
        "ON CONFLICT DO NOTHING",
        (
            access.actor.get() or f"user:{user_id}",
            _now(),
            access.actor_kind.get(),
            content_hash(page["content"]),
            page_id,
        ),
    )
