# Backlog

Findings from the MCP audit that are still open.

## Protocol

- **2026-07-28 is not supported.** It drops `initialize` for `server/discover` and per-request
  metadata. Clients that know both eras fall back to `initialize`; one that only speaks the new
  version cannot connect.
- **No tool declares `outputSchema`.** Errors use `structuredContent` with their own shape, and
  the TypeScript SDK checks that against the declared schema even on errors, so the error shape
  has to be settled first.
- **Tools that return a list answer only as text**, without `structuredContent`.
- **The 401 has no `WWW-Authenticate` header.**

## Tools

- **Most parameters have no description** (150 of 202).
- **A former slug is not accepted everywhere.** `delete_page`, `move_page` (also as
  `parent_slug`), `rename_page`, `list_children`, `get_linked_knowledge`, `related_pages` and
  `suggest_tags` answer `NOT_FOUND`; so do their REST endpoints.
- **`create_page` ignores a `parent_slug` it cannot find**, a former slug included, and leaves the
  page at the top level without a warning.
- **An edit through a slug that is being renamed can answer `NOT_FOUND`.** Nothing is saved, and
  repeating the call works.
- **`propose_knowledge_relation` keeps the first evidence** when the proposal already exists. The
  answer shows the stored one, but not that the new one was ignored. Accepting a proposal whose
  relation already exists also drops the proposal's evidence.
- **`extract` compares the type with case**, unlike the other tools.
- **`depth` over the maximum** is capped in `get_linked_knowledge` and refused in
  `get_knowledge_subgraph`.
- **No rate limit on tool calls.**

## History

- **Pages renamed during an edit before this was fixed** may still have the old `.md` in the Git
  backup and a history that starts at the rename. They are not repaired.
- **Purged pages and deleted workspaces stay in the Git backup.** Their text is no longer reachable
  through a page that reuses the name, but it is still in the repository on disk.
- **`list_recent_changes` can miss a save** that commits after its own second was read past.

## To evaluate

Three more `warnings` when saving a page: `missing_typed_relation`, `parent_does_not_link` and
`undeclared_type`.
