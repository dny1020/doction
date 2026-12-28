import { describe, expect, it } from 'vitest'
import { renderMarkdown } from './markdown.js'

// The sanitizer is a security boundary, so it is checked by tests and not by looking at a
// screen. Both halves at once: that dangerous HTML does not survive, and that enabling it
// took nothing away from what the markdown already rendered.

describe('HTML embebido', () => {
  it('quita el script y su contenido', () => {
    const html = renderMarkdown('Antes\n\n<script>alert(1)</script>\n\nDespués')
    expect(html).not.toContain('<script')
    expect(html).not.toContain('alert(1)')
    // The surrounding document still renders; it is not rejected whole.
    expect(html).toContain('Antes')
    expect(html).toContain('Después')
  })

  it('quita los manejadores de evento y deja el elemento', () => {
    const html = renderMarkdown('<img src="x" onerror="alert(1)" alt="a">')
    expect(html).toContain('<img')
    expect(html).not.toContain('onerror')
  })

  it.each(['onclick', 'onload', 'onmouseover', 'onfocus'])('quita %s', (handler) => {
    expect(renderMarkdown(`<div ${handler}="alert(1)">hola</div>`)).not.toContain(handler)
  })

  it('desactiva las URL javascript:, escritas como enlace o como HTML', () => {
    // markdown-it rejects the scheme before building the link…
    expect(renderMarkdown('[pincha](javascript:alert(1))')).not.toContain('<a ')
    // ...and the sanitizer strips it when it arrives as embedded HTML too.
    const html = renderMarkdown('<a href="javascript:alert(1)">pincha</a>')
    expect(html).toContain('pincha')
    expect(html).not.toContain('javascript:')
  })

  it('desactiva las URL data:', () => {
    const html = renderMarkdown('<img src="data:text/html,<script>alert(1)</script>">')
    expect(html).not.toContain('data:text/html')
  })

  it.each(['iframe', 'object', 'embed', 'form', 'style', 'template'])('quita <%s>', (tag) => {
    expect(renderMarkdown(`<${tag}>x</${tag}>`)).not.toContain(`<${tag}`)
  })

  it('deja pasar el HTML que solo significa, no ejecuta', () => {
    const html = renderMarkdown(
      '<details><summary>Más</summary>oculto</details> <abbr title="SIP">SIP</abbr> <kbd>Esc</kbd>',
    )
    expect(html).toContain('<details>')
    expect(html).toContain('<summary>')
    expect(html).toContain('<abbr title="SIP">')
    expect(html).toContain('<kbd>')
  })

  it('conserva los enlaces y las imágenes normales', () => {
    const html = renderMarkdown('[doc](/uploads/x.png) ![alt](https://example.test/a.png)')
    expect(html).toContain('href="/uploads/x.png"')
    expect(html).toContain('src="https://example.test/a.png"')
  })

  it('deja fuera cualquier input que no sea una casilla deshabilitada', () => {
    const html = renderMarkdown('<input type="text" value="robado">')
    expect(html).not.toContain('<input')
  })
})

describe('GFM: nada de lo que ya se pintaba se ha perdido', () => {
  it('pinta tablas con su alineación', () => {
    const html = renderMarkdown('| a | b |\n|:--|--:|\n| 1 | 2 |')
    expect(html).toContain('<table>')
    // Alignment arrives as a class and not as `style`: the sanitizer strips inline
    // styles, so markdown.js translates it before it is lost.
    expect(html).toContain('class="align-left"')
    expect(html).toContain('class="align-right"')
    expect(html).not.toContain('style=')
  })

  it('pinta tachado', () => {
    expect(renderMarkdown('~~fuera~~')).toContain('<s>')
  })

  it('conserva la clase de lenguaje que busca el resaltador', () => {
    const html = renderMarkdown('```python\nprint(1)\n```')
    expect(html).toContain('class="language-python"')
  })

  it('deja el bloque mermaid intacto para que prose.js lo convierta', () => {
    expect(renderMarkdown('```mermaid\ngraph TD;\n```')).toContain('class="language-mermaid"')
  })

  it('no ejecuta el HTML que vive dentro de un bloque de código', () => {
    const html = renderMarkdown('```html\n<script>alert(1)</script>\n```')
    expect(html).not.toContain('<script>alert')
    expect(html).toContain('&lt;script&gt;')
  })
})

