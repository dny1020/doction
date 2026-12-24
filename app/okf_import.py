"""Import an Open Knowledge Format bundle as a new workspace.

Files are kept exactly as they came. The archive is read in memory and checked whole before
anything is written, and nothing in it is ever executed.
"""

import io
import json
import posixpath
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass, field

from app import access, db, frontmatter, graph_archive, knowledge_graph, okf, uploads

MAX_PAGES = 5000
MAX_FILES = 10000
_MAX_NOTES = 200

_EMPTY_BLOCK_RE = re.compile(r"^---[ \t]*\r?\n---[ \t]*(?:\r?\n|$)")
_LOG_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class Concept:
    path: str
    content: str
    front: dict
    title: str
    slug: str = ""
    parent: str | None = None
    aliases: list[str] = field(default_factory=list)


@dataclass
class Bundle:
    title: str = ""
    # Exported by doction, so its own `x-doction-` keys mean what they say.
    native: bool = False
    concepts: list[Concept] = field(default_factory=list)
    files: dict[str, bytes] = field(default_factory=dict)
    images: dict[str, bytes] = field(default_factory=dict)
    relations: list[dict] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def error(self, path: str, message: str) -> None:
        self.errors.append({"path": path, "message": message})

    def warn(self, path: str, message: str) -> None:
        self.warnings.append({"path": path, "message": message})


# ── Reading the archive ──────────────────────────────────────────────────────


def _check_path(name: str) -> None:
    parts = name.split("/")
    if (
        "\\" in name
        or "\0" in name
        or ":" in parts[0]
        or len(name) > 1000
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"Unsafe path in the archive: {name[:200]!r}")


def _read_zip(raw: bytes) -> dict[str, bytes]:
    if len(raw) > graph_archive.MAX_BYTES:
        raise ValueError("Archive too large (max 64 MiB)")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            if len(entries) > MAX_FILES:
                raise ValueError(f"Too many files (max {MAX_FILES})")
            if sum(entry.file_size for entry in entries) > graph_archive.MAX_BYTES:
                raise ValueError("Archive expanded size exceeds 64 MiB")
            files = {}
            for entry in entries:
                _check_path(entry.filename)
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise ValueError(f"Symbolic links are not accepted: {entry.filename!r}")
                if entry.filename in files:
                    raise ValueError(f"Duplicate path: {entry.filename!r}")
                files[entry.filename] = archive.read(entry)
            return files
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("Not a readable ZIP archive") from exc
    except (EOFError, OSError, zlib.error) as exc:
        raise ValueError("Not a readable ZIP archive") from exc


def _strip_folder(files: dict[str, bytes]) -> dict[str, bytes]:
    """Drop the folder that wraps the whole bundle, unless links count from above it."""
    folders = {name.partition("/")[0] if "/" in name else "" for name in files}
    if len(folders) != 1 or "" in folders:
        return files
    folder = folders.pop()
    if files.get(f"{folder}/index.md", b"").startswith(b"---"):
        return {name[len(folder) + 1 :]: body for name, body in files.items()}
    rooted = re.compile(rb"[(<\"'\s]/" + re.escape(folder.encode()) + rb"/")
    if any(name.endswith(".md") and rooted.search(body) for name, body in files.items()):
        return files
    return {name[len(folder) + 1 :]: body for name, body in files.items()}


# ── Checking ─────────────────────────────────────────────────────────────────


def _metadata(bundle: Bundle, path: str, text: str) -> dict | None:
    """The block of a file; None when it has none, or when it is wrong and was reported."""
    if not text.startswith("---") or text.splitlines()[0].rstrip() != "---":
        return None
    if _EMPTY_BLOCK_RE.match(text):
        return {}
    if not frontmatter.split(text)[0]:
        bundle.error(path, "The metadata block is not closed")
        return None
    front = okf.load(text)
    if front is None:
        bundle.error(path, "The metadata is not a valid YAML mapping")
    return front


def _check_reserved(bundle: Bundle, path: str, text: str) -> None:
    front = _metadata(bundle, path, text)
    if path == "index.md":
        if isinstance((front or {}).get("title"), str):
            bundle.title = front["title"].strip()
        bundle.native = "x-doction-workspace" in (front or {})
        version = str((front or {}).get("okf_version") or okf.VERSION)
        if version != okf.VERSION:
            bundle.warn(path, f"Declares OKF {version}; read as {okf.VERSION}")
    elif front is not None:
        bundle.error(path, "Only the index.md of the root can have metadata")
    if posixpath.basename(path) == "log.md":
        for line in text.splitlines():
            if line.startswith("## ") and not _LOG_DATE_RE.match(line[3:].strip()):
                bundle.error(path, f"A log heading must be a date: {line[:80]!r}")


