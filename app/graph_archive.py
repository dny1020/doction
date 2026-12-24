"""Portable Markdown + graph archives; validated before one import transaction."""

import io
import json
import zipfile

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import access, db, graph_contract

MAX_BYTES = 64 * 1024 * 1024


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Page(Record):
    id: int
    slug: str
    title: str
    revision: int = Field(ge=1)
    parent_id: int | None
    graph_required: bool
    aliases: list[str]
    revisions: list[dict]


class Edge(Record):
    source_id: int
    target_id: int
    kind: str
    evidence: str
    provenance: dict
    actor: str
    created_at: str
    status: str | None = None
    resolved_by: str | None = None
    resolved_at: str | None = None


class Manifest(Record):
    version: int
    workspace: str
    pages: list[Page] = Field(max_length=5000)
    relations: list[Edge] = Field(max_length=20000)
    proposals: list[Edge] = Field(max_length=20000)


def export_workspace(workspace_id):
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ws = conn.execute("SELECT slug FROM workspaces WHERE id=%s", (workspace_id,)).fetchone()
        pages = conn.execute(
            (
                "SELECT id,slug,title,content,revision,parent_id,graph_required "
                "FROM pages WHERE workspace_id=%s AND deleted_at IS NULL ORDER BY "
                "id"
            ),
            (workspace_id,),
        ).fetchall()
        ids = {p["id"] for p in pages}
        for p in pages:
            p["parent_id"] = p["parent_id"] if p["parent_id"] in ids else None
            p["aliases"] = [
                r["slug"]
                for r in conn.execute(
                    "SELECT slug FROM page_aliases WHERE page_id=%s ORDER BY slug", (p["id"],)
                ).fetchall()
            ]
            p["revisions"] = conn.execute(
                (
                    "SELECT revision,title,content,actor,recorded_at FROM "
                    "knowledge_revisions WHERE page_id=%s ORDER BY revision"
                ),
                (p["id"],),
            ).fetchall()
        edges = []
        proposals = []
        for table, target in [
            ("knowledge_relations", edges),
            ("knowledge_relation_proposals", proposals),
        ]:
            query = (
                (
                    "SELECT r.* FROM knowledge_relations r JOIN pages s ON "
                    "s.id=r.source_id WHERE s.workspace_id=%s"
                )
                if table == "knowledge_relations"
                else (
                    "SELECT r.* FROM knowledge_relation_proposals r JOIN pages s ON "
                    "s.id=r.source_id WHERE s.workspace_id=%s"
                )
            )
            for row in conn.execute(query, (workspace_id,)).fetchall():
                if row["source_id"] not in ids or row["target_id"] not in ids:
                    continue
                prov = json.loads(row["provenance_json"])
                if prov.get("page_id") is not None and prov["page_id"] not in ids:
                    # Its page and revision do not travel; the quoted evidence still does.
                    prov = {k: v for k, v in prov.items() if k not in ("page_id", "revision")}
                    prov["evidence_missing"] = True
                edge = {
                    k: row[k]
                    for k in ("source_id", "target_id", "kind", "evidence", "actor", "created_at")
                }
                edge["provenance"] = prov
                edge["status"] = row.get("status")
                edge["resolved_by"] = row.get("resolved_by")
                edge["resolved_at"] = row.get("resolved_at")
                target.append(edge)
        manifest = {
            "version": 1,
            "workspace": ws["slug"],
            "pages": [{k: v for k, v in p.items() if k != "content"} for p in pages],
            "relations": edges,
            "proposals": proposals,
        }
    encoded = json.dumps(manifest, ensure_ascii=False)
    if len(encoded.encode()) + sum(len(p["content"].encode()) for p in pages) > MAX_BYTES:
        raise ValueError("Workspace archive exceeds the 64 MiB expanded limit")
    if len(pages) > 5000 or len(edges) > 20000 or len(proposals) > 20000:
        raise ValueError("Workspace archive exceeds the supported record limits")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in pages:
            z.writestr(f"{ws['slug']}/{p['slug']}.md", p["content"])
        z.writestr(f"{ws['slug']}/graph.json", encoded)
    return buf.getvalue()


