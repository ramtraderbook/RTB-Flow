import { useCallback, useEffect, useRef, useState } from 'react'
import { projectMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'
import useStore from '../../hooks/useStore'
import HelpPopover from './HelpPopover'
import LLMSummaryBar from './LLMSummaryBar'
import LLMTopPanel from './LLMTopPanel'
import LLMIterationsTable from './LLMIterationsTable'
import LLMReasoningPanel from './LLMReasoningPanel'
import LLMFunnel from './LLMFunnel'
import { QualityPanelGate } from './LLMQualityPanel'
import MechanismDiversityBlock from './MechanismDiversityBlock'
import NicheArchive from './NicheArchive'
import MilestoneStepper from './live/MilestoneStepper'
import MilestoneFunnel from './MilestoneFunnel'
import ProgressPanel from './ProgressPanel'
import LiveKpis, { resolveLiveCost, terminalElapsed } from './live/LiveKpis'
import { formatNumber } from '../../utils/format'
import './LLMResultsPanel.css'

// Why a milestone ended without a validated candidate (GET /llm/milestones/{run_id}).
const MILESTONE_REASON_LABELS: Record<string, string> = {
  repeated_abstention: 'Detenida por abstenciones repetidas del modelo',
  empty_shortlist: 'sin candidatas en la lista corta',
  shortlist_exhausted: 'lista corta agotada (ninguna pasó el Replay)',
  missing_signal_ledger: 'sin registro de señales',
}

export function milestoneReasonLabel(reason: string): string {
  return MILESTONE_REASON_LABELS[reason] ?? reason
}

function milestoneEndOf(data: { terminal_reason?: unknown; attempts?: unknown }): { reason: string | null; lastRejection: string | null } {
  const attempts: { status?: unknown; receipt?: { reason?: unknown; error?: unknown } }[] = Array.isArray(data.attempts) ? data.attempts : []
  const rejected = attempts.slice().reverse().find(attempt => attempt?.status === 'REJECTED')
  const receipt = rejected?.receipt
  const lastRejection = receipt?.error === 'MissingSignalLedgerError'
    ? MILESTONE_REASON_LABELS.missing_signal_ledger
    : receipt?.reason
  return {
    reason: typeof data.terminal_reason === 'string' ? data.terminal_reason : null,
    lastRejection: typeof lastRejection === 'string' ? lastRejection : null,
  }
}

// ── Estilos ────────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  empty: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '32px 16px',
    textAlign: 'center',
    color: '#4b5563',
    fontSize: 12,
    fontFamily: 'monospace',
  },
  filterRow: {
    display: 'flex',
    justifyContent: 'flex-end',
    alignItems: 'center',
    gap: 8,
  },
  checkboxLabel: {
    color: '#6b7280',
    fontSize: 11,
    fontFamily: 'monospace',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    gap: 4,
  },
  progressSection: {
    display: 'flex',
    flexDirection: 'column',
    gap: 6,
    border: '1px solid #1f2937',
    borderRadius: 6,
    padding: '10px 12px',
    fontFamily: 'monospace',
    fontSize: 11,
  },
  barRow: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
  },
  barLabel: {
    color: '#6b7280',
    minWidth: 120,
    flexShrink: 0,
  },
  barTrack: {
    flex: 1,
    height: 6,
    background: '#1f2937',
    borderRadius: 3,
    overflow: 'hidden',
  },
  activityRow: {
    display: 'flex',
    alignItems: 'center',
    gap: 6,
    marginTop: 2,
    color: '#9ca3af',
    fontSize: 11,
    fontFamily: 'monospace',
  },
  activityLabel: {
    color: '#6b7280',
    flexShrink: 0,
  },
  activityValue: {
    color: '#d1d5db',
  },
  staleAlert: {
    color: '#f59e0b',
    fontSize: 11,
    fontFamily: 'monospace',
    marginTop: 2,
  },
}

const STEP_LABELS: Record<string, any> = {
  prompting: 'prompting LLM',
  parsing: 'parsing YAML',
  validating: 'validating',
  backtesting: 'backtesting',
  evaluating_fitness: 'evaluating fitness',
  saving: 'saving',
}

const API = '/api/generator'
const STALE_THRESHOLD_MS = 90_000
const ACTIVE_STATES = new Set(['generating', 'backtesting', 'started'])
const TERMINAL_STATES = new Set(['completed', 'stopped', 'failed', 'error'])

function fmtSeconds(s: any) {
  if (!s || s <= 0) return '0s'
  const m = Math.floor(s / 60)
  const sec = Math.round(s % 60)
  if (m === 0) return `${sec}s`
  return `${m}m ${sec}s`
}

