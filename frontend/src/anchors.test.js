import { describe, expect, it } from 'vitest'
import { headingId, splitSection } from './anchors.js'

describe('headingId', () => {
  it('ignora tildes, mayúsculas y signos', () => {
    expect(headingId('Decisión: ¿qué cambió?')).toBe('decision-que-cambio')
    expect(headingId('---')).toBe('heading')
  })
})

describe('splitSection', () => {
  it('separa la página de la sección', () => {
    expect(splitSection('agente#Cómo se verificó')).toEqual({
      page: 'agente',
      section: 'Cómo se verificó',
    })
    expect(splitSection('#Notas')).toEqual({ page: '', section: 'Notas' })
  })

  it('no parte un título que solo lleva una almohadilla', () => {
    for (const title of ['C# notes', 'Issue #12', 'C#', 'agente']) {
      expect(splitSection(title)).toEqual({ page: title, section: '' })
    }
  })
})
