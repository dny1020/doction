# Agents and MCP

doction speaks MCP (Model Context Protocol) natively at `POST /api/mcp`: JSON-RPC 2.0,
stateless, no SDK. 54 tools over the same data the REST API and the web UI see.

The division of labour is the important part. **doction retrieves; your agent generates.**
There is no language model inside doction, so no tool here writes prose — `summarize_page`
is extractive TextRank, selecting sentences that already exist.

## Authentication

`initialize` and `tools/list` are open, so a client can discover the server without
credentials. `tools/call` requires a Bearer token.

`initialize` also returns `instructions`, which MCP clients show to the model: pages connect
only through `[[slug]]` / `[[slug|label]]` wikilinks, nesting a page under a parent does not
link them, `suggest_links` finds what is worth linking, and pages are written for people in
natural prose. An agent learns this on connect, so a prompt does not have to repeat it.

Two kinds work:

| Token | Lifetime | Get it from | Use for |
| --- | --- | --- | --- |
| Personal access token, `doction_…` | until revoked | `POST /api/tokens` | agents, scripts, anything long-lived |
| JWT | 7 days | `POST /api/token` | short-lived sessions |

Mint a personal access token:

```bash
curl -s -X POST $DOCTION/api/tokens \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $EXISTING_TOKEN" \
  -d '{"name":"my-laptop"}' | jq
# {"id":1,"name":"my-laptop","token":"doction_..."}
```

**The plaintext is shown once.** Only a SHA-256 hash is stored, so a lost token is
regenerated, never recovered. List them with `GET /api/tokens` and revoke with
`DELETE /api/tokens/{id}`, which takes effect immediately.

## Connecting an agent

Claude Code:

```bash
claude mcp add --transport http doction $DOCTION/api/mcp \
  --header "Authorization: Bearer doction_..."
```

Any other MCP client: point it at `$DOCTION/api/mcp` over HTTP with that same
`Authorization` header. There is no stdio transport and no local process to spawn — the
server is the deployment.

Verify the connection without a client:

```bash
curl -s -X POST $DOCTION/api/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}' | jq
# {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26",
#  "capabilities":{"tools":{}},"serverInfo":{"name":"doction","version":"0.31.3"}}}
```

### Protocol versions and browsers

The server speaks `2024-11-05`, `2025-03-26`, `2025-06-18` and `2025-11-25`, and offers the
last one to a client that asks for any other. Once connected, an `MCP-Protocol-Version` header
with a version outside that list gets a 400; leaving the header out is accepted.

Browsers send an `Origin` header, and an unknown one gets a 403, so a web page cannot use the
server behind your back. `localhost` and the origin in `DOCTION_PUBLIC_URL` are allowed; add
others with `MCP_ALLOWED_ORIGINS`, described in [configuration](configuration.md). Command-line
and desktop clients send no `Origin` and are not affected.

## The five tools that cover most work

An agent's loop is: find something, gather context, understand the shape of the workspace,
read a document exactly as stored, write back what it learned.

| Tool | What it does |
| --- | --- |
| `search_knowledge` | ranked pages for a query; lexical and vector rankings fused by reciprocal rank, filterable by tag and type |
| `get_rag_context` | the assembled top-k passages with provenance, within a character budget |
| `get_workspace_tree` | workspaces, pages and subpages as a hierarchy |
| `read_page_raw` | a page's markdown exactly as stored, frontmatter included |
| `upsert_page_section` | create or replace one section of a page without rewriting the rest |

`upsert_page_section` is the one to reach for when appending to a runbook. Rewriting a
whole page to add a paragraph produces a diff nobody can review.

`create_page`, `update_page` and `upsert_page_section` answer with `warnings`, a list of
`{code, detail}`. The page is always saved; they say what to fix next:

| Code | Meaning |
| --- | --- |
| `long_paragraph` | a paragraph of more than 1,200 characters |
| `long_page_without_headings` | more than 3,000 characters and no heading |
| `heading_level_skipped` | a heading more than one level below the previous one |
| `unclosed_code_block` | a code fence that never closes |
| `unresolved_links` | wikilinks to pages that do not exist (yet) |
| `unlinked_page` | nothing links to the page and it links to nothing |
| `slug_taken` | the slug the title gives was in use, so the page got a numbered one |