// ── Spinner SVG ───────────────────────────────────────────────────────────────

function Spinner() {
  return (
    <svg
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="none"
      stroke="#34d399"
      strokeWidth="2.5"
      strokeLinecap="round"
      style={{ animation: 'spin 1s linear infinite', flexShrink: 0 }}
    >
      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
      <path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />
    </svg>
  )
}

// ── Progress bars + activity ───────────────────────────────────────────────────

function LLMProgressBars({ runStatus, iterCount, passedCount, status, llmActivity, elapsedSeconds }: { runStatus?: any; iterCount?: any; passedCount?: any; status?: any; llmActivity?: any; elapsedSeconds?: any }) {
  const lastActivityTs = useRef<any>(null)
  const [staleSecs, setStaleSecs] = useState<any>(null)

  const targetPassed = runStatus?.target_passed ?? null
  const maxIter = runStatus?.max_iterations ?? null

  // Para runs completados, el backend provee passed_count directamente.
  // Usarlo como fuente de verdad si las iteraciones aún no cargaron (passedCount=0).
  const resolvedPassedCount = passedCount > 0
    ? passedCount
    : (runStatus?.passed_count ?? 0)

  // Track activity timestamp
  useEffect(() => {
    lastActivityTs.current = llmActivity ? Date.now() : null
    queueMicrotask(() => setStaleSecs(null))
  }, [llmActivity])

  // Stale timer — only when generating
  useEffect(() => {
    if (status !== 'generating' && status !== 'backtesting') {
      queueMicrotask(() => setStaleSecs(null))
      return
    }
    const iv = setInterval(() => {
      if (lastActivityTs.current !== null) {
        const elapsed = Date.now() - lastActivityTs.current
        if (elapsed >= STALE_THRESHOLD_MS) {
          setStaleSecs(Math.floor(elapsed / 1000))
        } else {
          setStaleSecs(null)
        }
      }
    }, 5000)
    return () => clearInterval(iv)
  }, [status])

  const isGenerating = status === 'generating' || status === 'backtesting'

  // bar fill helpers
  const passedPct = targetPassed != null && targetPassed > 0
    ? Math.min(100, (resolvedPassedCount / targetPassed) * 100) : 0
  const iterPct = maxIter != null && maxIter > 0
    ? Math.min(100, (iterCount / maxIter) * 100) : 0

  const passedLabel = targetPassed != null
    ? `${resolvedPassedCount}/${targetPassed} candidatas de Cribado`
    : `${resolvedPassedCount} candidatas de Cribado`
  const iterLabel = maxIter != null
    ? `${iterCount}/${maxIter} iters`
    : `${iterCount} iters`

  // activity text
  let activityText = null
  if (llmActivity) {
    const step = STEP_LABELS[llmActivity.step] || llmActivity.step
    const detail = llmActivity.detail ? ` · ${llmActivity.detail}` : ''
    activityText = `Iter ${llmActivity.iteration} · ${step}${detail}`
  }

  return (
    <div className="bg-panel gen-llm-progress" style={S.progressSection}>
      {/* Header row: titulo + elapsed */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
        <span style={{ color: '#9ca3af', fontSize: 10, letterSpacing: '0.05em' }}>PROGRESO LLM</span>
        <span style={{ color: '#6b7280', fontSize: 10, fontFamily: 'monospace' }}>
          {isGenerating && <Spinner />}
          {' '}
          <span style={{ color: elapsedSeconds > 0 ? '#d1d5db' : '#4b5563' }}>
            {fmtSeconds(elapsedSeconds)}
          </span>
          {isGenerating && <span style={{ color: '#4b5563', marginLeft: 4 }}>elapsed</span>}
        </span>
      </div>

      {/* Bar 1: Objetivo */}
      <div style={S.barRow}>
        <span style={S.barLabel}>Objetivo: {passedLabel}</span>
        <div style={S.barTrack}>
          <div style={{
            height: '100%',
            width: `${passedPct}%`,
            background: '#22c55e',
            borderRadius: 3,
            transition: 'width 0.4s ease',
          }} />
        </div>
      </div>

      {/* Bar 2: Iteraciones */}
      <div style={S.barRow}>
        <span style={S.barLabel}>Iteraciones: {iterLabel}</span>
        <div style={S.barTrack}>
          <div style={{
            height: '100%',
            width: `${iterPct}%`,
            background: '#3b82f6',
            borderRadius: 3,
            transition: 'width 0.4s ease',
          }} />
        </div>
      </div>

      {/* Activity line */}
      <div style={S.activityRow}>
        <span style={S.activityLabel}>Actividad:</span>
        {isGenerating && <Spinner />}
        {activityText
          ? <span style={S.activityValue}>{activityText}</span>
          : <span style={{ color: 'var(--color-text-secondary)' }}>Sin datos · requiere backend</span>
        }
      </div>

      {/* Stale alert */}
      {staleSecs !== null && (
        <div style={S.staleAlert}>
          ⚠ Sin actividad hace {staleSecs}s
        </div>
      )}
    </div>
  )
}

// ── Component ──────────────────────────────────────────────────────────────────

type SectionProps = { active?: boolean; children: React.ReactNode }
export function LLMLiveSection({ active = true, children }: SectionProps) { return <div hidden={!active}>{children}</div> }
export function LLMResultsSection({ active = true, children }: SectionProps) { return <div hidden={!active}>{children}</div> }
export function LLMReasoningSection({ active = true, children }: SectionProps) { return <div hidden={!active}>{children}</div> }
export function LLMIterationsSection({ active = true, children }: SectionProps) { return <div hidden={!active}>{children}</div> }
export function LLMQualitySection({ active = true, children }: SectionProps) { return <div hidden={!active}>{children}</div> }

export default function LLMResultsPanel({ section, milestoneFunnel = false, hideQualityArchive = false }: { section?: 'live' | 'results' | 'quality'; milestoneFunnel?: boolean; hideQualityArchive?: boolean } = {}) {
  const { runId, selectedRunId, llmIterations, llmTopResults, llmHistory, loadLLMIterations, loadLLMTop, activeRunStartTs, stopRun, pauseRun, resumeRun, progress } = useGeneratorStore()
  const currentProgress = runId && (progress?.run_id === runId || (!progress?.run_id && !selectedRunId)) ? progress : null
  const status = useGeneratorStore((s) => s.status)
  const runType = useGeneratorStore((s) => s.runType)
  const globalActivity = useStore((s) => s.llmActivity)
  const llmActivity = runType === 'llm' && runId && globalActivity?.run_id === runId ? globalActivity : null
  const [statusSnapshot, setStatusSnapshot] = useState<{ runId: string; runType: string; data: any } | null>(null)
  const runStatus = statusSnapshot?.runId === runId && statusSnapshot?.runType === runType ? statusSnapshot.data : null
  const [onlyPassed, setOnlyPassed] = useState(false)
  const [resultsTab, setResultsTab] = useState<'candidates' | 'iterations'>('candidates')
  const [displayIterations, setDisplayIterations] = useState<any[]>([])
  const [selectedIteration, setSelectedIteration] = useState<any>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [milestoneEnd, setMilestoneEnd] = useState<{ reason: string | null; lastRejection: string | null } | null>(null)
  const [iterationsError, setIterationsError] = useState<string | null>(null)
  const [funnelError, setFunnelError] = useState<string | null>(null)
  const llmIterationsError = useGeneratorStore((s) => s.llmIterationsError)
  // Each source clears only its own error when IT succeeds (never on retry click).
  const pollError = statusError || iterationsError || (runType !== 'milestone' ? (llmIterationsError || funnelError) : null)
  const [funnelSnapshot, setFunnelSnapshot] = useState<{ runId: string; runType: string; data: any } | null>(null)
  const funnel = funnelSnapshot?.runId === runId && funnelSnapshot?.runType === runType ? funnelSnapshot.data : null

  // ── Cronómetro client-side para LLM ────────────────────────────────────────
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const timerRef = useRef<any>(null)

  // Identity can repeat (A -> B -> A); invalidate requests by selection lifetime.
  const selectionVersion = useRef(0)
  useEffect(() => {
    selectionVersion.current += 1
    return () => { selectionVersion.current += 1 }
  }, [runId, runType])

  const fetchRunStatus = useCallback(async () => {
    if (!runId) return
    const version = selectionVersion.current
    try {
      const res = await fetch(
        runType === 'milestone'
          ? `${API}/llm/milestones/${runId}`
          : `${API}/llm/runs/${runId}/status`,
      )
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      if (!res.ok) {
        setStatusError(`No se pudo actualizar el estado del run (HTTP ${res.status}).`)
        return
      }
      setStatusError(null)
      {
        const data = await res.json()
        if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
        setStatusSnapshot({ runId, runType, data })
        if (runType === 'milestone') {
          const terminal = ['VALIDATED', 'COMPLETED_NO_VALIDATED_CANDIDATE', 'FAILED'].includes(data.state)
          setMilestoneEnd(terminal && data.state !== 'VALIDATED' ? milestoneEndOf(data) : null)
          const projected = projectMilestoneResults(data.shortlist || [])
          useGeneratorStore.setState({
            llmTopResults: projected,
            results: projected,
            allResults: projected,
            ...(terminal ? { status: data.state === 'FAILED' ? 'error' : 'completed' } : {}),
          })
        }
      }
    } catch (err) {
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      console.error('[LLMResultsPanel] Error fetching status:', err)
      setStatusError('No se pudo actualizar el estado del run (sin conexión con el backend).')
    }
  }, [runId, runType])

  // The read-only funnel is available for both classic and milestone runs.
  const fetchFunnel = useCallback(async () => {
    if (!runId || (runType === 'milestone' && !milestoneFunnel)) return
    const version = selectionVersion.current
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/funnel`)
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      if (res.ok) {
        const data = await res.json()
        if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
        setFunnelSnapshot({ runId, runType, data })
        setFunnelError(null)
      } else if (res.status === 404) {
        // Older backend without the funnel endpoint: nothing to show, not an error.
        setFunnelError(null)
      } else {
        setFunnelError(`No se pudo cargar el embudo (HTTP ${res.status}).`)
      }
    } catch (err) {
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      console.error('[LLMResultsPanel] Error fetching funnel:', err)
      setFunnelError('No se pudo cargar el embudo (sin conexión con el backend).')
    }
  }, [runId, runType, milestoneFunnel])

  const fetchIterations = useCallback(async () => {
    // Milestone runs have no classic iterations endpoint (S11): never call it.
    if (!runId || runType === 'milestone') return
    const version = selectionVersion.current
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/iterations?only_passed=${onlyPassed}`)
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      if (!res.ok) {
        setIterationsError(`No se pudieron cargar las iteraciones (HTTP ${res.status}).`)
        return
      }
      const data = await res.json()
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      setIterationsError(null)
      setDisplayIterations(Array.isArray(data) ? data : [])
    } catch (err) {
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      console.error('[LLMResultsPanel] Error fetching iterations:', err)
      setIterationsError('No se pudieron cargar las iteraciones (sin conexión con el backend).')
    }
  }, [onlyPassed, runId, runType])

  useEffect(() => {
    const isActive = ACTIVE_STATES.has(status)

    // Limpiar timer anterior siempre
    if (timerRef.current) {
      clearInterval(timerRef.current)
      timerRef.current = null
    }

    if (isActive) {
      // Si tenemos timestamp de inicio, calcular elapsed inicial
      const startTs = activeRunStartTs || Date.now()
      const initialElapsed = Math.floor((Date.now() - startTs) / 1000)
      queueMicrotask(() => setElapsedSeconds(initialElapsed))

      timerRef.current = setInterval(() => {
        const ts = activeRunStartTs || startTs
        setElapsedSeconds(Math.floor((Date.now() - ts) / 1000))
      }, 1000)
    } else if (TERMINAL_STATES.has(status)) {
      // Congelar el valor pero no resetear a 0 (para que se vea el total)
    }

    return () => {
      if (timerRef.current) clearInterval(timerRef.current)
    }
  }, [status, activeRunStartTs])

  // Clear all run-local state on every history switch, including terminal runs.
  useEffect(() => {
    const version = selectionVersion.current
    queueMicrotask(() => {
      if (useGeneratorStore.getState().runId !== runId || selectionVersion.current !== version) return
      setStatusSnapshot(null)
      setMilestoneEnd(null)
      setDisplayIterations([])
      setSelectedIteration(null)
      setOnlyPassed(false)
      setFunnelSnapshot(null)
      setStatusError(null)
      setIterationsError(null)
      setFunnelError(null)
      useGeneratorStore.setState({ llmIterationsError: null })
    })
  }, [runId, runType])

  // Fetch run status + iterations + top on mount or runId change
  useEffect(() => {
    if (!runId) return
    if (runType !== 'milestone') {
      loadLLMIterations(runId)
      loadLLMTop(runId, 5)
    }
    void Promise.resolve().then(fetchFunnel)
    void Promise.resolve().then(fetchRunStatus)
  }, [fetchFunnel, fetchRunStatus, loadLLMIterations, loadLLMTop, runId, runType])

  // Polling when generating/backtesting
  useEffect(() => {
    if (!runId) return
    if (status !== 'generating' && status !== 'backtesting') return
    const interval = setInterval(() => {
      fetchRunStatus()
      if (runType !== 'milestone') {
        loadLLMIterations(runId)
        loadLLMTop(runId, 5)
      }
      fetchFunnel()
    }, 4000)
    return () => clearInterval(interval)
  }, [fetchFunnel, fetchRunStatus, loadLLMIterations, loadLLMTop, runId, runType, status])

  // When onlyPassed changes, refetch filtered iterations
  useEffect(() => {
    if (!runId || runType === 'milestone') return
    void Promise.resolve().then(fetchIterations)
  }, [fetchIterations, onlyPassed, runId, runType])

  const retryPolling = () => {
    fetchRunStatus()
    if (runId && runType !== 'milestone') {
      loadLLMIterations(runId)
      loadLLMTop(runId, 5)
      fetchFunnel()
      // Always: the unfiltered fetch can fail too, and only its success clears it.
      fetchIterations()
    }
  }

  // Sync displayIterations from store when not filtering
  useEffect(() => {
    if (!onlyPassed) {
      queueMicrotask(() => setDisplayIterations(llmIterations))
    }
  }, [llmIterations, onlyPassed])

  function handleSelectIteration(iter: any) {
    setSelectedIteration((prev) => (prev?.id === iter.id ? null : iter))
  }

  // Compute iter/passed counts from store iterations
  // Filas provisionales (outcome='backtesting'/'in_progress') no cuentan como iteraciones terminadas
  const IN_PROGRESS_OUTCOMES = new Set(['backtesting', 'in_progress', 'prompting', 'validating'])
  const currentIterations = runType === 'milestone' ? [] : llmIterations.filter(i => i.run_id === runId)
  const iterCount = currentIterations.filter((i) => !IN_PROGRESS_OUTCOMES.has(i.outcome)).length
  const passedCount = currentIterations.filter((i) => i.outcome === 'pass').length
  const historyRun = llmHistory.find((run) => run.run_id === runId)
  const runData = { ...historyRun, ...runStatus }
  const completedElapsed = terminalElapsed(runData)
  const shownElapsed = TERMINAL_STATES.has(status) ? (completedElapsed ?? elapsedSeconds) : elapsedSeconds
  const model = runData.model ?? runData.llm_model ?? runData.config?.model ?? currentIterations.find(i => i.llm_model)?.llm_model
  const provider = runData.provider ?? runData.llm_provider ?? runData.config?.provider ?? currentIterations.find(i => i.llm_provider)?.llm_provider
  const milestoneCount = runType === 'milestone' ? funnel?.attempts : null
  const milestonePassed = runType === 'milestone' ? funnel?.candidates : null
  const repeatedAbstention = runType === 'milestone' && milestoneEnd?.reason === 'repeated_abstention'
  const liveCount = runType === 'milestone' ? (milestoneCount ?? runData.total_tested ?? runData.total_iterations ?? null) : (currentIterations.length ? iterCount : (runData.total_tested ?? runData.total_iterations ?? null))
  const liveMax = runData.max_iterations ?? null
  const liveCost = resolveLiveCost(currentIterations, runData.total_cost_usd)
  const livePct = typeof liveCount === 'number' && typeof liveMax === 'number' && liveMax > 0 ? Math.max(0, Math.min(100, liveCount / liveMax * 100)) : null
  const active = ACTIVE_STATES.has(status) || status === 'paused'
  const statusLabel: Record<string, string> = { generating: 'En curso', backtesting: 'En curso', started: 'En curso', in_progress: 'En curso', running: 'En curso', paused: 'Pausada', completed: 'Completada', stopped: 'Detenida', failed: 'Error', error: 'Error', GENERATING: 'En curso', SHORTLISTED: 'En curso', VALIDATING: 'En curso', VALIDATED: 'Validada', COMPLETED_NO_VALIDATED_CANDIDATE: 'Sin candidata validada', FAILED: 'Rechazada' }
  const phase = runType === 'milestone' ? (runStatus?.state ?? 'Sin datos') : status === 'paused' || TERMINAL_STATES.has(status) ? (statusLabel[status] ?? status) : llmActivity?.step ? (STEP_LABELS[llmActivity.step] || llmActivity.step) : 'Sin datos · requiere backend'
  const activityStep = status === 'paused' || TERMINAL_STATES.has(status) ? null : llmActivity?.step

  const pollingAlert = pollError && (
    <div role="alert" style={{ border: '1px solid #f59e0b', borderRadius: 6, padding: '6px 10px', color: '#f59e0b', fontSize: 11, fontFamily: 'monospace', display: 'flex', gap: 8, alignItems: 'center' }}>
      <span>{pollError}</span>
      <button type="button" onClick={retryPolling} style={{ background: 'transparent', border: '1px solid #f59e0b', borderRadius: 3, color: '#f59e0b', fontSize: 10, fontFamily: 'monospace', cursor: 'pointer' }}>Reintentar</button>
    </div>
  )

  // ── No run active ──────────────────────────────────────────────────────────

  if (!runId) {
    return (
      <div className="bg-panel" style={S.empty}>
        Configura un run LLM y presiona "Iniciar LLM" para empezar.
      </div>
    )
  }

  // ── Render ────────────────────────────────────────────────────────────────

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <LLMLiveSection active={!section || section === 'live'}>
      <div className="gen-live-stack">
      <div hidden><ProgressPanel terminalElapsedSeconds={completedElapsed} /></div>
      {runType === 'llm' && <section aria-label="Telemetría classic">
        {!currentProgress && <div>Sin datos · requiere backend</div>}
        {currentProgress?.error_message && <div role="alert">{currentProgress.error_message}</div>}
        {currentProgress?.current_strategy && <div>Estrategia actual: {currentProgress.current_strategy}</div>}
        {currentProgress?.estimated_remaining_seconds != null && <div>Tiempo restante estimado: {fmtSeconds(currentProgress.estimated_remaining_seconds)}</div>}
      </section>}
      <section className="llm-live-strip" aria-label="Estado de la corrida">
        <strong>{statusLabel[status] ?? status}</strong><span>{runId}</span><span>{runType === 'milestone' ? 'Milestone' : 'Classic'}</span><span>{phase}</span>
        <span>Iteraciones: {liveCount ?? '—'} / {liveMax ?? '—'}</span>
        {livePct != null && <span className="llm-live-mini" role="progressbar" aria-label="Progreso de iteraciones" aria-valuemin={0} aria-valuemax={100} aria-valuenow={livePct}><i style={{ width: `${livePct}%` }} /></span>}
        <span>Costo: {liveCost.total == null ? (runType === 'milestone' && !liveCost.incomplete ? 'no disponible' : '—') : formatNumber(liveCost.total, 3)} / {typeof runData.max_budget_usd === 'number' ? formatNumber(runData.max_budget_usd, 3) : '—'} USD</span><span>{fmtSeconds(shownElapsed)}</span>
        <span className="llm-live-spacer" />
        {runType === 'llm' && active && (status === 'paused' ? <button type="button" onClick={resumeRun}>Reanudar</button> : <button type="button" onClick={pauseRun}>Pausar</button>)}
        <button type="button" onClick={stopRun} disabled={!active}>Detener</button>
      </section>
      <div data-testid="milestone-stepper-block" className="llm-live-track gen-live-card">
        <strong>Actividad · fase actual: {phase}</strong><p>Etapas ilustrativas · requiere backend<HelpPopover label="Ayuda: Etapas detalladas">Etapas detalladas: Ilustrativo · requiere datos nuevos del backend</HelpPopover></p>
        <div className="gen-live-header-meta">
          <span>Modelo: {provider ? `${provider} / ` : ''}{model ?? (runType === 'milestone' ? <span title="El API del milestone no informa el modelo.">no disponible</span> : '—')}</span>
          {runStatus?.design_window && <span>Diseño / Cribado: {runStatus.design_window.from ?? runStatus.design_window.date_from} → {runStatus.design_window.to ?? runStatus.design_window.date_to}</span>}
          {runStatus?.holdout_window && <span>Holdout / Replay: {runStatus.holdout_window.from ?? runStatus.holdout_window.date_from} → {runStatus.holdout_window.to ?? runStatus.holdout_window.date_to}</span>}
        </div>
        {runType === 'milestone' ? <MilestoneStepper state={runStatus?.state} hasHoldout={Boolean(runStatus?.holdout_window)} /> : <ol className="gen-live-stepper" aria-label="Etapas de actividad"><li className={['prompting', 'parsing', 'validating'].includes(activityStep) ? 'active' : activityStep === 'backtesting' ? 'done' : undefined}>Diseñando</li><li className={activityStep === 'backtesting' ? 'active' : undefined}>Backtesting</li><li className={activityStep === 'evaluating_fitness' ? 'active' : undefined}>Evaluando</li></ol>}
        {milestoneEnd && <div data-testid="milestone-end-reason">
          Motivo de fin: {milestoneEnd.reason ? milestoneReasonLabel(milestoneEnd.reason) : 'sin motivo informado'}
          {milestoneEnd.lastRejection && <> · último rechazo: {milestoneEnd.lastRejection}</>}
        </div>}
      </div>
      <LiveKpis iterations={currentIterations} count={runType === 'milestone' ? (milestoneCount ?? runData.total_tested ?? runData.total_iterations ?? null) : (currentIterations.length ? iterCount : (runData.total_tested ?? runData.total_iterations ?? null))} passed={runType === 'milestone' ? (milestonePassed ?? runData.passed_count ?? runData.total_passed ?? null) : (currentIterations.length ? passedCount : (runData.passed_count ?? runData.total_passed ?? null))} max={runData.max_iterations ?? null} cost={runData.total_cost_usd} elapsed={shownElapsed} milestone={runType === 'milestone'} runId={runId} lane={runType === 'milestone' ? 'Milestone' : 'Classic'} model={model ? `${provider ? `${provider} / ` : ''}${model}` : null} window={runStatus?.design_window && (runStatus.design_window.from ?? runStatus.design_window.date_from) && (runStatus.design_window.to ?? runStatus.design_window.date_to) ? `${runStatus.design_window.from ?? runStatus.design_window.date_from} → ${runStatus.design_window.to ?? runStatus.design_window.date_to}` : null} target={runData.target_passed ?? null} budget={runData.max_budget_usd ?? null} />
      {runType !== 'milestone' && <LLMProgressBars
        key={runId}
        runStatus={runStatus}
        iterCount={iterCount}
        passedCount={passedCount}
        status={status}
        llmActivity={llmActivity}
        elapsedSeconds={shownElapsed}
      />}

      {(!section || section === 'live') && pollingAlert}
      <div className="gen-live-grid llm-live-middle">
        <div className="gen-live-card">{runType === 'milestone' ? (milestoneFunnel ? <MilestoneFunnel /> : <p>Embudo: Sin datos · requiere backend</p>) : <LLMFunnel funnel={funnel} />}</div>
        <section className="gen-live-card" aria-label="Actividad reciente"><h3>Actividad reciente</h3><p>Ilustrativo · requiere datos nuevos del backend</p><p>Sin datos · requiere backend</p></section>
      </div>
      <section className="gen-live-card llm-live-ledger" aria-label="Iteraciones">{runType === 'milestone' ? <p>Iteraciones clásicas no disponibles<HelpPopover label="Ayuda: Iteraciones clásicas">Este carril no lista filas de iteraciones clásicas.</HelpPopover></p> : <><div style={S.filterRow}>
        <label style={S.checkboxLabel}>
          <input
            type="checkbox"
            style={{ accentColor: '#6b7280', cursor: 'pointer' }}
            checked={onlyPassed}
            onChange={(e) => setOnlyPassed(e.target.checked)}
          />
          Solo candidatas de Cribado
        </label>
      </div>

      <LLMIterationsTable iterations={displayIterations.filter(i => i.run_id === runId)} /></>}</section>
      <details className="llm-live-extra"><summary>Estado y guardas · mapa de nichos</summary><section aria-label="Estado y guardas">{runType === 'milestone' ? <p>Guardas clásicas no disponibles<HelpPopover label="Ayuda: Guardas clásicas">Las guardas clásicas no están disponibles para este carril.</HelpPopover></p> : <LLMSummaryBar runStatus={runStatus} iterations={currentIterations} />}</section><section aria-label="Razonamiento">{runType === 'milestone' ? <p>Razonamiento por iteración no disponible<HelpPopover label="Ayuda: Razonamiento por iteración">Razonamiento por iteración no disponible para milestone.</HelpPopover></p> : <p>Seleccioná una iteración para inspeccionar su razonamiento.</p>}</section><NicheArchive runId={runId} /></details>
      </div>
      </LLMLiveSection>
      <LLMQualitySection active={!section || section === 'quality'}><section aria-label="Tablero de calidad" className="llm-quality-board">{runType !== 'milestone' && <QualityPanelGate runId={runId} board />}{section === 'quality' && !hideQualityArchive && <NicheArchive runId={runId} />}</section></LLMQualitySection>
      <LLMResultsSection active={!section || section === 'results'}><div className="gen-results-layout llm-results-board">
        <section className="llm-results-summary" aria-label="Resumen de la corrida">
          {[['Run ID', runId], ['Carril', runType === 'milestone' ? 'Milestone' : 'Classic'], ['Modelo', model], ['Diseño', runData.design_window && (runData.design_window.from ?? runData.design_window.date_from) && (runData.design_window.to ?? runData.design_window.date_to) ? `${runData.design_window.from ?? runData.design_window.date_from} → ${runData.design_window.to ?? runData.design_window.date_to}` : null], ['Holdout', runData.holdout_window && (runData.holdout_window.from ?? runData.holdout_window.date_from) && (runData.holdout_window.to ?? runData.holdout_window.date_to) ? `${runData.holdout_window.from ?? runData.holdout_window.date_from} → ${runData.holdout_window.to ?? runData.holdout_window.date_to}` : null], ['Estado', repeatedAbstention ? milestoneReasonLabel('repeated_abstention') : runData.terminal_reason ? `${statusLabel[status] ?? status} · ${milestoneReasonLabel(runData.terminal_reason)}` : (statusLabel[runData.state] ?? runData.state ?? statusLabel[status] ?? status)], ['Iteraciones', liveCount == null ? null : `${liveCount}${liveMax != null ? ` / ${liveMax}` : ''}`], ['Costo', liveCost.total == null ? null : `${formatNumber(liveCost.total, 2)} USD`], ['Duración', activeRunStartTs || completedElapsed != null ? fmtSeconds(shownElapsed) : null]].map(([label, value]) => <div key={String(label)}><span>{label}</span><strong>{value ?? 'Sin datos'}</strong></div>)}
        </section>
        <section className="llm-results-funnel" aria-label="Embudo de resultados"><strong>Embudo · % etapa anterior</strong>{[['Iteraciones', funnel?.attempts], ['Candidatas', funnel?.candidates], ['Lista corta', Array.isArray(runStatus?.shortlist) ? runStatus.shortlist.length : null], ['Validada', runStatus?.state === 'VALIDATED' ? 1 : runStatus?.state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 0 : null]].map(([label, count], index, stages) => <div className="llm-results-stage" key={String(label)}><span>{label}: {typeof count === 'number' ? count : 'Sin datos'} · {index > 0 && typeof count === 'number' && typeof stages[index - 1][1] === 'number' && Number(stages[index - 1][1]) > 0 ? `${formatNumber(count / Number(stages[index - 1][1]) * 100, 1)}%` : '—'}</span><div className="llm-results-track"><i style={{ width: typeof count === 'number' && typeof stages[0][1] === 'number' && Number(stages[0][1]) > 0 ? `${Math.min(100, count / Number(stages[0][1]) * 100)}%` : '0%' }} /></div></div>)}</section>
        {repeatedAbstention && <p><span>Abstenciones repetidas; el costo incurrido se mantiene.</span><HelpPopover label="Ayuda: Abstenciones repetidas">El modelo respondió sin una estrategia dos veces seguidas. El costo ya incurrido se mantiene.</HelpPopover></p>}{section === 'results' && pollingAlert}
        <div className="llm-results-workspace"><div className="llm-results-master">
          {runType === 'milestone' && runStatus?.mechanism_diversity && <MechanismDiversityBlock diversity={runStatus.mechanism_diversity} showCounts compact />}
          <div role="tablist" aria-label="Vista de resultados"><button role="tab" aria-selected={resultsTab === 'candidates'} onClick={() => setResultsTab('candidates')}>Candidatas {runType === 'milestone' ? (Array.isArray(runStatus?.shortlist) ? llmTopResults.length : '—') : (llmIterationsError || currentIterations.some(i => i.outcome === 'pass' && i.strategy_id == null) ? '—' : currentIterations.filter(i => i.passes_filters === 1 && i.outcome === 'pass' && i.strategy_id != null).length)}</button><button role="tab" aria-label="Iteraciones" aria-selected={resultsTab === 'iterations'} onClick={() => setResultsTab('iterations')}>Iteraciones {liveCount ?? '—'}</button></div>
          <div hidden={resultsTab !== 'candidates'}><LLMTopPanel topResults={llmTopResults} onSelectIteration={handleSelectIteration} milestoneStatus={runStatus} parentOwnsAlert classicPreview /></div>
          {resultsTab === 'iterations' && <section className="llm-results-internal-scroll" tabIndex={0} aria-label="Iteraciones de resultados">{runType === 'milestone' ? <p>Iteraciones clásicas no disponibles<HelpPopover label="Ayuda: Iteraciones clásicas en resultados">Este carril no lista iteraciones clásicas.</HelpPopover></p> : <LLMIterationsTable iterations={currentIterations} />}</section>}{runType !== 'milestone' && selectedIteration && <section className="llm-results-internal-scroll" tabIndex={0} aria-label="Detalle de iteración"><LLMReasoningPanel iteration={selectedIteration} /></section>}
        </div></div></div></LLMResultsSection>
    </div>
  )
}
