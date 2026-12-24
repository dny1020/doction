import { describe, expect, it } from 'vitest'
import { MAP_H, MAP_W, localMap, sinTituloRepetido } from './localMap.js'

const nodo = (slug, type = null) => ({ slug, title: slug.toUpperCase(), type })
const arista = (source, target, broken = false) => ({ source, target, broken })

describe('localMap', () => {
  it('places both directions once, marks broken links and steps one further out', () => {
    const graph = {
      nodes: [nodo('a', 'service'), nodo('b'), nodo('c'), nodo('d')],
      edges: [
        arista('a', 'b'),
        arista('b', 'a'),
        arista('c', 'a'),
        arista('a', 'x', true),
        arista('c', 'd'),
      ],
    }
    const mapa = localMap(graph, 'a', 'A')
    expect(mapa.vecinos.map((v) => [v.slug, v.broken])).toEqual([
      ['b', false],
      ['c', false],
      ['x', true],
    ])
    expect(mapa.vecinos[1].lejanos.map((l) => l.slug)).toEqual(['d'])
    expect(mapa.centro.type).toBe('service')
  })

  it('falls back to backlinks when the graph is missing or trimmed', () => {
    const mapa = localMap(null, 'a', 'A', [{ slug: 'b', title: 'Be' }])
    expect(mapa.vecinos[0].title).toBe('Be')
  })

  it('caps the neighbours and keeps every point inside the canvas', () => {
    const slugs = Array.from({ length: 12 }, (_, i) => 'n' + i)
    const graph = {
      nodes: [],
      edges: slugs.flatMap((s) => [arista('a', s), arista(s, s + 'x'), arista(s, s + 'y')]),
    }
    const mapa = localMap(graph, 'a', 'A')
    expect(mapa.vecinos).toHaveLength(8)
    expect(mapa.ocultos).toBe(4)
    for (const p of mapa.vecinos.flatMap((v) => [v, ...v.lejanos])) {
      expect(p.x).toBeGreaterThan(5)
      expect(p.x).toBeLessThan(MAP_W - 5)
      expect(p.y).toBeGreaterThan(5)
      expect(p.y).toBeLessThan(MAP_H - 5)
    }
  })
})

describe('sinTituloRepetido', () => {
  it('drops only a first H1 equal to the title, keeping the frontmatter', () => {
    expect(sinTituloRepetido('---\ntype: x\n---\n# Hola\n\ntexto', 'Hola')).toBe(
      '---\ntype: x\n---\n\ntexto',
    )
    expect(sinTituloRepetido('# Otro\ntexto', 'Hola')).toBe('# Otro\ntexto')
    expect(sinTituloRepetido('texto\n# Hola', 'Hola')).toBe('texto\n# Hola')
    expect(sinTituloRepetido('## Hola', 'Hola')).toBe('## Hola')
  })
})
