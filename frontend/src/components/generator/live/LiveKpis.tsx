import { formatNumber } from '../../../utils/format'

export function formatElapsed(seconds: number) {
  const s = Math.max(0, Math.round(seconds || 0))
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`
}

export function terminalElapsed(run: any): number | null {
  if (typeof run?.elapsed_seconds === 'number' && run.elapsed_seconds > 0) return run.elapsed_seconds
  const start = Date.parse(run?.created_at)
  const end = Date.parse(run?.completed_at)
  return Number.isFinite(start) && Number.isFinite(end) && end >= start ? (end - start) / 1000 : null
}

export function resolveLiveCost(iterations: any[], cost?: number | null) {
  const unpricedRepair = iterations.some(i => {
    let audit = i.llm_audit_json
    if (typeof audit === 'string') {
      try { audit = JSON.parse(audit) } catch { audit = null }
    }
    return [i.unpriced_repair_timeouts, audit?.unpriced_repair_timeouts].some(value => Number.isInteger(value) && value > 0)
  })
  const incomplete = unpricedRepair || iterations.some(i => typeof i.cost_usd !== 'number' || !Number.isFinite(i.cost_usd))
  const total = unpricedRepair ? null : typeof cost === 'number' && Number.isFinite(cost) ? cost : cost !== undefined || incomplete ? null : iterations.length ? iterations.reduce((sum, i) => sum + i.cost_usd, 0) : null
  return { total, incomplete }
}

export default function LiveKpis({ iterations, count, passed, max, cost, elapsed, milestone = false, runId, lane, model, window, target, budget }: { iterations: any[]; count: number | null; passed: number | null; max: number | null; cost?: number | null; elapsed: number; milestone?: boolean; runId?: string | null; lane?: string | null; model?: string | null; window?: string | null; target?: number | null; budget?: number | null }) {
  const { total, incomplete } = resolveLiveCost(iterations, cost)
  const progress = (value: number | null | undefined, limit: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) && typeof limit === 'number' && Number.isFinite(limit) && limit > 0 ? Math.max(0, Math.min(100, value / limit * 100)) : null
  const iterPct = progress(count, max)
  const costPct = progress(total, budget)
  const passedPct = progress(passed, target)
  const bar = (label: string, value: number | null) => value == null ? null : <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={value} style={{ height: 5, background: 'var(--color-border)', marginTop: 6 }}><div style={{ width: `${value}%`, height: '100%', background: 'var(--color-focus-ring)' }} /></div>
  return <section aria-label="Indicadores de la corrida" style={{ background: 'var(--color-panel)', border: '1px solid var(--color-border-row)', borderRadius: 10, padding: '12px 16px', fontSize: 12 }}>
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 24, borderBottom: '1px solid var(--color-border-row)', paddingBottom: 8 }}>
      {[['Run', runId], ['Carril', lane], ['Modelo', model], ['Ventana', window]].map(([label, value]) => <span key={label} style={{ color: 'var(--color-text-secondary)' }}>{label} <b style={{ color: 'var(--color-text)', marginLeft: 6 }}>{value || 'Sin datos'}</b></span>)}
    </div>
    <div className="gen-live-kpis">
      <div><span>Iteraciones / max</span><strong title={count == null || max == null ? 'no informado por la API' : undefined}>{count ?? '—'} / {max ?? '—'}</strong>{iterPct != null && <span>{formatNumber(iterPct, 1)}%</span>}{bar('Iteraciones', iterPct)}</div>
      <div><span>Target pasadas · Cribado</span><strong>{passed ?? '—'}</strong>{target != null && <span> / {target}</span>}{bar('Target Cribado', passedPct)}</div>
      <div><span>Costo / max budget USD</span><strong title={total == null && incomplete ? 'costo incompleto: hay iteraciones sin precio' : total == null && milestone ? 'El API del milestone no informa el costo LLM acumulado.' : undefined}>{total == null ? (milestone && !incomplete ? 'no disponible' : '—') : `${formatNumber(total, 3)} USD`}</strong>{budget != null && <span> / {formatNumber(budget, 3)} USD</span>}{costPct != null && <span>{formatNumber(costPct, 1)}%</span>}{bar('Presupuesto', costPct)}</div>
      <div><span>Tiempo transcurrido</span><strong>{formatElapsed(elapsed)}</strong></div>
    </div>
  </section>
}
