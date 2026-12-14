import type { ApiError, StressDetails } from '../campaignApi'
import ApiErrorBanner from '../ApiErrorBanner'
import { redactReservedWindowKeys } from '../reservedWindowGuard'
import { formatNumber, formatFractionPct } from '../../../utils/formatNumber'

const fmt = (n: number | null, digits = 2) => typeof n === 'number' && Number.isFinite(n) ? formatNumber(n, digits) : 'No disponible'
const safe = (s: string) => redactReservedWindowKeys(s).value
const yesNo = (v: boolean | null) => v == null ? 'No disponible (inconcluso)' : v ? 'Sí' : 'No'

export default function StressPanel({ state }: { state: { data: StressDetails | null; loading: boolean; error: ApiError | null } }) {
  const scenarios = state.data?.scenarios
  const latency = state.data?.latency
  return <>
    <section id="report-scenarios" aria-label="Escenarios de robustez"><h2>Escenarios de robustez</h2>
      {state.loading ? <p role="status">Cargando estrés…</p> : state.error ? <ApiErrorBanner error={state.error} /> : !scenarios ? <p>No disponible</p> : <>
        <p>Veredicto del gate: <strong>{safe(scenarios.gate_verdict)}</strong> · Veredicto del recibo: <strong>{safe(scenarios.receipt_verdict)}</strong></p>
        <p>Aceptación explícita de CAUTION: {yesNo(scenarios.accept_caution_opt_in)}</p>
        {scenarios.rows.length ? <div className="report-table-scroll"><table><thead><tr><th>Escenario</th><th>PnL base (USDT)</th><th>PnL estrés (USDT)</th><th>Retención</th><th>Pasó</th></tr></thead><tbody>{scenarios.rows.map((row, i) => <tr key={i}><td>{safe(row.name)}</td><td className="tabular-nums text-right">{fmt(row.baseline_pnl)}</td><td className="tabular-nums text-right">{fmt(row.stressed_pnl)}</td><td className="tabular-nums text-right">{formatFractionPct(row.retention_ratio).replace(/^\+/, '')}</td><td>{yesNo(row.passed)}</td></tr>)}</tbody></table></div> : <p>No disponible</p>}
      </>}
    </section>
    <section id="report-latency" aria-label="Latencia"><h2>Latencia</h2>
      {state.loading ? <p role="status">Cargando latencia…</p> : state.error ? <p>Detalles no disponibles por error de lectura.</p> : !latency ? <p>No disponible</p> : <>
        <p>Veredicto del gate: <strong>{safe(latency.gate_verdict)}</strong> · Modelo de salida: {safe(latency.exit_model)}</p>
        <p>Nivel evaluado: {latency.judged_tier_ms == null ? 'No disponible' : `${fmt(latency.judged_tier_ms, 0)} ms`} · Recibo aprobado: {yesNo(latency.receipt_passed)}</p>
        {latency.cells.length ? <div className="report-table-scroll"><table><thead><tr><th>Latencia (ms)</th><th>PnL (USDT)</th><th>Trades</th><th>Win rate (%)</th><th>DD máx (%)</th></tr></thead><tbody>{latency.cells.map((cell, i) => <tr key={i}><td className="tabular-nums text-right">{fmt(cell.latency_ms, 0)}</td><td className="tabular-nums text-right">{fmt(cell.total_pnl)}</td><td className="tabular-nums text-right">{fmt(cell.total_trades, 0)}</td><td className="tabular-nums text-right">{fmt(cell.win_rate)}</td><td className="tabular-nums text-right">{fmt(cell.max_drawdown_pct)}</td></tr>)}</tbody></table></div> : <p>No disponible</p>}
      </>}
    </section>
  </>
}
