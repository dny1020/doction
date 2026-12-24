import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useI18n } from '../i18n.jsx'

// Our own confirmation dialog, replacing window.confirm. A native <dialog>, whose
// showModal already traps focus and returns it on close. Usage:
//   const confirm = useConfirm()
//   if (await confirm(t('confirm_purge'), { confirmLabel: t('delete'), danger: true })) …

const ConfirmContext = createContext(() => Promise.resolve(false))

export function ConfirmProvider({ children }) {
  const { t } = useI18n()
  const dialogRef = useRef(null)
  const [request, setRequest] = useState(null) // { message, confirmLabel, danger, resolve }

  const confirm = useCallback(
    (message, { confirmLabel, danger = false } = {}) =>
      new Promise((resolve) => {
        setRequest({ message, confirmLabel, danger, resolve })
      }),
    [],
  )

  useEffect(() => {
    if (request && dialogRef.current && !dialogRef.current.open) {
      // showModal focuses the first button, Cancel, so a stray Enter confirms nothing.
      dialogRef.current.showModal()
    }
  }, [request])

  function close(result) {
    if (request) request.resolve(result)
    setRequest(null)
    if (dialogRef.current && dialogRef.current.open) dialogRef.current.close()
  }

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <dialog ref={dialogRef} className="confirm-dialog" onCancel={() => close(false)} /* Esc */>
        {request && (
          <>
            <p className="confirm-dialog-msg">{request.message}</p>
            <div className="confirm-dialog-actions">
              <button className="btn" type="button" onClick={() => close(false)}>
                {t('cancel')}
              </button>
              <button
                className={'btn ' + (request.danger ? 'btn-danger' : 'btn-primary')}
                type="button"
                onClick={() => close(true)}
              >
                {request.confirmLabel || t('save')}
              </button>
            </div>
          </>
        )}
      </dialog>
    </ConfirmContext.Provider>
  )
}

export function useConfirm() {
  return useContext(ConfirmContext)
}
