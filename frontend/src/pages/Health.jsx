import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'
import { api } from '../api.js'
import { useI18n } from '../i18n.jsx'
import { newPageWithTitlePath, pagePath } from '../routes.js'
import { ListSkeleton } from '../components/Skeleton.jsx'
import { useDocumentTitle } from '../useDocumentTitle.js'

// What the workspace's graph says is wrong with it, each finding one click from the fix:
// a broken link leads to writing the page, an orphan or a duplicate to opening it.
export default function Health() {
  const { ws } = useParams()
  const { t } = useI18n()
  const [datos, setDatos] = useState(null) // null = cargando
  const [error, setError] = useState(false)
  useDocumentTitle(t('health'), ws)

  useEffect(() => {
    setDatos(null)
    setError(false)
    api
      .get('/api/insights')
      .then(setDatos)
      .catch(() => setError(true))
  }, [ws])

  if (error) return <p className="auth-error">{t('health_failed')}</p>
  if (datos === null) return <ListSkeleton />

  const duplicados = datos.duplicates?.pairs || []
  const desfasadas = datos.stale || []
  const ilegibles = datos.invalid_metadata || []
  const dificiles = datos.readability || []
  const sinHallazgos =
    datos.broken_links.length === 0 &&
    datos.orphans.length === 0 &&
    duplicados.length === 0 &&
    desfasadas.length === 0 &&
    ilegibles.length === 0 &&
    dificiles.length === 0

  return (
    <div className="settings">
      <h1 className="settings-h1">{t('health')}</h1>
      <p className="card-desc">
        {datos.pages} {t('graph_nodes')} · {datos.links} {t('graph_edges')}
      </p>
      {sinHallazgos && <p className="card-desc">{t('health_clean')}</p>}

      {datos.broken_links.length > 0 && (
        <Seccion titulo={t('health_broken')} ayuda={t('health_broken_desc')}>
          {datos.broken_links.map((b) => (
            <li className="row" key={b.target}>
              <div className="row-name">
                <span className="row-title">{b.target}</span>
                <span className="meta">
                  {t('health_cited_by')}{' '}
                  {b.sources.map((s, i) => (
                    <span key={s}>
                      {i > 0 && ', '}
                      <Link to={pagePath(ws, s)}>{s}</Link>
                    </span>
                  ))}
                </span>
              </div>
              <div className="row-actions">
                <Link className="btn btn-sm" to={newPageWithTitlePath(ws, b.target)}>
                  {t('health_write')}
                </Link>
              </div>
            </li>
          ))}
        </Seccion>
      )}

      {datos.orphans.length > 0 && (
        <Seccion titulo={t('health_orphans')} ayuda={t('health_orphans_desc')}>
          {datos.orphans.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
            </li>
          ))}
        </Seccion>
      )}

      {desfasadas.length > 0 && (
        <Seccion titulo={t('health_stale')} ayuda={t('health_stale_desc')}>
          {desfasadas.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
              <span className="meta">
                {p.days_behind} {t('health_days_behind')}
              </span>
            </li>
          ))}
        </Seccion>
      )}

      {duplicados.length > 0 && (
        <Seccion titulo={t('health_duplicates')} ayuda={t('health_duplicates_desc')}>
          {duplicados.map((d) => (
            <li className="row" key={d.a.slug + d.b.slug}>
              <div className="row-name">
                <Link className="row-title" to={pagePath(ws, d.a.slug)}>
                  {d.a.title}
                </Link>
                <Link className="row-title" to={pagePath(ws, d.b.slug)}>
                  {d.b.title}
                </Link>
              </div>
              <span className="meta">{Math.round(d.score * 100)} %</span>
            </li>
          ))}
        </Seccion>
      )}

      {ilegibles.length > 0 && (
        <Seccion titulo={t('health_metadata')} ayuda={t('health_metadata_desc')}>
          {ilegibles.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
            </li>
          ))}
        </Seccion>
      )}

      {dificiles.length > 0 && (
        <Seccion titulo={t('health_readability')} ayuda={t('health_readability_desc')}>
          {dificiles.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
              <span className="meta">
                {[...new Set(p.warnings.map((w) => t('health_' + w.code)))].join(', ')}
              </span>
            </li>
          ))}
        </Seccion>
      )}

      {datos.central.length > 0 && (
        <Seccion titulo={t('health_central')} ayuda={t('health_central_desc')}>
          {datos.central.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
            </li>
          ))}
        </Seccion>
      )}
    </div>
  )
}

function Seccion({ titulo, ayuda, children }) {
  return (
    <section>
      <h2 className="card-title">{titulo}</h2>
      <p className="card-desc">{ayuda}</p>
      <ul className="rows rows--divided">{children}</ul>
    </section>
  )
}
