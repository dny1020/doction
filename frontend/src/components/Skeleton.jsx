import { useEffect, useState } from 'react'
import { useI18n } from '../i18n.jsx'

// A loading placeholder shaped like what is coming, shown only after a delay: one that
// flashes for 80 ms reads as a glitch.
const DELAY = 250

function useVisibleAfterDelay(delay = DELAY) {
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setVisible(true), delay)
    return () => clearTimeout(timer)
  }, [delay])
  return visible
}

// The bars mean nothing to a screen reader, so the wait is also said in words.
function Skeleton({ className, children }) {
  const { t } = useI18n()
  const visible = useVisibleAfterDelay()
  if (!visible) return null
  return (
    <div className="skeleton" role="status">
      <span className="visually-hidden">{t('loading')}</span>
      <div className={className} aria-hidden="true">
        {children}
      </div>
    </div>
  )
}

// Sidebar tree: real row heights and indents, so nothing shifts when the tree arrives.
export function TreeSkeleton({ rows = 7 }) {
  const visible = useVisibleAfterDelay()
  if (!visible) return null
  // Fixed rather than random indents: a tree that dances on every load draws the eye
  // exactly when there is nothing to look at.
  const levels = [0, 0, 1, 1, 2, 0, 1]
  return (
    <div className="skeleton-tree" aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton-row" data-level={levels[i % levels.length]}>
          <span className="skeleton-bar" />
        </div>
      ))}
    </div>
  )
}

// Document body: a headline and paragraphs at the reading column's width.
export function DocumentSkeleton() {
  return (
    <Skeleton className="skeleton-doc">
      <span className="skeleton-bar skeleton-bar--title" />
      <span className="skeleton-bar" />
      <span className="skeleton-bar" />
      <span className="skeleton-bar skeleton-bar--short" />
      <span className="skeleton-bar" />
      <span className="skeleton-bar skeleton-bar--short" />
    </Skeleton>
  )
}

// List rows, for the trash and settings. `inline` is for a list under its own heading.
export function ListSkeleton({ rows = 4, inline = false }) {
  return (
    <Skeleton className={'skeleton-list' + (inline ? ' skeleton-list--inline' : '')}>
      {Array.from({ length: rows }, (_, i) => (
        <span key={i} className="skeleton-bar" />
      ))}
    </Skeleton>
  )
}

// A title over one large area: the editor and the graph.
export function PaneSkeleton() {
  return (
    <Skeleton className="skeleton-pane">
      <span className="skeleton-bar skeleton-bar--title" />
      <span className="skeleton-bar" />
    </Skeleton>
  )
}
