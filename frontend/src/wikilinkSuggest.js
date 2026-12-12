// Autocomplete for [[wikilinks]] in the editor: what is being typed, and which pages fit.

// The text typed after a `[[` that is still open just before the caret, or null when the
// caret is not inside one. A `]`, `|` or line break ends the target.
export function consultaWikilink(texto, cursor) {
  const antes = texto.slice(0, cursor)
  const inicio = antes.lastIndexOf('[[')
  if (inicio === -1) return null
  const consulta = antes.slice(inicio + 2)
  if (/[\]|\n]/.test(consulta)) return null
  return { inicio, consulta }
}

// Pages whose slug or title match, the ones that start with the query first.
export function sugerencias(paginas, consulta, max = 6) {
  const q = consulta.trim().toLowerCase()
  if (!q) return paginas.slice(0, max)
  const empiezan = []
  const contienen = []
  for (const pagina of paginas) {
    const slug = pagina.slug.toLowerCase()
    const titulo = pagina.title.toLowerCase()
    if (slug.startsWith(q) || titulo.startsWith(q)) empiezan.push(pagina)
    else if (slug.includes(q) || titulo.includes(q)) contienen.push(pagina)
  }
  return empiezan.concat(contienen).slice(0, max)
}

// The text with the open `[[query` replaced by a finished link, and where the caret goes.
export function completarWikilink(texto, consulta, cursor, slug) {
  const enlace = '[[' + slug + ']]'
  return {
    texto: texto.slice(0, consulta.inicio) + enlace + texto.slice(cursor),
    cursor: consulta.inicio + enlace.length,
  }
}