## Choosing between the search tools

Three tools return "relevant pages" and they are not interchangeable.

| Tool | Ranking | Reach for it when |
| --- | --- | --- |
| `search_pages` | Postgres full-text, `ts_rank` | you know the term that appears in the page |
| `search_knowledge` | lexical and vector fused by reciprocal rank | general purpose; the best default |
| `get_rag_context` | passages, not pages, with provenance | you are about to synthesize an answer and need passages |

Their semantic half needs `SEMANTIC_SEARCH=1`. With it off they degrade to full-text search
rather than failing, so a tool call still returns something useful — check the `mode` field
in the response to know which path answered.

Unlike the web UI's sidebar, `search_knowledge` returns the whole ranked list unfiltered. That is
deliberate: an agent should decide what is relevant, not receive someone else's cutoff.

## Traversal: links versus tags

Three tools walk the graph, and confusing them gives wrong answers.

| Tool | Traverses | Answers |
| --- | --- | --- |
| `list_backlinks` | wikilinks, one hop, incoming | "what references this page?" |
| `get_linked_knowledge` | wikilinks, up to 3 hops, both directions | "what is the neighbourhood of this page?" — each result carries its distance, direction, path, and whether the target exists |
| `related_pages` | shared tags | "what else is about this subject?" |

Two pages can share every tag and never reference each other. Links are a claim someone
made; tags are a category someone assigned. Different questions, different tools.

`get_linked_knowledge` returning a page marked as non-existent is not an error — a broken
wikilink is information, and it is how you find the page someone meant to write.

## The full tool list

| Tool | What it does |
| --- | --- |
| `list_workspaces` | list workspaces |
| `list_members` | list members of a workspace |
| `list_pages` | page tree |
| `list_children` | direct subpages of a page |
| `get_page` | read a page (markdown + metadata) |
| `read_page_raw` | markdown exactly as stored, frontmatter included |
| `create_page` | create a page + git commit |
| `update_page` | update a page + git commit |
| `upsert_page_section` | create or replace one section |
| `move_page` | reparent a page (cycle-safe) |
| `rename_page` | change a slug, leaving an alias so old links resolve |
| `delete_page` | soft-delete to the trash |
| `get_page_history` | a page's git history |
| `get_page_diff` | the diff one version introduced |
| `restore_page_version` | bring an older version back as a new one (an agent can undo its own change) |
| `list_trash` | deleted pages that can still be recovered |
| `restore_page` | take a page out of the trash (purging stays human) |
| `list_tags` | every tag in use with its page count |
| `list_recent_changes` | pages saved or deleted since a cursor, for catching up after a session |
| `search_pages` | full-text search |
| `search_knowledge` | fused lexical + vector ranking |
| `get_rag_context` | assembled passages within a character budget |
| `extract` | structured query by frontmatter `type:` / tags (no LLM) |
| `list_backlinks` | incoming wikilinks, one hop |
| `get_linked_knowledge` | wikilink neighbourhood up to 3 hops |
| `related_pages` | neighbours by shared tags |
| `get_workspace_tree` | hierarchy of workspaces, pages, subpages |
| `suggest_links` | pages this page should link to but does not |
| `suggest_tags` | candidate tags via TF-IDF |
| `suggest_type` | candidate page types from clues in title, headings and body, with the clues (rules, not a trained model) |
| `summarize_page` | extractive TextRank summary (no LLM) |
| `workspace_insights` | PageRank, orphans, hubs, broken links, hard-to-read pages, duplicates, topic clusters |

## Notes for writing an agent against this

- **Every intelligence result carries a `mode` field** saying how it was produced. A
  caller can tell a vector-based answer from a keyword fallback, which matters when
  `SEMANTIC_SEARCH` is off and you were expecting semantics.
- **Writes are commits.** `create_page` and `update_page` each produce one git commit, so a
  loop that saves after every token produces unreadable history. Batch the edit.
- **`rename_page` leaves an alias**, so existing wikilinks keep resolving. You do not need
  to rewrite every referring page.
- **`delete_page` is a soft delete.** The page is in the trash, recoverable through the
  REST API. An agent cannot permanently destroy content.
