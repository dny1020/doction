import asyncio
import dataclasses
import hashlib
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.status import HTTP_303_SEE_OTHER

from app import (
    access,
    db,
    embeddings,
    git_repo,
    graph,
    graph_archive,
    graph_contract,
    i18n,
    importer,
    mcp,
    meta,
    ocr,
    okf,
    okf_import,
    reminder_notifications,
    reminders,
    seed,
    suggest,
    trust,
    uploads,
    webhooks,
)
from app import schemas as out
from app.auth import (
    TOKEN_PREFIX,
    generate_api_token,
    hash_api_token,
)
from app.auth import hash_password as _hash_password
from app.auth import verify_password as _verify_password
from app.avatar import normalize_color
from app.logging_config import configure_logging
from app.models import Workspace
from app.version import LICENSE_ID, VERSION

configure_logging()
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
SESSION_MAX_AGE = 60 * 60 * 24 * 7
WORKSPACE_MAX_AGE = 60 * 60 * 24 * 30
LANG_MAX_AGE = 60 * 60 * 24 * 365
# Only behind TLS; off by default so http dev needs no configuration.
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "").lower() in {"1", "true", "yes"}
# Closes web registration on public instances. The first user can always be created, or
# the instance would be unreachable; the rest go through scripts/create_user.py.
DISABLE_REGISTRATION = os.environ.get("DISABLE_REGISTRATION", "").lower() in {"1", "true", "yes"}

# AGPL-3.0 §13: network users are owed the source. Configurable, so a modified fork points
# at its own code.
SOURCE_URL = os.environ.get("SOURCE_URL", "").strip() or "https://github.com/dny1020/doction"

# Security headers as defence in depth. script-src keeps 'unsafe-inline' for the theme
# script in frontend/index.html.
_CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": _CSP,
}

# ── REST API ─────────────────────────────────────────────────────────────────

# PBKDF2 processes whatever it is given, so without a cap a megabyte-long password
# would be free CPU for an attacker.
_MAX_PASSWORD_LEN = 256


class _TokenIn(BaseModel):
    email: str
    password: str = Field(max_length=_MAX_PASSWORD_LEN)


class _PageIn(BaseModel):
    # Optional: a one-line note should not force a title. db.create_page derives
    # one from the first line of the content.
    title: str = ""
    content: str = ""
    parent_slug: str | None = None
    slug: str | None = None
    idempotency_key: str | None = None
    relations: list[dict] | None = None
    source_documents: list[int] | None = Field(default=None, max_length=100)


class _WebhookIn(BaseModel):
    url: str
    # Empty means all events; otherwise a comma-separated list:
    # page.created, page.updated, page.deleted, page.moved, page.renamed
    events: str = ""


class _MoveIn(BaseModel):
    parent_slug: str | None = None


class _RenameIn(BaseModel):
    slug: str


class _PagePatch(BaseModel):
    expected_revision: int | None = None
    title: str | None = None
    content: str | None = None
    source_documents: list[int] | None = Field(default=None, max_length=100)


class _WorkspaceIn(BaseModel):
    name: str


class _ApiTokenIn(BaseModel):
    name: str = "token"
    policy: access.Policy | None = None


class _MemberIn(BaseModel):
    email: str
    role: str = "member"


api_router = APIRouter(prefix="/api")


def _api_user(request: Request) -> int:
    uid = getattr(request.state, "user_id", None)
    if uid is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return int(uid)


def _api_workspace(request: Request, user_id: int) -> int:
    if getattr(request.state, "workspace_denied", False):
        # Existing but not yours answers the same as not existing: a 403 would say
        # the workspace is there.
        raise HTTPException(status_code=404, detail="Workspace not found")
    ws = getattr(request.state, "workspace", None)
    if ws is None:
        ws = db.ensure_default_workspace(user_id)
    action = {"GET": "read", "POST": "create", "PUT": "update", "DELETE": "delete"}.get(
        request.method, "read"
    )
    # The middleware guards the route; this also guards default-workspace fallback.
    access.require(ws.slug, action, request.path_params.get("slug"))
    return int(ws.id)


# Levels the response time when the email does not exist: without it, the missing
# ~100ms of PBKDF2 tells an attacker which emails are registered.
_DUMMY_PASSWORD_HASH = _hash_password("doction-timing-dummy")


def _authenticate(request: Request, email: str, password: str):
    """Email and password to User, rate-limited per (ip, email).

    Shared by the SPA login and POST /api/token, which would otherwise be unguarded.
    """
    email = email.strip().lower()
    ip = request.client.host if request.client else "?"
    key = f"{ip}:{email}"
    if _login_too_many(key):
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
    user = db.get_user_by_email(email)
    if user is None:
        _verify_password(password, _DUMMY_PASSWORD_HASH)
    if user is None or not _verify_password(password, user.password_hash):
        _login_record_failure(key)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    _login_clear(key)
    return user


@api_router.post("/token", tags=["auth"], response_model=out.Token)
def api_token(request: Request, body: _TokenIn):
    user = _authenticate(request, body.email, body.password)
    return {
        "token": _encode_token(int(user.id), user.token_version),
        "token_type": "bearer",
    }


@api_router.post("/tokens", status_code=201, tags=["auth"], response_model=out.ApiTokenCreated)
def api_create_token(request: Request, body: _ApiTokenIn):
    uid = _api_user(request)
    token = generate_api_token()
    token_id = db.create_api_token(
        uid, body.name, hash_api_token(token), body.policy.model_dump() if body.policy else None
    )
    # The plaintext is returned once and never stored.
    return {"id": token_id, "name": body.name.strip() or "token", "token": token}


@api_router.get("/tokens", tags=["auth"], response_model=list[out.ApiToken])
def api_list_tokens(request: Request):
    uid = _api_user(request)
    return [dataclasses.asdict(t) for t in db.list_api_tokens(uid)]


@api_router.get("/webhooks", tags=["webhooks"], response_model=list[out.Webhook])
def api_list_webhooks(request: Request):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    # Pending and failed counts ride along so a webhook that is not delivering shows
    # up without opening it: `last_status` covers only the last attempt.
    counts = db.delivery_counts(wid)
    hooks = []
    for hook in db.list_webhooks(wid):
        row = dataclasses.asdict(hook)
        row.update(counts.get(hook.id, {"pending": 0, "failed": 0}))
        hooks.append(row)
    return hooks


