# Visual system

**Status: implemented in the application and on the documentation site** (`docs/assets/doction.css`).

---

## 1. Philosophy and identity

doction is a knowledge base an engineer writes in and an agent reads through an API. The
interface is **a sheet you read beside the map of what it connects to**, not a dashboard.

The identity rests on **three voices**, so a reader always knows what kind of thing they see:

| Voice | Face | What it sets |
|---|---|---|
| Written | Source Serif 4 | the document: titles and prose a person wrote |
| Interface | Manrope | navigation, controls, messages, every non-document screen |
| Machine | JetBrains Mono | code, slugs, hashes, timestamps, tags, counts |

The one memorable element is **the page's map**: every page is read beside a live drawing of
its own connections, coloured by what each page is.

Principles:

1. The document is the protagonist. Nothing around it has more contrast than it does.
2. Hierarchy comes from type and space first, a line second, a surface third, a shadow last.
3. Colour is information: a page's type, something clickable, or a state.
4. Density follows the task: airy to read, compact to navigate and manage.
5. A redesign adds or removes no functionality.

## 2. Direction and rationale

**Sheets on mist, with the map in view.** Editorial minimalism remains the base (scores below).
A first version stopped there and was rejected: correct, but pale, and it hid the connections
that make a wiki a second brain. This one adds three opaque layers (mist, sheet, map) and a
colour per page type. No translucency and no neumorphic relief. Scored 1 (poor) to 5:

| Criterion | A Editorial | B Glass | C Soft/Neumorphic | D Hybrid |
|---|---|---|---|---|
| Legibility | 5 | 2 | 2 | 4 |
| Information density | 4 | 3 | 2 | 3 |
| Accessibility | 5 | 2 | 1 | 3 |
| Coherence | 5 | 3 | 3 | 3 |
| Rendering cost | 5 | 2 | 4 | 3 |
| Fit for a knowledge base | 5 | 2 | 2 | 4 |
| Maintainability | 5 | 2 | 2 | 3 |

- **B** makes contrast depend on whatever scrolls behind a panel, so it cannot be measured.
- **C** separates controls by soft shadows that fail 3:1 and vanish in forced-colours mode.
- **D** needs a rule for when a surface is translucent; no screen here needs one.

Floating layers (menu, popover, dialog, palette) keep one soft shadow. That is elevation, not
a second style.

What the previous system kept or lost, and why:

| Decision | Verdict | Reason |
|---|---|---|
| Six workspace hues, derived from slug | reduce to the switcher's swatch | the palette now encodes page type; two hue systems would compete |
| `oklch()` tokens, contrast measured on the worst ground | keep | it is the method |
| Self-hosted fonts, no external request | keep | LAN/VPN deployment |
| Mono only for machine values | keep | now one of the three voices |
| Flat canvas, no pure white | keep | |
| Dark sheet with 16px grid | drop | the highest-contrast thing on screen was the navigation |
| Document card with registration marks | drop | a box around the only content adds nothing |
| Hard yellow offset shadow, lift and press | drop | loud on every screen; fought the accent |
| H2 counter `01 02 03` | drop | invents a sequence the content does not have |
| Uppercase tracked labels | drop | mixed with sentence case across screens |
| Diazo yellow as "you are here" | drop from the UI | below 3:1 on light ground; stays in the brand icon |
| 16px sans body | replace with 18px serif | long-form reading |

## 3. Colour and semantic tokens

All colour is `oklch()`; no literal colour outside the token blocks. `--ws-h` / `--ws-c` come
from `workspaceTone.js` and feed only `--swatch`.

