import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from 'd3-force'

// Where the graph's nodes go, nothing about how they look. Separate from Graph.jsx so
// graphLayout.test.js can measure overlaps without a browser.

export const NODE_R = 5
const MAX_R = 14
export const LABEL_AT = 40 // above this, only nodes with links are labelled

// Label geometry, shared by the collider and the renderer. Centred under the node, so each
// node is a symmetric box, the only shape forceCollide can model.
const LABEL_PX = 6.6 // mean advance of the UI face at --text-sm (12px)
export const LABEL_BASELINE = 13 // from the node's centre down to the label's baseline
const LABEL_MAX = 24 // characters; a title longer than this is elided

// "Parent / Child" titles share their prefix, which is exactly what elision would keep and
// what tells the nodes apart least: the label is the last segment.
export function labelOf(title) {
  const text = (title || '').split(' / ').pop()
  return text.length > LABEL_MAX ? text.slice(0, LABEL_MAX - 1) + '…' : text
}

export function halfLabel(node) {
  return (labelOf(node.title).length * LABEL_PX) / 2
}

// A page's weight in the graph is how many pages point at it. Here rather than in the view
// because the collider sizes itself with this and the renderer draws the same circle.
export function radius(node) {
  return Math.min(MAX_R, NODE_R + Math.sqrt(node.incoming || 0) * 2.5)
}

// The pan and zoom that put every node, with its label, inside a canvas of w x h. The
// layout is not bounded by the canvas, so without this the edges of the graph are cut off.
// screen = centre + k * (world + pan), so centring the box means panning by minus its centre.
export function fitView(nodes, w, h, pad = 24) {
  const placed = nodes.filter((n) => Number.isFinite(n.x) && Number.isFinite(n.y))
  if (placed.length === 0 || !w || !h) return { x: 0, y: 0, k: 1 }
  let x0 = Infinity
  let x1 = -Infinity
  let y0 = Infinity
  let y1 = -Infinity
  for (const n of placed) {
    const half = Math.max(radius(n), halfLabel(n))
    x0 = Math.min(x0, n.x - half)
    x1 = Math.max(x1, n.x + half)
    y0 = Math.min(y0, n.y - radius(n))
    y1 = Math.max(y1, n.y + LABEL_BASELINE + 4)
  }
  const k = Math.min(
    2.5,
    Math.max(0.25, Math.min((w - 2 * pad) / (x1 - x0), (h - 2 * pad) / (y1 - y0))),
  )
  return { x: -(x0 + x1) / 2, y: -(y0 + y1) / 2, k }
}

// Every distance below is in label widths rather than in pixels chosen by eye. A node is as
// wide as its name, so a workspace of long titles needs more room than one of short ones,
// and the simulation is the only place that knows which it has.
export function buildSimulation(nodes, links) {
  return (
    forceSimulation(nodes)
      .force(
        'link',
        forceLink(links)
          .id((d) => d.slug)
          // Far enough apart that neither end's label reaches the other's node, plus a gap.
          // At a flat 70 a link was shorter than the two labels hanging off it.
          .distance((d) => 40 + halfLabel(d.source) + halfLabel(d.target))
          .strength(0.25),
      )
      // distanceMax is what lets the repulsion be this strong: without it every node pushes
      // every other one, so the strength had to stay low enough not to tear a 300-node
      // workspace apart and was then far too low to separate fifteen.
      .force('charge', forceManyBody().strength(-520).distanceMax(520))
      // The collider works on the whole label box, not the circle, which is what stops two
      // names overlapping while their nodes sit politely apart.
      .force('collide', forceCollide((d) => Math.max(radius(d), halfLabel(d)) + 8).strength(0.85))
      // forceX/forceY, not forceCenter, which holds no node, so orphans drifted off the canvas.
      // Y pulls harder than X: the canvas is wide and labels are horizontal.
      .force('x', forceX(0).strength(0.04))
      .force('y', forceY(0).strength(0.08))
      .stop()
  )
}