@api_router.get(
    "/webhooks/{webhook_id}/deliveries",
    tags=["webhooks"],
    response_model=list[out.Delivery],
)
def api_webhook_deliveries(request: Request, webhook_id: int):
    """What this webhook has delivered and what it has not. Read-only: looking is not a retry."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    if not any(hook.id == webhook_id for hook in db.list_webhooks(wid)):
        raise HTTPException(status_code=404, detail="Webhook not found")
    return [dataclasses.asdict(d) for d in db.list_deliveries(webhook_id)]


@api_router.post("/webhooks", status_code=201, tags=["webhooks"], response_model=out.WebhookCreated)
def api_create_webhook(request: Request, body: _WebhookIn):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL must be http(s)")
    secret = secrets.token_hex(24)
    hook_id = db.create_webhook(wid, url, secret, body.events.strip())
    # Shown once and never returned again, like a PAT. The receiver needs it to verify
    # the X-Doction-Signature header.
    return {"id": hook_id, "url": url, "events": body.events.strip(), "secret": secret}


@api_router.delete("/webhooks/{webhook_id}", status_code=204, tags=["webhooks"])
def api_delete_webhook(request: Request, webhook_id: int):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    if not db.delete_webhook(wid, webhook_id):
        raise HTTPException(status_code=404, detail="Webhook not found")


@api_router.delete("/tokens/{token_id}", status_code=204, tags=["auth"])
def api_revoke_token(request: Request, token_id: int):
    uid = _api_user(request)
    if not db.revoke_api_token(uid, token_id):
        raise HTTPException(status_code=404, detail="Token not found")


@api_router.get("/workspaces", tags=["workspaces"], response_model=list[out.Workspace])
def api_list_workspaces(request: Request):
    _api_user(request)
    # Built by hand to return only these fields, not user_id and the rest.
    return [
        {"id": w.id, "slug": w.slug, "name": w.name, "role": w.role}
        for w in request.state.workspaces
    ]


@api_router.post(
    "/workspaces",
    status_code=201,
    tags=["workspaces"],
    response_model=out.WorkspaceName,
)
def api_create_workspace(request: Request, body: _WorkspaceIn):
    uid = _api_user(request)
    slug = db.create_workspace(uid, body.name)
    return {"slug": slug, "name": body.name.strip() or "Workspace"}


def _api_owned_workspace(uid: int, slug: str) -> Workspace:
    ws = db.get_workspace_by_slug(uid, slug)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if ws.role != "owner":
        raise HTTPException(status_code=403, detail="Owner role required")
    return ws


@api_router.put("/workspaces/{slug}", tags=["workspaces"], response_model=out.WorkspaceName)
def api_rename_workspace(request: Request, slug: str, body: _WorkspaceIn):
    uid = _api_user(request)
    _api_owned_workspace(uid, slug)  # owner only
    if not db.rename_workspace(uid, slug, body.name):
        raise HTTPException(status_code=400, detail="Enter a valid name")
    return {"slug": slug, "name": body.name.strip()}


@api_router.delete("/workspaces/{slug}", tags=["workspaces"], response_model=out.SlugOk)
def api_delete_workspace(request: Request, response: Response, slug: str):
    uid = _api_user(request)
    _api_owned_workspace(uid, slug)  # owner only
    if not db.delete_workspace(uid, slug):
        raise HTTPException(status_code=400, detail="Cannot delete your only workspace")
    # If the active workspace was deleted, point the cookie at one that remains.
    if request.cookies.get("workspace") == slug:
        remaining = db.list_workspaces(uid)
        if remaining:
            _ws_cookie(response, remaining[0].slug)
    return {"slug": slug, "ok": True}


@api_router.get("/workspaces/{slug}/members", tags=["workspaces"], response_model=list[out.Member])
def api_list_members(request: Request, slug: str):
    uid = _api_user(request)
    ws = db.get_workspace_by_slug(uid, slug)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return [
        {
            "user_id": m.user_id,
            "email": m.email,
            "display_name": m.display_name,
            "role": m.role,
        }
        for m in db.list_workspace_members(int(ws.id))
    ]


@api_router.post(
    "/workspaces/{slug}/members",
    status_code=201,
    tags=["workspaces"],
    response_model=out.MemberAdded,
)
def api_add_member(request: Request, slug: str, body: _MemberIn):
    uid = _api_user(request)
    ws = _api_owned_workspace(uid, slug)
    target = db.get_user_by_email(body.email.strip().lower())
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if db.get_member_role(int(target.id), int(ws.id)) is not None:
        raise HTTPException(status_code=409, detail="Already a member")
    db.add_workspace_member(int(ws.id), int(target.id), "member")
    return {"workspace": slug, "user_id": int(target.id), "role": "member"}


@api_router.delete("/workspaces/{slug}/members/{member_id}", status_code=204, tags=["workspaces"])
def api_remove_member(request: Request, slug: str, member_id: int):
    uid = _api_user(request)
    ws = _api_owned_workspace(uid, slug)
    if db.get_member_role(member_id, int(ws.id)) == "owner":
        raise HTTPException(status_code=400, detail="Cannot remove the owner")
    if not db.remove_workspace_member(int(ws.id), member_id):
        raise HTTPException(status_code=404, detail="Member not found")


@api_router.get(
    "/workspaces/{slug}/export",
    tags=["workspaces"],
    response_class=Response,
    responses={
        200: {
            "content": {"application/zip": {}},
            "description": "Markdown and a versioned graph manifest",
        }
    },
)
def api_export_workspace(request: Request, slug: str) -> Response:
    """Download Markdown, identities, relationships and their evidence as a ZIP."""
    uid = _api_user(request)
    ws = db.get_workspace_by_slug(uid, slug)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    try:
        archive = graph_archive.export_workspace(int(ws.id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=archive,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}.zip"'},
    )


@api_router.get(
    "/workspaces/{slug}/okf",
    tags=["workspaces"],
    response_class=Response,
    responses={
        200: {
            "content": {"application/zip": {}},
            "description": "An Open Knowledge Format 0.3 bundle",
        }
    },
)
def api_export_okf(request: Request, slug: str) -> Response:
    """Download the workspace as an Open Knowledge Format bundle, readable by other tools."""
    uid = _api_user(request)
    ws = db.get_workspace_by_slug(uid, slug)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    try:
        bundle = okf.export_bundle(int(ws.id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=bundle,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}-okf.zip"'},
    )


@api_router.post(
    "/workspaces/import", status_code=201, tags=["workspaces"], response_model=out.WorkspaceImported
)
async def api_import_workspace(
    request: Request, file: UploadFile = File(...), name: str = Form("Imported workspace")
):
    uid = _api_user(request)
    raw = await file.read(graph_archive.MAX_BYTES + 1)
    try:
        return await asyncio.to_thread(graph_archive.import_workspace, uid, name, raw)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@api_router.post(
    "/okf/import", status_code=201, tags=["workspaces"], response_model=out.OkfImported
)
async def api_import_okf(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    name: str = Form("", max_length=200),
    dry_run: bool = Form(False),
):
    """Create a workspace from an Open Knowledge Format bundle. With `dry_run` nothing is
    written, and the answer (200) says what would be imported and what is wrong."""
    uid = _api_user(request)
    raw = await file.read(graph_archive.MAX_BYTES + 1)
    try:
        result = await asyncio.to_thread(
            okf_import.import_bundle, uid, name.strip(), raw, dry_run=dry_run
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if dry_run:
        response.status_code = 200
    return result


@api_router.get("/pages", tags=["pages"], response_model=list[out.PageNode])
def api_list_pages(request: Request):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    return db.list_pages_tree(wid)


@api_router.post("/pages", status_code=201, tags=["pages"], response_model=out.PageCreated)
def api_create_page(request: Request, body: _PageIn):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    try:
        slug = db.create_page(
            uid,
            wid,
            body.title,
            body.content,
            parent_slug=body.parent_slug,
            requested_slug=body.slug,
            idempotency_key=body.idempotency_key,
            relations=body.relations,
            source_documents=body.source_documents,
        )
    except db.RevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    page = db.get_page(slug, wid)
    title = page.title if page else body.title
    _commit_page(request, wid, slug, title, page.content if page else body.content)
    return {"slug": slug, "title": title}


@api_router.get("/tags", tags=["pages"], response_model=list[out.TagCount])
def api_tags(request: Request):
    uid = _api_user(request)
    return db.tag_counts(_api_workspace(request, uid))


@api_router.get("/tags/{tag}", tags=["pages"], response_model=list[out.TaggedPage])
def api_tag_pages(request: Request, tag: str):
    uid = _api_user(request)
    return db.pages_with_tag(_api_workspace(request, uid), tag)


@api_router.get("/changes", tags=["pages"], response_model=out.Changes)
def api_changes(request: Request, since: str = "", limit: int = Query(100, ge=1, le=500)):
    """What changed after `since` (an earlier `cursor`), for an agent catching up."""
    uid = _api_user(request)
    changes = db.recent_changes(_api_workspace(request, uid), since, limit)
    return {"changes": changes, "cursor": changes[-1]["changed_at"] if changes else since}


@api_router.get("/pages/{slug}/history", tags=["pages"], response_model=list[out.HistoryEntry])
def api_page_history(request: Request, slug: str, limit: int = 50):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return git_repo.get_page_history(_workspace_slug(request, wid), slug, limit=limit)


@api_router.get("/pages/{slug}/history/{sha}", tags=["pages"], response_model=out.PageAtCommit)
def api_page_at_commit(request: Request, slug: str, sha: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    content = git_repo.get_page_at_commit(_workspace_slug(request, wid), slug, sha)
    if content is None:
        raise HTTPException(status_code=404, detail="Commit not found")
    return {"slug": slug, "sha": sha, "content": content}


@api_router.get("/pages/{slug}/history/{sha}/diff", tags=["pages"], response_model=out.PageDiff)
def api_page_diff(request: Request, slug: str, sha: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    diff = git_repo.diff_page(_workspace_slug(request, wid), slug, sha)
    if diff is None:
        raise HTTPException(status_code=404, detail="Commit not found")
    return {"slug": slug, "sha": sha, "diff": diff}


@api_router.get("/pages/{slug}/raw", response_class=PlainTextResponse, tags=["pages"])
def api_get_page_raw(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return page.content


@api_router.get("/pages/{slug}", tags=["pages"], response_model=out.Page)
def api_get_page(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    children = db.list_child_pages(wid, int(page.id or 0))
    return {
        "slug": page.slug,
        "title": page.title,
        "content": page.content,
        "parent_slug": page.parent_slug,
        "graph_context": graph_contract.read_context(wid, page),
        "revision": page.revision,
        "git_status": "synced" if page.git_revision == page.revision else "pending",
        "children": [
            {"slug": c.slug, "title": c.title}
            for c in children
            if access.allowed(_workspace_slug(request, wid), "read", c.slug)
        ],
        "created_at": page.created_at,
        "updated_at": page.updated_at,
    }


@api_router.put("/pages/{slug}", tags=["pages"], response_model=out.PageUpdated)
def api_update_page(request: Request, slug: str, body: _PagePatch):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    new_title = body.title if body.title is not None else page.title
    new_content = body.content if body.content is not None else page.content
    try:
        db.update_page(
            uid,
            wid,
            slug,
            new_title,
            new_content,
            expected_revision=body.expected_revision,
            source_documents=body.source_documents,
        )
    except db.RevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _commit_page(request, wid, slug, new_title, new_content)
    return {"slug": slug, "title": new_title, "updated": True}


@api_router.post("/pages/{slug}/move", tags=["pages"], response_model=out.PageMoved)
def api_move_page(request: Request, slug: str, body: _MoveIn):
    """Reparents a page. Cheap: the git repo is flat, so no file moves."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    try:
        moved = db.move_page(wid, slug, body.parent_slug)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if moved is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return {"slug": moved, "parent_slug": body.parent_slug}