describe('GFM: lo que faltaba', () => {
  it('pinta listas de tareas', () => {
    const html = renderMarkdown('- [ ] pendiente\n- [x] hecha')
    expect(html).toContain('type="checkbox"')
    expect(html).toContain('checked')
    expect(html).not.toContain('[ ]')
  })

  it('deja las casillas deshabilitadas: la vista de lectura lee', () => {
    expect(renderMarkdown('- [x] hecha')).toContain('disabled')
  })

  it('marca las matemáticas en línea sin pintarlas todavía', () => {
    const html = renderMarkdown('la energía es $E = mc^2$ y ya')
    expect(html).toContain('<span class="math">E = mc^2</span>')
  })

  it('marca las matemáticas en bloque', () => {
    expect(renderMarkdown('$$\\int_0^1 x\\,dx$$')).toContain('class="math math--block"')
  })

  it('escapa el origen de la fórmula, que llega desde la página', () => {
    const html = renderMarkdown('$<script>alert(1)</script>$')
    expect(html).not.toContain('<script>alert')
  })

  it('no confunde los precios con fórmulas', () => {
    const html = renderMarkdown('cuesta $10 y no $20')
    expect(html).not.toContain('class="math"')
  })
})

describe('frontmatter', () => {
  it('no se pinta como encabezado', () => {
    const html = renderMarkdown('---\ntype: runbook\nowner: sre\n---\n\nEl cuerpo.')
    expect(html).not.toContain('type: runbook')
    expect(html).not.toContain('<h2>')
    expect(html).toContain('El cuerpo.')
  })

  it('solo se recorta al principio', () => {
    const html = renderMarkdown('Texto.\n\n---\n\nMás texto.')
    expect(html).toContain('Texto.')
    expect(html).toContain('Más texto.')
    expect(html).toContain('<hr>')
  })

  it('un documento sin frontmatter no cambia', () => {
    expect(renderMarkdown('# Hola\n\nQué tal.')).toContain('<h1>Hola</h1>')
  })
})

describe('wikilinks', () => {
  const env = { ws: 'telco', slugs: new Set(['failover', 'sbc-runbook']) }

  it('convierte [[destino]] en un ancla a la página del workspace', () => {
    const html = renderMarkdown('ver [[failover]] para el detalle', env)
    expect(html).toContain('href="/app/w/telco/p/failover"')
    expect(html).toContain('class="wikilink"')
    expect(html).toContain('>failover</a>')
  })

  it('usa la etiqueta de [[destino|texto]] y conserva el destino', () => {
    const html = renderMarkdown('ver [[failover|el procedimiento]]', env)
    expect(html).toContain('href="/app/w/telco/p/failover"')
    expect(html).toContain('>el procedimiento</a>')
  })

  it('marca el destino inexistente y lleva a escribirlo', () => {
    const html = renderMarkdown('falta [[nunca-escrita]]', env)
    expect(html).toContain('wikilink--missing')
    expect(html).toContain('href="/app/w/telco/new?title=nunca-escrita"')
  })

  it('no afirma que falte nada si aún no se sabe qué slugs existen', () => {
    const html = renderMarkdown('ver [[cualquiera]]', { ws: 'telco' })
    expect(html).toContain('class="wikilink"')
    expect(html).not.toContain('wikilink--missing')
  })

  it('sin workspace se queda como texto, que es lo que se veía antes', () => {
    const html = renderMarkdown('ver [[failover]]', {})
    expect(html).not.toContain('<a')
    expect(html).toContain('[[failover]]')
  })

  it('[[página#sección]] abre la página en esa sección', () => {
    const html = renderMarkdown('ver [[failover#Cómo volver|volver]] y [[#Notas]]', env)
    expect(html).toContain('href="/app/w/telco/p/failover#como-volver"')
    expect(html).toContain('href="#notas"')
    expect(html).not.toContain('wikilink--missing')
    expect(renderMarkdown('[[nueva#Uno]]', env)).toContain('href="/app/w/telco/new?title=nueva"')
  })

  // ── Injection ──────────────────────────────────────────────────────────────

  it('un destino con esquema ejecutable acaba como ruta relativa, no como esquema', () => {
    const html = renderMarkdown('[[javascript:alert(1)]]', env)
    expect(html).not.toContain('href="javascript:')
    expect(html).toContain('/app/w/telco/new?title=javascript')
  })

  // String matching will not do here: `onclick=` legitimately appears as the link's
  // visible text. What matters is which attributes the anchor ends up with.
  const anchorOf = (html) => {
    const host = document.createElement('div')
    host.innerHTML = html
    return host.querySelector('a')
  }

  it('un destino con comillas no puede salirse del atributo', () => {
    const a = anchorOf(renderMarkdown('[[a" onclick="alert(1)]]', env))
    expect([...a.attributes].map((x) => x.name).sort()).toEqual(['class', 'href'])
    expect(a.getAttribute('href')).not.toContain('"')
    expect(a.textContent).toBe('a" onclick="alert(1)')
  })

  it('un destino con ángulos no puede abrir una etiqueta', () => {
    const a = anchorOf(renderMarkdown('[[<img src=x onerror=alert(1)>]]', env))
    expect([...a.attributes].map((x) => x.name).sort()).toEqual(['class', 'href'])
    expect(a.querySelector('img')).toBeNull()
    expect(a.getAttribute('href').startsWith('/app/w/telco/')).toBe(true)
  })

  it('una etiqueta con markup se escapa como texto', () => {
    const html = renderMarkdown('[[failover|<b>negrita</b>]]', env)
    expect(html).not.toContain('<b>negrita</b>')
    expect(html).toContain('href="/app/w/telco/p/failover"')
  })

  it('no cruza líneas ni se come el párrafo', () => {
    const html = renderMarkdown('[[sin cerrar\ny más texto', env)
    expect(html).toContain('y más texto')
    expect(html).not.toContain('<a')
  })

  it('un wikilink dentro de un bloque de código sigue siendo código', () => {
    const html = renderMarkdown('```\n[[failover]]\n```', env)
    expect(html).toContain('<code')
    expect(html).not.toContain('<a')
  })
})

