---
description: A self-hosted, markdown-first knowledge base for humans and coding agents. Plain markdown in git, local search, a REST API and a native MCP server.
hide:
  - toc
---

<div class="dx-home" markdown>

<div class="dx-hero" markdown>

# doction

<p class="dx-meta"><span>Self-hosted</span> <span>Markdown-first</span> <span>REST + MCP</span></p>

<p class="dx-lead">A markdown-first knowledge base for humans and coding agents. Write plain
markdown in the browser, keep every change in git, and let your agents search, read and write
the same pages over a REST API or a native MCP server — on your own hardware.</p>

<div class="dx-actions" markdown>

[Get started](install.md){ .md-button .md-button--primary }
[REST API](api.md){ .md-button }
[MCP](mcp.md){ .md-button }

</div>

</div>

<aside class="dx-map" aria-label="Map of this page">
<svg viewBox="0 0 380 372" role="group" aria-label="The pages of this documentation and the links between them">
<path class="dx-edge" d="M314 186Q311 238 283 282"/>
<path class="dx-edge" d="M314 186Q286 142 283 90"/>
<path class="dx-edge" d="M97 90Q94 142 66 186"/>
<path class="dx-edge" d="M97 90Q215 162 283 282"/>
<path class="dx-edge" d="M97 90Q122 186 97 282"/>
<path class="dx-edge" d="M66 186Q146 239 190 324"/>
<path class="dx-edge" d="M66 186Q187 206 283 282"/>
<path class="dx-edge" d="M97 282Q190 258 283 282"/>
<path class="dx-edge" d="M190 324Q231 291 283 282"/>
<path class="dx-edge" d="M190 324Q138 315 97 282"/>
<path class="dx-edge" d="M190 324Q113 219 97 90"/>
<path class="dx-edge" d="M190 186Q172 117 190 48"/>
<path class="dx-edge" d="M190 186Q224 126 283 90"/>
<path class="dx-edge" d="M190 186Q252 170 314 186"/>
<path class="dx-edge" d="M190 186Q249 222 283 282"/>
<path class="dx-edge" d="M190 186Q208 255 190 324"/>
<path class="dx-edge" d="M190 186Q156 246 97 282"/>
<path class="dx-edge" d="M190 186Q128 202 66 186"/>
<path class="dx-edge" d="M190 186Q131 150 97 90"/>
<a class="dx-node" data-tone="violet" href="docs/architecture/"><path class="dx-edge dx-edge--on" d="M190 186Q172 117 190 48"/><circle class="dx-hit" cx="190" cy="48" r="22"/><circle cx="190" cy="48" r="8"/><text x="190" y="71">Architecture</text></a>
<a class="dx-node" data-tone="amber" href="docs/operations/"><path class="dx-edge dx-edge--on" d="M190 186Q224 126 283 90"/><circle class="dx-hit" cx="283" cy="90" r="22"/><circle cx="283" cy="90" r="8"/><text x="283" y="113">Operations</text></a>
<a class="dx-node" data-tone="amber" href="docs/install/"><path class="dx-edge dx-edge--on" d="M190 186Q252 170 314 186"/><circle class="dx-hit" cx="314" cy="186" r="22"/><circle cx="314" cy="186" r="8"/><text x="314" y="209">Install</text></a>
<a class="dx-node" data-tone="blue" href="docs/mcp/"><path class="dx-edge dx-edge--on" d="M190 186Q249 222 283 282"/><circle class="dx-hit" cx="283" cy="282" r="22"/><circle cx="283" cy="282" r="8"/><text x="283" y="305">MCP</text></a>
<a class="dx-node" data-tone="blue" href="docs/api/"><path class="dx-edge dx-edge--on" d="M190 186Q208 255 190 324"/><circle class="dx-hit" cx="190" cy="324" r="22"/><circle cx="190" cy="324" r="8"/><text x="190" y="347">REST API</text></a>
<a class="dx-node" data-tone="violet" href="docs/search/"><path class="dx-edge dx-edge--on" d="M190 186Q156 246 97 282"/><circle class="dx-hit" cx="97" cy="282" r="22"/><circle cx="97" cy="282" r="8"/><text x="97" y="305">Search</text></a>
<a class="dx-node" data-tone="violet" href="docs/links-and-graph/"><path class="dx-edge dx-edge--on" d="M190 186Q128 202 66 186"/><circle class="dx-hit" cx="66" cy="186" r="22"/><circle cx="66" cy="186" r="8"/><text x="66" y="209">Links and graph</text></a>
<a class="dx-node" data-tone="violet" href="docs/writing-pages/"><path class="dx-edge dx-edge--on" d="M190 186Q131 150 97 90"/><circle class="dx-hit" cx="97" cy="90" r="22"/><circle cx="97" cy="90" r="8"/><text x="97" y="113">Writing pages</text></a>
<g class="dx-node dx-node--self"><circle cx="190" cy="186" r="15"/><text x="190" y="218">doction</text></g>
</svg>
<div class="dx-map-note">
<p>Every page in doction is read beside a map like this one: what it links to, coloured by what
each page is.</p>
<ul>
<li data-tone="blue">Service</li>
<li data-tone="amber">Runbook</li>
<li data-tone="violet">Concept</li>
</ul>
</div>
</aside>

