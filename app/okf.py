"""Export a workspace as an Open Knowledge Format 0.3 bundle.

OKF is a copy for exchange, never the internal model: pages are read, converted and zipped,
and nothing in the database changes.
"""

import hashlib
import io
import json
import posixpath
import re
import zipfile
from datetime import UTC
from urllib.parse import quote

import yaml

from app import db, frontmatter, graph_contract, meta, trust
from app.graph_archive import MAX_BYTES

VERSION = "0.3"
UNTYPED = "Document"
REPORT_NAME = "doction-export.json"

RESERVED = {"index", "log"}
_STATUSES = {"active": "stable", "archived": "deprecated", "superseded": "deprecated"}
# Keys whose spelling matters to an OKF reader; doction reads them in any case.
_OKF_KEYS = {"type", "title", "description", "resource", "tags", "sources", "usage_window"}
_OKF_KEYS |= {"status", "superseded_by", "stale_after"}
_NOT_INCLUDED = [
    "revision history",
    "proposed relations",
    "members and permissions",
    "reminders",
    "files that pages were imported from",
]

_FENCE_RE = re.compile(r"^[ ]{0,3}(```|~~~)")
_CODE_SPAN_RE = re.compile(r"`[^`]*`")
UPLOAD_RE = re.compile(r"/uploads/([0-9a-f]{32}\.[a-z0-9]{2,5})")
# Characters YAML forbids or reads as a line break, legal inside a JSON string.
_UNSAFE_RE = re.compile("[\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]")


class _Loader(yaml.SafeLoader):
    """YAML 1.2 values as OKF reads them, except that dates and decimals stay as written."""

    def construct_mapping(self, node, deep=False):
        keys = [str(key.value) for key, _ in node.value]
        if len(keys) != len(set(keys)):
            raise yaml.YAMLError("duplicate key")
        return super().construct_mapping(node, deep=deep)


_Loader.yaml_implicit_resolvers = {}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^[-+]?(?:0|[1-9][0-9]*)$"), list("-+0123456789")
)


# ── Metadata ─────────────────────────────────────────────────────────────────


def _escape(match) -> str:
    return f"\\u{ord(match.group(0)):04x}"


def _dump(value) -> str:
    """A value on one line: JSON is valid YAML and leaves no type to guess."""
    return _UNSAFE_RE.sub(_escape, json.dumps(value, ensure_ascii=False))


def load(content: str) -> dict | None:
    """The metadata block with its types, or None if an OKF reader would reject it."""
    if not frontmatter.is_valid(content):
        return None
    try:
        data = yaml.load(frontmatter.inner(content), Loader=_Loader)
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    if not data:
        return {}
    return {str(key): value for key, value in data.items()}


def _lowercase(data: dict) -> dict:
    return {key.strip().lower(): value for key, value in data.items()}


def _write_metadata(content: str, changes: dict) -> tuple[str, bool]:
    """Apply `changes` (None removes a key), keeping the other lines as they were.

    The second value is True when the block had to be written again from its values.
    """
    loaded = load(content)
    front = _lowercase(frontmatter.parse(content)[0] if loaded is None else loaded)
    for key in loaded or {}:
        name = key.strip().lower()
        if key != name and name in _OKF_KEYS:
            changes = {name: front[name], **changes}

    expected = {**front, **changes}
    expected = {key: value for key, value in expected.items() if value is not None}
    if loaded is not None:
        lines = {k: None if v is None else _dump(v) for k, v in changes.items()}
        edited = frontmatter.replace_keys(content, lines)
        result = load(edited)
        if result is not None:
            result = {k: v for k, v in _lowercase(result).items() if v is not None}
            if result == expected:
                return edited, False
    block = [f"{_dump(key)}: {_dump(value)}" for key, value in expected.items()]
    return "\n".join(["---", *block, "---", ""]) + frontmatter.split(content)[1], True


def _instant(value) -> str | None:
    moment = trust.instant(value)
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _actor(name: str, kind: str | None) -> str:
    """An OKF actor. Only a browser session is a person; ids stand in for names and emails."""
    scheme = {"human": "human", "process": "process"}.get(kind or "", "doction")
    return f"{scheme}:{re.sub(r'[^A-Za-z0-9._-]+', '-', name)}"