describe('enlaces de un bundle importado', () => {
  const env = { ws: 'acme', links: { '../a b.md': 'a', 'ñ.md': 'n', 'check.py': null } }

  it('abre la página a la que lleva la ruta', () => {
    const html = renderMarkdown('[uno](<../a b.md>) y [dos](ñ.md)', env)
    expect(html).toContain('href="/app/w/acme/p/a"')
    expect(html).toContain('href="/app/w/acme/p/n"')
  })

  it('deja sin destino lo que no es una página y no toca los demás', () => {
    const html = renderMarkdown('[código](check.py) y [web](https://e.com/check.py)', env)
    expect(html).toContain('<a class="wikilink wikilink--missing">código</a>')
    expect(html).toContain('href="https://e.com/check.py"')
  })
})

describe('notas al pie', () => {
  it('numera por orden de lectura y las lista al final', () => {
    const html = renderMarkdown('Uno[^b] dos[^a] tres[^b].\n\n[^a]: Nota *A*\n[^b]: Nota B\n\nFin')
    expect(html.match(/class="footnote-ref"/g)).toHaveLength(3)
    expect(html).toContain('title="Nota B">1</a>')
    const lista = html.slice(html.indexOf('<ol class="footnotes">'))
    expect(lista.indexOf('Nota B')).toBeLessThan(lista.indexOf('Nota <em>A</em>'))
    expect(html.indexOf('Fin')).toBeLessThan(html.indexOf('<ol class="footnotes">'))
  })

  it('no pierde texto: referencia sin nota, nota sin cita y varios párrafos', () => {
    const html = renderMarkdown('Falta[^x] y `[^y]`\n\n[^y]: Uno\nsigue\n\n    Otro párrafo\n\nFin')
    expect(html).toContain('Falta[^x]')
    expect(html).toContain('<code>[^y]</code>')
    expect(html).toMatch(/<li>\s*<p>Uno\s+sigue<\/p>\s*<p>Otro párrafo<\/p>/)
    expect(html).toContain('<p>Fin</p>')
  })

  it('admite notas que se citan entre sí sin entrar en un bucle', () => {
    const html = renderMarkdown('Va[^a]\n\n[^a]: ver[^b]\n[^b]: ver[^a]')
    expect(html.match(/<li>/g)).toHaveLength(2)
  })

  it('escapa el texto de la nota', () => {
    const html = renderMarkdown('x[^a]\n\n[^a]: "><img src=x onerror=alert(1)>')
    const caja = document.createElement('div')
    caja.innerHTML = html
    expect(caja.querySelectorAll('img')).toHaveLength(1)
    expect(caja.querySelector('[onerror]')).toBeNull()
  })
})
