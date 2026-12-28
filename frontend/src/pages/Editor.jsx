import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Link,
  useBlocker,
  useNavigate,
  useOutletContext,
  useParams,
  useSearchParams,
} from 'react-router'
import { api, withWorkspace } from '../api.js'
import { useI18n } from '../i18n.jsx'
import { useToast } from '../components/Toast.jsx'
import BusyButton from '../components/BusyButton.jsx'
import { useConfirm } from '../components/ConfirmDialog.jsx'
import { PaneSkeleton } from '../components/Skeleton.jsx'
import { followFootnote, renderMarkdown } from '../markdown.js'
import { enhanceProse } from '../prose.js'
import { pagePath, wsPath } from '../routes.js'
import { clearDraft, readDraft, writeDraft } from '../drafts.js'
import { useDocumentTitle } from '../useDocumentTitle.js'
import { DOCUMENT_TYPES, documentType, withDocumentType } from '../documentType.js'
import { completarWikilink, consultaWikilink, sugerencias } from '../wikilinkSuggest.js'

// Split editor: markdown source left, live preview right. `mode` is "new" or "edit".
export default function Editor({ mode }) {
  const isEdit = mode === 'edit'
  const { t, lang } = useI18n()
  const { slug } = useParams()
  const [searchParams] = useSearchParams()
  const parentSlug = searchParams.get('parent') || ''
  // A wikilink to a page that does not exist arrives with its target as the title.
  const seededTitle = searchParams.get('title') || ''
  const { ws, pages, reloadPages } = useOutletContext()
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const textareaRef = useRef(null)
  const formRef = useRef(null)
  const previewRef = useRef(null)

  const slugSet = useMemo(() => new Set(pages.map((p) => p.slug)), [pages])
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [loaded, setLoaded] = useState(!isEdit) // nothing to load in "new" mode
  const [busy, setBusy] = useState(false)
  const [uploading, setUploading] = useState(null) // i18n key of the upload in flight
  const [error, setError] = useState(null)
  const [revision, setRevision] = useState(null)
  const [conflict, setConflict] = useState(false)
  const [relations, setRelations] = useState([])
  // Files imported into this text; the page keeps their names and hashes when saved.
  const [sourceDocuments, setSourceDocuments] = useState([])
  const [catalogue, setCatalogue] = useState([])
  useEffect(() => {
    let active = true
    api
      .post('/api/knowledge/get_relation_catalogue', { workspace: ws })
      .then((d) => {
        if (active) setCatalogue(d.relations)
      })
      .catch((e) => {
        if (active) setError(e.message)
      })
    return () => {
      active = false
    }
  }, [ws])
  // A save that failed on a dead network is not one the server rejected: the first is
  // retried when it returns, the second has to be read.
  const [offline, setOffline] = useState(false)
  // A local draft from an earlier session, offered for restore.
  const [draft, setDraft] = useState(null)
  // The markdown the preview is painting: debounced behind what is typed, so a long
  // document is not re-rendered on every keystroke.
  const [preview, setPreview] = useState('')
  // Only matters on mobile, where the split stacks; the toggle is hidden above 820px.
  const [showPreview, setShowPreview] = useState(false)

  // Unsaved-changes guard, compared against what was loaded. Refs and not state, because
  // the blocker and beforeunload are evaluated outside the render cycle.
  const initialRef = useRef({ title: '', content: '' })
  const currentRef = useRef({ title: '', content: '' })
  currentRef.current = { title, content }
  const relationsRef = useRef(relations)
  relationsRef.current = relations
  const isEditRef = useRef(isEdit)
  isEditRef.current = isEdit
  const savedRef = useRef(false) // true after a save, so navigation stops being blocked

  function isDirty() {
    if (savedRef.current) return false
    return (
      currentRef.current.title !== initialRef.current.title ||
      currentRef.current.content !== initialRef.current.content ||
      (!isEditRef.current && relationsRef.current.length > 0)
    )
  }

  // In edit mode, load the current title and content.
  useEffect(() => {
    if (!isEdit) return
    api
      .get('/api/pages/' + slug)
      .then((page) => {
        setRevision(page.revision)
        setTitle(page.title)
        setContent(page.content)
        setPreview(page.content)
        initialRef.current = { title: page.title, content: page.content }
        const saved = readDraft(ws, slug)
        if (saved && (saved.title !== page.title || saved.content !== page.content)) {
          setDraft(saved)
        }
        setLoaded(true)
      })
      .catch((e) => {
        setError(e.message)
        setLoaded(true)
      })
  }, [isEdit, slug, ws])

  // A half-written new page leaves a draft too.
  useEffect(() => {
    if (isEdit) return
    const saved = readDraft(ws, null)
    if (saved && (saved.title || saved.content || saved.relations?.length)) setDraft(saved)
  }, [isEdit, ws])

  // A broken wikilink prefills the title (never over a draft) and moves the unsaved
  // baseline, so leaving untouched does not ask to discard changes.
  useEffect(() => {
    if (isEdit || !seededTitle) return
    setTitle((current) => {
      if (current) return current
      initialRef.current = { ...initialRef.current, title: seededTitle }
      return seededTitle
    })
  }, [isEdit, seededTitle])

  // Write the draft on a debounce, not on every keystroke.
  useEffect(() => {
    if (!loaded || savedRef.current || draft) return
    if (
      title === initialRef.current.title &&
      content === initialRef.current.content &&
      !relations.length
    )
      return
    const timer = setTimeout(
      () => writeDraft(ws, slug, { title, content, relations, revision, sourceDocuments }),
      600,
    )
    return () => clearTimeout(timer)
  }, [ws, slug, title, content, relations, revision, sourceDocuments, loaded, draft])

  // The preview is debounced too: without it, typing in a long document re-renders all
  // of the markdown on every keypress and it shows.
  useEffect(() => {
    const timer = setTimeout(() => setPreview(content), 150)
    return () => clearTimeout(timer)
  }, [content])

  const previewHtml = useMemo(
    () => renderMarkdown(preview, { ws, slugs: slugSet }),
    [preview, ws, slugSet],
  )

  // While editing, the document title follows the field, so a rename shows in the tab
  // before it is saved.
  useDocumentTitle(title ? t('edit') + ': ' + title : t('new_page'), ws)

  // The preview runs the same enhancements as the reading view, so the editor and the
  // reader never show two different things for one document.
  useEffect(() => {
    enhanceProse(previewRef.current)
  }, [previewHtml])

  // In-app navigation with unsaved changes asks for confirmation.
  const blocker = useBlocker(() => isDirty())
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    confirm(t('unsaved_changes'), { confirmLabel: t('discard'), danger: true }).then((leave) => {
      if (leave) blocker.proceed()
      else blocker.reset()
    })
  }, [blocker, confirm, t])

  // Closing or reloading the tab with unsaved changes gets the browser's own prompt.
  useEffect(() => {
    function onBeforeUnload(event) {
      if (!isDirty()) return
      event.preventDefault()
      event.returnValue = '' // Chrome needs it to show the prompt
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [])

  // ⌘S / Ctrl-S saves, and so does ⌘Enter. The global shortcut
  // listener ignores text fields on purpose, so this one lives here; requestSubmit goes
  // through the form's validation.
  useEffect(() => {
    function onKey(event) {
      if (!(event.metaKey || event.ctrlKey)) return
      // ⌘Enter only from inside this form, not from a dialog open over the editor.
      const isEnter = event.key === 'Enter' && formRef.current?.contains(event.target)
      if (event.key === 's' || event.key === 'S' || isEnter) {
        event.preventDefault()
        formRef.current?.requestSubmit()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  async function onSave(event) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      let targetSlug = slug
      if (isEdit) {
        await api.put('/api/pages/' + slug, {
          title,
          content,
          expected_revision: revision,
          source_documents: sourceDocuments,
        })
      } else {
        const body = { title, content, relations, source_documents: sourceDocuments }
        if (parentSlug) body.parent_slug = parentSlug
        const created = await api.post('/api/pages', body)
        targetSlug = created.slug
      }
      savedRef.current = true
      clearDraft(ws, isEdit ? slug : null)
      setOffline(false)
      reloadPages()
      navigate(pagePath(ws, targetSlug))
    } catch (e) {
      // The draft stays: this is exactly when it is needed.
      setConflict(e.status === 409)
      setOffline(Boolean(e.offline))
      setError(e.status === 401 ? t('session_expired') : e.offline ? t('offline_desc') : e.message)
      setBusy(false)
    }
  }

  function restoreDraft() {
    setTitle(draft.title)
    setContent(draft.content)
    setRelations(draft.relations || [])
    setSourceDocuments(draft.sourceDocuments || [])
    if (isEdit && draft.revision) setRevision(draft.revision)
    setDraft(null)
  }

  function discardDraft() {
    clearDraft(ws, isEdit ? slug : null)
    setDraft(null)
  }

  // [[ opens a list of pages to link; arrows move, Enter or Tab accept, Escape closes.
  const [consulta, setConsulta] = useState(null)
  const [elegida, setElegida] = useState(0)
  const opciones = useMemo(
    () => (consulta ? sugerencias(pages, consulta.consulta) : []),
    [pages, consulta],
  )

  function onChangeContenido(event) {
    const { value, selectionStart } = event.target
    setContent(value)
    setConsulta(consultaWikilink(value, selectionStart))
    setElegida(0)
  }

  function elegirOpcion(pagina) {
    const el = textareaRef.current
    const resultado = completarWikilink(content, consulta, el.selectionStart, pagina.slug)
    setContent(resultado.texto)
    setConsulta(null)
    // The caret can only move once React has put the new text in the textarea.
    setTimeout(() => {
      el.focus()
      el.setSelectionRange(resultado.cursor, resultado.cursor)
    }, 0)
  }

  function onKeyDownContenido(event) {
    if (opciones.length === 0) return
    if (event.key === 'ArrowDown') setElegida((elegida + 1) % opciones.length)
    else if (event.key === 'ArrowUp') setElegida((elegida - 1 + opciones.length) % opciones.length)
    else if (event.key === 'Enter' || event.key === 'Tab') elegirOpcion(opciones[elegida])
    else if (event.key === 'Escape') setConsulta(null)
    else return
    event.preventDefault()
  }

  // Reads the caret when the upload lands and updates from the latest text, so whatever
  // was typed while the upload was in flight is kept.
  function insertAtCursor(text) {
    const el = textareaRef.current
    setContent((prev) =>
      el ? prev.slice(0, el.selectionStart) + text + prev.slice(el.selectionEnd) : prev + text,
    )
  }

  // Uploads an image to /api/uploads and inserts ![](url). Shared by paste and drop.
  async function uploadImage(file) {
    const form = new FormData()
    form.append('file', file, file.name || 'pasted.png')
    setUploading('img_uploading')
    try {
      // A bare fetch with FormData, so the workspace has to be added by hand.
      const res = await fetch(withWorkspace('/api/uploads'), {
        method: 'POST',
        body: form,
        credentials: 'same-origin',
      })
      let data = null
      try {
        data = await res.json()
      } catch {
        data = null
      }
      if (res.ok && data && data.url) {
        insertAtCursor('![](' + data.url + ')')
        toast(t('img_uploaded'))
      } else {
        toast((data && data.detail) || t('img_upload_failed'), 'error')
      }
    } catch {
      toast(t('img_upload_failed'), 'error')
    } finally {
      setUploading(null)
    }
  }

  // Converts a PDF, docx... on the server and puts the markdown in the editor, where the
  // author reads it before saving: nothing is created until then.
  async function importDocument(file) {
    const form = new FormData()
    form.append('file', file, file.name)
    setUploading('import_running')
    try {
      const res = await fetch(withWorkspace('/api/import'), {
        method: 'POST',
        body: form,
        credentials: 'same-origin',
      })
      let data = null
      try {
        data = await res.json()
      } catch {
        data = null
      }
      if (res.ok && data) {
        if (!title.trim()) setTitle(data.title)
        insertAtCursor(data.markdown)
        setSourceDocuments((prev) => [...prev, data.source_document_id])
        const repeated = data.existing_pages.map((page) => page.title).join(', ')
        const notices = data.warnings.map((w) => t('import_' + w.code) + ' ' + w.detail)
        if (repeated) notices.unshift(t('import_repeated') + ' ' + repeated)
        toast([t('import_done'), ...notices].join(' '))
      } else {
        toast((data && data.detail) || t('import_failed'), 'error')
      }
    } catch {
      toast(t('import_failed'), 'error')
    } finally {
      setUploading(null)
    }
  }

  async function onPaste(event) {
    const items = event.clipboardData ? Array.from(event.clipboardData.items) : []
    for (const item of items) {
      if (item.type && item.type.indexOf('image/') === 0) {
        event.preventDefault()
        const file = item.getAsFile()
        if (file) await uploadImage(file)
      }
    }
  }

  // Dropped files are taken over and only images uploaded; left to the browser, a dropped
  // file would navigate away from the editor. Dragging text keeps the native behaviour.
  function hasFiles(event) {
    return Array.from(event.dataTransfer?.types || []).includes('Files')
  }

  async function onDrop(event) {
    if (!hasFiles(event)) return
    event.preventDefault()
    for (const file of Array.from(event.dataTransfer.files)) {
      if (file.type.startsWith('image/')) await uploadImage(file)
      else await importDocument(file)
    }
  }

  async function onPickDocument(event) {
    const file = event.target.files[0]
    event.target.value = ''
    if (file) await importDocument(file)
  }

  if (!loaded) return <PaneSkeleton />

  return (
    <form className="editor" onSubmit={onSave} ref={formRef}>
      <div className="editor-bar">
        <input
          className="field field--bare title-input"
          type="text"
          placeholder={t('title')}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          required
          autoFocus
        />
        <div className="editor-actions">
          {uploading && (
            <span className="meta" role="status">
              {t(uploading)}
            </span>
          )}
          <label className="btn">
            {t('import_document')}
            <input
              type="file"
              hidden
              disabled={Boolean(uploading)}
              accept=".pdf,.docx,.odt,.rtf,.epub,.pptx,.xlsx,.csv"
              onChange={onPickDocument}
            />
          </label>
          <button
            className="btn editor-preview-toggle"
            type="button"
            onClick={() => setShowPreview((v) => !v)}
          >
            {showPreview ? t('write') : t('preview')}
          </button>
          <Link className="btn" to={isEdit ? pagePath(ws, slug) : wsPath(ws)}>
            {t('cancel')}
          </Link>
          <BusyButton
            className="btn btn-primary"
            type="submit"
            disabled={busy}
            busy={busy}
            busyLabel={t('saving')}
          >
            {isEdit ? t('save') : t('create')}
          </BusyButton>
        </div>
      </div>
      <details className="editor-knowledge">
        <summary>{t('document_properties')}</summary>
        <label>
          {t('document_type')}
          <select
            className="field"
            value={documentType(content)}
            onChange={(e) => setContent(withDocumentType(content, e.target.value))}
          >
            <option value="">{t('document_untyped')}</option>
            {documentType(content) && !DOCUMENT_TYPES.includes(documentType(content)) && (
              <option>{documentType(content)}</option>
            )}
            {DOCUMENT_TYPES.map((type) => (
              <option key={type}>{type}</option>
            ))}
          </select>
        </label>
        {!isEdit && (
          <>
            <p className="muted">{t('initial_connections_hint')}</p>
            {relations.map((r, index) => (
              <div className="initial-connection" key={index}>
                <label>
                  {t('connection_kind')}
                  <select
                    className="field"
                    value={r.kind}
                    onChange={(e) =>
                      setRelations(
                        relations.map((x, i) => (i === index ? { ...x, kind: e.target.value } : x)),
                      )
                    }
                  >
                    {catalogue.map((c) => (
                      <option value={c.kind} key={c.kind}>
                        {c.labels[lang]}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  {t('connection_target')}
                  <input
                    className="field"
                    list="initial-targets"
                    required
                    value={r.target}
                    onChange={(e) =>
                      setRelations(
                        relations.map((x, i) =>
                          i === index ? { ...x, target: e.target.value } : x,
                        ),
                      )
                    }
                  />
                </label>
                <label>
                  {t('connection_evidence')}
                  <input
                    className="field"
                    required
                    maxLength={4000}
                    value={r.evidence}
                    onChange={(e) =>
                      setRelations(
                        relations.map((x, i) =>
                          i === index ? { ...x, evidence: e.target.value } : x,
                        ),
                      )
                    }
                  />
                </label>
                <button
                  className="btn"
                  type="button"
                  onClick={() => setRelations(relations.filter((_, i) => i !== index))}
                >
                  {t('delete')}
                </button>
              </div>
            ))}
            <datalist id="initial-targets">
              {pages.map((p) => (
                <option key={p.slug} value={p.slug}>
                  {p.title}
                </option>
              ))}
            </datalist>
            <button
              className="btn"
              type="button"
              onClick={() =>
                setRelations([
                  ...relations,
                  {
                    kind:
                      documentType(content) === 'Decision'
                        ? 'belongs_to'
                        : documentType(content) === 'Incident'
                          ? 'affects'
                          : 'related_to',
                    target: '',
                    evidence: '',
                  },
                ])
              }
            >
              {t('connection_add')}
            </button>
          </>
        )}
        {isEdit && <p className="muted">{t('edit_connections_hint')}</p>}
      </details>
      {conflict && (
        <div className="editor-notice" role="alert">
          <p>{t('editor_conflict')}</p>
          <Link className="btn" to={pagePath(ws, slug)} target="_blank" rel="noopener noreferrer">
            {t('view_current')}
          </Link>
          <button
            className="btn"
            type="button"
            onClick={async () => {
              try {
                const current = await api.get('/api/pages/' + slug)
                setRevision(current.revision)
                setConflict(false)
              } catch (e) {
                setError(e.message)
              }
            }}
          >
            {t('editor_merge_reviewed')}
          </button>
        </div>
      )}
      {draft && (
        <div className="editor-notice">
          <span>{t('draft_found')}</span>
          <span className="editor-notice-actions">
            <button className="btn btn-sm btn-primary" type="button" onClick={restoreDraft}>
              {t('draft_restore')}
            </button>
            <button className="btn btn-sm" type="button" onClick={discardDraft}>
              {t('draft_discard')}
            </button>
          </span>
        </div>
      )}
      {offline && (
        <div className="editor-notice editor-notice--warn">
          <span>{t('offline_title')}</span>
          <span className="editor-notice-actions">
            <button
              className="btn btn-sm"
              type="button"
              onClick={() => formRef.current?.requestSubmit()}
            >
              {t('retry')}
            </button>
          </span>
        </div>
      )}
      {error && (
        <p className="auth-error" role="alert">
          {error}
        </p>
      )}
      <div className={'editor-split' + (showPreview ? ' editor-split--preview' : '')}>
        <textarea
          ref={textareaRef}
          className="field field--bare editor-textarea"
          placeholder={t('write_markdown')}
          value={content}
          onChange={onChangeContenido}
          onKeyDown={onKeyDownContenido}
          onBlur={() => setConsulta(null)}
          onPaste={onPaste}
          onDragOver={(e) => hasFiles(e) && e.preventDefault()}
          onDrop={onDrop}
        />
        {opciones.length > 0 && (
          <ul className="wikilink-suggest" role="listbox" aria-label={t('pages')}>
            {opciones.map((pagina, i) => (
              <li
                key={pagina.slug}
                role="option"
                aria-selected={i === elegida}
                className={i === elegida ? 'active' : undefined}
                // mousedown, not click: the textarea would lose focus first and close the list.
                onMouseDown={(e) => {
                  e.preventDefault()
                  elegirOpcion(pagina)
                }}
              >
                <span>{pagina.title}</span>
                <span className="meta">{pagina.slug}</span>
              </li>
            ))}
          </ul>
        )}
        {content ? (
          <div
            ref={previewRef}
            className="prose preview"
            onClick={followFootnote}
            dangerouslySetInnerHTML={{ __html: previewHtml }}
          />
        ) : (
          <div className="prose preview preview-empty">{t('preview_hint')}</div>
        )}
      </div>
    </form>
  )
}