def _event(row: dict, date_key: str) -> dict:
    event = {"by": _actor(row["actor"], row["actor_kind"]), "at": _instant(row[date_key])}
    return {key: value for key, value in event.items() if value}


# ── Paths and links ──────────────────────────────────────────────────────────


def _paths(pages: list[dict], fixed: dict[int, str], taken: set[str]) -> dict[int, str]:
    """Page id to its path: where it was imported from, or `parent/child.md`."""
    by_id = {page["id"]: page for page in pages}
    paths = {page_id: path for page_id, path in fixed.items() if page_id in by_id}
    used = taken | set(paths.values())
    for page in pages:
        chain = []
        current = page
        while current and current["id"] not in paths and current not in chain:
            chain.append(current)
            current = by_id.get(current["parent_id"])
        for item in reversed(chain):
            parent = paths.get(item["parent_id"])
            folder = parent[:-3] + "/" if parent else ""
            name = item["slug"]
            while name in RESERVED or f"{folder}{name}.md" in used:
                name += "-page"
            paths[item["id"]] = f"{folder}{name}.md"
            used.add(paths[item["id"]])
    return paths


def _blank(match) -> str:
    return " " * len(match.group(0))


def _mask_code(text: str) -> str:
    """The same text with code blanked out, so every offset still matches."""
    lines = []
    fence = ""
    for line in text.splitlines(keepends=True):
        mark = _FENCE_RE.match(line)
        if fence or mark:
            lines.append(" " * len(line))
            if not fence:
                fence = mark.group(1)
            elif mark and mark.group(1) == fence:
                fence = ""
        else:
            lines.append(line)
    return _CODE_SPAN_RE.sub(_blank, "".join(lines))


def _convert_links(body: str, path: str, targets: dict[str, str]) -> tuple[str, list[str]]:
    """Wikilinks as relative Markdown links, and the ones that lead nowhere yet."""
    folder = posixpath.dirname(path)
    result = []
    broken = []
    position = 0
    for match in meta.WIKILINK_RE.finditer(_mask_code(body)):
        target = match.group(1).strip()
        page, section = meta.split_section(target)
        if not page:
            continue
        destination = targets.get(db.slugify(page))
        if destination is None:
            broken.append(target)
            continue
        inner = body[match.start() + 2 : match.end() - 2]
        _, _, label = inner.partition("|")
        label = label.strip() or target.rstrip("\\")
        link = posixpath.relpath(destination, folder or ".")
        anchor = f"#{db.slugify(section)}" if section else ""
        result.append(body[position : match.start()] + f"[{label}]({quote(link)}{anchor})")
        position = match.end()
    result.append(body[position:])
    return "".join(result), broken


# ── Relations and origin ─────────────────────────────────────────────────────


def file_hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def declared_relations(front: dict) -> list[dict]:
    """The entries of `x-doction-relations` that are mappings."""
    value = front.get("x-doction-relations")
    if not isinstance(value, list):
        return []
    return [relation for relation in value if isinstance(relation, dict)]


def is_known_relation(relation: dict, paths: set[str]) -> bool:
    kind, target = relation.get("kind"), relation.get("target")
    return (
        isinstance(kind, str)
        and kind in graph_contract.KINDS
        and isinstance(target, str)
        and target.startswith("/")
        and target[1:] in paths
    )


def relation_key(relation: dict) -> tuple[str, str, str]:
    return (
        str(relation.get("kind")),
        str(relation.get("target")),
        str(relation.get("evidence") or ""),
    )


def _merge_relations(front: dict, current: list[dict], paths: set[str]) -> list[dict] | None:
    """The relations to write in an imported page, or None when the file already has them."""
    declared = declared_relations(front)
    known = [relation for relation in declared if is_known_relation(relation, paths)]
    if {relation_key(r) for r in known} == {relation_key(r) for r in current}:
        return None
    return [r for r in declared if r not in known] + current


def _as_list(value) -> list:
    if not value:
        return []
    return value if isinstance(value, list) else [value]


# ── Concepts ─────────────────────────────────────────────────────────────────


