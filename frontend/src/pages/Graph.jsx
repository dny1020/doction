import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useOutletContext } from 'react-router'
import {
  LABEL_AT,
  LABEL_BASELINE,
  NODE_R,
  buildSimulation,
  fitView,
  labelOf,
  radius,
} from '../graphLayout.js'
import { filterGraph } from '../graphFilters.js'
import { api, isAbort } from '../api.js'
import { useI18n } from '../i18n.jsx'
import { pagePath } from '../routes.js'
import { tone } from '../documentType.js'
import EmptyState from '../components/EmptyState.jsx'
import { ListSkeleton } from '../components/Skeleton.jsx'
import { useDocumentTitle } from '../useDocumentTitle.js'

// The workspace as its wikilink graph. Our own SVG; d3-force only solves positions, so
// every colour comes from theme variables through CSS.

function reducedMotion() {
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

export default function Graph() {
  const { ws } = useOutletContext()
  const { t, lang } = useI18n()
  const navigate = useNavigate()
  const [rawData, setData] = useState(null)
  const [edgeFilter, setEdgeFilter] = useState('all')
  const [focus, setFocus] = useState('')
  const data = useMemo(() => filterGraph(rawData, edgeFilter, focus), [rawData, edgeFilter, focus])
  const [error, setError] = useState(false)
  // The counter is never read: it exists so the simulation can request a repaint without
  // putting positions into state.
  const [, setTick] = useState(0)
  const [hover, setHover] = useState(null)
  const [view, setView] = useState({ x: 0, y: 0, k: 1 })
  // World origin is (0,0) because that is where `forceCenter` pulls, but in an SVG (0,0)
  // is the corner: without measuring the canvas the graph draws against the edge.
  const [size, setSize] = useState({ w: 0, h: 0 })

  // The simulation's callbacks outlive a render, so they read the canvas size from a ref.
  const sizeRef = useRef(size)
  sizeRef.current = size
  // The graph fits itself once the layout settles and again whenever the canvas is resized,
  // until the reader pans or zooms; after that the view is theirs.
  const settledRef = useRef(false)
  const touchedRef = useRef(false)

  const svgRef = useRef(null)
  const simRef = useRef(null)
  const nodesRef = useRef([])
  const linksRef = useRef([])
  const dragRef = useRef(null)
  const panRef = useRef(null)
  const movedRef = useRef(null)

  useDocumentTitle(t('graph'), ws)

  // ResizeObserver, not window.resize: collapsing the sidebar changes the canvas width.
  // Depends on `data` (no <svg> before a graph) and only sets state on a real change, or each
  // render would trigger another notification.
  useEffect(() => {
    const svg = svgRef.current
    if (!svg) return undefined
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      setSize((prev) => (prev.w === width && prev.h === height ? prev : { w: width, h: height }))
    })
    observer.observe(svg)
    return () => observer.disconnect()
  }, [data])

  useEffect(() => {
    const controller = new AbortController()
    setData(null)
    setFocus('')
    setEdgeFilter('all')
    setError(false)
    api
      .get('/api/graph', controller.signal)
      .then(setData)
      .catch((e) => {
        if (!isAbort(e)) setError(true)
      })
    return () => controller.abort()
  }, [ws])

  // The simulation lives outside React: mutating positions in state every frame would
  // repaint the whole tree sixty times a second. This only signals a redraw, and the SVG
  // reads the positions by reference.
  useEffect(() => {
    if (!data || data.nodes.length === 0) return undefined

    const nodes = data.nodes.map((n) => ({ ...n }))
    const byId = new Map(nodes.map((n) => [n.slug, n]))
    // A broken target is not a page, so it gets a ghost node: the edge has somewhere to
    // end, and it is visible that it ends in nothing.
    for (const e of data.edges) {
      if (e.broken && !byId.has(e.target)) {
        const ghost = { slug: e.target, title: e.target, broken: true, incoming: 0, outgoing: 0 }
        byId.set(e.target, ghost)
        nodes.push(ghost)
      }
    }
    const links = data.edges
      .filter((e) => byId.has(e.source) && byId.has(e.target))
      .map((e) => ({ ...e }))

    nodesRef.current = nodes
    linksRef.current = links

    const sim = buildSimulation(nodes, links)

    simRef.current = sim

    settledRef.current = false
    touchedRef.current = false
    const fit = () => {
      settledRef.current = true
      if (!touchedRef.current) setView(fitView(nodes, sizeRef.current.w, sizeRef.current.h))
    }

    // With reduced motion the entrance is not animated: the layout is solved in full
    // before the first paint and drawn already still.
    if (reducedMotion()) {
      sim.tick(300)
      fit()
      setTick((n) => n + 1)
      return () => sim.stop()
    }
    sim.on('tick', () => setTick((n) => n + 1))
    sim.on('end', fit)
    sim.alpha(1).restart()
    return () => {
      sim.on('tick', null)
      sim.on('end', null)
      sim.stop()
    }
  }, [data])

  useEffect(() => {
    if (settledRef.current && !touchedRef.current) {
      setView(fitView(nodesRef.current, size.w, size.h))
    }
  }, [size])

  // ── Drag and pan ───────────────────────────────────────────────────────────

  const toWorld = useCallback(
    (event) => {
      const rect = svgRef.current.getBoundingClientRect()
      return {
        x: (event.clientX - rect.left - rect.width / 2) / view.k - view.x,
        y: (event.clientY - rect.top - rect.height / 2) / view.k - view.y,
      }
    },
    [view],
  )

  // screen = centre + k * (world + pan). `toWorld` is the inverse.
  const worldTransform = `translate(${size.w / 2}, ${size.h / 2}) scale(${view.k}) translate(${view.x}, ${view.y})`

  const onPointerDown = (event, node) => {
    event.currentTarget.setPointerCapture(event.pointerId)
    if (node) {
      dragRef.current = node
      // A drag ends in the same `click` a tap does, so without this moving a node opened
      // its page. Record where it started and how far it moved.
      movedRef.current = { x: event.clientX, y: event.clientY, moved: false }
      simRef.current?.alphaTarget(0.2).restart()
    } else {
      touchedRef.current = true
      panRef.current = { px: event.clientX, py: event.clientY, ...view }
    }
  }

  const onPointerMove = (event) => {
    if (dragRef.current) {
      const from = movedRef.current
      if (from && Math.hypot(event.clientX - from.x, event.clientY - from.y) > 4) {
        from.moved = true
      }
      const p = toWorld(event)
      dragRef.current.fx = p.x
      dragRef.current.fy = p.y
      setTick((n) => n + 1)
    } else if (panRef.current) {
      const start = panRef.current
      const dx = (event.clientX - start.px) / start.k
      const dy = (event.clientY - start.py) / start.k
      setView((v) => ({ ...v, x: start.x + dx, y: start.y + dy }))
    }
  }

  const onPointerUp = () => {
    if (dragRef.current) {
      // Release the pin, so the node obeys the forces again and the graph settles back
      // instead of staying deformed.
      dragRef.current.fx = null
      dragRef.current.fy = null
      dragRef.current = null
      simRef.current?.alphaTarget(0)
    }
    panRef.current = null
  }

  const onWheel = (event) => {
    touchedRef.current = true
    const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12
    setView((v) => ({ ...v, k: Math.min(4, Math.max(0.25, v.k * factor)) }))
  }

  const counts = useMemo(() => {
    if (!data) return null
    return {
      nodes: data.nodes.length,
      edges: data.edges.length,
      orphans: data.nodes.filter((n) => n.orphan).length,
      broken: data.edges.filter((e) => e.broken).length,
    }
  }, [data])

  if (error) {
    return (
      <div className="settings">
        <h1 className="settings-h1">{t('graph')}</h1>
        <EmptyState title={t('graph_empty')} hint={t('graph_empty_desc')} />
      </div>
    )
  }
  if (!data) return <ListSkeleton rows={6} />
  if (data.nodes.length === 0) {
    return (
      <div className="settings">
        <h1 className="settings-h1">{t('graph')}</h1>
        <EmptyState title={t('graph_empty')} hint={t('graph_empty_desc')} />
      </div>
    )
  }

  const nodes = nodesRef.current
  const links = linksRef.current
  // While a node is hovered, what it does not touch steps back.
  const cerca = new Set(hover ? [hover] : [])
  for (const l of hover ? links : []) {
    if (l.source.slug === hover) cerca.add(l.target.slug)
    if (l.target.slug === hover) cerca.add(l.source.slug)
  }
  const labelAll = nodes.length <= LABEL_AT

  return (
    <div className="graph-page">
      <header className="graph-header">
        <h1 className="settings-h1">{t('graph')}</h1>
        <p className="card-desc">{t('graph_desc')}</p>
        <div className="graph-controls">
          <label>
            {t('connection_kind')}
            <select
              className="field"
              aria-label={t('connection_kind')}
              value={edgeFilter}
              onChange={(e) => setEdgeFilter(e.target.value)}
            >
              <option value="all">{t('graph_all_connections')}</option>
              <option value="typed">{t('graph_typed')}</option>
              <option value="wikilink">{t('graph_references')}</option>
            </select>
          </label>
          <button
            className="btn btn-sm"
            type="button"
            onClick={() => {
              touchedRef.current = false
              setView(fitView(nodesRef.current, size.w, size.h))
            }}
          >
            {t('graph_fit')}
          </button>
          <label>
            {t('graph_focus')}
            <select className="field" value={focus} onChange={(e) => setFocus(e.target.value)}>
              <option value="">{t('graph_whole_space')}</option>
              {rawData?.nodes.map((n) => (
                <option key={n.slug} value={n.slug}>
                  {n.title}
                </option>
              ))}
            </select>
          </label>
        </div>
        <dl className="graph-facts">
          <Fact value={counts.nodes} label={t('graph_nodes')} />
          <Fact value={counts.edges} label={t('graph_edges')} />
          <Fact value={counts.orphans} label={t('graph_orphans')} />
          <Fact value={counts.broken} label={t('graph_broken')} tone="danger" />
        </dl>
        {data.truncated && (
          <p className="graph-note">
            {t('graph_truncated').replace('{n}', counts.nodes).replace('{total}', data.pages)}
          </p>
        )}
      </header>

      <svg
        ref={svgRef}
        className="card graph-canvas"
        role="img"
        aria-label={t('graph_desc')}
        onPointerDown={(e) => onPointerDown(e, null)}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={onPointerUp}
        onWheel={onWheel}
      >
        <defs>
          <marker
            id="relation-arrow"
            viewBox="0 0 10 10"
            refX="16"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 0 L 10 5 L 0 10 z" className="graph-arrow" />
          </marker>
        </defs>
        <g transform={worldTransform} className="graph-world">
          {links.map((l, i) => (
            <line
              key={i}
              className={
                'graph-edge' +
                (l.broken
                  ? ' graph-edge--broken'
                  : l.origin === 'typed'
                    ? ' graph-edge--typed'
                    : '') +
                (hover && l.source.slug !== hover && l.target.slug !== hover ? ' is-dim' : '')
              }
              markerEnd={l.origin === 'typed' ? 'url(#relation-arrow)' : undefined}
              x1={l.source.x}
              y1={l.source.y}
              x2={l.target.x}
              y2={l.target.y}
            >
              <title>{l.kind || t('graph_references')}</title>
            </line>
          ))}
          {nodes.map((n) => (
            <g
              key={n.slug}
              role={n.broken ? undefined : 'link'}
              tabIndex={n.broken ? undefined : 0}
              aria-label={n.title}
              onKeyDown={(e) => {
                if (!n.broken && e.key === 'Enter') navigate(pagePath(ws, n.slug))
              }}
              className={
                'graph-node' +
                (n.broken ? ' graph-node--broken' : '') +
                (n.orphan ? ' graph-node--orphan' : '') +
                (hover === n.slug ? ' is-hover' : '') +
                (hover && !cerca.has(n.slug) ? ' is-dim' : '')
              }
              data-tone={tone(n.type)}
              transform={`translate(${n.x || 0}, ${n.y || 0})`}
              onPointerDown={(e) => {
                e.stopPropagation()
                onPointerDown(e, n)
              }}
              onPointerEnter={() => setHover(n.slug)}
              onPointerLeave={() => setHover(null)}
              onClick={() => {
                if (movedRef.current?.moved || n.broken) return
                navigate(pagePath(ws, n.slug))
              }}
            >
              <circle r={n.broken ? NODE_R : radius(n)} />
              {(labelAll || n.incoming > 0 || hover === n.slug) && (
                <text y={radius(n) + LABEL_BASELINE}>{labelOf(n.title)}</text>
              )}
            </g>
          ))}
        </g>
      </svg>
      <details className="graph-text">
        <summary>{t('graph_text_view')}</summary>
        <ul className="connection-list">
          {data.edges.map((e, i) => (
            <li key={i}>
              <Link to={pagePath(ws, e.source)}>
                {rawData.nodes.find((n) => n.slug === e.source)?.title || e.source}
              </Link>
              <span className="connection-label">
                {data.catalogue?.find((c) => c.kind === e.kind)?.labels[lang] ||
                  t('graph_references')}
              </span>
              {e.broken ? (
                <span>
                  {e.target} ({t('graph_broken')})
                </span>
              ) : (
                <Link to={pagePath(ws, e.target)}>
                  {rawData.nodes.find((n) => n.slug === e.target)?.title || e.target}
                </Link>
              )}
              {e.evidence && <p>{e.evidence}</p>}
            </li>
          ))}
        </ul>
        {data.nodes
          .filter((n) => !data.edges.some((e) => e.source === n.slug || e.target === n.slug))
          .map((n) => (
            <p key={n.slug}>
              <Link to={pagePath(ws, n.slug)}>{n.title}</Link>
            </p>
          ))}
      </details>
    </div>
  )
}

function Fact({ value, label, tone }) {
  return (
    <div className={tone === 'danger' && value > 0 ? 'graph-fact graph-fact--alert' : 'graph-fact'}>
      <dt className="graph-fact-value">{value}</dt>
      <dd className="graph-fact-label">{label}</dd>
    </div>
  )
}
