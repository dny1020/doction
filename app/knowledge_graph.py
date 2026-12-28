"""Permission-filtered graph reads and transactional relation lifecycle."""

import json
from collections import deque

from app import access, db, graph_contract
from app.relation_catalog import CATALOG, catalogue


def record(conn, workspace_id, source, target, relation_id, action, snapshot, user_id):
    conn.execute(
        "INSERT INTO knowledge_relation_history "
        "(workspace_id,source_id,target_id,relation_id,action,snapshot_json,actor,recorded_at,"
        "actor_kind) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            workspace_id,
            source,
            target,
            relation_id,
            action,
            json.dumps(snapshot),
            access.actor.get() or f"user:{user_id}",
            db._now(),
            access.actor_kind.get(),
        ),
    )


def snapshot(workspace_id):
    with db.connect() as conn:
        ws = conn.execute("SELECT slug FROM workspaces WHERE id=%s", (workspace_id,)).fetchone()
        pages = conn.execute(
            "SELECT p.id,p.slug,p.title,p.revision,m.type,m.frontmatter_json FROM pages p "
            "LEFT JOIN page_meta m ON m.page_id=p.id WHERE p.workspace_id=%s "
            "AND p.deleted_at IS NULL ORDER BY p.slug",
            (workspace_id,),
        ).fetchall()
        for p in pages:
            p["status"] = str(
                json.loads(p.pop("frontmatter_json") or "{}").get("status") or "active"
            )
        live_ids = {p["id"] for p in pages}
        pages = [p for p in pages if access.allowed(ws["slug"], "read", p["slug"])]
        by_id = {p["id"]: p for p in pages}
        links = conn.execute(
            "SELECT src_page_id,dst_page_id,dst_slug FROM page_links WHERE workspace_id=%s",
            (workspace_id,),
        ).fetchall()
        typed = conn.execute(
            "SELECT r.*, EXISTS(SELECT 1 FROM knowledge_relation_proposals q WHERE "
            "q.source_id=r.source_id AND q.target_id=r.target_id AND q.kind=r.kind "
            "AND q.status='accepted') AS confirmed FROM knowledge_relations r "
            "JOIN pages s ON s.id=r.source_id JOIN pages t ON t.id=r.target_id "
            "WHERE s.workspace_id=%s AND t.workspace_id=%s ORDER BY r.id",
            (workspace_id, workspace_id),
        ).fetchall()
        deleted = conn.execute(
            "SELECT id,slug FROM pages WHERE workspace_id=%s AND deleted_at IS NOT NULL",
            (workspace_id,),
        ).fetchall()
    deleted_slugs = {p["id"]: p["slug"] for p in deleted}
    edges = []
    for link in links:
        if link["src_page_id"] not in by_id:
            continue
        target = by_id.get(link["dst_page_id"])
        if target is not None and target["id"] == link["src_page_id"]:
            continue
        # A hidden/deleted resolved page is not a broken public target.
        if target is None and link["dst_page_id"] is not None:
            continue
        if target is None and not access.allowed(ws["slug"], "read", link["dst_slug"]):
            continue
        edges.append(
            {
                "source": by_id[link["src_page_id"]]["slug"],
                "target": target["slug"] if target else link["dst_slug"],
                "origin": "wikilink",
                "kind": "references",
                "broken": target is None,
            }
        )
    for row in typed:
        prov = json.loads(row["provenance_json"])
        # Set by an import whose evidence page was already gone.
        evidence_missing = bool(prov.pop("evidence_missing", False))
        evidence_id = prov.get("page_id")
        if evidence_id in by_id:
            if "page" in prov:
                prov["page"] = by_id[evidence_id]["slug"]
        elif evidence_id in live_ids:
            continue  # it exists, but this token may not know about it
        elif evidence_id is not None:
            evidence_missing = True
        if evidence_missing:
            slug = deleted_slugs.get(evidence_id) or prov.get("page")
            # An unidentified page cannot be checked, so only unrestricted readers see it.
            if not access.allowed(ws["slug"], "read", slug):
                continue
        if row["source_id"] not in by_id or row["target_id"] not in by_id:
            continue
        edges.append(
            {
                **row,
                "source": by_id[row["source_id"]]["slug"],
                "target": by_id[row["target_id"]]["slug"],
                "origin": "typed",
                "broken": False,
                "provenance": prov,
                "evidence_missing": evidence_missing,
                # Written directly, or accepted from a proposal someone reviewed.
                "assertion": "confirmed" if row["confirmed"] else "asserted",
            }
        )
        edges[-1].pop("confirmed")
        edges[-1].pop("provenance_json")
    return {"nodes": pages, "edges": edges, "catalogue": catalogue()}


