"""Page versioning with git: silent, and never blocks a save."""

import fcntl
import logging
import os
import re
import subprocess
from functools import wraps
from pathlib import Path

from app.models import HistoryEntry, Page

logger = logging.getLogger(__name__)

# SHAs come from the URL, so hex only — never something starting with `-` that
# `git show` would read as an option.
_SHA_RE = re.compile(r"[0-9a-fA-F]{4,64}")


def _pages_dir() -> Path:
    from app.db import data_dir

    return data_dir() / "pages"


def ensure_repo() -> None:
    pages = _pages_dir()
    pages.mkdir(parents=True, exist_ok=True)
    if (pages / ".git").exists():
        return
    result = subprocess.run(["git", "init", str(pages)], capture_output=True, text=True)
    if result.returncode != 0:
        logger.warning("git init failed: %s", result.stderr)
        return
    subprocess.run(
        ["git", "-C", str(pages), "config", "user.email", "doction@localhost"], capture_output=True
    )
    subprocess.run(["git", "-C", str(pages), "config", "user.name", "doction"], capture_output=True)


def _serialized(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        pages = _pages_dir()
        pages.mkdir(parents=True, exist_ok=True)
        with (pages / ".doction-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return function(*args, **kwargs)

    return wrapped


@_serialized
def commit_page(
    ws_slug: str, page_slug: str, content: str, author: str, message: str
) -> str | None:
    pages = _pages_dir()
    ws_dir = pages / ws_slug
    try:
        ws_dir.mkdir(parents=True, exist_ok=True)
        md_file = ws_dir / f"{page_slug}.md"
        md_file.write_text(content, encoding="utf-8")
    except OSError as exc:
        logger.warning("git: could not write page file: %s", exc)
        return None

    rel_path = f"{ws_slug}/{page_slug}.md"

    result = subprocess.run(
        ["git", "-C", str(pages), "add", rel_path],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logger.warning("git add failed: %s", result.stderr)
        return None

    # Nothing staged: return the file's last known SHA.
    diff = subprocess.run(
        ["git", "-C", str(pages), "diff", "--cached", "--quiet"],
        capture_output=True,
    )
    if diff.returncode == 0:
        last = subprocess.run(
            ["git", "-C", str(pages), "log", "-1", "--format=%h", "--", rel_path],
            capture_output=True,
            text=True,
        )
        return last.stdout.strip() or None

    env = os.environ.copy()
    env.setdefault("GIT_COMMITTER_NAME", "doction")
    env.setdefault("GIT_COMMITTER_EMAIL", "doction@localhost")

    result = subprocess.run(
        ["git", "-C", str(pages), "commit", "-m", message, f"--author={author} <{author}>"],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        logger.warning("git commit failed: %s", result.stderr)
        return None

    sha = subprocess.run(
        ["git", "-C", str(pages), "log", "-1", "--format=%h"],
        capture_output=True,
        text=True,
    )
    return sha.stdout.strip() or None


def _commit_index(pages: Path, author: str, message: str) -> bool:
    env = os.environ.copy()
    env.setdefault("GIT_COMMITTER_NAME", "doction")
    env.setdefault("GIT_COMMITTER_EMAIL", "doction@localhost")
    done = subprocess.run(
        ["git", "-C", str(pages), "commit", f"--author={author} <{author}>", "-m", message],
        capture_output=True,
        text=True,
        env=env,
    )
    if done.returncode != 0:
        logger.warning("git commit failed: %s", done.stderr)
    return done.returncode == 0


@_serialized
def rename_page_file(ws_slug: str, old_slug: str, new_slug: str, author: str) -> None:
    """`git mv` the .md and commit, in a commit of its own that the history can follow.

    A git failure never breaks the operation: the rename already happened in Postgres,
    which is the source of truth.
    """
    pages = _pages_dir()
    old_rel = f"{ws_slug}/{old_slug}.md"
    new_rel = f"{ws_slug}/{new_slug}.md"
    if (pages / new_rel).exists():
        # Left by a purged page: `git mv` refuses to replace it.
        subprocess.run(["git", "-C", str(pages), "rm", "-q", "-f", new_rel], capture_output=True)
        _commit_index(pages, author, f"Remove leftover: {new_slug}")

    moved = subprocess.run(
        ["git", "-C", str(pages), "mv", old_rel, new_rel],
        capture_output=True,
        text=True,
    )
    if moved.returncode != 0:
        logger.warning("git mv failed: %s", moved.stderr)
        return
    _commit_index(pages, author, f"Rename: {old_slug} -> {new_slug}")


def _pending_rename(conn, ws_slug: str, page: dict, renamed_from: str | None) -> str | None:
    """The slug whose file still has to be moved to the page's current one, if any.

    A save can get here before the rename that changed the slug under it. It then moves the file
    itself: writing a new one would cut the history in two.
    """
    folder = _pages_dir() / ws_slug
    if renamed_from and renamed_from != page["slug"] and (folder / f"{renamed_from}.md").exists():
        return renamed_from
    if (folder / f"{page['slug']}.md").exists():
        return None
    formers = conn.execute(
        "SELECT slug FROM page_aliases WHERE page_id = %s ORDER BY created_at DESC", (page["id"],)
    ).fetchall()
    for former in formers:
        file = folder / f"{former['slug']}.md"
        # An alias can also be a name another page, now purged, left a file under.
        if (
            file.exists()
            and conn.execute(
                "SELECT 1 FROM knowledge_revisions WHERE page_id = %s AND content = %s LIMIT 1",
                (page["id"], file.read_bytes().decode()),
            ).fetchone()
        ):
            return former["slug"]
    return None


def commit_and_record(
    workspace_id: int,
    ws_slug: str,
    page_slug: str,
    author: str,
    *,
    message: str | None = None,
    renamed_from: str | None = None,
) -> None:
    """Bring the page's file up to date, rename included, and store the SHA on the page.

    The one point REST and MCP share.
    """
    from app import db

    # PostgreSQL serializes snapshots across processes; read current content after locking.
    # The conditional update cannot mark a newer concurrent edit as backed up.
    with db.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(17321, %s)", (workspace_id,))
        row = conn.execute(
            "SELECT id, slug, title, content, revision FROM pages "
            "WHERE workspace_id = %s AND deleted_at IS NULL AND (slug = %s OR id IN "
            "(SELECT page_id FROM page_aliases WHERE workspace_id = %s AND slug = %s))",
            (workspace_id, page_slug, workspace_id, page_slug),
        ).fetchone()
        if row is None:
            return
        former = _pending_rename(conn, ws_slug, row, renamed_from)
        if former:
            rename_page_file(ws_slug, former, row["slug"], author)
        sha = commit_page(
            ws_slug, row["slug"], row["content"], author, message or f"Save: {row['title']}"
        )
        if sha:
            conn.execute(
                "UPDATE pages SET git_commit = %s, git_revision = %s "
                "WHERE id = %s AND revision = %s",
                (sha, row["revision"], row["id"], row["revision"]),
            )


def get_page_history(ws_slug: str, page_slug: str, limit: int = 50) -> list[HistoryEntry]:
    """The commits of a page, newest first, back through its renames.

    `git log --follow` guesses renames by similarity and continues into any page that had the
    same text, so the rename commits written here are followed instead.
    """
    history: list[HistoryEntry] = []
    name, start = page_slug, "HEAD"
    while True:
        former = None
        for entry in _log(f"{ws_slug}/{name}.md", start, limit - len(history)):
            history.append(entry)
            if entry.message.startswith("Rename: ") and entry.message.endswith(f" -> {name}"):
                former = entry.message.removeprefix("Rename: ").removesuffix(f" -> {name}")
                break
        if former is None:
            return history
        name, start = former, f"{history[-1].sha}^"


def _log(rel_path: str, start: str, limit: int) -> list[HistoryEntry]:
    pages = _pages_dir()
    if limit <= 0 or not (pages / ".git").exists():
        return []
    result = subprocess.run(
        [
            "git",
            "-C",
            str(pages),
            "log",
            f"--max-count={limit}",
            "--format=%H|%ai|%an|%s",
            start,
            "--",
            rel_path,
        ],
        capture_output=True,
        text=True,
    )
    entries = []
    for line in result.stdout.splitlines():
        parts = line.split("|", 3)
        if len(parts) == 4:
            entries.append(
                HistoryEntry(
                    sha=parts[0][:7],
                    timestamp=parts[1],
                    author=parts[2],
                    message=parts[3],
                )
            )
    return entries


def get_page_at_commit(ws_slug: str, page_slug: str, sha: str) -> str | None:
    pages = _pages_dir()
    if not _SHA_RE.fullmatch(sha) or not (pages / ".git").exists():
        return None
    rel_path = f"{ws_slug}/{page_slug}.md"
    result = subprocess.run(
        ["git", "-C", str(pages), "show", f"{sha}:{rel_path}"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def _own_former_slugs(ws_slug: str, page: Page, sha: str) -> list[tuple[str, str]]:
    """(slug, content at the commit) for each earlier name the file had there.

    An alias may also be a name that belonged to another page, now purged, so it only counts if
    the text is one of this page's revisions or git recorded the rename.
    """
    from app import db

    page_id = int(page.id or 0)
    formers = db.former_slugs(page_id)
    found = []
    for former in formers:
        content = None if former == page.slug else get_page_at_commit(ws_slug, former, sha)
        if content is None:
            continue
        if db.had_content(page_id, content) or any(
            _renamed(ws_slug, former, name) for name in (page.slug, *formers)
        ):
            found.append((former, content))
    return found


def _renamed(ws_slug: str, old_slug: str, new_slug: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(_pages_dir()), "log", "--format=%s", "--", f"{ws_slug}/{old_slug}.md"],
        capture_output=True,
        text=True,
    )
    return f"Rename: {old_slug} -> {new_slug}" in result.stdout.splitlines()


def get_page_version(ws_slug: str, page: Page, sha: str) -> str | None:
    """The page's content at a commit, also from before a rename, when the file had another name."""
    from app import db

    content = get_page_at_commit(ws_slug, page.slug, sha)
    if content is not None and db.had_content(int(page.id or 0), content):
        return content
    formers = _own_former_slugs(ws_slug, page, sha)
    return formers[0][1] if formers else content


def get_page_diff(ws_slug: str, page: Page, sha: str) -> str | None:
    """What a commit changed in the page, under whichever name the file had then."""
    diff = diff_page(ws_slug, page.slug, sha)
    if diff == "":
        for former, _ in _own_former_slugs(ws_slug, page, sha):
            diff = diff or diff_page(ws_slug, former, sha)
    return diff


def diff_page(ws_slug: str, page_slug: str, sha: str) -> str | None:
    """The unified diff `sha` introduced; `git show` handles the root commit."""
    pages = _pages_dir()
    if not _SHA_RE.fullmatch(sha) or not (pages / ".git").exists():
        return None
    rel_path = f"{ws_slug}/{page_slug}.md"
    result = subprocess.run(
        ["git", "-C", str(pages), "show", "--format=", "--no-color", sha, "--", rel_path],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout
