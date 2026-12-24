import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, useNavigate, useParams } from 'react-router'
import {
  Activity,
  Bell,
  Check,
  ChevronsUpDown,
  Hash,
  Share2,
  LogOut,
  PanelLeftClose,
  Plus,
  Search,
  Settings,
  Terminal,
  Trash2,
  X,
} from 'lucide-react'
import { useAuth } from '../auth.jsx'
import { useI18n } from '../i18n.jsx'
import { api, isAbort } from '../api.js'
import { avatarColor, avatarLetter } from '../avatar.js'
import { newPagePath, pagePath, wsPath } from '../routes.js'
import LanguageToggle from './LanguageToggle.jsx'
import ThemeToggle from './ThemeToggle.jsx'
import PageTree from './PageTree.jsx'
import { TreeSkeleton } from './Skeleton.jsx'

// Brand, workspace picker, live search, page tree, new-page button, and at the bottom
// the theme toggle and user menu.
export default function Sidebar({
  ws,
  pages,
  types,
  pagesReady,
  pagesError,
  onReload,
  onCollapse,
}) {
  const { user, logout } = useAuth()
  const { t } = useI18n()
  const navigate = useNavigate()
  const params = useParams()

  const [query, setQuery] = useState('')
  const [results, setResults] = useState(null) // null shows the tree; [] means no matches
  const [wsOpen, setWsOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)

  const wsRef = useRef(null)
  const avatarRef = useRef(null)

  // The active page's slug, from the route, to highlight it in the tree.
  const activeSlug = params.slug || null

  // Live search, debounced so it does not hit the API on every keystroke.
  useEffect(() => {
    const q = query.trim()
    if (!q) {
      setResults(null)
      return
    }
    const controller = new AbortController()
    const timer = setTimeout(() => {
      api
        .get('/api/search?mode=hybrid&q=' + encodeURIComponent(q), controller.signal)
        .then(setResults)
        .catch((e) => {
          // Without this an earlier slow response could land after the next one and
          // leave results for something else on screen.
          if (!isAbort(e)) setResults([])
        })
    }, 200)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [query])

  // Closes the dropdowns on a click outside them.
  useEffect(() => {
    function onDocClick(event) {
      if (wsRef.current && !wsRef.current.contains(event.target)) setWsOpen(false)
      if (avatarRef.current && !avatarRef.current.contains(event.target)) setMenuOpen(false)
    }
    document.addEventListener('click', onDocClick)
    return () => document.removeEventListener('click', onDocClick)
  }, [])

  function switchWorkspace(slug) {
    setWsOpen(false)
    navigate(wsPath(slug))
    // The server remembers the last one so a bare `/` comes back here. Not awaited: the
    // URL is what decides, and a failure loses only that memory.
    api.post('/api/workspaces/' + slug + '/switch').catch(() => {})
  }

  async function onLogout() {
    await logout()
    navigate('/login')
  }

  const active = user ? user.workspaces.find((w) => w.slug === ws) : null
  const letter = user ? avatarLetter(user.display_name, user.email) : '?'

  return (
    <aside className="sidebar" aria-label="Sidebar">
      <div className="sidebar-head">
        <Link className="brand" to="/">
          <Terminal className="brand-icon lucide" size={20} />
          doction
        </Link>
        <button
          className="sidebar-toggle"
          type="button"
          onClick={onCollapse}
          aria-label={t('hide_sidebar')}
          title={t('hide_sidebar')}
        >
          <PanelLeftClose size={16} />
        </button>
      </div>

      {user && user.workspaces.length > 0 && (
        <div className="workspace-wrap">
          <div
            className="ws-select"
            ref={wsRef}
            onKeyDown={(e) => closeOnEscape(e, wsOpen, setWsOpen)}
          >
            <button
              className="ws-trigger"
              type="button"
              aria-expanded={wsOpen}
              aria-controls="ws-menu"
              onClick={() => setWsOpen(!wsOpen)}
            >
              <span className="ws-swatch" aria-hidden="true" />
              <span className="ws-trigger-label">{active ? active.name : '—'}</span>
              <ChevronsUpDown className="ws-trigger-icon lucide" size={15} />
            </button>
            <div
              id="ws-menu"
              className={'ws-menu' + (wsOpen ? ' open' : '')}
              // Closed it is only invisible; `inert` keeps its items out of the tab order.
              inert={!wsOpen}
            >
              <div className="ws-menu-list">
                {user.workspaces.map((w) => (
                  <button
                    key={w.slug}
                    type="button"
                    className={'ws-option' + (w.slug === ws ? ' active' : '')}
                    onClick={() => switchWorkspace(w.slug)}
                  >
                    <span className="ws-option-name">{w.name}</span>
                    <Check className="ws-option-check lucide" size={14} />
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      <div className="search-wrap">
        <div className="search-field">
          <Search className="lucide" size={15} />
          <input
            id="sidebar-search"
            type="search"
            placeholder={t('search_placeholder')}
            autoComplete="off"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {query && (
            <button
              className="search-clear"
              type="button"
              onClick={() => setQuery('')}
              aria-label={t('clear_search')}
            >
              <X size={14} />
            </button>
          )}
        </div>
        {results !== null && (
          <div id="search-results">
            {results.length > 0 ? (
              <ul className="rows results">
                {results.map((r) => (
                  <li className="row" key={r.slug}>
                    <span className="row-name">
                      <Link to={pagePath(ws, r.slug)} onClick={() => setQuery('')}>
                        {r.title}
                      </Link>
                      <Snippet parts={r.parts} text={r.snippet} />
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="no-results">
                <p className="muted">
                  {t('no_matches')} “{query}”.
                </p>
                <Link className="btn btn-sm" to={newPagePath(ws)} onClick={() => setQuery('')}>
                  {t('create_this_page')}
                </Link>
              </div>
            )}
          </div>
        )}
      </div>

      <nav className="side-links" aria-label="Workspace">
        <NavLink className="side-link" to={wsPath(ws, '/reminders')}>
          <Bell className="lucide" size={16} /> {t('reminders')}
        </NavLink>
        <NavLink className="side-link" to={wsPath(ws, '/graph')}>
          <Share2 className="lucide" size={16} /> {t('graph')}
        </NavLink>
        <NavLink className="side-link" to={wsPath(ws, '/tags')}>
          <Hash className="lucide" size={16} /> {t('tags')}
        </NavLink>
        <NavLink className="side-link" to={wsPath(ws, '/health')}>
          <Activity className="lucide" size={16} /> {t('health')}
        </NavLink>
      </nav>

      {results === null && (
        <>
          <div className="sidebar-group">
            <span className="eyebrow">{t('pages')}</span>
            <Link
              className="icon-btn"
              to={newPagePath(ws)}
              aria-label={t('new_page')}
              title={t('new_page')}
            >
              <Plus className="lucide" size={16} />
            </Link>
          </div>
          <nav className="page-list">
            {pagesError ? (
              <p className="muted" role="alert">
                {t('tree_error')}{' '}
                <button className="btn btn-sm" type="button" onClick={onReload}>
                  {t('retry')}
                </button>
              </p>
            ) : !pagesReady ? (
              <TreeSkeleton />
            ) : pages.length > 0 ? (
              <PageTree
                ws={ws}
                pages={pages}
                types={types}
                activeSlug={activeSlug}
                onReload={onReload}
              />
            ) : (
              <p className="muted">{t('no_pages_yet')}</p>
            )}
          </nav>
        </>
      )}

      <div className="sidebar-foot">
        <div className="sidebar-user">
          <div className="sidebar-controls">
            <LanguageToggle />
            <ThemeToggle />
          </div>
          <div
            className="avatar-wrap"
            ref={avatarRef}
            onKeyDown={(e) => closeOnEscape(e, menuOpen, setMenuOpen)}
          >
            <button
              className="avatar"
              type="button"
              onClick={() => setMenuOpen(!menuOpen)}
              title={user ? user.email : ''}
              aria-label={t('account_menu')}
              aria-expanded={menuOpen}
              aria-controls="account-menu"
              style={user ? { background: avatarColor(user) } : undefined}
            >
              {letter}
            </button>
            <div
              id="account-menu"
              className={'avatar-menu' + (menuOpen ? ' open' : '')}
              inert={!menuOpen}
            >
              {user && user.display_name && (
                <div className="avatar-menu-name">{user.display_name}</div>
              )}
              {user && <div className="avatar-menu-email">{user.email}</div>}
              <div className="avatar-menu-divider" />
              <Link className="avatar-menu-item" to="/settings" onClick={() => setMenuOpen(false)}>
                <Settings size={14} /> {t('settings')}
              </Link>
              <Link
                className="avatar-menu-item"
                to={wsPath(ws, '/trash')}
                onClick={() => setMenuOpen(false)}
              >
                <Trash2 size={14} /> {t('trash')}
              </Link>
              <div className="avatar-menu-divider" />
              <button className="avatar-menu-item" type="button" onClick={onLogout}>
                <LogOut size={14} /> {t('log_out')}
              </button>
            </div>
          </div>
        </div>
      </div>
    </aside>
  )
}

// Esc inside an open dropdown closes it and returns focus to its trigger, which is the
// first button in every dropdown's wrapper. Shared by the four dropdowns in the shell.
export function closeOnEscape(event, open, setOpen) {
  if (event.key !== 'Escape' || !open) return
  setOpen(false)
  event.currentTarget.querySelector('button')?.focus()
}

// A result's snippet arrives already split into spans by the server: the matching ones
// go in <mark> and the rest as text. Nothing from the server is painted as markup.
export function Snippet({ parts, text }) {
  if (!parts || parts.length === 0) return <p className="snippet">{text}</p>
  return (
    <p className="snippet">
      {parts.map((part, i) => (part.match ? <mark key={i}>{part.text}</mark> : part.text))}
    </p>
  )
}
