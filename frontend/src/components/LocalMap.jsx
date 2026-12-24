import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { useI18n } from '../i18n.jsx'
import { MAP_H, MAP_W, curva, localMap } from '../localMap.js'
import { newPageWithTitlePath, pagePath, wsPath } from '../routes.js'
import { tone } from '../documentType.js'

const corto = (title) => {
  const texto = title.split(' / ').pop()
  return texto.length > 18 ? texto.slice(0, 17) + '…' : texto
}

// What this page connects to, always beside it (DESIGN.md §14).
export default function LocalMap({ ws, slug, title, graph, backlinks }) {
  const { t } = useI18n()
  const [foco, setFoco] = useState(null)
  const mapa = useMemo(
    () => localMap(graph, slug, title, backlinks),
    [graph, slug, title, backlinks],
  )
  const { centro, vecinos, cruces, ocultos } = mapa
  const clase = (...slugs) => 'map-edge' + (foco && slugs.includes(foco) ? ' is-on' : '')

  return (
    <nav className="local-map" aria-label={t('graph')}>
      <svg
        viewBox={`0 0 ${MAP_W} ${MAP_H}`}
        className={foco ? 'has-focus' : undefined}
        onPointerLeave={() => setFoco(null)}
      >
        {cruces.map(([a, b]) => (
          <path key={a.slug + ' ' + b.slug} className={clase(a.slug, b.slug)} d={curva(a, b)} />
        ))}
        {vecinos.map((v) => (
          <g key={v.slug}>
            <path
              className={clase(v.slug) + (v.broken ? ' map-edge--broken' : '')}
              d={curva(centro, v)}
            />
            {v.lejanos.map((l) => (
              <g key={l.slug} data-tone={tone(l.type)}>
                <path className={clase(v.slug)} d={curva(v, l)} />
                <circle className="map-far" cx={l.x} cy={l.y} r="3.5">
                  <title>{l.title}</title>
                </circle>
              </g>
            ))}
          </g>
        ))}
        {vecinos.map((v) => (
          <Link
            key={v.slug}
            className={
              'map-node' + (v.broken ? ' map-node--broken' : '') + (foco === v.slug ? ' is-on' : '')
            }
            data-tone={tone(v.type)}
            to={v.broken ? newPageWithTitlePath(ws, v.title) : pagePath(ws, v.slug)}
            onPointerEnter={() => setFoco(v.slug)}
            onFocus={() => setFoco(v.slug)}
            onBlur={() => setFoco(null)}
          >
            <title>{v.title}</title>
            <circle className="map-hit" cx={v.x} cy={v.y} r="22" />
            <circle cx={v.x} cy={v.y} r="8" />
            <text x={v.x} y={v.y + 23}>
              {corto(v.title)}
            </text>
          </Link>
        ))}
        <g className="map-node map-node--self" data-tone={tone(centro.type)}>
          <circle cx={centro.x} cy={centro.y} r="15" />
          <text x={centro.x} y={centro.y + 32}>
            {corto(centro.title)}
          </text>
        </g>
      </svg>
      <Link className="map-all" to={wsPath(ws, '/graph')}>
        {t('graph')}
        {ocultos > 0 && ` +${ocultos}`}
      </Link>
    </nav>
  )
}