def subgraph(user_id, args):
    from app.knowledge import bounded, workspace_for

    ws = workspace_for(user_id, args)
    access.require(ws.slug, "read")
    root = db.get_page(args.get("slug", ""), int(ws.id))
    if root is None:
        raise ValueError("Page not found")
    depth = bounded(args.get("depth"), 1, 3)
    limit = bounded(args.get("limit"), 100, 100)
    data = snapshot(int(ws.id))
    nodes = {p["slug"]: p for p in data["nodes"]}
    if root.slug not in nodes:
        raise PermissionError("Page not permitted")
    kinds = args.get("kinds")
    if kinds is not None and (
        not isinstance(kinds, list) or any(k not in {*CATALOG, "references"} for k in kinds)
    ):
        raise ValueError("Unsupported relation kinds")
    edges = [e for e in data["edges"] if kinds is None or e["kind"] in kinds]
    adjacency = {}
    for e in edges:
        if e["broken"]:
            continue
        adjacency.setdefault(e["source"], []).append(e)
        adjacency.setdefault(e["target"], []).append(e)
    found = {root.slug: {"distance": 0, "path": [root.slug], "steps": []}}
    queue = deque([root.slug])
    truncated = False
    while queue:
        current = queue.popleft()
        state = found[current]
        if state["distance"] >= depth:
            continue
        for e in adjacency.get(current, []):
            other = e["target"] if current == e["source"] else e["source"]
            if other in found:
                continue
            if len(found) >= limit:
                truncated = True
                continue
            found[other] = {
                "distance": state["distance"] + 1,
                "path": state["path"] + [other],
                "steps": state["steps"]
                + [{k: e[k] for k in ("source", "target", "origin", "kind")}],
            }
            queue.append(other)
    return {
        "workspace": ws.slug,
        "slug": root.slug,
        "nodes": [{**nodes[slug], **state} for slug, state in found.items()],
        "edges": [
            e for e in edges if e["source"] in found and (e["target"] in found or e["broken"])
        ],
        "truncated": truncated,
        "catalogue": data["catalogue"],
    }


def provenance(conn, ws, source, value):
    if value is None:
        return {}
    if not isinstance(value, dict) or value.keys() - {"page", "revision", "section", "reference"}:
        raise ValueError("Invalid provenance")
    value = dict(value)
    for key in ("page", "section", "reference"):
        if key in value and (not isinstance(value[key], str) or len(value[key]) > 2000):
            raise ValueError("Invalid provenance text")
    slug = value.get("page", source.slug)
    page = conn.execute(
        "SELECT id,revision FROM pages WHERE workspace_id=%s AND slug=%s AND deleted_at IS NULL",
        (ws.id, slug),
    ).fetchone()
    access.require(ws.slug, "read", slug)
    if page is None:
        raise ValueError("Evidence page not found")
    revision = value.get("revision", page["revision"])
    if (
        not isinstance(revision, int)
        or not conn.execute(
            "SELECT 1 FROM knowledge_revisions WHERE page_id=%s AND revision=%s",
            (page["id"], revision),
        ).fetchone()
    ):
        raise ValueError("Evidence revision not found")
    return {**value, "page_id": page["id"], "revision": revision}


def change(user_id, args, *, proposal=False):
    from app.knowledge import page_for

    ws, source = page_for(user_id, args)
    access.require(ws.slug, "relate", source.slug)
    access.require(ws.slug, "read", args.get("target"))
    if proposal and (not isinstance(args.get("evidence"), str) or not args["evidence"].strip()):
        raise ValueError("A proposal needs evidence")
    normalized = graph_contract.normalize(
        [{k: args[k] for k in ("kind", "target", "evidence") if k in args}]
    )[0]
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (int(ws.id),))
        current = conn.execute(
            "SELECT id FROM pages WHERE id=%s AND deleted_at IS NULL", (source.id,)
        ).fetchone()
        if current is None:
            raise ValueError("Source page not found")
        target = conn.execute(
            "SELECT id,slug FROM pages WHERE workspace_id=%s AND deleted_at IS NULL "
            "AND (slug=%s OR id IN (SELECT page_id FROM page_aliases WHERE "
            "workspace_id=%s AND slug=%s))",
            (ws.id, normalized["target"], ws.id, normalized["target"]),
        ).fetchone()
        if target is not None:
            access.require(ws.slug, "read", target["slug"])
        if target is None:
            raise ValueError("Target page not found in this workspace")
        if source.id == target["id"]:
            raise ValueError("A page cannot relate to itself")
        prov = provenance(conn, ws, source, args.get("provenance"))
        # Constant table alternatives, never document-derived SQL.
        insert_proposal = (
            "INSERT INTO knowledge_relation_proposals "
            "(source_id,target_id,kind,evidence,provenance_json,actor,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(source_id,target_id,kind) "
            "DO NOTHING RETURNING *"
        )
        insert_relation = (
            "INSERT INTO knowledge_relations "
            "(source_id,target_id,kind,evidence,provenance_json,actor,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(source_id,target_id,kind) "
            "DO NOTHING RETURNING *"
        )
        query = insert_proposal if proposal else insert_relation
        row = conn.execute(
            query,
            (
                source.id,
                target["id"],
                normalized["kind"],
                normalized["evidence"],
                json.dumps(prov),
                access.actor.get() or f"user:{user_id}",
                db._now(),
            ),
        ).fetchone()
        if row:
            record(
                conn,
                ws.id,
                source.id,
                target["id"],
                None if proposal else row["id"],
                "proposed" if proposal else "created",
                {**normalized, "provenance": prov},
                user_id,
            )
        elif not proposal:
            _check_same_claim(conn, source.id, target["id"], normalized, args)
        if proposal:
            row = conn.execute(
                (
                    "SELECT * FROM knowledge_relation_proposals WHERE source_id=%s "
                    "AND target_id=%s AND kind=%s"
                ),
                (source.id, target["id"], normalized["kind"]),
            ).fetchone()
            return {"proposal": public_proposal(row, source.slug, target["slug"])}
        graph_contract.validate(conn, source.id)
    from app.knowledge import relations

    return {"relations": relations(int(ws.id), source.id)}


