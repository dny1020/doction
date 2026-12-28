import { useEffect, useState } from 'react'
import { useLocation } from 'react-router'
import { headingId } from '../anchors.js'
import { useI18n } from '../i18n.jsx'

// "On this page", from the painted h1–h3. Only the last visible heading in the top band is
// active, so two are never active at once.
export default function Toc({ proseRef, wrapRef, content }) {
  const { t } = useI18n()
  const location = useLocation()
  const [items, setItems] = useState([])
  const [activeId, setActiveId] = useState(null)

  useEffect(() => {
    const prose = proseRef.current
    const wrap = wrapRef.current
    if (!prose || !wrap) return undefined

    // Every heading gets its id, listed below or not: `[[page#Section]]` may point at any.
    const used = {}
    prose.querySelectorAll('h1, h2, h3, h4, h5, h6').forEach((h) => {
      const base = headingId(h.textContent)
      used[base] = (used[base] ?? -1) + 1
      h.id = used[base] ? base + '-' + used[base] : base
    })

    const heads = Array.from(prose.querySelectorAll('h1, h2, h3'))
    if (heads.length < 2) {
      setItems([])
      setActiveId(null)
      wrap.classList.remove('has-toc')
      return undefined
    }

    const built = heads.map((h) => ({
      id: h.id,
      text: h.textContent,
      level: h.tagName.toLowerCase(),
    }))
    setItems(built)
    setActiveId(built[0].id)
    wrap.classList.add('has-toc')

    if (!('IntersectionObserver' in window)) return undefined

    const order = built.map((item) => item.id)
    const visible = new Set()
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) visible.add(entry.target.id)
          else visible.delete(entry.target.id)
        })
        const current = order.filter((id) => visible.has(id))
        if (current.length > 0) setActiveId(current[current.length - 1])
      },
      { rootMargin: '0px 0px -66% 0px', threshold: 0 },
    )
    heads.forEach((h) => observer.observe(h))

    return () => {
      observer.disconnect()
      wrap.classList.remove('has-toc')
    }
  }, [content, proseRef, wrapRef])

  // The browser looks for the fragment before the page has loaded, so it is followed here.
  useEffect(() => {
    if (!location.hash) return
    const id = decodeURIComponent(location.hash.slice(1))
    const heads = proseRef.current?.querySelectorAll('h1, h2, h3, h4, h5, h6') || []
    Array.from(heads)
      .find((h) => h.id === id)
      ?.scrollIntoView()
  }, [content, location, proseRef])

  if (items.length === 0) return null

  return (
    <aside className="toc" aria-label="Table of contents">
      <div className="eyebrow">{t('on_this_page')}</div>
      <nav id="toc-nav">
        {items.map((item) => (
          <a
            key={item.id}
            href={'#' + item.id}
            className={'toc-item toc-' + item.level + (item.id === activeId ? ' active' : '')}
          >
            {item.text}
          </a>
        ))}
      </nav>
    </aside>
  )
}