def _add_markdown(bundle: Bundle, path: str, raw: bytes) -> None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        bundle.error(path, "Not UTF-8 text")
        return
    if posixpath.basename(path) in ("index.md", "log.md"):
        _check_reserved(bundle, path, text)
        bundle.files[path] = raw
        return
    front = _metadata(bundle, path, text)
    if front is None or not str(front.get("type") or "").strip():
        bundle.warn(path, "Has no type, so it is kept as a file and not as a page")
        bundle.files[path] = raw
        return
    if "\0" in text:
        bundle.error(path, "Contains a null character")
        return
    try:
        db._check_content_size(text)
    except ValueError as exc:
        bundle.error(path, str(exc))
        return
    if isinstance(front.get("tags"), str) and "," in front["tags"]:
        bundle.warn(path, "Its single tag has commas, and doction reads several")
    title = front.get("title")
    if not isinstance(title, str) or not title.strip():
        title = posixpath.basename(path)[:-3]
    bundle.concepts.append(Concept(path, text, front, " ".join(title.split())))


def _name_pages(bundle: Bundle) -> None:
    """Slugs, parents and aliases, none of them repeated."""
    by_path = {concept.path: concept for concept in bundle.concepts}
    used = set()
    for concept in bundle.concepts:
        name = concept.path[:-3]
        if bundle.native:
            name = str(concept.front.get("x-doction-slug") or posixpath.basename(name))
        base = db.slugify(name)
        concept.slug = base
        suffix = 2
        while concept.slug in used:
            concept.slug = f"{base}-{suffix}"
            suffix += 1
        used.add(concept.slug)
        folder = posixpath.dirname(concept.path)
        while folder and concept.parent is None:
            if folder + ".md" in by_path:
                concept.parent = folder + ".md"
            folder = posixpath.dirname(folder)
    if not bundle.native:
        return
    for concept in bundle.concepts:
        aliases = concept.front.get("x-doction-aliases")
        for alias in aliases if isinstance(aliases, list) else []:
            if isinstance(alias, str) and db.slugify(alias) == alias and alias not in used:
                used.add(alias)
                concept.aliases.append(alias)


def _read_relations(bundle: Bundle) -> None:
    paths = {concept.path for concept in bundle.concepts}
    for concept in bundle.concepts:
        seen = set()
        for relation in okf.declared_relations(concept.front):
            key = okf.relation_key(relation)
            if not okf.is_known_relation(relation, paths) or relation["target"][1:] == concept.path:
                bundle.warn(concept.path, "A relation was not imported: unknown kind or target")
            elif len(key[2]) > 4000 or key[:2] in seen:
                bundle.warn(concept.path, "A relation was not imported: repeated or too long")
            else:
                seen.add(key[:2])
                bundle.relations.append(
                    {
                        "source": concept.path,
                        "target": relation["target"][1:],
                        "kind": relation["kind"],
                        "evidence": key[2],
                        "provenance": _provenance(relation.get("provenance")),
                    }
                )


def _provenance(value) -> dict:
    """The parts that still mean something here: the cited revision did not travel."""
    if not isinstance(value, dict):
        return {}
    kept = {}
    for name in ("section", "reference"):
        if isinstance(value.get(name), str) and len(value[name]) <= 2000:
            kept[name] = value[name]
    if "page" in value or value.get("evidence_missing"):
        kept["evidence_missing"] = True
    return kept


def read_bundle(raw: bytes) -> Bundle:
    """Everything the archive holds, classified, with what is wrong in it."""
    bundle = Bundle()
    files = _read_zip(raw)
    for path in sorted(files):
        if any(part.startswith(".") for part in path.split("/")):
            bundle.ignored.append(path)
            del files[path]
    for path, body in sorted(_strip_folder(files).items()):
        if path == okf.REPORT_NAME:
            bundle.ignored.append(path)
        elif path.endswith(".md"):
            _add_markdown(bundle, path, body)
        else:
            bundle.files[path] = body
    if len(bundle.concepts) > MAX_PAGES:
        raise ValueError(f"Too many pages (max {MAX_PAGES})")
    if not bundle.concepts and not bundle.errors:
        bundle.error("", "There are no OKF concepts: no Markdown file declares a type")
    referenced = set()
    for concept in bundle.concepts:
        referenced.update(okf.UPLOAD_RE.findall(concept.content))
    for name in referenced:
        image = bundle.files.get(f"uploads/{name}")
        if image is not None and uploads.is_stored_image(name, image):
            bundle.images[name] = bundle.files.pop(f"uploads/{name}")
    _name_pages(bundle)
    _read_relations(bundle)
    return bundle


