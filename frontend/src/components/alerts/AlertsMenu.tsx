import { useEffect, useRef, useState } from 'react'
import useAlertsStore from '../../stores/alertsStore'
import { ALERT_DEFS, ALERT_ORDER } from './alertDefs'

/**
 * AlertsMenu — botón de campana con popover de configuración de alertas.
 * Permite silenciar el sonido global (master mute) y activar/desactivar el
 * toast y el sonido de cada detector. La config se persiste en alertsStore.
 */
export default function AlertsMenu() {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement | null>(null)

  const masterMuted = useAlertsStore((s) => s.masterMuted)
  const detectors = useAlertsStore((s) => s.detectors)
  const toggleMaster = useAlertsStore((s) => s.toggleMaster)
  const toggleChannel = useAlertsStore((s) => s.toggleChannel)
  const setMenuOpen = useAlertsStore((s) => s.setMenuOpen)

  // Espeja el estado del popover al store para que el ToastStack pause los
  // toasts mientras el menú de config está abierto (evita el solape en la
  // esquina superior derecha). Al desmontar, garantiza que quede en false.
  useEffect(() => {
    setMenuOpen(open)
    return () => setMenuOpen(false)
  }, [open, setMenuOpen])

  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [open])

  return (
    <div ref={wrapRef} style={{ position: 'relative' }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-label="Configuración de alertas"
        title={masterMuted ? 'Alertas: sonido silenciado' : 'Alertas'}
        style={{
          fontSize: '14px',
          lineHeight: '14px',
          padding: '4px 6px',
          background: 'transparent',
          border: '1px solid var(--color-border)',
          borderRadius: 4,
          color: 'var(--color-text-secondary)',
          cursor: 'pointer',
        }}
      >
        {masterMuted ? '🔕' : '🔔'}
      </button>

      {open && (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 6px)',
            right: 0,
            zIndex: 100001,
            width: 260,
            background: 'var(--color-panel-alt)',
            border: '1px solid var(--color-border)',
            borderRadius: 6,
            boxShadow: '0 8px 32px rgba(0,0,0,0.8)',
            padding: 10,
            fontFamily: 'monospace',
            fontSize: '0.72rem',
            color: 'var(--color-text)',
          }}
        >
          {/* Master mute */}
          <label
            className="flex items-center justify-between"
            style={{ padding: '4px 2px', cursor: 'pointer', marginBottom: 6, borderBottom: '1px solid var(--color-border)' }}
          >
            <span style={{ fontWeight: 700 }}>Silenciar sonido</span>
            <input type="checkbox" checked={masterMuted} onChange={toggleMaster} />
          </label>

          {/* Encabezado de columnas */}
          <div
            className="grid"
            style={{ gridTemplateColumns: '1fr 44px 44px', color: 'var(--color-text-muted)', fontSize: '0.62rem', padding: '2px 2px 4px', textTransform: 'uppercase', letterSpacing: 0.5 }}
          >
            <span>Detector</span>
            <span className="text-center">Toast</span>
            <span className="text-center">Sonido</span>
          </div>

          {ALERT_ORDER.map((id) => {
            const def = ALERT_DEFS[id]
            const cfg = (detectors as any)[id] || { toast: true, sound: true }
            return (
              <div
                key={id}
                className="grid items-center"
                style={{ gridTemplateColumns: '1fr 44px 44px', padding: '3px 2px' }}
              >
                <span style={{ color: def.color }}>
                  {def.icon} {def.label}
                </span>
                <span className="flex justify-center">
                  <input type="checkbox" checked={!!cfg.toast} onChange={() => toggleChannel(id, 'toast' as any)} />
                </span>
                <span className="flex justify-center">
                  <input
                    type="checkbox"
                    checked={!!cfg.sound}
                    disabled={masterMuted}
                    onChange={() => toggleChannel(id, 'sound' as any)}
                  />
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
