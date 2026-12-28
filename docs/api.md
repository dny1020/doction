# REST API

doction's server is JSON only. It stores raw markdown, renders nothing, and every surface below
returns JSON unless the table says otherwise.

This page lists every operation the application serves. It is not maintained by hand: a test
compares the list below against the schema the running application produces, and fails if an
endpoint is added without an entry or an entry survives an endpoint's removal. If you are reading
a copy of this page that came with a release, it was complete for that release.

## Authentication

Three ways in, for three different callers:

| Credential | How to get it | Lifetime |
| --- | --- | --- |
| Session cookie | `POST /api/auth/login` | 7 days, `httponly` |
| JWT | `POST /api/token` | 7 days |
| Personal access token | `POST /api/tokens` | until revoked |

```bash
# long-lived token for an agent or a script; the plaintext is shown ONCE
curl -s -X POST $DOCTION/api/tokens -b cookies.txt \
  -H 'content-type: application/json' -d '{"name": "my-laptop"}'
# → {"id": 1, "name": "my-laptop", "token": "doction_..."}

curl -s $DOCTION/api/pages -H "authorization: Bearer $TOKEN"
```

A token beginning `doction_` is looked up as a personal access token; anything else is tried as a
JWT. Send it in `authorization: Bearer`.

Four operations need no credential: `GET /health`, `GET /api/i18n`, `POST /api/auth/login` and
`POST /api/auth/register`. Registration is **open by default**, so an instance on a reachable
address lets anyone create an account until you set `DISABLE_REGISTRATION=1`.

## Workspaces

Every page belongs to a workspace, and page operations act on the workspace in the request
context rather than one named in the path. Add `?ws=<slug>` to any page operation to pick one
explicitly, or switch the session's default with `POST /api/workspaces/{slug}/switch`.

Workspaces are shared by membership, with roles `owner` and `member`. Members are added by an
existing account's email, because the server sends no mail.

## The interactive documentation

The application also serves its own schema and two browsers for it:

| Path | What it is |
| --- | --- |
| `/openapi.json` | the OpenAPI document, generated from the running routes |
| `/docs` | Swagger UI |
| `/redoc` | ReDoc |

**All three are public and need no authentication.** Verified against a live instance: each
answers 200 with no credential. They describe the shape of the surface, which is public knowledge
for an open-source application, but they do enumerate it. If that is not what you want on a
reachable instance, block the three paths at your reverse proxy.

Both browsers fetch their JavaScript and CSS from a public CDN. On an instance with no outbound
network access they load a blank page, while `/openapi.json` keeps working, because the document
itself is served locally.

The document declares the same version `/health` reports, so you can tell which build you are
reading.

Every operation declares what it returns. JSON bodies are Pydantic models in `app/schemas.py`,
validated on the way out, so the schema cannot promise a field the server stopped sending. The
rest name their media type: the zip export, the raw markdown, uploaded images and the
application's HTML.

## Every endpoint

```
# auth
POST   /api/auth/login
POST   /api/auth/logout
POST   /api/auth/register
POST   /api/token
GET    /api/tokens
POST   /api/tokens
DELETE /api/tokens/{token_id}

# account
POST   /api/lang/{code}
GET    /api/me
POST   /api/settings/password
POST   /api/settings/profile

# workspaces
GET    /api/workspaces
POST   /api/workspaces
DELETE /api/workspaces/{slug}
PUT    /api/workspaces/{slug}
GET    /api/workspaces/{slug}/export
GET    /api/workspaces/{slug}/okf
POST   /api/workspaces/import
POST   /api/okf/import
GET    /api/workspaces/{slug}/members
POST   /api/workspaces/{slug}/members
DELETE /api/workspaces/{slug}/members/{member_id}
POST   /api/workspaces/{slug}/switch

# pages
GET    /api/pages
POST   /api/pages
DELETE /api/pages/{slug}
GET    /api/pages/{slug}
PUT    /api/pages/{slug}
GET    /api/pages/{slug}/children
GET    /api/tags
GET    /api/tags/{tag}
GET    /api/changes
GET    /api/pages/{slug}/history
GET    /api/pages/{slug}/history/{sha}
GET    /api/pages/{slug}/history/{sha}/diff
POST   /api/pages/{slug}/move
GET    /api/pages/{slug}/raw
POST   /api/pages/{slug}/rename
POST   /api/pages/{slug}/restore/{sha}
GET    /api/pages/{slug}/view
GET    /api/trash
POST   /api/trash/{slug}/purge
POST   /api/trash/{slug}/restore

# search
GET    /api/search

# intelligence
GET    /api/graph
GET    /api/insights
GET    /api/pages/{slug}/suggest-links
GET    /api/pages/{slug}/suggest-tags
GET    /api/pages/{slug}/suggest-type
GET    /api/pages/{slug}/summary

# webhooks
GET    /api/webhooks
POST   /api/webhooks
DELETE /api/webhooks/{webhook_id}
GET    /api/webhooks/{webhook_id}/deliveries

# uploads
POST   /api/uploads
POST   /api/import
GET    /uploads/{name}

# mcp
POST   /api/mcp

# system
GET    /api/i18n
GET    /api/system
GET    /health

# app
GET    /
GET    /app
GET    /app/{full_path}
GET    /login
GET    /register
```

