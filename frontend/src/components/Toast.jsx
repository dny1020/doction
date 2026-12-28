import { createContext, useCallback, useContext, useRef, useState } from 'react'

// Global toasts: brief notices bottom-right that dismiss themselves.
// Usage: const toast = useToast(); toast('Saved') or toast('Something failed', 'error').
// toast('Moved', 'ok', { label: 'Undo', onClick }) adds a button and stays longer.

const ToastContext = createContext(() => {})

const SHOW_MS = 4000 // visible
const ACTION_MS = 10000 // visible when there is something to press or a lot to read
const LONG_TEXT = 80
const FADE_MS = 300 // exit transition before it leaves the DOM

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([])
  const nextId = useRef(1)

  const toast = useCallback((text, tone = 'ok', action = null) => {
    const visible = action || text.length > LONG_TEXT ? ACTION_MS : SHOW_MS
    const id = nextId.current++
    setToasts((list) => [...list, { id, text, tone, action, show: false }])
    // `.show` lands a tick later so the CSS transition fires.
    setTimeout(() => {
      setToasts((list) => list.map((item) => (item.id === id ? { ...item, show: true } : item)))
    }, 20)
    setTimeout(() => {
      setToasts((list) => list.map((item) => (item.id === id ? { ...item, show: false } : item)))
    }, visible)
    setTimeout(() => {
      setToasts((list) => list.filter((item) => item.id !== id))
    }, visible + FADE_MS)
  }, [])

  return (
    <ToastContext.Provider value={toast}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((item) => (
          <div key={item.id} className={'toast toast--' + item.tone + (item.show ? ' show' : '')}>
            {item.text}
            {item.action && (
              <button
                className="btn btn-sm"
                type="button"
                onClick={() => {
                  setToasts((list) => list.filter((other) => other.id !== item.id))
                  item.action.onClick()
                }}
              >
                {item.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}

export function useToast() {
  return useContext(ToastContext)
}
