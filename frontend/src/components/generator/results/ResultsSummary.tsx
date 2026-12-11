import { formatElapsed, terminalElapsed } from '../live/LiveKpis'
import { STAGE_TITLE, costLabel, stageSummary } from '../RunHistory'

type Props = { mode: 'auto' | 'milestone' | 'llm'; status?: string; run?: any; funnel?: any }
const value = (v: any) => v == null ? 'no disponible' : String(v)
const windowLabel = (window: any) => {
  const from = window?.from ?? window?.date_from
  const to = window?.to ?? window?.date_to
  return from && to ? `${from} → ${to}` : 'no disponible'
}

export default function ResultsSummary({ mode, status, run, funnel }: Props) {
  const data = run || {}
  const milestone = mode === 'milestone'
  const active = ['started', 'generating', 'backtesting', 'paused'].includes(status || '') || ['GENERATING', 'SHORTLISTED', 'DISPATCHING', 'VALIDATING'].includes(data.state)
  const iterations = mode === 'auto' ? data.tested : funnel?.attempts ?? data.iterations_completed ?? data.total_tested ?? data.total_iterations
  const max = mode === 'auto' ? data.total_strategies : data.max_iterations
  const candidates = mode === 'auto' ? data.passed : funnel?.candidates ?? data.total_passed ?? data.passed_count
  const shortlistRows = Array.isArray(data.shortlist) ? data.shortlist : null
  const shortlist = shortlistRows ? shortlistRows.length : null
  const validated = typeof data.validated_count === 'number' ? data.validated_count : data.state === 'VALIDATED' && data.candidate ? 1 : data.state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 0 : null
  const elapsed = terminalElapsed(data)
  const cost = costLabel(data.total_cost_usd)
  const stages = stageSummary({
    ...data,
    run_type: mode === 'auto' ? 'auto' : 'llm',
    lane: mode === 'milestone' ? 'milestone' : mode === 'llm' ? 'classic' : data.lane,
    iterations_completed: mode === 'auto' ? data.tested : data.iterations_completed ?? funnel?.attempts,
    total_passed: data.total_passed ?? data.passed_count ?? (mode === 'auto' ? data.passed : funnel?.candidates),
  })
  const holdoutMissing = windowLabel(data.holdout_window) === 'no disponible'
  const replayMetricsMissing = !shortlistRows?.some((item: any) => item?.replay_pf != null || item?.replay_trades != null)
  const historicalGap = milestone && data.state === 'VALIDATED' && holdoutMissing && replayMetricsMissing
  const title = historicalGap ? 'Evidencia histórica no disponible' : active ? 'Corrida en curso' : milestone
    ? data.state === 'VALIDATED' ? 'Una candidata validada en Replay'
      : data.state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 'Sin candidata validada'
      : 'Resultado de la corrida'
    : mode === 'auto' && status === 'completed' ? 'Corrida AUTO finalizada' : 'Resultado de la corrida'
  const design = data.design_window ?? (mode === 'auto' ? data : null)
  const terminalLabels: Record<string, string> = { VALIDATED: 'Validada', REJECTED: 'Rechazada', COMPLETED_NO_VALIDATED_CANDIDATE: 'Sin candidata validada', FAILED: 'Fallida', STOPPED: 'Detenida', CANCELLED: 'Detenida' }
  const terminal = terminalLabels[data.state]
  const reason = data.terminal_reason
  const ending = terminal ? `${terminal}${reason ? ` · ${reason}` : ''}` : value(reason)
  return <section className="gen-results-summary" aria-label="Resumen de la corrida">
    <p className="gen-section-eyebrow">Resumen</p><h2>{title}</h2>
    <p title={STAGE_TITLE} style={{ maxWidth: 720, lineHeight: 1.35 }}>{stages}</p>
    {mode !== 'auto' && <p>Modelo: {[data.provider, data.model].filter(Boolean).join(' / ') || 'no disponible'}</p>}
    <div className="gen-results-kpis">
      <div><span>{mode === 'auto' ? 'Testeadas / generadas' : 'Iteraciones completadas / máximo'}</span><strong title={iterations == null || max == null ? 'no informado por la API' : undefined}>{iterations ?? '—'} / {max ?? '—'}</strong></div>
      <div><span>Pasaron Cribado</span><strong title={candidates == null ? 'no informado por la API; filas guardadas no son pases' : undefined}>{candidates == null ? 'no disponible' : candidates}</strong></div>
      <div><span>Lista corta / Replay validado</span><strong>{shortlist == null && validated == null ? 'no disponible' : `${value(shortlist)} / ${value(validated)}`}</strong></div>
      <div><span>Duración / costo</span><strong>{elapsed == null ? 'no disponible' : formatElapsed(elapsed)}</strong><small>{cost}</small></div>
    </div>
    <div className="gen-results-meta"><span>Diseño / Cribado: {windowLabel(design)}</span><span>Holdout / Replay: {windowLabel(data.holdout_window)}</span><span>Fin: {ending}</span></div>
  </section>
}
