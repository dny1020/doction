// A button that says what it is doing while its request is in flight. Both labels share one
// grid cell, so the button keeps the width of the longer one and nothing beside it moves.
export default function BusyButton({ busy, busyLabel, children, className = 'btn', ...props }) {
  return (
    <button className={className + ' btn-busy'} aria-busy={busy} {...props}>
      <span data-hidden={busy || undefined}>{children}</span>
      <span data-hidden={!busy || undefined}>{busyLabel}</span>
    </button>
  )
}
