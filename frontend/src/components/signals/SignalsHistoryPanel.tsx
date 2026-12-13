import { useMemo, useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import useSignalsStore from '../../stores/signalsStore'
import DataAgeBadge from '../DataAgeBadge'

// Grid compartido entre el header de columnas y las filas virtualizadas, para
// que ambos queden perfectamente alineados. HORA · N · INDICADOR · SEÑAL · TF.
const ROW_GRID = '70px 24px minmax(0, 140px) minmax(200px, 1fr) 56px'

// ── Constantes de estilo ───────────────────────────────────────────────────────

const LEVEL_STYLES = {
  CRITICAL:  { bg: '#7f1d1d', border: '#ef4444', text: '#fca5a5', dot: '#ef4444' },
  IMPORTANT: { bg: '#78350f', border: '#f59e0b', text: '#fcd34d', dot: '#f59e0b' },
  INFO:      { bg: '#1e3a5f', border: '#3b82f6', text: '#93c5fd', dot: '#3b82f6' },
}

const LEVEL_LABELS = {
  CRITICAL: 'CRIT',
  IMPORTANT: 'IMP',
  INFO: 'INFO',
}

// Mapa TF → colores; null/'—' cae en fallback
const TF_STYLES = {
  '5m':  { text: '#34d399', bg: '#0a2a20' },
  '15m': { text: '#22d3ee', bg: '#0a2a30' },
  '1h':  { text: '#60a5fa', bg: '#1e3a5f' },
  '4h':  { text: '#a78bfa', bg: '#2d1f4a' },
  '1D':  { text: '#fb923c', bg: '#3a2015' },
}
const TF_FALLBACK = { text: 'var(--color-text-secondary)', bg: 'var(--color-surface-2)' }

// ── Helpers ────────────────────────────────────────────────────────────────────

function fmtTime(ts) {
  if (!ts) return '—'
  const d = new Date(ts)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const ss = String(d.getSeconds()).padStart(2, '0')
  return `${hh}:${mm}:${ss}`
}

function TFBadge({ tf }) {
  const style = TF_STYLES[tf] ?? TF_FALLBACK
  const label = tf ?? '—'
  return (
    <span
      className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-semibold"
      style={{ color: style.text, backgroundColor: style.bg }}
    >
      {label}
    </span>
  )
}

// ── Componente principal ───────────────────────────────────────────────────────

export default function SignalsHistoryPanel() {
  // Selectores específicos; nunca suscribimos al objeto entero
  const signals     = useSignalsStore((s) => s.signals)
  const filters     = useSignalsStore((s) => s.filters)
  const toggleLevel = useSignalsStore((s) => s.toggleLevel)
  const clear       = useSignalsStore((s) => s.clear)

  // Conteos por nivel sobre el buffer total (no filtrado)
  const counts = useMemo(
    () =>
      signals.reduce(
        (acc, sig) => {
          if (sig.level in acc) acc[sig.level]++
          return acc
        },
        { CRITICAL: 0, IMPORTANT: 0, INFO: 0 }
      ),
    [signals]
  )

  // Filas visibles según filtros, orden DESC por ts (más reciente arriba)
  const visible = useMemo(
    () =>
      signals
        .filter((s) => filters[s.level])
        .slice()
        .sort((a: any, b: any) => (b.ts ?? 0) - (a.ts ?? 0)),
    [signals, filters]
  )

  // Virtualización: el buffer de señales llega hasta 500 filas. Solo se montan
  // las visibles + overscan. Alturas variables (la columna SEÑAL hace wrap) →
  // medición dinámica con measureElement.
  const scrollRef = useRef(null)
  const rowVirtualizer = useVirtualizer({
    count: visible.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 28,
    overscan: 12,
  })

  return (
    <div
      className="rounded flex flex-col bg-panel-alt border border-border"
      style={{ height: '100%' }}
    >
      {/* ── Header ── */}
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0 border-b border-border"
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#60a5fa' }} />
        <span
          className="text-sm font-semibold tracking-widest text-fg-dim"
        >
          HISTÓRICO DE SEÑALES
        </span>
        {/* Badge total no filtrado */}
        <span
          className="ml-2 text-xs font-bold rounded-full px-2 py-0.5"
          style={{ backgroundColor: 'var(--color-primary-wash)', color: 'var(--color-text)' }}
        >
          {signals.length}
        </span>
      </div>

      {/* ── Barra de filtros ── */}
      <div
        className="px-3 py-2 flex items-center gap-2 flex-wrap flex-shrink-0 border-b border-border"
      >
        {(['CRITICAL', 'IMPORTANT', 'INFO']).map((level) => {
          const s = LEVEL_STYLES[level]
          const active = filters[level]
          return (
            <button
              key={level}
              onClick={() => toggleLevel(level)}
              className="rounded px-2 py-0.5 text-[11px] font-semibold tracking-wide transition-opacity"
              style={{
                backgroundColor: active ? s.bg : 'transparent',
                border: `1px solid ${active ? s.border : `${s.border}55`}`,
                color: active ? s.text : `${s.text}66`,
                cursor: 'pointer',
              }}
            >
              {LEVEL_LABELS[level]} <span style={{ opacity: active ? 1 : 0.5 }}>{counts[level]}</span>
            </button>
          )
        })}

        {/* Botón limpiar — a la derecha */}
        <button
          onClick={clear}
          className="ml-auto rounded px-2 py-0.5 text-[11px] font-semibold tracking-wide"
          style={{
            backgroundColor: 'transparent',
            border: '1px solid #ef444466',
            color: '#ef4444',
            cursor: 'pointer',
          }}
        >
          Limpiar
        </button>
      </div>

      {/* ── Header de columnas (fuera del scroll, alineado con las filas) ── */}
      {visible.length > 0 && (
        <div
          className="grid text-xs flex-shrink-0 border-b border-border"
          style={{
            gridTemplateColumns: ROW_GRID,
            backgroundColor: 'var(--color-bg)',
          }}
        >
          <span className="px-2 py-1.5 text-left font-semibold tracking-wider" style={{ color: 'var(--color-text-muted)' }}>HORA</span>
          <span className="px-1 py-1.5 text-center font-semibold tracking-wider" style={{ color: 'var(--color-text-muted)' }} title="NIVEL">N</span>
          <span className="px-2 py-1.5 text-left font-semibold tracking-wider" style={{ color: 'var(--color-text-muted)' }}>INDICADOR</span>
          <span className="px-2 py-1.5 text-left font-semibold tracking-wider" style={{ color: 'var(--color-text-muted)' }}>SEÑAL</span>
          <span className="px-2 py-1.5 text-center font-semibold tracking-wider" style={{ color: 'var(--color-text-muted)' }}>TF</span>
        </div>
      )}

      {/* ── Tabla (filas virtualizadas) ── */}
      <div
        ref={scrollRef}
        className="overflow-y-auto flex-1"
        style={{ minHeight: 0 }}
      >
        {visible.length === 0 ? (
          <div
            className="flex items-center justify-center py-8 text-xs"
            style={{ color: 'var(--color-text-muted)', fontFamily: 'Inter, sans-serif' }}
          >
            Sin señales para mostrar
          </div>
        ) : (
          <div style={{ height: rowVirtualizer.getTotalSize(), position: 'relative', width: '100%' }}>
            {rowVirtualizer.getVirtualItems().map((vi) => {
              const i = vi.index
              const sig = visible[i] as any
              const ls = LEVEL_STYLES[sig.level] ?? LEVEL_STYLES.INFO
              // Combinar label + detail si existe
              const señal = sig.detail
                ? `${sig.label} · ${sig.detail}`
                : (sig.label ?? '—')

              return (
                <div
                  key={`${sig.id ?? 'signal'}-${sig.ts ?? i}-${i}`}
                  data-index={i}
                  ref={rowVirtualizer.measureElement}
                  className="grid items-center text-xs transition-colors"
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${vi.start}px)`,
                    gridTemplateColumns: ROW_GRID,
                    borderLeft: `4px solid ${ls.border}`,
                    borderBottom: '1px solid var(--color-border-row)',
                    backgroundColor: 'transparent',
                  }}
                  onMouseEnter={(e) => {
                    e.currentTarget.style.backgroundColor = 'var(--color-surface-3)' 
                  }}
                  onMouseLeave={(e) => {
                    e.currentTarget.style.backgroundColor = 'transparent'
                  }}
                >
                  {/* HORA */}
                  <span
                    className="px-2 py-1.5 font-mono"
                    style={{ color: 'var(--color-text-secondary)', whiteSpace: 'nowrap' }}
                  >
                    {fmtTime(sig.ts)}
                  </span>

                  {/* NIVEL — círculo de color */}
                  <span className="px-1 py-1.5 flex justify-center">
                    <span
                      className="inline-block rounded-full"
                      style={{
                        width: '8px',
                        height: '8px',
                        backgroundColor: ls.dot,
                        flexShrink: 0,
                      }}
                    />
                  </span>

                  {/* INDICADOR */}
                  <span
                    className="px-2 py-1.5 font-medium"
                    style={{
                      color: 'var(--color-text)',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {sig.source ?? '—'}
                  </span>

                  {/* SEÑAL */}
                  <span
                    className="px-2 py-1.5"
                    style={{
                      color: 'var(--color-text-secondary)',
                      whiteSpace: 'normal',
                      wordBreak: 'break-word',
                    }}
                  >
                    {señal}
                  </span>

                  {/* TF */}
                  <span className="px-2 py-1.5 flex justify-center">
                    <TFBadge tf={sig.tf ?? null} />
                  </span>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* ── Footer ── */}
      <div
        className="px-4 py-1.5 flex-shrink-0 text-[11px] flex items-center justify-between border-t border-border"
        style={{
          color: 'var(--color-text-muted)',
        }}
      >
        <span>Mostrando {visible.length} de {signals.length}</span>
        <DataAgeBadge timestamp={signals.length ? signals[signals.length - 1].ts : null} />
      </div>
    </div>
  )
}