```css
:root {
  /* The workspace's hue, set on <html> by workspaceTone.js: only the switcher's swatch uses it. */
  --ws-h: 258;
  --ws-c: 0.085;
  --swatch: oklch(0.55 calc(var(--ws-c) + 0.06) var(--ws-h));

  /* Mist behind, sheets on top. */
  --background:     oklch(0.922 0.014 252);
  --surface:        oklch(0.996 0.001 250);
  --surface-muted:  oklch(0.965 0.007 250);
  --surface-inset:  oklch(0.950 0.010 252);

  --nav-bg:     var(--background);
  --nav-hover:  oklch(0.950 0.010 252);
  --nav-active: var(--surface);

  --ink:        oklch(0.242 0.030 259);
  --ink-strong: var(--ink);
  --ink-muted:  oklch(0.440 0.035 258);
  --ink-subtle: oklch(0.464 0.035 258);
  --ink-on-accent:   oklch(0.996 0.001 250);
  /* Ink on the avatar's identity colour, which does not follow the theme. */
  --ink-on-identity: oklch(0.985 0.002 265);

  --border-subtle:  oklch(0.888 0.017 254);
  --border-default: oklch(0.590 0.030 256);

  --accent:       oklch(0.467 0.201 268);
  --accent-hover: oklch(0.400 0.180 268);
  --accent-soft:  oklch(0.935 0.030 268);
  --accent-ring:  var(--accent);

  /* What a page is (documentType.js). Always beside a name or a label. */
  --type-blue:   oklch(0.467 0.201 268);
  --type-teal:   oklch(0.503 0.087 182);
  --type-amber:  oklch(0.525 0.120 58);
  --type-violet: oklch(0.497 0.175 305);
  --type-red:    oklch(0.519 0.165 14);
  --type-none:   oklch(0.560 0.030 256);

  --danger:      oklch(0.500 0.180 20);
  --danger-soft: oklch(0.930 0.035 20);
  --ok-soft:     oklch(0.960 0.030 160);
  --warning:     oklch(0.525 0.120 58);
  --mark:        oklch(0.920 0.110 95);   /* search-match highlight */
  --callout-bg:  oklch(0.965 0.007 250);

  --code-bg:     oklch(0.258 0.046 264);
  --code-text:   oklch(0.930 0.025 264);
  --code-muted:  oklch(0.760 0.035 260);
  --code-string: oklch(0.850 0.090 182);
  --code-number: oklch(0.830 0.100 70);

  --scrim: oklch(0.20 0.012 265 / 0.45);
}

[data-theme="dark"] {
  --background:     oklch(0.199 0.027 261);
  --surface:        oklch(0.255 0.032 260);
  --surface-muted:  oklch(0.296 0.037 260);
  --surface-inset:  oklch(0.317 0.043 262);

  --nav-hover:  oklch(0.255 0.032 260);
  --nav-active: oklch(0.317 0.043 262);

  --ink:        oklch(0.945 0.013 260);
  --ink-muted:  oklch(0.790 0.028 258);
  --ink-subtle: oklch(0.753 0.031 258);
  --ink-on-accent: oklch(0.220 0.035 264);

  --border-subtle:  oklch(0.350 0.039 261);
  --border-default: oklch(0.610 0.040 260);

  --accent:       oklch(0.777 0.113 272);
  --accent-hover: oklch(0.840 0.080 272);
  --accent-soft:  oklch(0.340 0.070 270);

  --type-blue:   oklch(0.777 0.113 272);
  --type-teal:   oklch(0.794 0.095 182);
  --type-amber:  oklch(0.806 0.118 70);
  --type-violet: oklch(0.788 0.119 308);
  --type-red:    oklch(0.794 0.121 11);
  --type-none:   oklch(0.680 0.030 258);

  --danger:      oklch(0.794 0.121 11);
  --danger-soft: oklch(0.330 0.070 11);
  --ok-soft:     oklch(0.340 0.050 170);
  --warning:     oklch(0.806 0.118 70);
  --mark:        oklch(0.450 0.080 95);
  --callout-bg:  oklch(0.296 0.037 260);

  --code-bg:     oklch(0.191 0.027 261);

  --scrim: oklch(0.10 0.008 265 / 0.62);
}
```

`frontend/src/contraste.test.js` reads these values from the stylesheet and fails below 4.5:1
for text, 3:1 for control borders and untyped dots, or outside sRGB. It is the source for
ratios; none are copied here.

**Page types.** Eleven types share five colours, mapped in `documentType.js`. The colour always
sits beside a name or the type's label.

| Tone | Types |
|---|---|
| blue | Service |
| teal | Project, Person, Conversation |
| amber | Runbook, Task |
| violet | Decision, Concept, Research |
| red | Incident, Event |
| none | no type, or a page beyond the graph's 300-node limit |

