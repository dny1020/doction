// Contrast and gamut of the tokens in style.css, on the six workspace tones (DESIGN.md §3).
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'
import { WORKSPACE_TONES } from './workspaceTone.js'

const css = readFileSync(resolve(process.cwd(), '../app/static/style.css'), 'utf8')

function bloque(selector) {
  const inicio = css.indexOf('\n' + selector + ' {')
  const cuerpo = css.slice(inicio, css.indexOf('\n}', inicio))
  return Object.fromEntries(
    [...cuerpo.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]),
  )
}

const claro = bloque(':root')
const temas = { claro, oscuro: { ...claro, ...bloque('[data-theme="dark"]') } }

function lineal(tema, nombre, tono) {
  let valor = tema[nombre]
  const alias = valor.match(/^var\((--[\w-]+)\)$/)
  if (alias) return lineal(tema, alias[1], tono)
  valor = valor
    .replaceAll('var(--ws-h)', tono.hue)
    .replaceAll('var(--ws-c)', tono.chroma)
    .replace(/calc\(([\d.]+) ([*+-]) ([\d.]+)\)/g, (_, a, op, b) =>
      op === '*' ? a * b : op === '+' ? Number(a) + Number(b) : a - b,
    )
  const [L, C, H] = valor
    .match(/oklch\(([^)/]+)/)[1]
    .trim()
    .split(/\s+/)
    .map(Number)
  const a = C * Math.cos((H * Math.PI) / 180)
  const b = C * Math.sin((H * Math.PI) / 180)
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
}

function luminancia(rgb) {
  const [r, g, b] = rgb.map((x) => Math.min(1, Math.max(0, x)))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

const fondos = [
  '--background',
  '--surface',
  '--surface-muted',
  '--surface-inset',
  '--nav-bg',
  '--nav-hover',
  '--nav-active',
]
const lienzo = ['--surface', '--surface-muted', '--surface-inset']
const codigo = ['--code-bg']
const pares = [
  ['--ink', [...fondos, '--accent-soft', '--mark', '--callout-bg', '--danger-soft'], 4.5],
  ['--ink-muted', fondos, 4.5],
  ['--ink-subtle', fondos, 4.5],
  ['--accent', [...fondos, '--accent-soft'], 4.5],
  ['--border-default', fondos, 3],
  ['--type-blue', lienzo, 4.5],
  ['--type-teal', lienzo, 4.5],
  ['--type-amber', lienzo, 4.5],
  ['--type-violet', lienzo, 4.5],
  ['--type-red', lienzo, 4.5],
  ['--type-none', fondos, 3],
  ['--ink-on-accent', ['--accent', '--accent-hover'], 4.5],
  ['--danger', [...fondos, '--danger-soft'], 4.5],
  ['--warning', lienzo, 4.5],
  ['--code-text', codigo, 4.5],
  ['--code-muted', codigo, 4.5],
  ['--code-string', codigo, 4.5],
  ['--code-number', codigo, 4.5],
]

describe.each(Object.entries(temas))('tema %s', (_, tema) => {
  it.each(pares)('%s', (tinta, sobre, minimo) => {
    for (const tono of WORKSPACE_TONES) {
      const a = lineal(tema, tinta, tono)
      expect(Math.min(...a), `${tinta} fuera de sRGB en ${tono.name}`).toBeGreaterThan(-0.0015)
      expect(Math.max(...a), `${tinta} fuera de sRGB en ${tono.name}`).toBeLessThan(1.0015)
      for (const fondo of sobre) {
        const [x, y] = [luminancia(a), luminancia(lineal(tema, fondo, tono))].sort((p, q) => q - p)
        expect((x + 0.05) / (y + 0.05), `${fondo} en ${tono.name}`).toBeGreaterThanOrEqual(minimo)
      }
    }
  })
})
