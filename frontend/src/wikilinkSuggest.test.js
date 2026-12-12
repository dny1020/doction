import { describe, expect, it } from 'vitest'
import { completarWikilink, consultaWikilink, sugerencias } from './wikilinkSuggest.js'

const paginas = [
  { slug: 'kamailio', title: 'Kamailio' },
  { slug: 'rpi-red', title: 'RPI / Red y Proxy' },
  { slug: 'red-interna', title: 'Red interna' },
]

describe('consultaWikilink', () => {
  it('finds what is typed inside an open [[', () => {
    const texto = 'ver [[ka'
    expect(consultaWikilink(texto, texto.length)).toEqual({ inicio: 4, consulta: 'ka' })
  })

  it('is null once the link is closed, labelled or broken across lines', () => {
    expect(consultaWikilink('ver [[ka]] y', 12)).toBeNull()
    expect(consultaWikilink('ver [[ka|etiqueta', 17)).toBeNull()
    expect(consultaWikilink('ver [[ka\nmas', 12)).toBeNull()
    expect(consultaWikilink('sin enlaces', 5)).toBeNull()
  })
})

describe('sugerencias', () => {
  it('puts the pages that start with the query before the ones that contain it', () => {
    expect(sugerencias(paginas, 'red').map((p) => p.slug)).toEqual(['red-interna', 'rpi-red'])
  })

  it('matches the title as well as the slug', () => {
    expect(sugerencias(paginas, 'proxy').map((p) => p.slug)).toEqual(['rpi-red'])
  })

  it('offers the first pages for an empty query and respects the limit', () => {
    expect(sugerencias(paginas, '', 2)).toHaveLength(2)
  })
})

describe('completarWikilink', () => {
  it('closes the link and puts the caret after it', () => {
    const texto = 'ver [[ka y mas'
    const consulta = consultaWikilink(texto, 8)
    expect(completarWikilink(texto, consulta, 8, 'kamailio')).toEqual({
      texto: 'ver [[kamailio]] y mas',
      cursor: 16,
    })
  })
})