def _check_same_claim(conn, source_id, target_id, normalized, args):
    """Repeating a relation is a retry; new evidence for it would be lost without an error."""
    row = conn.execute(
        "SELECT id, revision, evidence, provenance_json FROM knowledge_relations "
        "WHERE source_id=%s AND target_id=%s AND kind=%s",
        (source_id, target_id, normalized["kind"]),
    ).fetchone()
    stored = json.loads(row["provenance_json"])
    given = args.get("provenance") or {}
    if (normalized["evidence"] and normalized["evidence"] != row["evidence"]) or any(
        stored.get(key) != value for key, value in given.items()
    ):
        raise db.RevisionConflict(
            "This relation already exists with other evidence, which was kept. To replace it, "
            f"call update_knowledge_relation with relation_id {row['id']} and "
            f"expected_revision {row['revision']}"
        )


def public_proposal(row, source, target):
    return {
        **{k: v for k, v in row.items() if k != "provenance_json"},
        "source": source,
        "target": target,
        "provenance": json.loads(row["provenance_json"]),
    }


def proposals(user_id, args):
    from app.knowledge import bounded, workspace_for

    ws = workspace_for(user_id, args)
    access.require(ws.slug, "read")
    status = args.get("status", "pending")
    if status not in {"pending", "accepted", "rejected", "all"}:
        raise ValueError("Invalid proposal status")
    limit = bounded(args.get("limit"), 100, 100)
    offset = int(args.get("offset", 0))
    if offset < 0:
        raise ValueError("offset must be nonnegative")
    slug = args.get("slug")
    page = db.get_page(slug, int(ws.id)) if slug else None
    if page is not None:
        slug = page.slug
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT r.*,s.slug AS source,t.slug AS target FROM knowledge_relation_proposals r "
            "JOIN pages s ON s.id=r.source_id JOIN pages t ON t.id=r.target_id "
            "WHERE s.workspace_id=%s AND t.workspace_id=%s AND s.deleted_at IS "
            "NULL AND t.deleted_at IS NULL "
            "ORDER BY r.id",
            (ws.id, ws.id),
        ).fetchall()
    rows = [
        public_proposal(r, r["source"], r["target"])
        for r in rows
        if (status == "all" or r["status"] == status)
        and (not slug or slug in (r["source"], r["target"]))
        and access.allowed(ws.slug, "read", r["source"])
        and access.allowed(ws.slug, "read", r["target"])
    ]
    return {
        "proposals": rows[offset : offset + limit],
        "next_offset": offset + limit if len(rows) > offset + limit else None,
    }


