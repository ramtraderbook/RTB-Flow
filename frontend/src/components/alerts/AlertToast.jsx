import { useEffect } from 'react'

// Tiempo que un toast permanece visible antes de auto-descartarse.
const TOAST_TTL_MS = 6000

/**
 * AlertToast — notificación individual. Se auto-descarta tras TOAST_TTL_MS y
 * puede cerrarse manualmente. El color del borde izquierdo codifica el detector.
 */
export default function AlertToast({ toast, onDismiss }) {
  useEffect(() => {
    const timer = setTimeout(() => onDismiss(toast.id), TOAST_TTL_MS)
    return () => clearTimeout(timer)
  }, [toast.id, onDismiss])

  return (
    <div
      role="status"
      className="flex items-start gap-2 rounded font-mono flash-new"
      style={{
        width: 260,
        padding: '8px 10px',
        backgroundColor: 'var(--color-panel-alt)',
        border: '1px solid var(--color-border)',
        borderLeft: `3px solid ${toast.color}`,
        boxShadow: '0 8px 24px rgba(0,0,0,0.6)',
        pointerEvents: 'auto',
      }}
    >
      <span style={{ fontSize: '14px', lineHeight: '16px' }}>{toast.icon}</span>
      <div className="flex-1" style={{ minWidth: 0 }}>
        <div style={{ color: toast.color, fontSize: '11px', fontWeight: 700, letterSpacing: '0.03em' }}>
          {toast.title}
        </div>
        {toast.message && (
          <div style={{ color: 'var(--color-text)', fontSize: '10px', marginTop: 2, wordBreak: 'break-word' }}>
            {toast.message}
          </div>
        )}
      </div>
      <button
        type="button"
        onClick={() => onDismiss(toast.id)}
        aria-label="Cerrar alerta"
        style={{
          color: 'var(--color-text-muted)',
          fontSize: '12px',
          lineHeight: '12px',
          cursor: 'pointer',
          background: 'transparent',
          border: 'none',
          padding: 0,
        }}
      >
        ✕
      </button>
    </div>
  )
}
