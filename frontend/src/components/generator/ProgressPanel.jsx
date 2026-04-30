import { useEffect, useRef, useState } from 'react'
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
  started: '#93c5fd',
  generating: '#93c5fd',
  backtesting: '#a78bfa',
  paused: '#fbbf24',
  completed: '#4ade80',
  stopped: '#fbbf24',
  error: '#f87171',
  idle: '#6b7280',
}

const STATUS_BG = {
  started: '#1e3a5f',
  generating: '#1e3a5f',
  backtesting: '#1e1b4b',
  paused: '#431407',
  completed: '#052e16',
  stopped: '#431407',
  error: '#450a0a',
  idle: '#1f2937',
}

const STATUS_LABEL = {
  started: 'INICIANDO',
  generating: 'GENERANDO',
  backtesting: 'BACKTESTING',
  paused: 'PAUSADO',
  completed: 'COMPLETADO',
  stopped: 'DETENIDO',
  error: 'ERROR',
  idle: 'IDLE',
}

// Estados activos donde el backend está trabajando: muestran animación
// indeterminada cuando aún no hay total/tested definido (caso manual:
// el backend tarda minutos cargando aggTrades antes de empezar a iterar).
const ACTIVE_STATES = new Set(['started', 'generating', 'backtesting'])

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

  // ── Cronómetro client-side ───────────────────────────────────────────────
  // Arranca en 0 cuando cambia el runId a un estado activo.
  // Se sincroniza con elapsed_seconds del backend si este es mayor.
  // Se congela cuando el estado es terminal.
  const [localElapsed, setLocalElapsed] = useState(0)
  const timerRef = useRef(null)
  const lastRunIdRef = useRef(null)

  useEffect(() => {
    const isActive = ACTIVE_STATES.has(status)
    // Nuevo run o transición a activo: resetear cronómetro
    if (runId && runId !== lastRunIdRef.current && isActive) {
      lastRunIdRef.current = runId
      setLocalElapsed(0)
    }

    if (isActive) {
      if (timerRef.current) clearInterval(timerRef.current)
      timerRef.current = setInterval(() => {
        setLocalElapsed((prev) => prev + 1)
      }, 1000)
    } else {
      if (timerRef.current) {
        clearInterval(timerRef.current)
        timerRef.current = null
      }
    }

    return () => {
      if (timerRef.current) clearInterval(timerRef.current)
    }
  }, [status, runId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Sincronizar con backend si este reporta más tiempo
  const backendElapsed = progress?.elapsed_seconds || 0
  const displayElapsed = backendElapsed > localElapsed ? backendElapsed : localElapsed

  // Solo mostrar si hay actividad — para LLM activos sin progress WS, mostrar de todos modos
  const runIsActive = ACTIVE_STATES.has(status)
  if (status === 'idle' && !progress) return null
  // Para LLM runs activos: progress es null hasta el final → mostrar banner mínimo
  if (runType === 'llm' && runIsActive && !progress) {
    return (
      <div style={S.wrap}>
        <div style={S.header}>
          <div style={S.title}>
            Progreso
            {runId ? <span style={{ color: '#4b5563', fontWeight: 'normal', fontSize: 10, marginLeft: 6 }}>{runId}</span> : null}
          </div>
          <div style={S.statusBadge('generating')}>GENERANDO LLM</div>
        </div>
        {/* Barra indeterminada */}
        <div style={{ ...S.progressBar, position: 'relative', overflow: 'hidden' }}>
          <div style={{
            position: 'absolute',
            top: 0, left: 0, height: '100%', width: '40%',
            background: 'linear-gradient(90deg, transparent 0%, #34d399 50%, transparent 100%)',
            animation: 'rtb-prog-slide 1.6s linear infinite',
            borderRadius: 4,
          }} />
          <style>{`@keyframes rtb-prog-slide{0%{transform:translateX(-100%);}100%{transform:translateX(350%);}}`}</style>
        </div>
        <div style={{ fontSize: 10, color: '#6b7280' }}>
          Run LLM en curso — ver progreso detallado en el panel de abajo
        </div>
      </div>
    )
  }

  const p = progress || {}
  const total = p.total_strategies || 0
  const tested = p.tested || 0
  const passed = p.passed || 0
  const failed = p.failed || 0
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

      {/* Progress bar — indeterminada (animada) cuando estado activo y total=0,
          determinada cuando ya conocemos total. Caso típico del manual: el
          backend tarda minutos cargando aggTrades antes de empezar a iterar
          y total se queda en 0 ese tiempo — la animación informa que NO está
          colgado, está procesando. */}
      {ACTIVE_STATES.has(status) && total === 0 ? (
        <div style={{ ...S.progressBar, position: 'relative', overflow: 'hidden' }}>
          <div style={{
            position: 'absolute',
            top: 0, left: 0, height: '100%', width: '40%',
            background: 'linear-gradient(90deg, transparent 0%, #3b82f6 50%, transparent 100%)',
            animation: 'rtb-prog-slide 1.6s linear infinite',
            borderRadius: 4,
          }} />
          <style>{`@keyframes rtb-prog-slide{0%{transform:translateX(-100%);}100%{transform:translateX(350%);}}`}</style>
        </div>
      ) : (
        <div style={S.progressBar}>
          <div style={S.progressFill(pct, status)} />
        </div>
      )}
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8, fontSize: 10, color: '#6b7280' }}>
        <span>
          {ACTIVE_STATES.has(status) && total === 0
            ? (status === 'started' ? 'Cargando datos del backtest...'
               : status === 'backtesting' ? 'Backtesteando...'
               : 'Generando...')
            : `${pct}%`}
        </span>
        <span>{tested}/{total} {runType === 'llm' ? 'iteraciones' : 'estrategias'}</span>
        {(status === 'generating' || status === 'backtesting') && remaining > 0 && (
          <span>~{fmtSeconds(remaining)} restantes</span>
        )}
        {(ACTIVE_STATES.has(status) || displayElapsed > 0) && <span>Elapsed: {fmtSeconds(displayElapsed)}</span>}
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
      {current && (status === 'started' || status === 'generating' || status === 'backtesting' || status === 'paused') && (
        <div style={S.currentStrategy}>
          {status === 'paused' ? 'Pausado en:' : runType === 'llm' ? 'Iteracion:' : status === 'started' ? 'Estado:' : 'Testeando:'} <span style={{ color: '#e5e7eb' }}>{current}</span>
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
