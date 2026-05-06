import { useMemo } from 'react'
import useSignalsStore from '../../stores/signalsStore'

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
const TF_FALLBACK = { text: '#9ca3af', bg: '#1f2937' }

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
        .sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0)),
    [signals, filters]
  )

  return (
    <div
      className="rounded flex flex-col"
      style={{
        backgroundColor: '#0d1117',
        border: '1px solid #1e293b',
        height: '100%',
      }}
    >
      {/* ── Header ── */}
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#60a5fa' }} />
        <span
          className="text-sm font-semibold tracking-widest"
          style={{ color: '#94a3b8', fontFamily: 'Inter, sans-serif' }}
        >
          HISTÓRICO DE SEÑALES
        </span>
        {/* Badge total no filtrado */}
        <span
          className="ml-2 text-xs font-bold rounded-full px-2 py-0.5"
          style={{ backgroundColor: '#1e3a5f', color: '#93c5fd' }}
        >
          {signals.length}
        </span>
      </div>

      {/* ── Barra de filtros ── */}
      <div
        className="px-3 py-2 flex items-center gap-2 flex-wrap flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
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

      {/* ── Tabla ── */}
      <div
        className="overflow-y-auto flex-1"
        style={{ minHeight: 0 }}
      >
        {visible.length === 0 ? (
          <div
            className="flex items-center justify-center py-8 text-xs"
            style={{ color: '#4b5563', fontFamily: 'Inter, sans-serif' }}
          >
            Sin señales para mostrar
          </div>
        ) : (
          <table className="w-full text-xs" style={{ borderCollapse: 'collapse' }}>
            {/* Header sticky */}
            <thead>
              <tr
                style={{
                  backgroundColor: '#0a0e17',
                  position: 'sticky',
                  top: 0,
                  zIndex: 1,
                }}
              >
                <th
                  className="px-2 py-1.5 text-left font-semibold tracking-wider"
                  style={{ color: '#4b5563', width: '70px', fontFamily: 'Inter, sans-serif' }}
                >
                  HORA
                </th>
                <th
                  className="px-1 py-1.5 text-center font-semibold tracking-wider"
                  style={{ color: '#4b5563', width: '24px', fontFamily: 'Inter, sans-serif' }}
                  title="NIVEL"
                >
                  N
                </th>
                <th
                  className="px-2 py-1.5 text-left font-semibold tracking-wider"
                  style={{ color: '#4b5563', fontFamily: 'Inter, sans-serif' }}
                >
                  INDICADOR
                </th>
                <th
                  className="px-2 py-1.5 text-left font-semibold tracking-wider"
                  style={{ color: '#4b5563', fontFamily: 'Inter, sans-serif' }}
                >
                  SEÑAL
                </th>
                <th
                  className="px-2 py-1.5 text-center font-semibold tracking-wider"
                  style={{ color: '#4b5563', width: '50px', fontFamily: 'Inter, sans-serif' }}
                >
                  TF
                </th>
              </tr>
            </thead>

            <tbody>
              {visible.map((sig, i) => {
                const ls = LEVEL_STYLES[sig.level] ?? LEVEL_STYLES.INFO
                // Combinar label + detail si existe
                const señal = sig.detail
                  ? `${sig.label} · ${sig.detail}`
                  : (sig.label ?? '—')

                return (
                  <tr
                    key={`${sig.id ?? 'signal'}-${sig.ts ?? i}-${i}`}
                    className="transition-colors"
                    style={{
                      borderLeft: `4px solid ${ls.border}`,
                      borderBottom: '1px solid #0f1623',
                      backgroundColor: 'transparent',
                    }}
                    onMouseEnter={(e) => {
                      e.currentTarget.style.backgroundColor = '#1f2937'
                    }}
                    onMouseLeave={(e) => {
                      e.currentTarget.style.backgroundColor = 'transparent'
                    }}
                  >
                    {/* HORA */}
                    <td
                      className="px-2 py-1.5 font-mono"
                      style={{ color: '#9ca3af', whiteSpace: 'nowrap' }}
                    >
                      {fmtTime(sig.ts)}
                    </td>

                    {/* NIVEL — círculo de color */}
                    <td className="px-1 py-1.5 text-center">
                      <span
                        className="inline-block rounded-full"
                        style={{
                          width: '8px',
                          height: '8px',
                          backgroundColor: ls.dot,
                          flexShrink: 0,
                        }}
                      />
                    </td>

                    {/* INDICADOR */}
                    <td
                      className="px-2 py-1.5 font-medium"
                      style={{
                        color: '#e5e7eb',
                        maxWidth: '140px',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {sig.source ?? '—'}
                    </td>

                    {/* SEÑAL */}
                    <td
                      className="px-2 py-1.5"
                      style={{
                        color: '#9ca3af',
                        minWidth: '200px',
                        whiteSpace: 'normal',
                        wordBreak: 'break-word',
                      }}
                    >
                      {señal}
                    </td>

                    {/* TF */}
                    <td className="px-2 py-1.5 text-center">
                      <TFBadge tf={sig.tf ?? null} />
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* ── Footer ── */}
      <div
        className="px-4 py-1.5 flex-shrink-0 text-[11px]"
        style={{
          borderTop: '1px solid #1e293b',
          color: '#4b5563',
          fontFamily: 'Inter, sans-serif',
        }}
      >
        Mostrando {visible.length} de {signals.length}
      </div>
    </div>
  )
}