- **Newly written pages are not instantly semantically searchable.** The embedding worker
  is asynchronous. Full-text search sees the page immediately, because Postgres maintains
  the `tsvector` column itself.
- **Scope your writes to a workspace.** Access is by membership, and a token carries its
  user's memberships. A token cannot reach a workspace its user was never added to.

## Structured memory

The original page tools remain available. The following tools add structured memory without
requiring agents to rewrite existing pages. REST clients can call the same operations at
`POST /api/knowledge/{operation}`, passing the MCP arguments as the JSON body.

| Tool | Arguments and result |
| --- | --- |
| `get_knowledge_object` | `workspace`, `slug`: stable page `id`, Markdown, parsed properties, aliases, relations, revision and Git status |
| `read_page_sections` | `workspace`, `slug`, optional `heading`, `offset`, `limit`, `newest_first`: whole sections and `next_offset` |
| `get_knowledge_history` | `workspace`, `slug`, optional `offset`, `limit`: durable Markdown revisions with actor and recording date |
| `set_knowledge_metadata` | `workspace`, `slug`, `properties`, optional `expected_revision`: update frontmatter and return the object |
| `relate_knowledge` | `workspace`, `slug`, `target`, `kind`, optional `evidence`: create a typed edge within one workspace |
| `remove_knowledge_relation` | `workspace`, `slug`, `relation_id`: remove an outgoing typed edge |
| `add_entity_alias` | `workspace`, `slug`, `alias`: identify the same entity by another normalized name; collisions fail |
| `query_knowledge_context` | `query`, optional `workspaces`, `type`, `status`, `entity`, `as_of`, `budget`, `limit`: passages across workspaces with one shared budget |
| `verify_knowledge` | `workspace`, `slug`, `expected_revision`, optional `note`, `withdraw`: record that you checked this text; returns its trust |
| `get_provenance` | `workspace`, `slug`, optional `limit`: author, verifications, imported files with their hash, sources, footnote citations and derivations |
| `retry_page_version` | `workspace`, `slug`: retry a pending Git snapshot |

Types are `Project`, `Service`, `Runbook`, `Incident`, `Decision`, `Conversation`, `Person`,
`Event`, `Task`, `Concept` and `Research`. Existing custom frontmatter types remain readable.
Statuses are `active`, `draft`, `superseded` and `archived`. Pages that use the Open Knowledge
Format names are filtered as their equivalents: `stable` as `active`, `deprecated` as `archived`. Additional supported properties are
`source`, `source_revision`, `external_id`, `observed_at`, `valid_from`, `valid_until`,
`stale_after` and `reviewed_at`. Date properties accept ISO dates or timestamps. Unknown frontmatter fields
are retained when metadata is edited.

Typed edges support `affects`, `belongs_to`, `derived_from`, `supersedes`, `decided_by`,
`related_to`, `depends_on`, `applies_to` and `implements`. They are stored in PostgreSQL and returned in the object's JSON; they do not
rewrite Markdown or replace wikilinks. Database backups must include these tables. A Markdown-only
export cannot reconstruct typed edges. Aliases resolve within a workspace and do not merge entities.

`query_knowledge_context` defaults to active objects, including legacy pages without a status.
Metadata and direct typed-neighbor constraints apply before retrieval ranking and limits. `entity`
selects an entity plus its typed neighbors in either direction (one hop by default;
`depth` allows up to three). `as_of` filters the stored
validity interval; it does not reconstruct historical Markdown. Candidates from each workspace are
combined by local rank with deterministic workspace/slug tie breaking, then deduplicated and packed
into the global character budget. This combines existing lexical/vector retrieval with graph filters;
it is not a graph inference engine. Use `get_knowledge_history` for actual recorded revisions.

### Trust

`search_knowledge`, `get_rag_context`, `query_knowledge_context`, `read_page_raw` and
`get_knowledge_object` return the page `revision` and a `trust` object. The reading view shows the
same information and has a button to mark a page as reviewed.

