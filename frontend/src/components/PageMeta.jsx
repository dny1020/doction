import { useI18n } from '../i18n.jsx'

// A page's coordinates, set in the margin beside the text (DESIGN.md §13).
export default function PageMeta({ slug, updated, editor, origins, trust, onVerify, verifying }) {
  const { t } = useI18n()
  const checked = trust.verified_at ? ' · ' + trust.verified_at.slice(0, 10) : ''
  const warnings = [trust.freshness, trust.validity].filter((state) =>
    ['stale', 'expired', 'not_yet', 'malformed'].includes(state),
  )
  return (
    <dl className="page-meta-list">
      <div>
        <dt>{t('page_label')}</dt>
        <dd>{slug}</dd>
      </div>
      <div>
        <dt>{t('updated')}</dt>
        <dd>{updated}</dd>
      </div>
      {editor && (
        <div>
          <dt>{t('by')}</dt>
          <dd>{editor}</dd>
        </div>
      )}
      {origins.map((origin) => (
        <div key={origin.sha256 + origin.imported_at} title={'SHA-256 ' + origin.sha256}>
          <dt>{t('origin')}</dt>
          <dd>{origin.filename}</dd>
        </div>
      ))}
      <div>
        <dt>{t('trust_label')}</dt>
        <dd>
          {t('trust_' + trust.tier)}
          {checked}
          {[...new Set(warnings)].map((state) => ' · ' + t('trust_' + state))}
        </dd>
        {trust.tier !== 'human-reviewed' && (
          <button className="btn btn-sm" type="button" onClick={onVerify} disabled={verifying}>
            {t('trust_mark')}
          </button>
        )}
      </div>
    </dl>
  )
}