@api_router.post("/pages/{slug}/rename", tags=["pages"], response_model=out.PageRenamed)
def api_rename_page(request: Request, slug: str, body: _RenameIn):
    """Changes the slug, leaving an alias for the old one so [[wikilinks]] keep resolving."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    try:
        renamed = db.rename_page(wid, slug, body.slug)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if renamed is None:
        raise HTTPException(status_code=404, detail="Page not found")
    if renamed != slug:
        author = getattr(request.state, "user_email", None) or "user"
        git_repo.rename_page_file(_workspace_slug(request, wid), slug, renamed, author)
    return {"slug": renamed, "previous_slug": slug}


@api_router.get("/pages/{slug}/children", tags=["pages"], response_model=list[out.PageRef])
def api_page_children(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    children = db.list_children(wid, slug)
    if children is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return children


@api_router.delete("/pages/{slug}", status_code=204, tags=["pages"])
def api_delete_page(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    if not db.delete_page(wid, slug):
        raise HTTPException(status_code=404, detail="Page not found")


@api_router.get(
    "/pages/{slug}/suggest-links",
    tags=["intelligence"],
    response_model=out.LinkSuggestions,
)
def api_suggest_links(request: Request, slug: str):
    """Candidate wikilinks: related pages, by embeddings or title mentions, that this
    page does not link to yet."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    result = suggest.suggest_links(wid, slug)
    if result is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return result