def _tags(content: str, front: dict) -> list[str] | None:
    """The tag list to write, or None when the block already says it all."""
    declared = front.get("tags")
    if isinstance(declared, str):
        written = [tag.strip() for tag in declared.split(",") if tag.strip()]
    elif isinstance(declared, list):
        written = [str(tag) for tag in declared if tag is not None]
    else:
        written = []
    known = {meta.normalize_tag(tag) for tag in written}
    inline = [tag for tag in meta.extract_tags(content) if tag not in known]
    if not inline and (written == declared or not written):
        return None
    return written + inline


def _lifecycle(front: dict, replacement: str | None) -> dict:
    raw = front.get("status")
    if not isinstance(raw, str) or not raw.strip():
        return {}
    status = raw.strip().lower()
    changes = {}
    if _STATUSES.get(status, status) != raw:
        changes["status"] = _STATUSES.get(status, status)
    if status == "superseded":
        # OKF has one word for both, and doction tells them apart.
        changes["x-doction-status"] = status
    if replacement and _STATUSES.get(status, status) == "deprecated":
        changes["superseded_by"] = "/" + replacement
    return changes


def _concept(page: dict, path: str, data: dict) -> tuple[str, dict]:
    """The page as an OKF file, and what the report should say about it."""
    content = page["content"]
    origin = data["origins"].get(page["id"])
    same_text = origin is not None and origin["body_hash"] == db.content_hash(content)
    loaded = load(content)
    front = _lowercase(frontmatter.parse(content)[0] if loaded is None else loaded)
    relations = data["relations"].get(page["id"], [])
    if origin:
        relations = _merge_relations(front, relations, data["paths"])
    checks = data["verified"].get(page["id"])
    if same_text and checks:
        # Nobody has changed the text since it arrived, so its own checks still count.
        checks = [*_as_list(front.get("verified")), *checks]

    if origin and page["title"] == origin["title"] and file_hash(content) == origin["sha256"]:
        changes = {"verified": checks, "x-doction-relations": relations}
        changes = {key: value for key, value in changes.items() if value is not None}
        if not changes:
            return content, {"broken": [], "declared": False, "rebuilt": False}
        text, rebuilt = _write_metadata(content, changes)
        return text, {"broken": [], "declared": False, "rebuilt": rebuilt}

    changes = _lifecycle(front, data["replacements"].get(page["id"]))

    page_type = meta.page_type(content)
    if not page_type:
        changes["type"] = UNTYPED
        changes["x-doction-untyped"] = True
    elif front.get("type") != page_type:
        changes["type"] = page_type
    if front.get("title") != page["title"] and not (origin and page["title"] == origin["title"]):
        changes["title"] = page["title"]
    tags = None if origin else _tags(content, front)
    if tags:
        changes["tags"] = tags
    if not origin and posixpath.basename(path) != page["slug"] + ".md":
        changes["x-doction-slug"] = page["slug"]
    if page["id"] in data["aliases"]:
        changes["x-doction-aliases"] = data["aliases"][page["id"]]

    # What a page says about its own review is kept, but not where a reader would trust it.
    declared = {}
    if not same_text:
        declared = {key: front[key] for key in ("generated", "verified") if front.get(key)}
        changes["generated"] = data["generated"].get(page["id"])
        changes["verified"] = checks
    elif checks:
        changes["verified"] = checks
    if declared:
        changes["x-doction-declared"] = declared

    if relations is not None and (relations or origin):
        changes["x-doction-relations"] = relations
        derived = [r["target"] for r in relations if r.get("kind") == "derived_from"]
        sources = _as_list(front.get("sources"))
        cited = {source.get("resource") for source in sources if isinstance(source, dict)}
        added = [{"resource": target} for target in derived if target not in cited]
        if added:
            changes["sources"] = [*sources, *added]

    block, body = frontmatter.split(content)
    body, broken = _convert_links(body, path, data["targets"])
    text, rebuilt = _write_metadata(block + body, changes)
    return text, {"broken": broken, "declared": bool(declared), "rebuilt": rebuilt}