## 4. Typography

Source Serif 4 (OFL), vendored woff2, latin and latin-ext: 400, 400 italic, 600.
Manrope 400/500/600 and JetBrains Mono 400/500 unchanged.

```css
--font-read: 'Source Serif 4', Charter, 'Iowan Old Style', Georgia, serif;
--font-ui:   'Manrope', system-ui, -apple-system, sans-serif;
--font-mono: 'JetBrains Mono', ui-monospace, Menlo, monospace;
```

| Role | Face | Size / line | Weight | Tracking |
|---|---|---|---|---|
| Document title | read | 36 / 1.15 (28 under 820px) | 600 | −0.015em |
| Prose H1 | read | 30 / 1.2 | 600 | −0.01em |
| Prose H2 | read | 24 / 1.3 | 600 | −0.005em |
| Prose H3 | read | 19 / 1.4 | 600 | 0 |
| Prose body | read | 18 / 1.65 (17 under 820px) | 400 | 0 |
| Screen title (Tags, Health, Settings…) | ui | 24 / 1.25 | 600 | −0.02em |
| Section heading | ui | 16 / 1.4 | 600 | 0 |
| Interface | ui | 14 / 1.45 | 400, 500 on controls | 0 |
| Navigation | ui | 13 / 1.35 | 400, 600 active | 0 |
| Label, group heading, table header | ui | 12 / 1.4 | 600 | 0 |
| Machine values | mono | 12 / 1.45 | 400 | 0 |

Scale tokens: `--text-sm` 12, `-nav` 13, `-base` 14, `-md` 16, `-read` 18, `-lg` 19,
`-xl` 24, `-2xl` 30, `-3xl` 36. `--text-4xl` 52 is for the docs landing only.

Rules: sentence case everywhere (no `text-transform: uppercase`); 11px is the floor;
`button, input, select, textarea { font: inherit; }` globally; inline code is `0.85em` mono;
tables inside prose use `--font-ui` at 14px with tabular figures.

## 5. Spacing

4px base: `--space-0` 2, `1` 4, `2` 8, `3` 12, `4` 16, `5` 20, `6` 24, `8` 32, `10` 40,
`12` 48, `16` 64, `20` 80, `24` 96 (only those in use are declared). `--space-7/9/14` are retired (to 8, 10, 12).

Prose: 1.1em between blocks; 48 above H2, 32 above H3, 12 below any heading.
Management screens: 24 between sections, 8 from heading to content, rows 40 high.

## 6. Layout and grid

```css
--sidebar-width: 256px;
--map-width:     380px;
--gap:            10px;    /* mist between sheets */
--measure:        42rem;   /* the document column */
--wide:           52rem;   /* history, placeholders */
--screen-width:   56rem;   /* management screens */
--topbar-height:  48px;
```

```text
Reading, ≥1200px
┌─────────┬───────────────────────────┬───────────────┐
│ sidebar │ breadcrumbs       actions │  map          │
│ on mist │ ● Service                 │               │
│  256    │ Title                     ├───────────────┤
│         │ slug  updated  by         │ On this page  │
│         │ prose, 42rem, centred     │ Referenced by │
│         │                           │ Related       │
└─────────┴───────────────────────────┴───────────────┘
```

- The document is centred in its sheet; management screens are left aligned.
- The map panel is fixed and scrolls on its own; the document scrolls with the page.
- The desktop top bar appears only when it has a title or the sidebar toggle to show.
- The graph uses the full width.

## 7. Surfaces, borders, shadows

| Level | Use | Background | Border | Shadow |
|---|---|---|---|---|
| 0 mist | page, sidebar | `--background` | none | none |
| 1 sheet | main content, map panel | `--surface` | none | `--shadow-sheet` (none in dark) |
| 2 well | maps, code, editor source, callouts | `--surface-muted`, `--surface-inset`, `--code-bg` | none or 1px subtle | none |
| 3 floating | menu, popover, autocomplete, toast | `--surface` | 1px `--border-subtle` | `--shadow-float` |
| 4 modal | dialog, palette, drawer | `--surface` | 1px `--border-subtle` | `--shadow-modal` |