@api_router.get(
    "/pages/{slug}/suggest-tags",
    tags=["intelligence"],
    response_model=out.TagSuggestions,
)
def api_suggest_tags(request: Request, slug: str):
    """Candidate tags, by TF-IDF against the rest of the workspace."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    result = suggest.suggest_tags(wid, slug)
    if result is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return result


@api_router.get(
    "/pages/{slug}/suggest-type",
    tags=["intelligence"],
    response_model=out.TypeSuggestion,
)
def api_suggest_type(request: Request, slug: str):
    """Candidate page types from clues in the title, headings and body, with the clues."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    result = suggest.suggest_type(wid, slug)
    if result is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return result


@api_router.get("/pages/{slug}/summary", tags=["intelligence"], response_model=out.Summary)
def api_page_summary(request: Request, slug: str, k: int = 3):
    """Extractive summary (TextRank) of the page; `lead` when semantic search is off."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    k = max(1, min(k, 10))
    return {"slug": slug, **suggest.summarize(page.content, k=k)}


@api_router.get("/insights", tags=["intelligence"], response_model=out.Insights)
def api_insights(request: Request):
    """Workspace health: the wikilink graph plus duplicates and semantic clusters."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    return suggest.workspace_insights(wid)


@api_router.get(
    "/graph", tags=["intelligence"], response_model=out.Graph, response_model_exclude_unset=True
)
def api_graph(request: Request):
    """Nodes and edges of the wikilink graph, ready to draw. `/insights` summarises instead."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    return graph.workspace_graph(wid)


@api_router.get(
    "/system",
    tags=["system"],
    response_model=out.System,
    response_model_exclude_unset=True,
)
def api_system(request: Request):
    """What this deployment is running: version, database and retrieval.

    Read-only: the flags come from the process environment. /health is the anonymous check.
    """
    uid = _api_user(request)
    wid = _api_workspace(request, uid)

    try:
        with db.connect() as conn:
            conn.execute("SELECT 1")
        db_state = "ok"
    except Exception:
        logger.exception("system report: base de datos inalcanzable")
        db_state = "unreachable"

    semantic = embeddings.semantic_enabled()
    report = {
        "version": VERSION,
        "db": db_state,
        # The AGPL obligation is the instance's, not the repository's: a network user
        # has to be able to reach the source from the application itself.
        "license": LICENSE_ID,
        "source_url": SOURCE_URL,
        "semantic_search": semantic,
        "rerank": embeddings.rerank_enabled(),
        "ocr_uploads": ocr.ocr_enabled(),
        # The constants that decide every hybrid result's order. Reported even with
        # semantics off: they are process configuration, not an index counter.
        "rrf_k": embeddings.RRF_K,
        "rrf_vector_weight": embeddings.RRF_VECTOR_WEIGHT,
        "search_min_score": embeddings.SEARCH_MIN_SCORE,
    }
    if semantic and db_state == "ok":
        # current_model_name() reads a class attribute, so this never loads the model. Counters only
        # with semantics on: a 0 would look like a broken index.
        model = embeddings.current_model_name()
        total, indexed = db.index_counts(wid, model, meta.CHUNKER_ID)
        report["embedding_model"] = model
        report["indexed_pages"] = indexed
        report["pending_pages"] = total - indexed
    return report


@api_router.get(
    "/search",
    tags=["search"],
    response_model=list[out.SearchHit | out.UploadHit],
    response_model_exclude_unset=True,
)
def api_search(request: Request, q: str = "", mode: str = "keyword", uploads: bool = False):
    """Workspace search: `keyword` (FTS), `semantic` (embeddings) or `hybrid`.

    `uploads=1` also matches text recognised in uploaded images (items with
    `type: "upload"`). Opt-in, so clients that expect only pages keep working."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    results = embeddings.search(wid, q, mode=mode)
    if uploads:
        results += [
            {
                "type": "upload",
                "name": h.name,
                "url": f"/uploads/{h.name}",
                "snippet": h.snippet,
                "parts": h.parts,
            }
            for h in db.search_uploads(wid, q)
        ]
    return results


# ── SPA bootstrap and JSON auth ──────────────────────────────────────────────
# Same httponly session cookie as REST and MCP; the SPA calls with
# `fetch(..., {credentials: 'same-origin'})`, so the cookie travels on its own.


def _workspace_brief(ws) -> dict:
    return {"slug": ws.slug, "name": ws.name, "role": ws.role}


def _me_payload(user_id: int, active_slug: str | None) -> dict:
    """The current user and their workspaces, for the SPA to start from."""
    user = db.get_user_by_id(user_id)
    workspaces = db.list_workspaces(user_id)
    if access.policy.get() is not None:
        permitted = {g["workspace"] for g in access.policy.get()["grants"]}
        workspaces = [w for w in workspaces if w.slug in permitted]
    active = None
    for w in workspaces:
        if w.slug == active_slug:
            active = w
    if active is None and workspaces:
        active = workspaces[0]
    return {
        "email": user.email if user else None,
        "display_name": user.display_name if user else None,
        "avatar_color": user.avatar_color if user else None,
        "workspaces": [_workspace_brief(w) for w in workspaces],
        "active_workspace": _workspace_brief(active) if active else None,
        "registration_open": _registration_open(),
    }


@api_router.get("/me", tags=["account"], response_model=out.Me)
def api_me(request: Request):
    user_id = _api_user(request)
    active = getattr(request.state, "workspace", None)
    return _me_payload(user_id, active.slug if active else None)


@api_router.post("/auth/login", tags=["auth"], response_model=out.Me)
def api_login(request: Request, response: Response, body: _TokenIn):
    user = _authenticate(request, body.email, body.password)
    user_id = int(user.id)
    workspace = db.ensure_default_workspace(user_id)
    _issue_session(response, user_id, workspace.slug, user.token_version)
    return _me_payload(user_id, workspace.slug)