def resolve(user_id, args):
    from app.knowledge import workspace_for

    ws = workspace_for(user_id, args)
    status = args.get("status")
    if status not in {"accepted", "rejected"}:
        raise ValueError("Choose accepted or rejected")
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (int(ws.id),))
        row = conn.execute(
            "SELECT r.*,s.slug AS source,t.slug AS target FROM knowledge_relation_proposals r "
            "JOIN pages s ON s.id=r.source_id JOIN pages t ON t.id=r.target_id "
            "WHERE r.id=%s AND s.workspace_id=%s AND t.workspace_id=%s "
            "AND s.deleted_at IS NULL AND t.deleted_at IS NULL FOR UPDATE OF r",
            (int(args["proposal_id"]), ws.id, ws.id),
        ).fetchone()
        if row is None:
            raise ValueError("Proposal not found")
        access.require(ws.slug, "relate", row["source"])
        access.require(ws.slug, "read", row["target"])
        if row["status"] != "pending":
            if row["status"] != status:
                raise db.RevisionConflict("Proposal already resolved")
            return {"proposal": public_proposal(row, row["source"], row["target"])}
        if status == "accepted":
            inserted = conn.execute(
                "INSERT INTO knowledge_relations "
                "(source_id,target_id,kind,evidence,provenance_json,actor,created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                (
                    row["source_id"],
                    row["target_id"],
                    row["kind"],
                    row["evidence"],
                    row["provenance_json"],
                    access.actor.get() or f"user:{user_id}",
                    db._now(),
                ),
            ).fetchone()
            if inserted:
                record(
                    conn,
                    ws.id,
                    row["source_id"],
                    row["target_id"],
                    inserted["id"],
                    "created",
                    public_proposal(row, row["source"], row["target"]),
                    user_id,
                )
            graph_contract.validate(conn, row["source_id"])
        record(
            conn,
            ws.id,
            row["source_id"],
            row["target_id"],
            None,
            status,
            public_proposal(row, row["source"], row["target"]),
            user_id,
        )
        source_slug, target_slug = row["source"], row["target"]
        row = conn.execute(
            (
                "UPDATE knowledge_relation_proposals SET "
                "status=%s,resolved_by=%s,resolved_at=%s WHERE id=%s RETURNING *"
            ),
            (status, access.actor.get() or f"user:{user_id}", db._now(), row["id"]),
        ).fetchone()
    return {"proposal": public_proposal(row, source_slug, target_slug)}


def history(user_id, args):
    from app.knowledge import bounded, page_for

    ws, page = page_for(user_id, args)
    access.require(ws.slug, "read")
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT h.*,s.slug AS source,t.slug AS target FROM knowledge_relation_history h "
            "JOIN pages s ON s.id=h.source_id JOIN pages t ON t.id=h.target_id "
            "WHERE h.workspace_id=%s AND (h.source_id=%s OR h.target_id=%s) "
            "AND s.deleted_at IS NULL AND t.deleted_at IS NULL ORDER BY h.id DESC",
            (ws.id, page.id, page.id),
        ).fetchall()
    rows = [
        {**r, "snapshot": json.loads(r["snapshot_json"])}
        for r in rows
        if access.allowed(ws.slug, "read", r["source"])
        and access.allowed(ws.slug, "read", r["target"])
    ]
    offset = int(args.get("offset", 0))
    limit = bounded(args.get("limit"), 20, 100)
    if offset < 0:
        raise ValueError("offset must be nonnegative")
    return {
        "history": rows[offset : offset + limit],
        "next_offset": offset + limit if len(rows) > offset + limit else None,
    }


def edit(user_id, args):
    from app.knowledge import page_for, relations

    ws, page = page_for(user_id, args)
    access.require(ws.slug, "relate", page.slug)
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (int(ws.id),))
        row = conn.execute(
            "SELECT * FROM knowledge_relations WHERE id=%s AND source_id=%s FOR UPDATE",
            (int(args["relation_id"]), page.id),
        ).fetchone()
        if row is None:
            raise ValueError("Relation not found")
        if args.get("expected_revision") != row["revision"]:
            raise db.RevisionConflict("Relation changed; reload before editing")
        target = conn.execute(
            "SELECT id,slug FROM pages WHERE workspace_id=%s AND slug=%s AND deleted_at IS NULL",
            (ws.id, args.get("target")),
        ).fetchone()
        if target is None or target["id"] == page.id:
            raise ValueError("Invalid target")
        access.require(ws.slug, "read", target["slug"])
        old = conn.execute("SELECT slug FROM pages WHERE id=%s", (row["target_id"],)).fetchone()
        access.require(ws.slug, "read", old["slug"])
        normalized = graph_contract.normalize(
            [{k: args[k] for k in ("kind", "target", "evidence") if k in args}]
        )[0]
        if conn.execute(
            (
                "SELECT 1 FROM knowledge_relations WHERE source_id=%s AND "
                "target_id=%s AND kind=%s AND id<>%s"
            ),
            (page.id, target["id"], normalized["kind"], row["id"]),
        ).fetchone():
            raise db.RevisionConflict("Relation already exists")
        prov = provenance(conn, ws, page, args.get("provenance"))
        conn.execute(
            (
                "UPDATE knowledge_relations SET "
                "target_id=%s,kind=%s,evidence=%s,provenance_json=%s,"
                "revision=revision+1 WHERE id=%s"
            ),
            (target["id"], normalized["kind"], normalized["evidence"], json.dumps(prov), row["id"]),
        )
        graph_contract.validate(conn, page.id)
        record(
            conn,
            ws.id,
            page.id,
            row["target_id"],
            row["id"],
            "updated",
            {"before": dict(row), "after": {**normalized, "provenance": prov}},
            user_id,
        )
    return {"relations": relations(int(ws.id), page.id)}