No other shadows, gradients or textures. In the dark theme tone alone separates the levels.

## 8. Radius

`--radius-sm` 6 (inline code, tags, menu items), `--radius-md` 9 (controls, inputs, code
blocks, rows), `--radius-lg` 12 (panels, menus, dialogs), `--radius-sheet` 16 (the two sheets
only), `--radius-pill` 999 (avatars and dots). A child's radius is never larger than its
parent's. Sheets lose radius and margin under 820px.

## 9. Iconography

lucide only. 16px in controls and rows, 18px in icon buttons, stroke 1.75. The brand glyph
(`terminal`) keeps stroke 2.5. An icon without a visible label needs `aria-label` and a
`title`. No icon tiles, no emoji as icons.

## 10. Navigation and sidebar

Top to bottom:

1. Brand and collapse button.
2. Workspace switcher, led by a 10px swatch at full workspace chroma
   (`oklch(0.55 calc(var(--ws-c) + 0.06) var(--ws-h))`, clipped to sRGB), so identity does not
   depend on the faint tint.
3. Search field with its `/` shortcut (`⌘K` opens the palette).
4. Workspace views as a single list: Reminders, Graph, Tags, Health.
5. "Pages" group heading with a "New page" button on its right; then the tree (scrolls).
6. Footer, one row: account menu, language, theme.

Rows are 32px (44px on coarse pointers), indent 16px per level. Current page or view:
`--nav-active` fill, 2px `--accent` rule, weight 600, `aria-current="page"`. Row menus (⋯)
show on hover and focus-within, always on coarse pointers. Long titles truncate with `title`.

## 11. Buttons, inputs, menus, dialogs

| Variant | Style | Use |
|---|---|---|
| primary | `--accent` fill, `--ink-on-accent` | one per view: the next step |
| secondary | `--surface`, 1px `--border-default` | other actions |
| quiet | no border, `--ink-muted`, hover `--surface-muted` | toolbars, row actions, icon buttons |
| danger | `--danger` text and border; filled only in the confirm dialog | destructive |

Height 32 (small 28, coarse hit area 44). No offset shadow, no translate.
Inputs: height 36, `--border-default`, radius 6, label above in sentence case, error text in
`--danger` below. Focus everywhere: `outline: 2px solid var(--accent-ring);
outline-offset: 2px`. Prose links use an underline offset change plus the same outline.
Selects and file inputs are styled to the same box; they stay native elements.
Menus: 4px padding, 32px items, danger item last after a divider, arrow keys and Esc.
Dialogs: max 440px, title states the action ("Delete page"), buttons repeat the verb, focus
is trapped and returns to the opener; a destructive dialog opens with focus on Cancel.
In flight, a button names the action ("Saving…") without changing width. A toast lasts 4s, or
10s when it carries an action such as Undo.

## 12. Cards, panels, floating elements

A card is allowed only when its content is a separate object with its own actions. Lists are
ruled rows, not cards. Cards never nest. The reading view has no card: the sheet is the page itself.
Command palette: 560px, input in `--font-ui` 16px, results with title, path or snippet in
mono/muted, active row `--accent-soft`, footer with key hints.

## 13. Reading and editing

**Reading.** Breadcrumbs with Edit (primary), New subpage, History and ⋯ on the same line; the
page's type; title; slug, updated and editor in one line; prose. A first H1 equal to the page
title is not rendered, because the header already says it; the stored markdown is untouched.
Links are accent and underlined; a missing wikilink is `--ink-muted` with a dashed underline.
Code blocks: `--code-bg`, 13px mono, horizontal scroll. Callout: `--callout-bg`, 3px left rule
in `--warning`. Tables: row rules only. Subpages, connections and reminders close the document.
The map panel holds the map, the contents, "Referenced by" and "Related".

**Signing in.** The same composition as inside: the form directly on the mist, no card, and a
sheet with a fixed drawing of the page types in their colours. The serif line is the `h1`.
Under 820px the drawing is a band above the form, without labels.