<div class="dx-body" markdown>

## Why doction

Engineering knowledge ends up split between a wiki people read and whatever an agent was told
in its last prompt. doction keeps one copy: pages are plain markdown in a git repository, search
runs locally, and an agent reaches the same pages a person does through a standard interface.

It is boring on purpose. doction does **retrieval** — the language model lives in your agent,
not here. There is no LLM, no API key and no SaaS inside it.

## What it does

<div class="dx-rows" markdown>

-   **[Markdown in git](writing-pages.md)**

    Pages, workspaces, `#tags` and a metadata block, rendered in the browser from the markdown
    as stored. Every save is a commit: browse diffs, restore any version.

-   **[Links and a graph](links-and-graph.md)**

    `[[wikilinks]]` become edges: backlinks, broken links and orphans called out, and a drawn
    graph of the whole workspace.

-   **[Local search](search.md)**

    PostgreSQL full-text search with accent folding, plus opt-in semantic search from a model
    baked into the image. No API keys.

-   **[REST API](api.md) and [MCP](mcp.md)**

    The server is JSON only. Browsers, scripts and agents use the same pages and auth, and
    `/api/mcp` offers 54 tools, from search to writing one section of a page.

-   **[Provenance and trust](mcp.md#trust)**

    Search and page reads tell an agent who wrote a text, whether someone checked it and
    if it is still current. Editing the text voids the check.

-   **[Open format](api.md#open-knowledge-format)**

    Export a workspace to the Open Knowledge Format or import one. A page nobody edits comes back
    byte for byte.

-   **[Reminders](mcp.md#reminders)**

    Dated actions per workspace or across the ones you can access, linked to the pages they are
    about. Agents query what is pending through MCP.

-   **[Local ML, no LLM](architecture.md#local-ml-without-an-llm)**

    Link and tag suggestions, near-duplicate detection, summaries and workspace insights,
    computed with numpy.

-   **[Self-hosted](install.md)**

    An app container and a Postgres container, amd64 and arm64, with no request leaving your
    network at runtime. Shared workspaces, signed webhooks, opt-in OCR.

</div>

## How it fits together

<div class="dx-figure">
<svg viewBox="0 0 600 236" role="img" aria-label="A browser, a coding agent and a script reach doction over /app, /api/mcp and /api; doction keeps pages in git, Postgres and embeddings.">
<path class="dx-edge" d="M90 35C90 80 300 60 300 101M300 35V101M510 35C510 80 300 60 300 101M300 135C300 176 90 156 90 201M300 135V201M300 135C300 176 510 156 510 201"/>
<rect class="dx-box" x="10" y="1" width="160" height="34" rx="9"/><text x="90" y="22.5">Browser</text>
<rect class="dx-box" x="220" y="1" width="160" height="34" rx="9"/><text x="300" y="22.5">Coding agent</text>
<rect class="dx-box" x="430" y="1" width="160" height="34" rx="9"/><text x="510" y="22.5">Script</text>
<rect class="dx-box dx-box--self" x="220" y="101" width="160" height="34" rx="9"/><text class="dx-box-self" x="300" y="122.5">doction</text>
<rect class="dx-box" x="10" y="201" width="160" height="34" rx="9"/><text x="90" y="222.5">git</text>
<rect class="dx-box" x="220" y="201" width="160" height="34" rx="9"/><text x="300" y="222.5">Postgres</text>
<rect class="dx-box" x="430" y="201" width="160" height="34" rx="9"/><text x="510" y="222.5">Embeddings</text>
<text class="dx-route" x="124" y="66">/app</text><text class="dx-route" x="300" y="66">/api/mcp</text><text class="dx-route" x="476" y="66">/api</text>
</svg>
</div>

Why the odd-looking decisions are what they are is in [Architecture](architecture.md).

## Get started

Two containers, one `.env`, and a first user: [install doction](install.md), then review the
[configuration](configuration.md). Connect a coding agent with a personal access token:

```bash
claude mcp add --transport http doction $DOCTION/api/mcp \
  --header "Authorization: Bearer doction_..."
```

</div>

</div>
