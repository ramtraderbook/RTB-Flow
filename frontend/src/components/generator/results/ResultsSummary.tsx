import { formatNumber } from '../../../utils/format'
import { formatElapsed, terminalElapsed } from '../live/LiveKpis'
import { resolveRunStatus } from '../runStatus'

type Props = { mode: 'auto' | 'milestone' | 'llm'; status?: string; run?: any; funnel?: any; rejectionTotal?: number | null }
const value = (v: any) => v == null ? 'no disponible' : String(v)
const windowLabel = (window: any) => {
  const from = window?.from ?? window?.date_from
  const to = window?.to ?? window?.date_to
  return from && to ? `${from} → ${to}` : 'no disponible'
}

export default function ResultsSummary({ mode, status, run, funnel, rejectionTotal }: Props) {
  const data = run || {}
  const milestone = mode === 'milestone'
  const resolved = resolveRunStatus({ ...data, status: status ?? data.status })
  const active = mode === 'auto' ? ['started', 'generating', 'backtesting', 'paused'].includes(status || '') : resolved.tone === 'info' || resolved.label === 'Pausada'
  const title = active ? 'Corrida en curso' : milestone
    ? data.state === 'VALIDATED' ? 'Una candidata validada en Replay'
      : data.state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 'Sin candidata validada'
      : 'Resultado de la corrida'
    : mode === 'auto' && status === 'completed' ? 'Corrida AUTO finalizada' : 'Resultado de la corrida'
  const iterations = mode === 'auto' ? data.tested ?? data.total_tested : funnel?.attempts ?? data.total_tested ?? data.total_iterations
  const max = mode === 'auto' ? data.total_strategies ?? data.total_generated : data.max_iterations
  const candidates = mode === 'auto' ? data.passed ?? data.total_passed : funnel?.candidates ?? data.passed_count
  const shortlist = Array.isArray(data.shortlist) ? data.shortlist.length : null
  const validated = data.state === 'VALIDATED' ? 1 : data.state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 0 : null
  const elapsed = terminalElapsed(data) ?? (typeof data.elapsed_seconds === 'number' ? data.elapsed_seconds : null)
  const cost = typeof data.total_cost_usd === 'number' ? `${formatNumber(data.total_cost_usd, 2)} USD` : 'no disponible'
  const design = data.design_window ?? (mode === 'auto' ? data : null)
  const reason = data.terminal_reason
  const ending = `${resolved.label}${reason ? ` · ${reason}` : ''}`
  if (mode === 'auto') {
    const missing = 'Sin datos · requiere backend'
    const actualWindow = data.config ?? data
    const window = windowLabel(actualWindow)
    const inconsistent = iterations != null && iterations > 0 && (max == null || max < iterations)
    const filters = data.config
    const filterNames: [string, string][] = [['min_profit_factor', 'MIN PF'], ['max_drawdown_pct', 'MAX DD'], ['min_trades', 'MIN TRADES'], ['min_win_rate', 'MIN WR'], ['max_consecutive_losses', 'MAX CONSEC'], ['max_stagnation_pct', 'MAX STAG'], ['min_avg_trade_pnl', 'MIN AVG PNL'], ['min_payout_ratio', 'MIN PAYOUT']]
    const entries = filterNames.filter(([key]) => typeof filters?.[key] === 'number' && Number.isFinite(filters[key]))
    return <section className="auto-results-summary" aria-label="Resumen de la corrida">
      <h2>{title}</h2>
      {rejectionTotal != null && <p>Entradas rechazadas por mínimo nocional: {rejectionTotal.toLocaleString('es-AR')}</p>}
      {entries.length > 0 && <p>Replay · {entries.map(([key, label]) => `${label}: ${formatNumber(filters[key], 2)}`).join(' · ')}</p>}
      <div className="auto-results-summary-strip">
        <div><span>Run ID</span><strong>{data.run_id ?? missing}</strong></div>
        <div><span>Estado</span><strong>{status || data.status ? resolved.label : missing}</strong></div>
        <div><span>Estrategias</span><strong>{inconsistent ? `${iterations} testeadas` : iterations == null && max == null ? missing : `${iterations ?? '—'} / ${max ?? '—'}`}</strong>{inconsistent && <small>Generadas: {max == null || max === 0 ? missing : max}</small>}{candidates != null && <small>{candidates} pasaron</small>}</div>
        <div><span>Ventana</span><strong>{window === 'no disponible' ? missing : window}</strong></div>
        <div><span>Duración</span><strong>{elapsed == null ? missing : formatElapsed(elapsed)}</strong></div>
      </div>
    </section>
  }
  return <section className="gen-results-summary" aria-label="Resumen de la corrida">
    <p className="gen-section-eyebrow">Resumen</p><h2>{title}</h2>
    {mode !== 'auto' && <p>Modelo: {[data.provider, data.model].filter(Boolean).join(' / ') || 'no disponible'}</p>}
    <div className="gen-results-kpis">
      <div><span>{mode === 'auto' ? 'Testeadas / generadas' : 'Iteraciones completadas / máximo'}</span><strong title={iterations == null || max == null ? 'no informado por la API' : undefined}>{iterations ?? '—'} / {max ?? '—'}</strong></div>
      <div><span>Candidatas Cribado</span><strong>{value(candidates)}</strong></div>
      <div><span>Lista corta / Replay validado</span><strong>{shortlist == null && validated == null ? 'no disponible' : `${value(shortlist)} / ${value(validated)}`}</strong></div>
      <div><span>Duración / costo</span><strong>{elapsed == null ? 'no disponible' : formatElapsed(elapsed)}</strong><small>{cost}</small></div>
    </div>
    <div className="gen-results-meta"><span>Diseño / Cribado: {windowLabel(design)}</span><span>Holdout / Replay: {windowLabel(data.holdout_window)}</span><span>Fin: {ending}</span></div>
  </section>
}
