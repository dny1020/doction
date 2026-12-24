import { useI18n } from '../i18n.jsx'

// A page's coordinates, set in the margin beside the text (DESIGN.md §13).
export default function PageMeta({ slug, updated, editor }) {
  const { t } = useI18n()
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
    </dl>
  )
}
