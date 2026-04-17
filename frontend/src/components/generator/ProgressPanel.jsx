import { useEffect, useRef } from 'react'
import useStore from '../../hooks/useStore'
import { useGeneratorStore } from '../../hooks/useGenerator'

const S = {
  wrap: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 12 },
  statusBadge: (status) => ({
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold',
    letterSpacing: '0.06em',
    background: STATUS_BG[status] || '#1f2937',
    color: STATUS_COLOR[status] || '#6b7280',
  }),
  progressBar: {
    background: '#1f2937',
    borderRadius: 4,
    height: 8,
    overflow: 'hidden',
    marginBottom: 10,
  },
  progressFill: (pct, status) => ({
    height: '100%',
    width: `${Math.min(pct, 100)}%`,
    background: status === 'completed' ? '#22c55e'
      : status === 'stopped' ? '#f59e0b'
      : status === 'paused' ? '#f59e0b'
      : status === 'error' ? '#ef4444'
      : '#3b82f6',
    borderRadius: 4,
    transition: 'width 0.4s ease',
  }),
  statsRow: { display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 },
  stat: {
    background: '#0f172a',
    borderRadius: 4,
    padding: '4px 10px',
    textAlign: 'center',
    flex: 1,
    minWidth: 70,
  },
  statVal: (color) => ({ color: color || '#e5e7eb', fontWeight: 'bold', fontSize: 14 }),
  statLabel: { color: '#6b7280', fontSize: 10, marginTop: 2 },
  currentStrategy: {
    color: '#94a3b8',
    fontSize: 10,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    marginTop: 4,
  },
}

const STATUS_COLOR = {
  generating: '#93c5fd',
  backtesting: '#a78bfa',
  paused: '#fbbf24',
  completed: '#4ade80',
  stopped: '#fbbf24',
  error: '#f87171',
  idle: '#6b7280',
}

const STATUS_BG = {
  generating: '#1e3a5f',
  backtesting: '#1e1b4b',
  paused: '#431407',
  completed: '#052e16',
  stopped: '#431407',
  error: '#450a0a',
  idle: '#1f2937',
}

const STATUS_LABEL = {
  generating: 'GENERANDO',
  backtesting: 'BACKTESTING',
  paused: 'PAUSADO',
  completed: 'COMPLETADO',
  stopped: 'DETENIDO',
  error: 'ERROR',
  idle: 'IDLE',
}

function fmtSeconds(s) {
  if (!s || s <= 0) return '—'
  const m = Math.floor(s / 60)
  const sec = Math.round(s % 60)
  if (m === 0) return `${sec}s`
  return `${m}m ${sec}s`
}

export default function ProgressPanel() {
  const { status, progress, runId, runType } = useGeneratorStore()
  // Sync WS → store generator
  const wsProgress = useStore((s) => s.generatorProgress)
  const { syncProgress } = useGeneratorStore()

  useEffect(() => {
    if (wsProgress && wsProgress.run_id) {
      syncProgress(wsProgress)
    }
  }, [wsProgress])

  // Solo mostrar si hay actividad
  if (status === 'idle' && !progress) return null

  const p = progress || {}
  const total = p.total_strategies || 0
  const tested = p.tested || 0
  const passed = p.passed || 0
  const failed = p.failed || 0
  const elapsed = p.elapsed_seconds || 0
  const remaining = p.estimated_remaining_seconds || 0
  const current = p.current_strategy || ''
  const pct = total > 0 ? Math.round((tested / total) * 100) : (status === 'completed' ? 100 : 0)

  return (
    <div style={S.wrap}>
      <div style={S.header}>
        <div style={S.title}>
          Progreso{runId ? <span style={{ color: '#4b5563', fontWeight: 'normal', fontSize: 10, marginLeft: 6 }}>{runId}</span> : null}
        </div>
        <div style={S.statusBadge(status)}>{STATUS_LABEL[status] || status.toUpperCase()}</div>
      </div>

      {/* Progress bar */}
      <div style={S.progressBar}>
        <div style={S.progressFill(pct, status)} />
      </div>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8, fontSize: 10, color: '#6b7280' }}>
        <span>{pct}%</span>
        <span>{tested}/{total} {runType === 'llm' ? 'iteraciones' : 'estrategias'}</span>
        {(status === 'generating' || status === 'backtesting') && remaining > 0 && (
          <span>~{fmtSeconds(remaining)} restantes</span>
        )}
        {elapsed > 0 && <span>Elapsed: {fmtSeconds(elapsed)}</span>}
      </div>

      {/* Stats */}
      <div style={S.statsRow}>
        <div style={S.stat}>
          <div style={S.statVal('#93c5fd')}>{total}</div>
          <div style={S.statLabel}>{runType === 'llm' ? 'TOTAL' : 'GENERADAS'}</div>
        </div>
        <div style={S.stat}>
          <div style={S.statVal('#a78bfa')}>{tested}</div>
          <div style={S.statLabel}>{runType === 'llm' ? 'ITERS' : 'TESTEADAS'}</div>
        </div>
        <div style={S.stat}>
          <div style={S.statVal('#4ade80')}>{passed}</div>
          <div style={S.statLabel}>{runType === 'llm' ? 'PASS' : 'PASARON'}</div>
        </div>
        <div style={S.stat}>
          <div style={S.statVal('#6b7280')}>{failed}</div>
          <div style={S.statLabel}>{runType === 'llm' ? 'FAIL' : 'FALLARON'}</div>
        </div>
      </div>

      {/* Estrategia actual */}
      {current && (status === 'generating' || status === 'backtesting' || status === 'paused') && (
        <div style={S.currentStrategy}>
          {status === 'paused' ? 'Pausado en:' : runType === 'llm' ? 'Iteracion:' : 'Testeando:'} <span style={{ color: '#e5e7eb' }}>{current}</span>
        </div>
      )}

      {/* Mensaje de error */}
      {p.error_message && (
        <div style={{
          background: '#450a0a',
          border: '1px solid #ef4444',
          borderRadius: 4,
          padding: '4px 8px',
          color: '#fca5a5',
          fontSize: 11,
          marginTop: 6,
        }}>
          {p.error_message}
        </div>
      )}
    </div>
  )
}