## What each group is for

**auth** and **account** cover getting in and the signed-in user's own settings. A personal
access token is shown once at creation and stored only as a hash, so a lost token is revoked and
replaced rather than recovered.

**workspaces** covers creating, sharing and exporting. `export` returns a zip of markdown files and a versioned `graph.json` manifest,
one per page, which is the supported way to take your content elsewhere.

**pages** is the bulk of the surface: the tree, one page's content, the move and rename
operations, git history, and the trash. [Writing pages](writing-pages.md) walks through it in
the order you would actually use it.

**search** is one operation with three modes. What a query does to what you typed is worth
reading before you rely on it: see [searching](search.md).

**intelligence** is the local machine learning: link and tag suggestions, an extractive summary,
the workspace insights and the wikilink graph. Every response carries a `mode` field saying how
it was produced, because a result from term statistics and one from an embedding model are
different claims. None of it calls out to a third party, and the embedding-backed parts degrade
to simpler methods when `SEMANTIC_SEARCH` is off.

**webhooks** delivers page events to a URL you control, signed with HMAC-SHA256. The delivery
list is read-only, so inspecting it never triggers a retry.

**uploads** takes an image pasted into the editor and serves it back through an authenticated
route, so an image in a private workspace does not become a public URL. `/api/import` converts
a PDF, docx, odt, rtf, epub, pptx, xlsx or csv (up to 20 MB) to markdown and returns
`{title, markdown, warnings}`; it saves nothing, so the editor shows the result for review. Each
warning is a `{code, detail}`: `repeated_lines_removed` names the page headers and footers taken
out of a PDF, and `ocr_truncated` says how many pages were read. A scanned PDF needs
`OCR_UPLOADS=1`.

**mcp** is the whole Model Context Protocol server, 54 tools behind one JSON-RPC endpoint. See
[agents and MCP](mcp.md).

**system** is what a monitor or an operator reads: `/health` for liveness and readiness, and
`/api/system` for the version, database state and which retrieval features are on.

**app** is the browser-facing surface rather than an API: the single-page application and the
redirects that lead to it.

## Errors

| Status | When |
| --- | --- |
| 400 | the request is well-formed but refused, such as page content over the 1 MiB limit |
| 401 | no credential, or one that does not check out |
| 404 | the thing does not exist, **or it exists and is not yours** |
| 409 | a conflict, such as registering an email that already exists |
| 422 | the body does not match the expected shape |
| 429 | too many failed login attempts for that address and address pair |

The 404-for-forbidden behaviour is deliberate. Answering 403 for a workspace you cannot see would
confirm that it exists.

## Structured memory

```
POST /api/knowledge/{operation}
```