def _index(workspace: dict, pages: list[dict], paths: dict[int, str]) -> str:
    """The root listing, grouped by type."""
    groups: dict[str, list[str]] = {}
    for page in pages:
        title = re.sub(r"([\\\[\]])", r"\\\1", " ".join(page["title"].split()))
        entry = f"* [{title}]({quote(paths[page['id']])})"
        description = frontmatter.parse(page["content"])[0].get("description")
        if isinstance(description, str) and description.strip():
            entry += " - " + " ".join(description.split())
        page_type = " ".join((meta.page_type(page["content"]) or UNTYPED).split())
        groups.setdefault(page_type, []).append(entry)
    lines = [
        "---",
        f"okf_version: {_dump(VERSION)}",
        f"title: {_dump(workspace['name'])}",
        f"x-doction-workspace: {_dump(workspace['slug'])}",
        "---",
    ]
    for page_type in sorted(groups):
        lines += ["", f"# {page_type}", "", *sorted(groups[page_type])]
    return "\n".join(lines) + "\n"


# ── Export ───────────────────────────────────────────────────────────────────


def _generated(conn, workspace_id: int, pages: list[dict]) -> dict[int, dict]:
    """Who wrote each page's current text, and when it first read this way."""
    current = {page["id"]: db.content_hash(page["content"]) for page in pages}
    rows = conn.execute(
        "SELECT r.page_id, r.actor, r.actor_kind, r.recorded_at, r.content_hash, "
        "CASE WHEN r.content_hash IS NULL THEN r.content END AS content "
        "FROM knowledge_revisions r JOIN pages p ON p.id = r.page_id "
        "WHERE p.workspace_id = %s AND p.deleted_at IS NULL ORDER BY r.page_id, r.revision",
        (workspace_id,),
    )
    result = {}
    for row in rows:
        written = row["content_hash"] or db.content_hash(row["content"])
        if row["page_id"] not in result and written == current.get(row["page_id"]):
            result[row["page_id"]] = _event(row, "recorded_at")
    return result


def _verified(conn, workspace_id: int, pages: list[dict]) -> dict[int, list[dict]]:
    """Checks this server saw of the text as it is now."""
    current = {page["id"]: db.content_hash(page["content"]) for page in pages}
    rows = conn.execute(
        "SELECT v.page_id, v.actor, v.actor_kind, v.created_at, v.content_hash "
        "FROM knowledge_verifications v JOIN pages p ON p.id = v.page_id "
        "WHERE p.workspace_id = %s AND v.withdrawn_at IS NULL ORDER BY v.id",
        (workspace_id,),
    )
    result: dict[int, list[dict]] = {}
    for row in rows:
        if row["content_hash"] == current.get(row["page_id"]):
            result.setdefault(row["page_id"], []).append(_event(row, "created_at"))
    return result


def _relations(conn, workspace_id: int, paths: dict[int, str]) -> tuple[dict, dict]:
    """(relations by source page, path of the page that replaces each one)."""
    rows = conn.execute(
        "SELECT r.source_id, r.target_id, r.kind, r.evidence, r.provenance_json, r.actor, "
        "r.created_at FROM knowledge_relations r JOIN pages p ON p.id = r.source_id "
        "WHERE p.workspace_id = %s ORDER BY r.id",
        (workspace_id,),
    )
    relations: dict[int, list[dict]] = {}
    replacements = {}
    for row in rows:
        if row["source_id"] not in paths or row["target_id"] not in paths:
            continue
        relation = {"kind": row["kind"], "target": "/" + paths[row["target_id"]]}
        if row["evidence"]:
            relation["evidence"] = row["evidence"]
        provenance = json.loads(row["provenance_json"] or "{}")
        page_id = provenance.pop("page_id", None)
        if page_id is not None:
            provenance.pop("page", None)
            if page_id in paths:
                provenance["page"] = "/" + paths[page_id]
            else:
                provenance.pop("revision", None)
                provenance["evidence_missing"] = True
        if provenance:
            relation["provenance"] = provenance
        relation["by"] = _actor(row["actor"], None)
        relation["at"] = _instant(row["created_at"])
        relations.setdefault(row["source_id"], []).append(relation)
        if row["kind"] == "supersedes":
            replacements[row["target_id"]] = paths[row["source_id"]]
    return relations, replacements


def _read(workspace_id: int) -> tuple[dict, list[dict], dict[int, str], dict]:
    """Everything the bundle needs, from one consistent snapshot."""
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        workspace = conn.execute(
            "SELECT slug, name FROM workspaces WHERE id = %s", (workspace_id,)
        ).fetchone()
        pages = conn.execute(
            "SELECT id, slug, title, content, parent_id FROM pages "
            "WHERE workspace_id = %s AND deleted_at IS NULL ORDER BY id",
            (workspace_id,),
        ).fetchall()
        stored = conn.execute(
            "SELECT path, page_id, content, title, sha256, body_hash FROM okf_files "
            "WHERE workspace_id = %s ORDER BY path",
            (workspace_id,),
        ).fetchall()
        origins = {row["page_id"]: row for row in stored if row["page_id"] is not None}
        files = {row["path"]: bytes(row["content"]) for row in stored if row["page_id"] is None}
        fixed = {page_id: row["path"] for page_id, row in origins.items()}
        paths = _paths(pages, fixed, {row["path"] for row in stored})
        targets = {}
        aliases: dict[int, list[str]] = {}
        for row in conn.execute(
            "SELECT slug, page_id FROM page_aliases WHERE workspace_id = %s ORDER BY slug",
            (workspace_id,),
        ):
            if row["page_id"] in paths:
                targets[row["slug"]] = paths[row["page_id"]]
                aliases.setdefault(row["page_id"], []).append(row["slug"])
        # A page wins over an alias with its name, as it does in the app.
        for page in pages:
            targets[page["slug"]] = paths[page["id"]]
        relations, replacements = _relations(conn, workspace_id, paths)
        data = {
            "files": files,
            "origins": origins,
            "paths": set(paths.values()),
            "targets": targets,
            "aliases": aliases,
            "relations": relations,
            "replacements": replacements,
            "generated": _generated(conn, workspace_id, pages),
            "verified": _verified(conn, workspace_id, pages),
        }
    return workspace, pages, paths, data


def export_bundle(workspace_id: int) -> bytes:
    """The workspace as a ZIP whose single folder is the bundle."""
    workspace, pages, paths, data = _read(workspace_id)
    report = {
        "okf_version": VERSION,
        "pages": len(pages),
        "relations": sum(len(found) for found in data["relations"].values()),
        "links_without_page": [],
        "review_claims_moved": [],
        "metadata_rewritten": [],
        "pages_not_in_index": [],
        "images_missing": [],
        "images_over_limit": [],
        "not_included": _NOT_INCLUDED,
    }
    files = dict(data["files"])
    if not data["origins"] and not files:
        files["index.md"] = _index(workspace, pages, paths).encode()
    images = set()
    for page in pages:
        path = paths[page["id"]]
        text, notes = _concept(page, path, data)
        files[path] = text.encode()
        images.update(UPLOAD_RE.findall(page["content"]))
        # An imported index is somebody's writing: it is not touched, only reported.
        if "index.md" in files and data["origins"] and page["id"] not in data["origins"]:
            report["pages_not_in_index"].append(path)
        for target in notes["broken"]:
            report["links_without_page"].append({"page": path, "target": target})
        if notes["declared"]:
            report["review_claims_moved"].append(path)
        if notes["rebuilt"]:
            report["metadata_rewritten"].append(path)
    size = sum(len(body) for body in files.values())
    if size > MAX_BYTES:
        raise ValueError("Workspace exceeds the 64 MiB export limit")

    buffer = io.BytesIO()
    root = workspace["slug"]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path, body in files.items():
            bundle.writestr(f"{root}/{path}", body)
        # Pages write `/uploads/name`, which OKF resolves from the root of the bundle.
        for name in sorted(images):
            image = db.data_dir() / "uploads" / name
            if f"uploads/{name}" in files:
                continue
            if not image.is_file():
                report["images_missing"].append(name)
            elif size + image.stat().st_size > MAX_BYTES:
                report["images_over_limit"].append(name)
            else:
                size += image.stat().st_size
                bundle.write(image, f"{root}/uploads/{name}", zipfile.ZIP_STORED)
        encoded = json.dumps(report, ensure_ascii=False, indent=2)
        bundle.writestr(f"{root}/{REPORT_NAME}", encoded)
    return buffer.getvalue()