@api_router.post("/auth/register", status_code=201, tags=["auth"], response_model=out.Me)
def api_register(response: Response, body: _TokenIn):
    email = body.email.strip().lower()
    if not _registration_open():
        raise HTTPException(status_code=403, detail="Registration is closed")
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid email")
    if len(body.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    if db.get_user_by_email(email) is not None:
        raise HTTPException(status_code=409, detail="That email is already registered")
    first_user = not db.has_users()
    user_id = db.create_user(email, _hash_password(body.password))
    workspace = db.ensure_default_workspace(user_id)
    workspace_id = int(workspace.id)
    if first_user:
        db.claim_unowned_pages(user_id, workspace_id)
    for title, content in seed.SEED_PAGES:
        db.create_page(user_id, workspace_id, title, content)
    _issue_session(response, user_id, workspace.slug)
    return _me_payload(user_id, workspace.slug)


@api_router.post("/auth/logout", tags=["auth"], response_model=out.Ok)
def api_logout(response: Response):
    response.delete_cookie("session")
    response.delete_cookie("workspace")
    return {"ok": True}


@api_router.get("/i18n", tags=["system"], response_model=out.Catalog)
def api_i18n(request: Request):
    """Translation catalogue for the active language, for the SPA. Public, login included."""
    lang = _lang(request)
    return {"lang": lang, "langs": list(i18n.LANGS), "t": i18n.get_catalog(lang)}


@api_router.post("/lang/{code}", tags=["account"], response_model=out.Lang)
def api_set_lang(response: Response, code: str):
    """Switches the SPA's language by setting the `lang` cookie."""
    if code not in i18n.LANGS:
        raise HTTPException(status_code=400, detail="Unsupported language")
    _lang_cookie(response, code)
    return {"lang": code}


@api_router.post(
    "/workspaces/{slug}/switch",
    tags=["workspaces"],
    response_model=out.WorkspaceBrief,
)
def api_switch_workspace(request: Request, response: Response, slug: str):
    uid = _api_user(request)
    ws = db.get_workspace_by_slug(uid, slug)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    _ws_cookie(response, ws.slug)
    return _workspace_brief(ws)


@api_router.get("/pages/{slug}/view", tags=["pages"], response_model=out.PageView)
def api_page_view(request: Request, slug: str):
    """Everything the SPA's reading view needs, in one call."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    # `or 0`: get_page always fills id, but the dataclass declares it optional.
    breadcrumbs = db.get_ancestors(int(page.id or 0), wid)
    children = db.list_child_pages(wid, int(page.id or 0))
    related = db.related_pages(wid, slug) or []
    return {
        **trust.blocks(wid, [page.slug])[page.slug],
        "origins": [
            {"filename": o["filename"], "sha256": o["sha256"], "imported_at": o["imported_at"]}
            for o in db.page_origins(int(page.id or 0))
        ],
        "links": db.bundle_links(int(page.id or 0), page.content),
        "graph_context": graph_contract.read_context(wid, page),
        "slug": page.slug,
        "title": page.title,
        "content": page.content,
        "parent_slug": page.parent_slug,
        "updated_at": page.updated_at,
        "updated_by_email": page.updated_by_email,
        "updated_by_name": page.updated_by_name,
        "breadcrumbs": [{"slug": c.slug, "title": c.title} for c in breadcrumbs],
        "children": [
            {"slug": c.slug, "title": c.title, "updated_at": c.updated_at} for c in children
        ],
        # Each mention carries its sentence as spans, so one page's text never
        # re-enters another's DOM as markup.
        "backlinks": [
            {
                "slug": m.slug,
                "title": m.title,
                "context": [{"text": part.text, "match": part.match} for part in m.context],
            }
            for m in db.mentions(wid, slug)
        ],
        "related": [
            {"slug": r.slug, "title": r.title, "shared_tags": r.shared_tags} for r in related
        ],
    }


# ── Settings, trash and version restore ──────────────────────────────────────


class _ProfileIn(BaseModel):
    display_name: str = ""
    avatar_color: str = ""


class _PasswordIn(BaseModel):
    current_password: str = Field(max_length=_MAX_PASSWORD_LEN)
    new_password: str = Field(max_length=_MAX_PASSWORD_LEN)
    confirm_password: str = Field(max_length=_MAX_PASSWORD_LEN)


@api_router.post("/settings/profile", tags=["account"], response_model=out.Me)
def api_update_profile(request: Request, body: _ProfileIn):
    uid = _api_user(request)
    name = body.display_name.strip()[:40]
    color = normalize_color(body.avatar_color)
    db.update_user_profile(uid, name or None, color)
    active = getattr(request.state, "workspace", None)
    return _me_payload(uid, active.slug if active else None)


@api_router.post("/settings/password", tags=["account"], response_model=out.Ok)
def api_update_password(request: Request, response: Response, body: _PasswordIn):
    uid = _api_user(request)
    user = db.get_user_by_id(uid)
    if user is None or not _verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if len(body.new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters")
    if body.new_password != body.confirm_password:
        raise HTTPException(status_code=400, detail="New passwords do not match")
    new_version = db.update_user_password(uid, _hash_password(body.new_password))
    # The token_version bump invalidates every JWT, so this tab's session is reissued
    # rather than logging out whoever just changed their password.
    _issue_session(response, uid, token_version=new_version)
    return {"ok": True}


@api_router.get("/trash", tags=["pages"], response_model=list[out.TrashItem])
def api_trash(request: Request):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    return [
        {"slug": p.slug, "title": p.title, "deleted_at": p.deleted_at}
        for p in db.list_deleted_pages(wid)
    ]


@api_router.post("/trash/{slug}/restore", tags=["pages"], response_model=out.SlugOk)
def api_trash_restore(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    if not db.restore_page(wid, slug):
        raise HTTPException(status_code=404, detail="Page not found in trash")
    return {"slug": slug, "ok": True}


@api_router.post("/trash/{slug}/purge", status_code=204, tags=["pages"])
def api_trash_purge(request: Request, slug: str):
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    if not db.purge_page(wid, slug):
        raise HTTPException(status_code=404, detail="Page not found in trash")


@api_router.post("/pages/{slug}/restore/{sha}", tags=["pages"], response_model=out.SlugOk)
def api_restore_version(request: Request, slug: str, sha: str):
    """Restores the content of an older version (a git commit) as a new version."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    page = db.get_page(slug, wid)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    ws_slug = _workspace_slug(request, wid)
    content = git_repo.get_page_at_commit(ws_slug, slug, sha)
    if content is None:
        raise HTTPException(status_code=404, detail="Version not found")
    title = page.title
    new_slug = db.update_page(uid, wid, slug, title, content)
    effective_slug = new_slug or slug
    author = getattr(request.state, "user_email", None) or "user"
    new_sha = git_repo.commit_page(
        ws_slug, effective_slug, content, author, f"Restore {sha}: {title}"
    )
    if new_sha:
        db.set_page_git_commit(wid, effective_slug, new_sha)
    return {"slug": effective_slug, "ok": True}


def _workspace_slug(request: Request, wid: int) -> str:
    """The active workspace's slug, which is also its directory name in git."""
    ws = getattr(request.state, "workspace", None)
    if ws is not None and int(ws.id) == wid:
        return ws.slug
    ws = db.get_workspace_by_id(wid)
    return ws.slug if ws else "default"


def _commit_page(request: Request, wid: int, slug: str, title: str, content: str) -> None:
    author = getattr(request.state, "user_email", None) or "user"
    git_repo.commit_and_record(wid, _workspace_slug(request, wid), slug, title, content, author)


@asynccontextmanager
async def lifespan(_: FastAPI):
    secret_key = os.environ.get("SECRET_KEY")
    # Known placeholders count as unset: an example compose with `change-me` would
    # sign JWTs with a key everyone has.
    if not secret_key or secret_key in {"change-me", "changeme", "dev-secret-key"}:
        if SECURE_COOKIES:
            # SECURE_COOKIES=1 means production behind TLS.
            raise RuntimeError(
                "SECRET_KEY must be set to a real secret when SECURE_COOKIES is enabled — "
                "refusing to start with an insecure default/placeholder in production"
            )
        secret_key = "dev-secret-key"
        logger.warning("SECRET_KEY not set — using insecure dev default, do not use in production")
    app.state.secret_key = secret_key
    db.init_db()
    git_repo.ensure_repo()
    logger.info("doction ready — db: %s", db.masked_database_url())

    embed_task: asyncio.Task | None = None
    if embeddings.semantic_enabled():
        embed_task = asyncio.create_task(embeddings.enrichment_worker())
        logger.info("semantic search ON — embedding worker running")

    # Unconditional: with no webhooks registered the query returns nothing and the
    # worker sleeps. One more flag would be one more way to lose events silently.
    webhook_task = asyncio.create_task(webhooks.delivery_worker())
    reminder_task = asyncio.create_task(reminder_notifications.delivery_worker())

    yield

    reminder_task.cancel()
    try:
        await reminder_task
    except asyncio.CancelledError:
        pass

    webhook_task.cancel()
    try:
        await webhook_task
    except asyncio.CancelledError:
        pass

    if embed_task is not None:
        embed_task.cancel()
        try:
            await embed_task
        except asyncio.CancelledError:
            # Cancelling the task raises this on purpose.
            pass
    db.reset_pool()


# Without this FastAPI declares 0.1.0 in /openapi.json.
app = FastAPI(title="doction", version=VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# Served by an authenticated route, not StaticFiles: a private upload must not be public.
UPLOADS_DIR = db.data_dir() / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
_UPLOAD_NAME_RE = re.compile(r"[0-9a-f]{32}\.[a-z0-9]{2,5}")


@app.get(
    "/uploads/{name}",
    tags=["uploads"],
    response_class=FileResponse,
    responses={200: {"content": {"image/*": {}}, "description": "The stored image"}},
)
async def serve_upload(request: Request, name: str) -> Response:
    _api_user(request)
    if not _UPLOAD_NAME_RE.fullmatch(name):
        raise HTTPException(status_code=404, detail="Not found")
    path = UPLOADS_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


@api_router.get("/notification-settings", tags=["reminders"])
def api_notification_settings(request: Request) -> dict:
    return reminder_notifications.get_settings(_api_user(request))


@api_router.put("/notification-settings", tags=["reminders"])
def api_save_notification_settings(request: Request, body: reminder_notifications.Settings) -> dict:
    try:
        return reminder_notifications.save_settings(_api_user(request), body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@api_router.post("/notification-settings/test", tags=["reminders"])
def api_test_notification_settings(request: Request) -> dict:
    try:
        return reminder_notifications.test_settings(_api_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@api_router.get("/reminders", tags=["reminders"])
def api_list_reminders(
    request: Request,
    workspace: str | None = None,
    status: str = "pending",
    period: str = "all",
    scope: str = "mine",
    page_slug: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    return _reminder_call(
        request,
        reminders.list_items,
        {
            "workspace": workspace,
            "status": status,
            "period": period,
            "scope": scope,
            "page_slug": page_slug,
            "limit": limit,
            "offset": offset,
        },
    )


@api_router.post("/reminders", tags=["reminders"], status_code=201)
def api_create_reminder(request: Request, body: reminders.Create, workspace: str) -> dict:
    return _reminder_call(request, reminders.create, {**body.model_dump(), "workspace": workspace})


@api_router.put("/reminders/{reminder_id}", tags=["reminders"])
def api_update_reminder(
    request: Request, reminder_id: int, body: reminders.Patch, workspace: str
) -> dict:
    return _reminder_call(
        request,
        reminders.update,
        {**body.model_dump(exclude_unset=True), "workspace": workspace, "id": reminder_id},
    )


@api_router.get("/reminders/{reminder_id}/history", tags=["reminders"])
def api_reminder_history(
    request: Request, reminder_id: int, workspace: str, limit: int = 20, offset: int = 0
) -> dict:
    return _reminder_call(
        request,
        reminders.history,
        {"workspace": workspace, "id": reminder_id, "limit": limit, "offset": offset},
    )


def _reminder_call(request, handler, args):
    user_id = _api_user(request)
    try:
        return handler(user_id, args)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except db.RevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@api_router.post("/knowledge/{operation}", tags=["knowledge"])
def api_knowledge(request: Request, operation: str, arguments: dict) -> dict:
    from app.knowledge import rest_call

    return rest_call(request, operation, arguments)


@app.exception_handler(RequestValidationError)
async def private_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/notification-settings"):
        details = [
            {"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in exc.errors()
        ]
        return JSONResponse({"detail": details}, status_code=422)
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(db.RelationRequired)
async def graph_requirement_error(_request: Request, exc: db.RelationRequired):
    return JSONResponse({"detail": str(exc), "code": "RELATION_REQUIRED"}, status_code=400)


app.include_router(api_router)
app.include_router(mcp.router)

# Must match the bundle's `base` (DOCTION_APP_PATH in vite.config.js): assets load by absolute path.
APP_PATH = "/" + os.getenv("DOCTION_APP_PATH", "/app").strip("/")
SPA_DIR = BASE_DIR / "static" / "app"


async def serve_spa(full_path: str = "") -> Response:
    """Serves the React SPA: the file if it exists, else index.html for client-side routes."""
    if full_path:
        candidate = (SPA_DIR / full_path).resolve()
        # Stay inside SPA_DIR and serve only real files.
        if SPA_DIR.resolve() in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
    index = SPA_DIR / "index.html"
    if index.is_file():
        return FileResponse(index)
    raise HTTPException(
        status_code=404,
        detail="SPA not built. Run: cd frontend && npm install && npm run build",
    )


@app.exception_handler(Exception)
async def unhandled_error(request: Request, _exc: Exception) -> Response:
    """Any uncaught exception becomes a JSON 500, without leaking the traceback."""
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


def _encode_token(user_id: int, token_version: int = 0) -> str:
    payload = {
        "sub": str(user_id),
        "ver": token_version,
        "exp": datetime.now(UTC) + timedelta(days=7),
    }
    return jwt.encode(payload, app.state.secret_key, algorithm="HS256")


def _decode_token(token: str) -> tuple[int, int] | None:
    """(user_id, token_version) from the JWT, or None if invalid or expired.

    The middleware compares the version against users.token_version, so a token issued
    before a password change no longer matches. Old JWTs without a `ver` claim are 0.
    """
    try:
        payload = jwt.decode(token, app.state.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    subject = payload.get("sub")
    if not isinstance(subject, str):
        return None
    try:
        uid = int(subject)
    except ValueError:
        return None
    version = payload.get("ver")
    return uid, version if isinstance(version, int) else 0


def _lang(request: Request) -> str:
    return getattr(request.state, "lang", i18n.DEFAULT_LANG)


def _registration_open() -> bool:
    """DISABLE_REGISTRATION closes web registration, except for the very first user."""
    return not DISABLE_REGISTRATION or not db.has_users()


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, httponly=True, samesite="lax", secure=SECURE_COOKIES, max_age=max_age
    )


def _ws_cookie(response: Response, slug: str) -> None:
    _set_cookie(response, "workspace", slug, WORKSPACE_MAX_AGE)


def _issue_session(
    response: Response, user_id: int, ws_slug: str | None = None, token_version: int = 0
) -> None:
    _set_cookie(response, "session", _encode_token(user_id, token_version), SESSION_MAX_AGE)
    if ws_slug:
        _ws_cookie(response, ws_slug)


def _lang_cookie(response: Response, lang: str) -> None:
    _set_cookie(response, "lang", lang, LANG_MAX_AGE)


@app.get(
    "/health",
    tags=["system"],
    response_model=out.Health,
    responses={503: {"model": out.Health, "description": "The database does not answer"}},
)
async def health() -> Response:
    """Liveness and readiness: checks that the database answers. 503 if it does not."""
    version = mcp.SERVER_INFO["version"]
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1")
    except Exception:
        logger.exception("health check failed: db unreachable")
        return JSONResponse(
            {"status": "error", "db": "unreachable", "version": version},
            status_code=503,
        )
    return JSONResponse({"status": "ok", "db": "ok", "version": version})


if APP_PATH != "/":
    # With the SPA on a subpath, the root and the familiar shortcuts still reach it.
    @app.get("/", tags=["app"], status_code=303, response_class=RedirectResponse)
    async def home() -> Response:
        """The frontend is the React SPA, served at APP_PATH."""
        return RedirectResponse(APP_PATH + "/", status_code=HTTP_303_SEE_OTHER)

    @app.get("/login", tags=["app"], status_code=303, response_class=RedirectResponse)
    async def login_redirect() -> Response:
        return RedirectResponse(APP_PATH + "/login", status_code=HTTP_303_SEE_OTHER)

    @app.get("/register", tags=["app"], status_code=303, response_class=RedirectResponse)
    async def register_redirect() -> Response:
        return RedirectResponse(APP_PATH + "/register", status_code=HTTP_303_SEE_OTHER)

    # A browser address outside the application that matches nothing, such as /settings,
    # is routed into it, where the SPA shows the page or its own 404. API clients, and
    # anything that does not ask for HTML, keep the JSON 404.
    RESERVED_PREFIXES = (
        "/api",
        "/static",
        "/uploads",
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        APP_PATH,
    )

    @app.exception_handler(StarletteHTTPException)
    async def not_found_into_app(request: Request, exc: StarletteHTTPException) -> Response:
        path = request.url.path
        wants_html = "text/html" in request.headers.get("accept", "")
        reserved = any(path == p or path.startswith(p + "/") for p in RESERVED_PREFIXES)
        if exc.status_code == 404 and request.method == "GET" and wants_html and not reserved:
            target = APP_PATH + path
            if request.url.query:
                target += "?" + request.url.query
            return RedirectResponse(target, status_code=HTTP_303_SEE_OTHER)
        return await http_exception_handler(request, exc)


# In-flight OCR tasks, held strongly so the GC cannot cancel them halfway.
_OCR_TASKS: set[asyncio.Task] = set()


async def _ocr_index_upload(name: str, user_id: int, workspace_id: int, path: Path) -> None:
    """OCR in a threadpool after the upload has answered, so it waits on nothing."""
    try:
        await asyncio.to_thread(ocr.index_upload, name, user_id, workspace_id, path)
    except Exception:
        logger.exception("ocr: failed to index %s", name)


@app.post("/api/uploads", tags=["uploads"], response_model=out.Upload)
async def upload_image(request: Request, file: UploadFile = File(...)):
    """Takes an image pasted or dragged into the editor, stores it under a name derived
    from its hash, and returns the URL to insert as markdown."""
    uid = _api_user(request)
    data = await file.read(uploads.MAX_BYTES + 1)
    if len(data) > uploads.MAX_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 5 MB)")
    ext = uploads.image_extension(file.content_type, data)
    if ext is None:
        raise HTTPException(status_code=400, detail="Unsupported image type")
    name = hashlib.sha256(data).hexdigest()[:32] + ext
    dest = UPLOADS_DIR / name
    if not dest.exists():
        dest.write_bytes(data)
    if ocr.ocr_enabled():
        wid = _api_workspace(request, uid)
        task = asyncio.create_task(_ocr_index_upload(name, uid, wid, dest))
        _OCR_TASKS.add(task)
        task.add_done_callback(_OCR_TASKS.discard)
    return {"url": f"/uploads/{name}"}


@app.post("/api/import", tags=["uploads"], response_model=out.ImportedDocument)
async def import_document(request: Request, file: UploadFile = File(...)):
    """Converts a PDF, docx, odt, epub, pptx, xlsx or csv to markdown. It creates no
    page: the author reviews the result first and saves it with `source_document_id`."""
    uid = _api_user(request)
    wid = _api_workspace(request, uid)
    datos = await file.read(importer.MAX_IMPORT_BYTES + 1)
    if len(datos) > importer.MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 20 MB)")
    nombre = Path(file.filename or "").name
    try:
        markdown, conversor, avisos = await asyncio.to_thread(importer.convertir, datos, nombre)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    sha256 = hashlib.sha256(datos).hexdigest()
    return {
        "title": Path(nombre).stem,
        "markdown": markdown,
        "existing_pages": db.pages_from_document(wid, sha256),
        "warnings": avisos,
        "source_document_id": db.add_source_document(
            wid,
            uid,
            sha256=sha256,
            filename=nombre[:255],
            media_type=(file.content_type or "")[:255],
            size=len(datos),
            converter=conversor,
            converter_version=importer.VERSION_ANYDOC,
        ),
    }


# In-memory login rate limit, keyed by (ip, email) over a sliding window. Enough for a
# single instance; it resets on restart.
_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW = timedelta(minutes=5)
_login_attempts: dict[str, list[datetime]] = {}


def _login_too_many(key: str) -> bool:
    now = datetime.now(UTC)
    cutoff = now - _LOGIN_WINDOW
    recent = [t for t in _login_attempts.get(key, []) if t > cutoff]
    if recent:
        _login_attempts[key] = recent
    else:
        _login_attempts.pop(key, None)
    return len(recent) >= _LOGIN_MAX_ATTEMPTS


def _login_record_failure(key: str) -> None:
    if len(_login_attempts) > 1000:
        for k in list(_login_attempts):
            _login_too_many(k)
    _login_attempts.setdefault(key, []).append(datetime.now(UTC))


def _login_clear(key: str) -> None:
    _login_attempts.pop(key, None)


@app.middleware("http")
async def attach_user(request: Request, call_next):
    request.state.user_id = None
    request.state.user_email = None
    request.state.user_display_name = None
    request.state.user_avatar_color = None
    request.state.workspaces = []
    request.state.workspace = None
    request.state.workspace_denied = False
    request.state.lang = i18n.resolve_lang(
        request.cookies.get("lang"), request.headers.get("accept-language")
    )

    # token_ver is validated against users.token_version; None means a PAT, which is
    # revoked individually rather than by version.
    user_id: int | None = None
    token_ver: int | None = None
    token_policy = None
    token_actor = None
    actor_kind = "unknown"
    session_claims = _decode_token(request.cookies.get("session") or "")
    if session_claims is not None and not request.headers.get("authorization"):
        user_id, token_ver = session_claims
        actor_kind = "human"
    else:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            actor_kind = "process"
            bearer = auth[7:].strip()
            if bearer.startswith(TOKEN_PREFIX):
                user_id = db.resolve_api_token(hash_api_token(bearer))
                if user_id is not None:
                    token_access = db.token_access(hash_api_token(bearer))
                    if token_access is None:
                        user_id = None  # revoked between authentication and policy lookup
                    else:
                        token_actor, token_policy = token_access
            else:
                bearer_claims = _decode_token(bearer)
                if bearer_claims is not None:
                    user_id, token_ver = bearer_claims

    if user_id is not None:
        user = db.get_user_by_id(user_id)
        if user is not None and token_ver is not None and token_ver != user.token_version:
            user = None  # JWT issued before a password change: revoked
        if user is not None:
            user_id = int(user.id)
            request.state.user_id = user_id
            request.state.user_email = user.email
            request.state.user_display_name = user.display_name
            request.state.user_avatar_color = user.avatar_color

            # Only when the user really has none: called unconditionally this put an
            # UPDATE in every authenticated request, pure WAL churn on the Pi.
            workspaces = db.list_workspaces(user_id)
            if not workspaces:
                db.ensure_default_workspace(user_id)
                workspaces = db.list_workspaces(user_id)
            if token_policy is not None:
                permitted = {g["workspace"] for g in token_policy["grants"]}
                workspaces = [w for w in workspaces if w.slug in permitted]
            request.state.workspaces = workspaces

            # ?ws= is explicit, so an unknown one is an error; the cookie only remembers the last
            # visit, so an unknown one falls back rather than showing a shared link the wrong page.
            requested_slug = (request.query_params.get("ws") or "").strip()
            explicit = bool(requested_slug)
            if not requested_slug:
                requested_slug = request.cookies.get("workspace") or ""

            workspace = None
            if requested_slug:
                for ws in workspaces:
                    if ws.slug == requested_slug:
                        workspace = ws
                        break
            request.state.workspace_denied = explicit and workspace is None
            if workspace is None and workspaces and not request.state.workspace_denied:
                workspace = workspaces[0]
            request.state.workspace = workspace

    policy_reset = access.policy.set(token_policy)
    actor_reset = access.actor.set(token_actor)
    kind_reset = access.actor_kind.set(actor_kind)
    try:
        if token_policy is not None and request.url.path.startswith("/api/"):
            from app.knowledge import authorize_rest

            authorize_rest(request)
        response = await call_next(request)
    except PermissionError as exc:
        response = JSONResponse({"detail": str(exc)}, status_code=403)
    finally:
        access.policy.reset(policy_reset)
        access.actor.reset(actor_reset)
        access.actor_kind.reset(kind_reset)

    workspace = getattr(request.state, "workspace", None)
    if workspace is not None and request.cookies.get("workspace") != workspace.slug:
        _ws_cookie(response, workspace.slug)

    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    # HSTS only behind TLS, never on http dev.
    if SECURE_COOKIES:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
        )

    return response


# Registered last on purpose: Starlette resolves in registration order, so mounted at
# the root its `/{full_path:path}` would swallow /api, /health, /uploads and /static.
_SPA_ROUTE = {
    "tags": ["app"],
    "response_class": HTMLResponse,
    "responses": {200: {"description": "The application's index.html, or a file of its bundle"}},
}
if APP_PATH == "/":
    app.get("/", **_SPA_ROUTE)(serve_spa)
    app.get("/{full_path:path}", **_SPA_ROUTE)(serve_spa)
else:
    app.get(APP_PATH, **_SPA_ROUTE)(serve_spa)
    app.get(APP_PATH + "/{full_path:path}", **_SPA_ROUTE)(serve_spa)