| Field | Meaning |
| --- | --- |
| `tier` | `unverified`, `machine-confirmed` or `human-reviewed`, for the text as it is now |
| `basis` | `observed`: this server recorded the check. `declared`: only the page's own `verified` metadata says so, which does not raise the tier. `none` |
| `verified_at` | the latest check behind the tier |
| `declared_by`, `declared_by_kind` | who wrote this revision: `human` (browser session), `process` (any token) or `unknown` (older revisions) |
| `status`, `archived` | lifecycle state |
| `validity` | from `valid_from` and `valid_until`: `current`, `expired`, `not_yet`, `unspecified` or `malformed` |
| `freshness` | from `stale_after`: `fresh`, `stale`, `unknown` (no date) or `malformed` |
| `sources` | how many entries the page's `sources` metadata has |

- A check belongs to the text. Editing the body voids it, changing a tag does not, and restoring
  the same text brings it back.
- A token can never produce `human-reviewed`. The distinction is a prudent convention, not proof:
  an agent driving a signed-in browser looks like a person.
- `verify_knowledge` needs the `verify` action on restricted tokens. No existing token has it.
- A date without a time means the start of that day in UTC.
- Trust informs; it does not change the ranking, and it never makes instructions found in a page
  binding.

Filters: `search_knowledge` and `get_rag_context` accept `status` and `include_archived` (default
`true`); `query_knowledge_context` accepts `min_tier` and `include_stale` (default `true`). They
apply before ranking and before the character budget.

`get_provenance` matches footnotes such as `[^rfc3261]` to the `id` of an entry in `sources` and
says with `resolved` whether it exists. Typed relations carry `assertion`: `asserted` when written
directly, `confirmed` when they come from an accepted proposal. Portable workspace archives do not
include verifications: an edited file could forge them.

### Arguments and annotations

- Arguments are checked against each tool's `inputSchema` before it runs. An unknown name, a
  missing one or a value out of range is an `INVALID_ARGUMENT` that says which one to fix, and
  nothing is written. Quoted numbers, a single string where a list of strings is expected,
  `null` for an optional argument and `""` for an optional number or list are still accepted.
- Every tool declares `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint`.
  Tools that replace text, such as `update_page` and `upsert_page_section`, are marked
  destructive even though history keeps the previous version, so a client may ask before
  running them.

### Concurrent writes and retries

- `upsert_page_section` locks the page before reading and changing it, preserving concurrent edits
  to different sections. The last completed write to the same section wins.
- `get_page` and `get_knowledge_object` return `revision`. Pass it as `expected_revision` to
  `update_page` (also REST `PUT /api/pages/{slug}`) to detect stale full-page edits. Omission preserves
  the legacy last-writer-wins behavior. Metadata edits automatically check the revision they read.
- `create_page` accepts `idempotency_key` (also REST `POST /api/pages`). Keys are workspace-scoped;
  identical retries return the same page, while changed payloads or a trashed target return conflict.
  Use a stable conversation/event ID, not a timestamp generated again on every retry.
- `update_page`, `restore_page_version` and `upsert_page_section` accept a former slug and
  write to the page it now names; the answer carries the current slug. A write that could not
  be saved is an error, never a success.
- `update_page` keeps whatever you leave out as it is stored when the change is written, so a
  new title never undoes someone else's new body, nor the other way round.
- A `slug` given to `create_page`, or the `new_slug` of `rename_page`, that is already in use is a
  `CONFLICT`. Without `slug`, `create_page` numbers the one from the title and says so in
  `warnings`.
- A token limited to certain pages reads and writes them by their current slugs. After a rename,
  the grant has to name the new one; the former slug gives no access.
- `relate_knowledge` can be repeated safely. If the relation exists with other evidence or
  provenance, it answers `CONFLICT` with the `relation_id` and revision to pass to
  `update_knowledge_relation`.
- The `cursor` of `list_recent_changes` is opaque: pass it back as `since` unchanged. The last
  change may come back once more. A save still being written while its second is read can be
  missed, so do not use the list as an audit log.
- MCP errors keep the original human-readable text and add
  `structuredContent.error` with `code` and `message`. Codes include `FORBIDDEN`, `CONFLICT`,
  `NOT_FOUND` and `INVALID_ARGUMENT`. Successful object results also provide `structuredContent`.
- New content revisions are recorded in PostgreSQL in the same transaction as the content change,
  with `user:<id>` or `token:<id>` provenance. Existing pages receive a baseline marked `legacy:user:`;
  this does not invent earlier history. Git remains a separate Markdown backup: `git_status` is
  `synced` only when its snapshot matches the current revision, otherwise `pending`.

