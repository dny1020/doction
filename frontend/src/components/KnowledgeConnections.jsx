import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router'
import { api } from '../api.js'
import { useI18n } from '../i18n.jsx'
import { pagePath } from '../routes.js'
import { useConfirm } from './ConfirmDialog.jsx'
import { ListSkeleton } from './Skeleton.jsx'

const empty = { target: '', kind: 'related_to', evidence: '', reference: '' }

export default function KnowledgeConnections({ ws, slug, pages }) {
  const { t, lang } = useI18n()
  const confirm = useConfirm()
  const [data, setData] = useState(null)
  const [proposals, setProposals] = useState([])
  const [next, setNext] = useState(null)
  const [history, setHistory] = useState(null)
  const [historyNext, setHistoryNext] = useState(null)
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const operation = useCallback(
    (name, body = {}) => api.post('/api/knowledge/' + name, { workspace: ws, slug, ...body }),
    [ws, slug],
  )
  const load = useCallback(async () => {
    const [graph, pending] = await Promise.all([
      operation('get_knowledge_subgraph', { depth: 1 }),
      operation('list_knowledge_relation_proposals'),
    ])
    setData(graph)
    setProposals(pending.proposals)
    setNext(pending.next_offset)
  }, [operation])
  useEffect(() => {
    let active = true
    Promise.all([
      operation('get_knowledge_subgraph', { depth: 1 }),
      operation('list_knowledge_relation_proposals'),
    ])
      .then(([graph, pending]) => {
        if (active) {
          setData(graph)
          setProposals(pending.proposals)
          setNext(pending.next_offset)
        }
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
    return () => {
      active = false
    }
  }, [operation])

  async function mutate(name, body) {
    setBusy(true)
    setError(null)
    try {
      await operation(name, body)
      await load()
      setForm(null)
      setHistory(null)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }
  async function readHistory(offset = 0) {
    setBusy(true)
    setError(null)
    try {
      const result = await operation('get_knowledge_relation_history', { offset })
      setHistory((old) => (offset ? [...old, ...result.history] : result.history))
      setHistoryNext(result.next_offset)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }
  async function moreProposals() {
    setBusy(true)
    setError(null)
    try {
      const result = await operation('list_knowledge_relation_proposals', { offset: next })
      setProposals((old) => [...old, ...result.proposals])
      setNext(result.next_offset)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }
  const label = (kind) => data?.catalogue.find((r) => r.kind === kind)?.labels[lang] || kind
  const title = (target) => pages.find((p) => p.slug === target)?.title || target
  const edges =
    data?.edges.filter((e) => e.origin === 'typed' && (e.source === slug || e.target === slug)) ||
    []
  return (
    <section className="knowledge-connections" aria-labelledby="connections-title">
      <div className="connections-heading">
        <h2 id="connections-title">{t('connections')}</h2>
        <div className="row-actions">
          <button
            className="btn btn-sm"
            type="button"
            disabled={busy}
            onClick={() => setForm({ ...empty })}
          >
            {t('connection_add')}
          </button>
          <button
            className="btn btn-sm"
            type="button"
            disabled={busy}
            onClick={() => readHistory()}
          >
            {t('history')}
          </button>
        </div>
      </div>
      {error && (
        <p role="alert" className="auth-error">
          {error}{' '}
          <button
            type="button"
            className="btn btn-sm"
            disabled={busy}
            onClick={() =>
              load()
                .then(() => setError(null))
                .catch((e) => setError(e.message))
            }
          >
            {t('retry')}
          </button>
        </p>
      )}
      {!data && !error && <ListSkeleton rows={2} inline />}
      {data && !edges.length && <p className="muted">{t('connections_empty')}</p>}
      {data?.truncated && <p className="muted">{t('connections_truncated')}</p>}
      <ul className="connection-list">
        {edges.map((edge) => (
          <li key={edge.id}>
            <p>
              <Link to={pagePath(ws, edge.source)}>{title(edge.source)}</Link>
              <span className="connection-label">{label(edge.kind)}</span>
              <Link to={pagePath(ws, edge.target)}>{title(edge.target)}</Link>
            </p>
            {edge.kind === 'supersedes' && edge.target === slug && (
              <p role="note" className="connection-warning">
                {t('connection_superseded')}
              </p>
            )}
            <details>
              <summary>{t('connection_evidence')}</summary>
              <p>{edge.evidence || t('connection_no_evidence')}</p>
              {edge.evidence_missing && (
                <p role="note" className="connection-warning">
                  {t('connection_evidence_missing')}
                </p>
              )}
              {edge.provenance?.revision && (
                <p className="meta">
                  {t('revision')} {edge.provenance.revision}
                  {edge.provenance.section ? ' · ' + edge.provenance.section : ''}
                </p>
              )}
              {edge.provenance?.reference && (
                <p className="connection-reference">{edge.provenance.reference}</p>
              )}
            </details>
            {edge.source === slug && (
              <div className="row-actions">
                <button
                  className="btn btn-sm"
                  type="button"
                  disabled={busy}
                  onClick={() => setForm({ ...edge, reference: edge.provenance?.reference || '' })}
                >
                  {t('edit')}
                </button>
                <button
                  className="btn btn-sm"
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    if (
                      await confirm(t('connection_remove_confirm'), {
                        danger: true,
                        confirmLabel: t('delete'),
                      })
                    )
                      mutate('remove_knowledge_relation', { relation_id: edge.id })
                  }}
                >
                  {t('delete')}
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {form && (
        <form
          className="connection-form"
          onSubmit={(e) => {
            e.preventDefault()
            mutate(form.id ? 'update_knowledge_relation' : 'relate_knowledge', {
              target: form.target,
              kind: form.kind,
              evidence: form.evidence,
              provenance: { reference: form.reference },
              ...(form.id ? { relation_id: form.id, expected_revision: form.revision } : {}),
            })
          }}
        >
          <label>
            {t('connection_target')}
            <input
              className="field"
              list="connection-targets"
              value={form.target}
              required
              onChange={(e) => setForm({ ...form, target: e.target.value })}
            />
          </label>
          <datalist id="connection-targets">
            {pages
              .filter((p) => p.slug !== slug)
              .map((p) => (
                <option key={p.slug} value={p.slug}>
                  {p.title}
                </option>
              ))}
          </datalist>
          <label>
            {t('connection_kind')}
            <select
              aria-label={t('connection_kind')}
              className="field"
              value={form.kind}
              onChange={(e) => setForm({ ...form, kind: e.target.value })}
            >
              {data?.catalogue.map((r) => (
                <option key={r.kind} value={r.kind}>
                  {r.labels[lang]}
                </option>
              ))}
            </select>
          </label>
          <label className="connection-wide">
            {t('connection_evidence')}
            <textarea
              className="field"
              value={form.evidence}
              maxLength={4000}
              required
              onChange={(e) => setForm({ ...form, evidence: e.target.value })}
            />
          </label>
          <label className="connection-wide">
            {t('connection_reference')}
            <input
              className="field"
              value={form.reference}
              maxLength={2000}
              onChange={(e) => setForm({ ...form, reference: e.target.value })}
            />
          </label>
          <div className="row-actions">
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {t('save')}
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => setForm(null)}>
              {t('cancel')}
            </button>
          </div>
        </form>
      )}
      {proposals.length > 0 && (
        <div className="connection-proposals">
          <h3>{t('connection_proposals')}</h3>
          <ul className="connection-list">
            {proposals.map((p) => (
              <li key={p.id}>
                <p>
                  <Link to={pagePath(ws, p.source)}>{title(p.source)}</Link>
                  <span className="connection-label">{label(p.kind)}</span>
                  <Link to={pagePath(ws, p.target)}>{title(p.target)}</Link>
                </p>
                <p>{p.evidence}</p>
                <div className="row-actions">
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() =>
                      mutate('resolve_knowledge_relation_proposal', {
                        proposal_id: p.id,
                        status: 'accepted',
                      })
                    }
                  >
                    {t('accept')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={busy}
                    onClick={() =>
                      mutate('resolve_knowledge_relation_proposal', {
                        proposal_id: p.id,
                        status: 'rejected',
                      })
                    }
                  >
                    {t('reject')}
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {next !== null && (
            <button className="btn" type="button" disabled={busy} onClick={moreProposals}>
              {t('load_more')}
            </button>
          )}
        </div>
      )}
      {history && (
        <div>
          <h3>{t('connection_history')}</h3>
          {!history.length && <p>{t('connections_empty')}</p>}
          <ul className="connection-list">
            {history.map((h) => (
              <li key={h.id}>
                <p>
                  {t('connection_action_' + h.action)} · {title(h.source)} → {title(h.target)}
                </p>
                <p className="meta">
                  {h.actor} · {h.recorded_at}
                </p>
                <details>
                  <summary>{t('connection_evidence')}</summary>
                  <p>
                    {h.snapshot.evidence ||
                      h.snapshot.after?.evidence ||
                      t('connection_no_evidence')}
                  </p>
                </details>
              </li>
            ))}
          </ul>
          {historyNext !== null && (
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => readHistory(historyNext)}
            >
              {t('load_more')}
            </button>
          )}
        </div>
      )}
    </section>
  )
}
