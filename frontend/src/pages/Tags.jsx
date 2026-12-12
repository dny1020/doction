import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'
import { api } from '../api.js'
import { useI18n } from '../i18n.jsx'
import { pagePath, wsPath } from '../routes.js'
import { ListSkeleton } from '../components/Skeleton.jsx'
import { useDocumentTitle } from '../useDocumentTitle.js'

// Tags as a way in: every tag with its page count, and the pages under the chosen one.
export default function Tags() {
  const { ws, tag } = useParams()
  const { t } = useI18n()
  const [tags, setTags] = useState(null) // null = cargando
  const [paginas, setPaginas] = useState([])
  useDocumentTitle(tag ? '#' + tag : t('tags'), ws)

  useEffect(() => {
    api
      .get('/api/tags')
      .then(setTags)
      .catch(() => setTags([]))
  }, [ws])

  useEffect(() => {
    if (!tag) {
      setPaginas([])
      return
    }
    api
      .get('/api/tags/' + encodeURIComponent(tag))
      .then(setPaginas)
      .catch(() => setPaginas([]))
  }, [ws, tag])

  if (tags === null) return <ListSkeleton />

  return (
    <div className="settings">
      <h1 className="settings-h1">{tag ? '#' + tag : t('tags')}</h1>
      <p className="card-desc">{t('tags_desc')}</p>

      {tags.length === 0 && <p className="card-desc">{t('tags_empty')}</p>}
      <ul className="tag-list">
        {tags.map((x) => (
          <li key={x.tag}>
            <Link
              className={'tag-chip' + (x.tag === tag ? ' active' : '')}
              to={wsPath(ws, '/tags/' + encodeURIComponent(x.tag))}
            >
              #{x.tag} <span className="meta">{x.pages}</span>
            </Link>
          </li>
        ))}
      </ul>

      {tag && (
        <ul className="rows rows--divided">
          {paginas.map((p) => (
            <li className="row" key={p.slug}>
              <Link className="row-title" to={pagePath(ws, p.slug)}>
                {p.title}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