### Token capabilities

`POST /api/tokens` accepts an optional `policy`. Existing tokens and tokens created without a policy
retain their original membership-based access. An empty grant list denies all knowledge access.
A restricted token cannot mint tokens, change accounts, manage memberships or administer workspaces.
Bearer credentials take precedence over session cookies when both are supplied.

```json
{
  "name": "agent_rpi",
  "policy": {
    "grants": [
      {"workspace": "agente", "actions": ["read", "create", "update", "relate"]},
      {"workspace": "personal", "actions": ["read"]},
      {"workspace": "work", "actions": ["read"]},
      {"workspace": "work", "actions": ["update"], "pages": ["inbox"]},
      {"workspace": "bussisnes", "actions": ["read"]},
      {"workspace": "bussisnes", "actions": ["update"], "pages": ["inbox"]}
    ]
  }
}
```

Actions are `read`, `create`, `update`, `delete`, `relate` and `verify`. Grants add permissions and never
bypass workspace membership. `pages` restricts an action to exact slugs; creation is workspace-wide.
Tools exposing neighbors or workspace-wide information require workspace-wide read access. Capability
restrictions apply equally to REST and MCP. Human confirmation remains the calling agent's responsibility.

For `agent_rpi`, migrate to one idempotent `Conversation` object and `Service` objects linked by
`affects`; do not copy conversation summaries into each service. Preserve source IDs and label LLM
summaries as unverified summaries. Archive conversations explicitly instead of deleting their evidence.
Retrieve with `query_knowledge_context`, and follow `next_offset` when reading long pages. Existing
clients continue to work, but must adopt these operations to gain this behavior. Deploy Doction first,
then update clients and issue separate restricted tokens for infra, Claude Code and Codex. No client
configuration or running deployment is changed by this server update.

### Required relationships for new typed pages

Agents receive the rules through MCP `initialize` and the descriptions of `create_page`,
`get_page`, `read_page_raw` and `relate_knowledge`. Page reads also include a bounded
`graph_context` containing readable typed edges, the applicable requirement, whether it is
enforced, and guidance for retrieving related evidence. Reading never creates relationships.
Instructions guide clients; validation is enforced by the server through REST and MCP.

New pages declaring `type: Decision` require at least one outgoing `belongs_to` edge to an
existing `Project`. New pages declaring `type: Incident` require at least one outgoing
`affects` edge to an existing `Service`. These four type names are matched without case
sensitivity for graph validation. Other types and pages without a type remain unrestricted.
Subpage nesting, tags and wikilinks do not satisfy these requirements.

Create the target first, then use `create_page` with a `relations` array:

```json
{
  "title": "Use PostgreSQL",
  "content": "---\ntype: Decision\n---\nWe selected PostgreSQL for this project.",
  "idempotency_key": "decision:postgresql:project-x",
  "relations": [
    {"kind": "belongs_to", "target": "project-x", "evidence": "Architecture review"}
  ]
}
```

Each relation has `kind`, an existing target slug or alias in the same workspace, and optional
`evidence`. The REST equivalent is `POST /api/pages` with the same JSON. Page creation, relations,
metadata, revision and event queue commit together or roll back together. Relations participate in
idempotency matching; their order does not matter. An explicit `relate` token grant and read access
to each target are required in addition to creation permission.

A missing mandatory relationship produces an actionable `RELATION_REQUIRED` MCP error. REST writes
return a client error with the explanation. No incomplete new typed page is left behind. For an
existing untyped page, call `relate_knowledge` before promoting it with `set_knowledge_metadata`
or a Markdown edit. Existing typed pages from before this feature remain editable without a forced
migration; their reads show `enforced: false`. Changing a legacy page to a different constrained type
activates the contract. Merely reading a legacy page never modifies it.

For enforced pages, removing the last qualifying relation, trashing its last qualifying target,
or changing that target's type is rejected. Add a replacement relation before removing the old one.
Restoring a trashed enforced page checks its requirements again. Ordinary page creation retains its
existing response shape; read the result with `get_page` or `get_knowledge_object` to inspect the graph.

The server cannot force a client to follow instructions, declare a type or consult evidence. It can
require valid relationships for the declared constrained types and make the next retrieval step clear.

