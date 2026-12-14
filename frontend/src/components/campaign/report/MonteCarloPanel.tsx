import { formatNumber } from '../../../utils/formatNumber'
import { redactReservedWindowKeys } from '../reservedWindowGuard'

type Stats = { reason?: string; profit?: Record<string, number>; drawdown_pct?: Record<string, number> }
type Model = { verdict?: string; funding_stress?: string; stats?: Stats; iid_comparison?: { method?: string; diagnostic_only?: boolean } }
export type MonteCarloEvidence = { method?: string; n_sims?: number; block_length?: number; dropout?: number; models?: Record<string, Model> }
const safe = (v: unknown) => typeof v === 'string' ? redactReservedWindowKeys(v).value : 'No disponible'
const num = (v: unknown, digits = 2) => typeof v === 'number' && Number.isFinite(v) ? formatNumber(v, digits) : 'No disponible'
export default function MonteCarloPanel({ data, error, loading }: { data?: MonteCarloEvidence | null; error?: boolean; loading?: boolean }) {
  return <section id="report-monte-carlo"><h2>Monte Carlo</h2>
    {error ? <p>Error al cargar Monte Carlo</p> : loading ? <p>Cargando Monte Carlo…</p> : !data ? <p>Sin evidencia Monte Carlo</p> : <>
      <p>Método: <span>{safe(data.method)}</span> · Simulaciones: {num(data.n_sims, 0)} · Bloque: {num(data.block_length, 0)} · Dropout: {num(data.dropout)}</p>
      {(['native', 'legacy'] as const).map(name => { const model = data.models?.[name]; return <section key={name} aria-label={name}><h3>{name}</h3>{!model ? <p>No disponible</p> : <>
        <p>Veredicto: {safe(model.verdict)}</p>
        <table style={{ width: 'auto', minWidth: 220 }}><tbody>{(['p10', 'p50', 'p90'] as const).map(k => <tr key={k}><th>PnL {k.toUpperCase()}</th><td style={{ textAlign: 'right', fontFamily: 'monospace' }}>{num(model.stats?.profit?.[k])}</td></tr>)}<tr><th>Drawdown P90 %</th><td style={{ textAlign: 'right', fontFamily: 'monospace' }}>{num(model.stats?.drawdown_pct?.p90)}</td></tr></tbody></table>
        <p>Funding stress: <span className="report-verdict" style={{ color: model.funding_stress === 'applied' ? '#22c55e' : '#f59e0b', background: model.funding_stress === 'applied' ? '#052e16' : '#451a03' }}>{safe(model.funding_stress)}</span> · Razón: {safe(model.stats?.reason)}</p>
        {model.iid_comparison && <p>Comparación diagnóstica: <span>{safe(model.iid_comparison.method)}</span></p>}
      </>}</section> })}
      <p>Diagnóstico de solo lectura; no constituye aprobación.</p>
    </>}
  </section>
}