# ── Writing ──────────────────────────────────────────────────────────────────


def _insert_pages(conn, bundle: Bundle, workspace_id: int, user_id: int) -> dict[str, int]:
    now = db._now()
    ids = {}
    for concept in bundle.concepts:
        row = conn.execute(
            "INSERT INTO pages (user_id, workspace_id, slug, title, content, created_at, "
            "updated_at, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                user_id,
                workspace_id,
                concept.slug,
                concept.title,
                concept.content,
                now,
                now,
                user_id,
            ),
        ).fetchone()
        ids[concept.path] = row["id"]
        db._record_revision(conn, row["id"], user_id)
        conn.execute(
            "INSERT INTO okf_files (workspace_id, path, page_id, title, sha256, body_hash) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                workspace_id,
                concept.path,
                row["id"],
                concept.title,
                okf.file_hash(concept.content),
                db.content_hash(concept.content),
            ),
        )
        for alias in concept.aliases:
            conn.execute(
                "INSERT INTO page_aliases (workspace_id, slug, page_id, created_at) "
                "VALUES (%s, %s, %s, %s)",
                (workspace_id, alias, row["id"], now),
            )
    # Once every page and alias exists, so links resolve in any order.
    for concept in bundle.concepts:
        if concept.parent:
            conn.execute(
                "UPDATE pages SET parent_id = %s WHERE id = %s",
                (ids[concept.parent], ids[concept.path]),
            )
        db._index_page_meta(conn, ids[concept.path], workspace_id, concept.content)
    return ids


def _insert_relations(conn, bundle: Bundle, workspace_id: int, user_id: int, ids: dict) -> None:
    actor = access.actor.get() or f"user:{user_id}"
    for relation in bundle.relations:
        source, target = ids[relation["source"]], ids[relation["target"]]
        evidence, provenance = relation["evidence"], relation["provenance"]
        row = conn.execute(
            "INSERT INTO knowledge_relations (source_id, target_id, kind, evidence, "
            "provenance_json, actor, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                source,
                target,
                relation["kind"],
                evidence,
                json.dumps(provenance),
                actor,
                db._now(),
            ),
        ).fetchone()
        snapshot = {
            "imported_from": bundle.title or "OKF",
            "evidence": evidence,
            "provenance": provenance,
        }
        knowledge_graph.record(
            conn, workspace_id, source, target, row["id"], "created", snapshot, user_id
        )


def report(bundle: Bundle, slug: str | None) -> dict:
    return {
        "slug": slug,
        "title": bundle.title,
        "pages": len(bundle.concepts),
        "files": len(bundle.files),
        "images": len(bundle.images),
        "relations": len(bundle.relations),
        "ignored": bundle.ignored[:_MAX_NOTES],
        "errors": bundle.errors[:_MAX_NOTES],
        "warnings": bundle.warnings[:_MAX_NOTES],
        "warning_count": len(bundle.warnings),
    }


def import_bundle(user_id: int, name: str, raw: bytes, *, dry_run: bool = False) -> dict:
    """Create a workspace from the bundle, or only say what would happen."""
    if access.policy.get() is not None:
        raise PermissionError("Restricted tokens cannot import workspaces")
    bundle = read_bundle(raw)
    if dry_run:
        return report(bundle, None)
    if bundle.errors:
        found = "; ".join(f"{e['path']}: {e['message']}" for e in bundle.errors[:5])
        raise ValueError(f"The bundle is not valid OKF. {found}")
    for image, data in bundle.images.items():
        uploads.store(image, data)
    with db.connect() as conn:
        workspace_id, slug = graph_archive.new_workspace(conn, user_id, name or bundle.title)
        ids = _insert_pages(conn, bundle, workspace_id, user_id)
        for path, body in bundle.files.items():
            conn.execute(
                "INSERT INTO okf_files (workspace_id, path, content) VALUES (%s, %s, %s)",
                (workspace_id, path, body),
            )
        _insert_relations(conn, bundle, workspace_id, user_id, ids)
    return report(bundle, slug)