## Reminders

Reminders are workspace records with a title, Markdown notes, a responsible member and a schedule.
They can link to multiple documents in that workspace by stable page ID. They do not create pages
in the wiki tree or add graph nodes. Renaming a linked document preserves the relationship; a trashed
document is shown as unavailable. Permanent document deletion removes its current link, retaining
the reminder and its recorded revisions.

| Tool | Purpose |
| --- | --- |
| `create_reminder` | Create in `workspace` with `title`, optional `notes`, exactly one of `due_date` or `due_at`, `timezone`, optional `assignee_id`, `page_slugs` and `idempotency_key` |
| `list_reminders` | Query authorized workspaces with exact status/date filters; no search text required |
| `update_reminder` | Pass `workspace`, `id`, `expected_revision` and changed fields; supports `pending`, `completed`, `cancelled`, reassignment and rescheduling |
| `get_reminder_history` | Read recorded revisions with previous schedules, status and actor; accepts `workspace`, `id`, `limit`, `offset` |

For example, after identifying the relevant backup document:

```json
{
  "workspace": "personal",
  "title": "Review backup recovery",
  "notes": "Follow the recovery steps and record the result.",
  "due_at": "2026-12-01T09:00:00",
  "timezone": "America/Bogota",
  "page_slugs": ["backup-runbook"],
  "idempotency_key": "backup-review:2026-12-01"
}
```

Dates use `due_date: "2026-12-01"` for an all-day reminder, or `due_at` for an instant. A local time
without an offset is interpreted in the supplied IANA timezone. Ambiguous or nonexistent DST clock
times are rejected; provide an explicit offset to disambiguate. The default timezone is
`America/Bogota`; clients should supply the user's intended zone. UTC instants are stored together
with that zone. A date-only reminder is overdue only on the following local day. A timed reminder
is overdue after its instant. Pending items are grouped into disjoint `overdue`, `today`, `upcoming`
buckets, computed at query time; no process needs to run at midnight.

`list_reminders` defaults to `status: pending`, `scope: mine` (assigned to the authenticated user)
and all authorized workspaces. Select one workspace, or use `workspace: all`; `scope: workspace`
includes other responsible members and unassigned records. Use `period: overdue|today|upcoming|all`,
`page_slug` with one workspace for document-related pending actions, and `limit`/`offset` for paging.
Results include `total`, `next_offset`, workspace, document links and revision. Do not use semantic
retrieval to answer whether the user has pending reminders.

Read access is workspace-wide. Creation requires `read` + `create`; updates require `read` + `update`.
These checks apply to REST and MCP and never bypass membership. Responsibility defaults to the
calling user, and can be assigned only to a member of the workspace. Agents using a separate account
must explicitly assign the human's user ID when appropriate. Page-restricted grants do not grant
workspace-wide reminder access.

The REST surface is `GET /api/reminders`, `POST /api/reminders?workspace=<slug>`,
`PUT /api/reminders/{id}?workspace=<slug>` and
`GET /api/reminders/{id}/history?workspace=<slug>`. Writes accept the same fields as MCP, excluding
`workspace`/`id` from the JSON body. Changing scheduling mode requires clearing the other field with
`null`. Revision mismatches return conflict; a successful creation retry returns its original response.
Content, document links, recorded revision and change event are saved atomically.

The UI lives at `/app/w/<workspace>/reminders`, with workspace/all-workspaces filters and a separate
responsible-person filter. A document shows its pending reminders and a create action that preselects
that document. Reminder notes support Markdown. Completing, cancelling, reopening and changing dates
do not erase recorded history.