**The documentation site.** Same mist, sheet and voices. Its landing is read like any page: the
document beside a map of the pages it links to, here with real links. Features are ruled rows.

**Editing.** A sticky bar holds the title input, Import, Cancel, Save (primary). Below it,
source (`--surface-inset`, mono 14/1.6) and preview (the reading styles) side by side from
960px; one pane with a Preview toggle below that. The bar wraps; nothing overflows at 320px.
Metadata and connections stay in their disclosure.

## 14. Knowledge graph

Two views of the same data (`GET /api/graph`), same colours.

**The page's map** (`LocalMap.jsx`, geometry in `localMap.js`).

- The page in the centre, up to eight neighbours around it, their own neighbours as small
  unlabelled dots. Fixed positions: nothing moves while reading.
- Hover or focus: that node's edges turn accent, the rest step back. A click opens the page; a
  missing one opens the editor with its title.
- "Graph" opens the whole workspace, with "+n" when neighbours were left out.
- If the graph fails or is trimmed, the page's backlinks still draw.

**The workspace graph** (`Graph.jsx`).

- Canvas `--surface-muted`, min height 360. Node: flat disc in its type's colour, radius by
  incoming links. Hover: ink ring; unrelated nodes and edges at 20% opacity.
- Orphan: hollow. Broken: dashed `--danger` stroke and label. Both differ by shape.
- Labels: ui 12, `--ink-muted`, 3px halo of the canvas colour.
- Fits the viewport on first load. The text list alternative stays.

## 15. Motion

`--ease-standard: cubic-bezier(0.2, 0, 0, 1)`; 120ms colour and opacity, 180ms menus and
dialogs, 240ms sidebar drawer. A menu grows from the corner of its trigger. Motion only answers an action or shows a change. Removed:
content rise on navigation, result stagger, sign-in entrance, cursor blink, button lift.
`prefers-reduced-motion: reduce` makes everything instant.

## 16. Responsive

| Width | Behaviour |
|---|---|
| ≥1200 | sidebar, document, map panel |
| 821–1199 | sidebar, document; the map panel closes the document, without contents |
| ≤820 | sidebar is a drawer behind a 48px top bar; 20px gutters |
| ≤540 | filters and forms in one column; action rows wrap |

No horizontal page scroll at 320px; wide content scrolls inside its own box. Coarse pointers:
44px targets, 16px fields. Safe-area insets honoured.

## 17. Accessibility

WCAG 2.2 AA. Ratios of §3 measured on every token change. Everything reachable by keyboard
with a visible outline; skip link to content; landmarks `nav`, `main`, `aside`; one `h1` per
screen. State never by colour alone. `forced-colors: active` keeps borders and outlines.
Usable at 200% zoom. Icon buttons have names; toasts use `aria-live="polite"`.

## 18. Themes

Light and dark, selected by `[data-theme="dark"]` on `<html>` (not a class). Same tokens,
same hierarchy. The canvas is never pure white or pure black. Code blocks are dark in both.
Address bar and manifest follow `--background`: update `index.html` and
`manifest.webmanifest` (`#dfe6ee` / `#0f1622`). The favicon and app icons stay prussian `#14325d` with `#f4d660`.

## 19. Component principles

1. One definition per job: row, field, button, menu, dialog, empty state, section heading.
2. A screen needing something else adds a modifier, not a new family.
3. A shared class has at least two callers; a token has at least one.
4. Every component defines default, hover, focus, active, disabled, loading, empty, error —
   whichever it can reach.
5. No new runtime dependency for styling. Plain CSS in `app/static/style.css`.
6. Copy: sentence case, verbs on buttons, the same verb in button, dialog and toast. Empty
   states say what to do next.

## 20. Antipatterns

Glass or backdrop blur; neumorphic shadows; gradients and glows; textures and grids; offset
"neo-brutalist" shadows; nested cards; uppercase tracked labels;
decorative numbering; mono for sentences; `!important` outside print and reduced motion;
literal colours or sizes in rules; hover-only actions on touch; more than one primary button
per view; neon graphs; invented metrics or panels; "AI"/"MCP" decoration; imitating Notion,
GitBook, Obsidian or Linear.
