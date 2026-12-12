export function filterGraph(data, origin = 'all', focus = '') {
  if (!data) return null
  let edges = data.edges.filter((e) => origin === 'all' || (e.origin || 'wikilink') === origin)
  let nodes = data.nodes
  if (focus) {
    const keep = new Set([focus])
    for (const e of edges)
      if (e.source === focus || e.target === focus) {
        keep.add(e.source)
        keep.add(e.target)
      }
    nodes = nodes.filter((n) => keep.has(n.slug))
    edges = edges.filter((e) => e.source === focus || e.target === focus)
  }
  return { ...data, nodes, edges }
}