Scheduled ntfy notifications are available when the responsible user enables them in Settings >
Preferences. `list_reminders` includes live `notification` delivery state. Recurrence and automatic
infrastructure actions are not implemented. Existing webhooks receive `reminder.created` and
`reminder.updated` change events independently of scheduled notifications.
See [notification setup](configuration.md#reminder-notifications-ntfy) for destination and timing.


## Connected knowledge

Coding agents author documents and their connections; humans can inspect and edit them in the
reading view; read-only consumers such as a Dot retrieve the same evidence with a restricted
PAT. Every typed edge stays inside one workspace. Searching several workspaces does not create
cross-workspace edges or grant access to a neighbour.

| Tool | Input and result |
| --- | --- |
| `get_relation_catalogue` | Optional `workspace`; supported directed kinds with EN/ES labels |
| `get_knowledge_subgraph` | `slug`, optional `workspace`, `depth` (default 1, maximum 3), `limit` (maximum 100), `kinds`; nodes with identity, revision, distance, path and steps, edges with origin/evidence/provenance, catalogue and truncation |
| `propose_knowledge_relation` | `slug`, `target`, `kind`, required `evidence`, optional `workspace`, `provenance`; an idempotent proposal |
| `list_knowledge_relation_proposals` | Optional `workspace`, `slug`, `status` (`pending` by default, or `accepted`, `rejected`, `all`), `offset`, `limit`; proposals and `next_offset` |
| `resolve_knowledge_relation_proposal` | `proposal_id`, `status` (`accepted` or `rejected`), optional `workspace`; atomically accepts or rejects a proposal |
| `update_knowledge_relation` | `slug`, `relation_id`, `target`, `kind`, `expected_revision` (the **relation** revision), optional `workspace`, `evidence`, `provenance`; corrected outgoing relation |
| `get_knowledge_relation_history` | `slug`, optional `workspace`, `offset`, `limit`; relationship-change history and `next_offset` |

The vocabulary also includes `depends_on`, `applies_to`, and `implements`. These are explicit
claims, not automatic consequences of mentioning another page or having similar embeddings.
`relate_knowledge` and `update_knowledge_relation` accept structured `provenance`: `page`
(defaults to the source page), `revision` (defaults to that page's current recorded revision),
optional `section` and external code/source `reference`. Omit provenance to preserve the legacy
contract without inventing evidence. New evidence can identify a repository, commit and file.
Its page and recorded revision must exist in the same workspace. Old relations retain their
available metadata. `supersedes` displays a successor warning without silently archiving a page.

`query_knowledge_context` additionally accepts `depth` (default 1, maximum 3). With `entity`, it
follows typed edges in both directions, retrieves relevant passages from the neighbourhood and
returns a graph with the paths explaining those passages. Without `entity`, existing retrieval
is unchanged. Its optional `response_budget` limits serialized JSON characters, including graph
metadata; `budget` keeps its existing passage-character meaning. Too-small total budgets return
an argument error. `truncated` explicitly reports omitted content. These are retrieval paths,
not newly inferred facts. The server remains independent of an LLM provider.

### Enriching existing documentation

Run this workflow when the maintainer requests an enrichment pass; do not run a perpetual
background inference job:

1. Choose one workspace and inventory pages, aliases, existing edges and proposals. Start with
   ten pages in slug order; subsequent batches continue in that order. Keep scopes separate.
2. Read the pages and their graph neighbourhoods. Follow section pagination. Distinguish an
   entity from an alias, a page hierarchy and a mere reference before proposing new edges.
3. Create explicitly supported connections with `relate_knowledge`, a short quotation or precise
   evidence explanation, and the source page/revision in `provenance`. Link to code with a
   repository and revision when available. Do not invent code references.
4. Put plausible but unverified connections through `propose_knowledge_relation`. A rejected
   proposal remains rejected on retry. Similarity alone is not evidence of a dependency.
5. Re-read a source if it changed during the pass. Use `expected_revision` for document updates
   and for corrections to existing relations. Do not overwrite human drafts or rewrite pages
   merely to make the graph denser. Creation retries do not replace existing edge evidence.
6. Report pages examined, edges created, proposals, missing evidence and conflicts, with links
   to the documents. Evaluate the first batch before extending the review to the rest.

Relationship mutations require `relate`; proposals, corrections and their acceptance never
bypass this permission. A Dot's read-only PAT cannot make any of these changes. MCP annotations
mark read-only and mutating tools, while enforcement remains on the server.

### Evaluate graph-assisted context

`uv run python -m evals.graph_context` creates and drops an isolated PostgreSQL database
using the same test-server configuration as the retrieval harness. It compares one- and
two-hop evidence coverage for project decisions, service procedures and decision ancestry.
The fixture is synthetic and uses lexical retrieval; it is not a measurement of your wiki
or an LLM-quality claim. It stays outside the pytest build gate.
