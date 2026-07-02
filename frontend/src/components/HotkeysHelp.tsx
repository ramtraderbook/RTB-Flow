import type { ReactNode, MouseEvent } from 'react'
import { createPortal } from 'react-dom'

/**
 * HotkeysHelp — overlay modal con la lista de atajos de teclado del dashboard.
 * Se abre/cierra con "?" y se cierra con Escape o click en el backdrop.
 */

const SHORTCUTS = [
  { keys: ['1', '–', '5'], desc: 'Seleccionar columna 1 a 5' },
  { keys: ['f'], desc: 'Columna a pantalla completa (foco)' },
  { keys: ['Space'], desc: 'Pausar / reanudar el tape' },
  { keys: ['Esc'], desc: 'Salir del foco / cerrar ayuda' },
  { keys: ['?'], desc: 'Mostrar / ocultar esta ayuda' },
]

function Key({ children }: { children: ReactNode }) {
  return (
    <kbd
      className="font-mono"
      style={{
        display: 'inline-block',
        minWidth: 18,
        textAlign: 'center',
        padding: '2px 6px',
        fontSize: '11px',
        color: 'var(--color-text)',
        background: 'var(--color-panel)',
        border: '1px solid var(--color-border)',
        borderRadius: 4,
      }}
    >
      {children}
    </kbd>
  )
}

interface HotkeysHelpProps {
  open: boolean
  onClose: () => void
}

export default function HotkeysHelp({ open, onClose }: HotkeysHelpProps) {
  if (!open || typeof document === 'undefined') return null

  return createPortal(
    <div
      onClick={onClose}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 100002,
        background: 'rgba(0,0,0,0.6)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      <div
        onClick={(e: MouseEvent) => e.stopPropagation()}
        style={{
          width: 340,
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-border)',
          borderRadius: 8,
          boxShadow: '0 12px 48px rgba(0,0,0,0.8)',
          padding: 18,
        }}
      >
        <div
          className="flex items-center justify-between"
          style={{ marginBottom: 14, borderBottom: '1px solid var(--color-border)', paddingBottom: 10 }}
        >
          <span style={{ color: 'var(--color-text)', fontWeight: 700, fontSize: '13px', letterSpacing: '0.05em' }}>
            Atajos de teclado
          </span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar ayuda"
            style={{ color: 'var(--color-text-muted)', background: 'transparent', border: 'none', cursor: 'pointer', fontSize: '14px' }}
          >
            ✕
          </button>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {SHORTCUTS.map((s, i) => (
            <div key={i} className="flex items-center justify-between">
              <span style={{ color: 'var(--color-text-secondary)', fontSize: '12px' }}>{s.desc}</span>
              <span className="flex items-center gap-1">
                {s.keys.map((k, j) =>
                  k === '–'
                    ? <span key={j} style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>–</span>
                    : <Key key={j}>{k}</Key>
                )}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>,
    document.body
  )
}