Uses the corresponding MCP operation name and arguments as a JSON object. See
[Agents and MCP](mcp.md#structured-memory) for operations and permission rules.

## Reminders

```
GET /api/reminders
POST /api/reminders
PUT /api/reminders/{reminder_id}
GET /api/reminders/{reminder_id}/history
```

See [reminders](mcp.md#reminders) for scheduling, responsibility and document links.

## Reminder notification preferences

```
GET /api/notification-settings
PUT /api/notification-settings
POST /api/notification-settings/test
```


### Portable workspace archives

`GET /api/workspaces/{slug}/export` preserves the existing Markdown paths and adds
`<workspace>/graph.json` (version 1): page identities, titles, hierarchy, aliases, recorded
Markdown revisions, typed relations, their provenance and relationship proposals. It is an
application archive, not a replacement for the PostgreSQL backup: account data, uploads,
verifications, the origin of imported documents and the full relation-change audit log are not included. Imported relations receive an import
history entry; original relation authors and evidence remain in the relation metadata.

`POST /api/workspaces/import` accepts multipart `file` (the ZIP) and `name` (the new workspace
name). It returns 201 with `slug`, `pages`, `relations` and `proposals`. The archive is validated
before a single reconstruction transaction, and identities are remapped to the new workspace.
It never merges into or overwrites an existing workspace. Invalid manifests, duplicate or
unexpected paths, broken internal references and hierarchy cycles return 400. Compressed and
expanded input are each limited to 64 MiB, 5,000 pages and 20,000 relationships of each kind.
If a page cited as evidence has been deleted, the relation is exported with its text and an
`evidence_missing` mark instead of the page and revision.
Restricted PATs cannot import or export workspaces. Workspace settings offers the same import.

### Open Knowledge Format

`GET /api/workspaces/{slug}/okf` returns the workspace as an
[Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) 0.3
bundle, for tools that know nothing about doction. Workspace settings has a button for it. To move
a workspace between doction servers, or to keep a copy, use the portable archive above.

| In doction | In the bundle |
|---|---|
| Page hierarchy | `parent.md` and `parent/child.md`; `index` and `log` are reserved and get another name |
| Page without a type | `type: Document` with `x-doction-untyped: true` |
| `[[wikilinks]]` | relative Markdown links; one to a page nobody has written stays as it is |
| Metadata and inline `#tags` | one `tags` list; every other key keeps its original lines |
| Status | `stable`, `draft` or `deprecated`, with `superseded_by` when another page replaces it |
| Last change to the text | `generated`, with its author and date |
| Checks recorded by the server | `verified`, only those of the current text |
| Typed relations | `x-doction-relations`; `derived_from` also adds an entry to `sources` |
| Images | `uploads/`, up to 64 MiB together with the text |

People and tokens appear as numbered ids, such as `human:user-1`, never as emails. The text of the
pages is exported as written, so read it before sharing a bundle. If a page declares its own
`generated` or `verified`, the claim moves to `x-doction-declared`, because this server did not see
that review happen.

`doction-export.json`, inside the bundle, lists links without a page, images that did not fit,
metadata that had to be rewritten to be valid YAML and what an OKF bundle does not carry: history,
proposals, members, reminders and the origin of imported documents. Restricted tokens cannot
export.

`POST /api/okf/import` takes multipart `file` (the ZIP, up to 64 MiB, 5,000 pages and 10,000 files)
and an optional `name`, and creates a new workspace. With `dry_run=true` it writes nothing and
returns 200 with the same summary: `pages`, `files`, `images`, `relations`, `ignored`, `errors` and
`warnings`. A bundle with errors is rejected with 400 and creates nothing. Workspace settings shows
the summary before importing.

- Every Markdown file with a `type` becomes a page with its text untouched. Its path gives the slug
  (`tables/orders.md` is `tables-orders`) and its folder the parent, if a page has that name.
- `index.md`, `log.md`, Markdown without a type and any other file are stored as they came and
  return in the next export. They are not visible in the app.
- A page nobody has edited is exported byte for byte, at its original path. An edited one keeps the
  metadata it had, and its `verified` moves to `x-doction-declared` if the text changed.
- `verified` in a bundle is a claim by its author: it shows as declared and gives no trust tier.
- Relations travel between doction servers through `x-doction-relations`. The revision they cite
  does not, and is marked with `evidence_missing`.
- Markdown links between imported pages open in the app and count as references in the graph and in
  backlinks. A link to a file that is not a page shows its text only. A page created in doction
  has no path in the bundle, so link from it with `[[wikilinks]]`.
- Files whose name starts with a dot are ignored. Paths that leave the bundle, symbolic links, repeated
  paths and YAML aliases are errors. Code in a bundle is never run.

The portable archive above does not carry the extra files of an imported bundle.

The new knowledge operations below use `POST /api/knowledge/{operation}` with the MCP
arguments as JSON; see [the MCP contract](mcp.md#connected-knowledge) for inputs and results.
