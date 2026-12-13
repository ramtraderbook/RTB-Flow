import { useEffect, useRef, useState } from 'react'
import useUiStore from '../stores/uiStore'
import { LAYOUT_PRESETS, PRESET_ORDER, matchPreset } from '../config/layoutPresets'

// Etiquetas cortas de cada columna del dashboard para los toggles individuales.
const COLUMN_LABELS: Record<number, string> = {
  1: 'Tape · Órdenes agresivas',
  2: 'DOM · Profundidad',
  3: 'Footprint · Passive',
  4: 'Señales · Volume · Activity',
  5: 'Indicadores',
}

/**
 * LayoutPresetSelector — botón + popover para elegir preset por rol y togglear
 * columnas del dashboard individualmente. Persistencia vía uiStore.
 */
export default function LayoutPresetSelector() {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement | null>(null)

  const colVisible = useUiStore((s) => s.colVisible)
  const applyPreset = useUiStore((s) => s.applyPreset)
  const toggleColumn = useUiStore((s) => s.toggleColumn)

  useEffect(() => {
    if (!open) return
    const onDoc = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [open])

  const active = matchPreset(colVisible)
  const visibleCount = [1, 2, 3, 4, 5].filter((n) => (colVisible as any)[n]).length

  return (
    <div ref={wrapRef} style={{ position: 'relative' }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-label="Layout del dashboard"
        title="Layout del dashboard"
        className="font-mono"
        style={{
          fontSize: '11px',
          padding: '4px 8px',
          background: 'transparent',
          border: '1px solid var(--color-border)',
          borderRadius: 4,
          color: 'var(--color-text-secondary)',
          cursor: 'pointer',
        }}
      >
        ⧉ {active ? (LAYOUT_PRESETS as any)[active].label : `Custom (${visibleCount})`}
      </button>

      {open && (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 6px)',
            right: 0,
            zIndex: 100001,
            width: 250,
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
          <div style={{ color: 'var(--color-text-muted)', fontSize: '0.62rem', textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 6 }}>
            Presets por rol
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10, paddingBottom: 10, borderBottom: '1px solid var(--color-border)' }}>
            {PRESET_ORDER.map((name: string) => {
              const isActive = active === name
              return (
                <button
                  key={name}
                  type="button"
                  onClick={() => applyPreset(name)}
                  style={{
                    fontFamily: 'monospace',
                    fontSize: '0.68rem',
                    padding: '3px 8px',
                    background: isActive ? 'var(--color-primary-wash)' : 'transparent',
                    border: `1px solid ${isActive ? 'var(--color-primary)' : 'var(--color-border)'}`,
                    borderRadius: 3,
                    color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
                    cursor: 'pointer',
                  }}
                >
                  {(LAYOUT_PRESETS as any)[name].label}
                </button>
              )
            })}
          </div>

          <div style={{ color: 'var(--color-text-muted)', fontSize: '0.62rem', textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 4 }}>
            Columnas
          </div>
          {[1, 2, 3, 4, 5].map((n) => (
            <label key={n} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '3px 2px', cursor: 'pointer' }}>
              <input type="checkbox" checked={!!(colVisible as any)[n]} onChange={() => toggleColumn(n as any)} />
              <span style={{ color: 'var(--color-text-muted)', width: 12 }}>{n}</span>
              <span>{COLUMN_LABELS[n]}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  )
}
