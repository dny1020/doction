import { curva } from '../localMap.js'
import { tone } from '../documentType.js'

// The sign-in's picture: the kinds of page doction keeps and how they lean on each other,
// drawn like a page's own map. A fixed drawing: there is no session to read a workspace with.
const CENTRO = { x: 450, y: 440 }
const NODOS = {
  Project: { x: 455, y: 205, hojas: 4 },
  Service: { x: 690, y: 330, hojas: 4 },
  Incident: { x: 725, y: 560, hojas: 3 },
  Runbook: { x: 500, y: 690, hojas: 4 },
  Research: { x: 245, y: 620, hojas: 3 },
  Decision: { x: 190, y: 330, hojas: 4 },
}
const CRUCES = [
  ['Project', 'Service'],
  ['Service', 'Incident'],
  ['Incident', 'Runbook'],
  ['Research', 'Decision'],
  ['Decision', 'Project'],
]

function hojasDe({ x, y, hojas }) {
  const angulo = Math.atan2(y - CENTRO.y, x - CENTRO.x)
  return Array.from({ length: hojas }, (_, i) => {
    const a = angulo + (i - (hojas - 1) / 2) * 0.6
    const largo = 95 + ((i * 37) % 60)
    return { x: x + Math.cos(a) * largo, y: y + Math.sin(a) * largo }
  })
}

export default function AuthMap() {
  return (
    <svg
      className="auth-map"
      viewBox="0 0 900 900"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
    >
      {CRUCES.map(([a, b]) => (
        <path key={a + b} className="map-edge" d={curva(NODOS[a], NODOS[b])} />
      ))}
      {Object.entries(NODOS).map(([tipo, nodo]) => (
        <g key={tipo} className="map-node" data-tone={tone(tipo)}>
          <path className="map-edge" d={curva(CENTRO, nodo)} />
          {hojasDe(nodo).map((hoja, i) => (
            <g key={i}>
              <path className="map-edge" d={curva(nodo, hoja)} />
              <circle cx={hoja.x} cy={hoja.y} r="5" />
            </g>
          ))}
          <circle cx={nodo.x} cy={nodo.y} r="13" />
          <text x={nodo.x} y={nodo.y + 36}>
            {tipo}
          </text>
        </g>
      ))}
      <circle className="auth-map-self" cx={CENTRO.x} cy={CENTRO.y} r="26" />
    </svg>
  )
}
