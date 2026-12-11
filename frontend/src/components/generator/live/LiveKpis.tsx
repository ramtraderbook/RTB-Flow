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

export default function LiveKpis({ iterations, count, passed, max, cost, elapsed, milestone = false }: { iterations: any[]; count: number | null; passed: number | null; max: number | null; cost?: number | null; elapsed: number; milestone?: boolean }) {
  const unpricedRepair = iterations.some(i => {
    let audit = i.llm_audit_json
    if (typeof audit === 'string') {
      try { audit = JSON.parse(audit) } catch { audit = null }
    }
    return [i.unpriced_repair_timeouts, audit?.unpriced_repair_timeouts].some(value => Number.isInteger(value) && value > 0)
  })
  const incomplete = unpricedRepair || iterations.some(i => typeof i.cost_usd !== 'number' || !Number.isFinite(i.cost_usd))
  const total = unpricedRepair ? null : typeof cost === 'number' && Number.isFinite(cost) ? cost : cost !== undefined || incomplete ? null : iterations.length ? iterations.reduce((sum, i) => sum + i.cost_usd, 0) : null
  return <section className="gen-live-kpis" aria-label="Indicadores de la corrida">
    <div><span>Iteraciones</span><strong title={count == null || max == null ? 'no informado por la API' : undefined}>{count ?? '—'} / {max ?? '—'}</strong></div>
    <div><span>Candidatas Cribado</span><strong>{passed ?? '—'}</strong></div>
    <div><span>Costo LLM</span><strong title={total == null && incomplete ? 'costo incompleto: hay iteraciones sin precio' : total == null && milestone ? 'El API del milestone no informa el costo LLM acumulado.' : undefined}>{total == null ? (milestone && !incomplete ? 'no disponible' : '—') : `${formatNumber(total, 3)} USD`}</strong></div>
    <div><span>Tiempo</span><strong>{formatElapsed(elapsed)}</strong></div>
  </section>
}