def validate_archive(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Archive too large")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            if len(infos) > 5001 or sum(i.file_size for i in infos) > MAX_BYTES:
                raise ValueError("Archive expanded size exceeds limit")
            names = [i.filename for i in infos]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate archive paths")
            graphs = [n for n in names if n.endswith("/graph.json")]
            if len(graphs) != 1:
                raise ValueError("Expected one graph.json manifest")
            manifest = Manifest.model_validate_json(z.read(graphs[0]))
            if manifest.version != 1 or db.slugify(manifest.workspace) != manifest.workspace:
                raise ValueError("Unsupported manifest")
            pages = {p.id: p for p in manifest.pages}
            if len(pages) != len(manifest.pages) or len({p.slug for p in pages.values()}) != len(
                pages
            ):
                raise ValueError("Duplicate page identity")
            aliases = {}
            contents = {}
            expected = {f"{manifest.workspace}/graph.json"}
            for p in pages.values():
                if not p.slug or db.slugify(p.slug) != p.slug:
                    raise ValueError("Invalid page slug")
                filename = f"{manifest.workspace}/{p.slug}.md"
                expected.add(filename)
                contents[p.id] = z.read(filename).decode("utf-8")
                db._check_content_size(contents[p.id])
                if p.parent_id is not None and p.parent_id not in pages:
                    raise ValueError("Parent outside workspace")
                seen = {p.id}
                parent = p.parent_id
                while parent is not None:
                    if parent in seen:
                        raise ValueError("Parent cycle")
                    seen.add(parent)
                    parent = pages[parent].parent_id
                revisions = {r.get("revision") for r in p.revisions}
                if len(revisions) != len(p.revisions) or p.revision not in revisions:
                    raise ValueError("Invalid revision history")
                for r in p.revisions:
                    if (
                        set(r) != {"revision", "title", "content", "actor", "recorded_at"}
                        or not isinstance(r["revision"], int)
                        or r["revision"] < 1
                        or any(
                            not isinstance(r[k], str)
                            for k in ("title", "content", "actor", "recorded_at")
                        )
                    ):
                        raise ValueError("Invalid revision")
                    db._check_content_size(r["content"])
                    if r["revision"] == p.revision and (
                        r["content"] != contents[p.id] or r["title"] != p.title
                    ):
                        raise ValueError("Current revision does not match Markdown")
                for alias in [p.slug, *p.aliases]:
                    if not alias or db.slugify(alias) != alias or alias in aliases:
                        raise ValueError("Ambiguous alias")
                    aliases[alias] = p.id
            if set(names) != expected or graphs[0] != f"{manifest.workspace}/graph.json":
                raise ValueError("Unexpected archive paths")
            for collection in [manifest.relations, manifest.proposals]:
                seen = set()
                for e in collection:
                    key = (e.source_id, e.target_id, e.kind)
                    if (
                        key in seen
                        or e.source_id not in pages
                        or e.target_id not in pages
                        or e.kind not in graph_contract.KINDS
                    ):
                        raise ValueError("Invalid or duplicate relationship")
                    seen.add(key)
                    if len(e.evidence) > 4000 or e.status not in {
                        None,
                        "pending",
                        "accepted",
                        "rejected",
                    }:
                        raise ValueError("Invalid relationship metadata")
                    if e.provenance:
                        if e.provenance.keys() - {
                            "page_id",
                            "page",
                            "revision",
                            "section",
                            "reference",
                            "evidence_missing",
                        }:
                            raise ValueError("Invalid provenance fields")
                        missing = e.provenance.get("evidence_missing", False)
                        if missing not in (True, False) or (missing and "page_id" in e.provenance):
                            raise ValueError("Invalid provenance fields")
                        evidence = pages.get(e.provenance.get("page_id"))
                        if missing:
                            pass
                        elif evidence is None or e.provenance.get("revision") not in {
                            r["revision"] for r in evidence.revisions
                        }:
                            raise ValueError("Evidence outside archive or missing revision")
                        for key in ("page", "section", "reference"):
                            if key in e.provenance and (
                                not isinstance(e.provenance[key], str)
                                or len(e.provenance[key]) > 2000
                            ):
                                raise ValueError("Invalid provenance text")
            return manifest, contents
    except (
        zipfile.BadZipFile,
        KeyError,
        UnicodeDecodeError,
        ValidationError,
        TypeError,
        RuntimeError,
        NotImplementedError,
    ) as exc:
        raise ValueError("Invalid graph archive") from exc


def new_workspace(conn, user_id, name):
    """An empty workspace owned by the caller, as (id, slug)."""
    name = name.strip() or "Imported workspace"
    now = db._now()
    conn.execute("SELECT pg_advisory_xact_lock(-2718281828)")
    slug = db._unique_workspace_slug(conn, db.slugify(name))
    row = conn.execute(
        "INSERT INTO workspaces(user_id,slug,name,created_at) VALUES (%s,%s,%s,%s) RETURNING id",
        (user_id, slug, name, now),
    ).fetchone()
    conn.execute(
        "INSERT INTO workspace_members(workspace_id,user_id,role,created_at) "
        "VALUES (%s,%s,'owner',%s)",
        (row["id"], user_id, now),
    )
    return row["id"], slug


def import_workspace(user_id, name, raw):
    if access.policy.get() is not None:
        raise PermissionError("Restricted tokens cannot import workspaces")
    manifest, contents = validate_archive(raw)
    with db.connect() as conn:
        now = db._now()
        ws, slug = new_workspace(conn, user_id, name)
        ids = {}
        for p in manifest.pages:
            ids[p.id] = conn.execute(
                (
                    "INSERT INTO "
                    "pages(user_id,workspace_id,slug,title,content,created_at,"
                    "updated_at,updated_by,revision,graph_required) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id"
                ),
                (
                    user_id,
                    ws,
                    p.slug,
                    p.title,
                    contents[p.id],
                    now,
                    now,
                    user_id,
                    p.revision,
                    p.graph_required,
                ),
            ).fetchone()["id"]
            for r in p.revisions:
                conn.execute(
                    (
                        "INSERT INTO "
                        "knowledge_revisions(page_id,revision,title,content,actor,recorded_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s)"
                    ),
                    (
                        ids[p.id],
                        r["revision"],
                        r["title"],
                        r["content"],
                        r["actor"],
                        r["recorded_at"],
                    ),
                )
        for p in manifest.pages:
            conn.execute(
                "UPDATE pages SET parent_id=%s WHERE id=%s", (ids.get(p.parent_id), ids[p.id])
            )
            for alias in p.aliases:
                conn.execute(
                    (
                        "INSERT INTO page_aliases(workspace_id,slug,page_id,created_at) "
                        "VALUES (%s,%s,%s,%s)"
                    ),
                    (ws, alias, ids[p.id], now),
                )
        for p in manifest.pages:
            db._index_page_meta(conn, ids[p.id], ws, contents[p.id])
        conn.execute(
            (
                "UPDATE page_links l SET dst_page_id=p.id FROM pages p WHERE "
                "l.workspace_id=%s AND p.workspace_id=%s AND l.dst_slug=p.slug"
            ),
            (ws, ws),
        )
        conn.execute(
            (
                "UPDATE page_links l SET dst_page_id=a.page_id FROM page_aliases "
                "a WHERE l.workspace_id=%s AND a.workspace_id=%s AND "
                "l.dst_slug=a.slug AND l.dst_page_id IS NULL"
            ),
            (ws, ws),
        )
        for is_proposal, collection in [(False, manifest.relations), (True, manifest.proposals)]:
            for e in collection:
                prov = dict(e.provenance)
                if "page_id" in prov:
                    prov["page_id"] = ids[prov["page_id"]]
                values = (
                    ids[e.source_id],
                    ids[e.target_id],
                    e.kind,
                    e.evidence,
                    json.dumps(prov),
                    e.actor,
                    e.created_at,
                )
                if is_proposal:
                    conn.execute(
                        (
                            "INSERT INTO "
                            "knowledge_relation_proposals(source_id,target_id,kind,evidence,"
                            "provenance_json,actor,created_at,status,resolved_by,resolved_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
                        ),
                        (*values, e.status or "pending", e.resolved_by, e.resolved_at),
                    )
                else:
                    inserted = conn.execute(
                        (
                            "INSERT INTO "
                            "knowledge_relations(source_id,target_id,kind,evidence,"
                            "provenance_json,actor,created_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id"
                        ),
                        values,
                    ).fetchone()
                    from app.knowledge_graph import record

                    record(
                        conn,
                        ws,
                        ids[e.source_id],
                        ids[e.target_id],
                        inserted["id"],
                        "created",
                        {
                            "imported_from": manifest.workspace,
                            "evidence": e.evidence,
                            "provenance": prov,
                        },
                        user_id,
                    )
        for page_id in ids.values():
            graph_contract.validate(conn, page_id)
    return {
        "slug": slug,
        "pages": len(ids),
        "relations": len(manifest.relations),
        "proposals": len(manifest.proposals),
    }
