// The page's own map: itself in the centre, its neighbours around it, and one more step out as
// unlabelled dots. Fixed geometry, so it never moves while you read and labels cannot collide.

export const MAP_W = 380
export const MAP_H = 340
const CENTRO = { x: MAP_W / 2, y: MAP_H / 2 - 8 }
const MAX_VECINOS = 8
const MAX_LEJANOS = 3

export function localMap(graph, slug, title, backlinks = []) {
  const nodos = new Map((graph?.nodes || []).map((n) => [n.slug, n]))
  const vecinos = new Map()
  const agregar = (otro, broken = false) => {
    if (otro !== slug && !vecinos.has(otro)) vecinos.set(otro, broken)
  }
  for (const e of graph?.edges || []) {
    if (e.source === slug) agregar(e.target, e.broken)
    else if (e.target === slug && !e.broken) agregar(e.source)
  }
  // A large workspace's graph arrives trimmed; the page's own backlinks never do.
  const titulos = new Map(backlinks.map((b) => [b.slug, b.title]))
  for (const b of backlinks) agregar(b.slug)

  const visibles = [...vecinos].slice(0, MAX_VECINOS)
  const cerca = new Set([slug, ...vecinos.keys()])
  const puestos = visibles.map(([s, broken], i) => {
    const angulo = -Math.PI / 2 + 0.35 + (i * 2 * Math.PI) / visibles.length
    const x = CENTRO.x + Math.cos(angulo) * 122
    const y = CENTRO.y + Math.sin(angulo) * 112
    const lejanos = new Set()
    for (const e of broken ? [] : graph?.edges || []) {
      const otro = e.source === s ? e.target : e.target === s ? e.source : null
      if (otro && !e.broken && !cerca.has(otro)) lejanos.add(otro)
    }
    return {
      slug: s,
      title: nodos.get(s)?.title || titulos.get(s) || s,
      type: nodos.get(s)?.type || null,
      broken,
      x,
      y,
      lejanos: [...lejanos].slice(0, MAX_LEJANOS).map((l, j, todos) => {
        const a = angulo + (j - (todos.length - 1) / 2) * 0.55
        return {
          slug: l,
          title: nodos.get(l)?.title || l,
          type: nodos.get(l)?.type || null,
          x: x + Math.cos(a) * 42,
          y: y + Math.sin(a) * 42,
        }
      }),
    }
  })
  const lugar = new Map(puestos.map((p) => [p.slug, p]))
  const entreVecinos = (graph?.edges || []).filter(
    (e) => !e.broken && e.source !== e.target && lugar.has(e.source) && lugar.has(e.target),
  )
  return {
    centro: { ...CENTRO, slug, title, type: nodos.get(slug)?.type || null },
    vecinos: puestos,
    cruces: entreVecinos.map((e) => [lugar.get(e.source), lugar.get(e.target)]),
    ocultos: vecinos.size - visibles.length,
  }
}

export function curva(a, b) {
  const mx = (a.x + b.x) / 2 + (b.y - a.y) * 0.13
  const my = (a.y + b.y) / 2 - (b.x - a.x) * 0.13
  return `M${a.x} ${a.y}Q${mx} ${my} ${b.x} ${b.y}`
}

// The page header already says the title: a document that opens by repeating it says it twice.
export function sinTituloRepetido(content, title) {
  const m = content.match(
    /^(---\r?\n[\s\S]*?\r?\n---\r?\n)?\s*#[ \t]+([^\r\n]+?)[ \t#]*(?:\r?\n|$)/,
  )
  if (!m || m[2].trim().toLowerCase() !== title.trim().toLowerCase()) return content
  return (m[1] || '') + content.slice(m[0].length)
}
