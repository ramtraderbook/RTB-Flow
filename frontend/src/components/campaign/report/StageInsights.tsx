import type { OatSummary, StagePanel } from '../campaignApi'
import DetailsBlock from '../DetailsBlock'
import { redactReservedWindowKeys } from '../reservedWindowGuard'
import { formatNumber, formatFractionPct } from '../../../utils/formatNumber'

const safe = (v: unknown) => typeof v === 'string' ? redactReservedWindowKeys(v).value : 'No disponible'
const fmt = (v: unknown, decimals = 2) => typeof v === 'number' && Number.isFinite(v) ? formatNumber(v, decimals) : 'No disponible'
export default function StageInsights({ sensitivity, scenarios }: { sensitivity?: StagePanel; scenarios?: StagePanel }) {
  const oat = sensitivity?.present ? sensitivity.details?.oat as OatSummary | undefined : undefined
  const points = Array.isArray(oat?.points) ? oat.points : []
  const magnitude = Math.max(1, ...points.map(p => typeof p.pnl === 'number' && Number.isFinite(p.pnl) ? Math.abs(p.pnl) : 0))
  const mc = sensitivity?.present ? sensitivity.mc_stress : null
  const fields: [string, string][] = [['PnL P10','final_profit_p10'],['PnL P50','final_profit_p50'],['PnL P90','final_profit_p90'],['Drawdown P50','drawdown_p50'],['Drawdown P80','drawdown_p80'],['Drawdown P90','drawdown_p90'],['Drawdown P95','drawdown_p95'],['Simulaciones','n_sims']]
  return <>
    <section id="report-sensitivity" aria-label="Sensibilidad"><h2>Sensibilidad y Monte Carlo</h2>
      {!sensitivity?.present ? <p>No disponible</p> : <>{points.length ? <div className="report-table-scroll"><table aria-label="Puntos OAT"><thead><tr><th>Parámetro</th><th>Valor</th><th>Trades</th><th>PnL</th><th>Estado</th></tr></thead><tbody>{points.map((p, i) => <tr key={i}><td>{safe(p.parameter)}</td><td>{typeof p.value === 'number' ? fmt(p.value) : safe(p.value)}</td><td>{fmt(p.trades, 0)}</td><td>{fmt(p.pnl)} {typeof p.pnl === 'number' && Number.isFinite(p.pnl) && <span className="report-bar" style={{ width: `${Math.abs(p.pnl) / magnitude * 100}px`, background: p.pnl < 0 ? '#ef4444' : '#22c55e' }} />}</td><td>{p.robust == null ? 'No disponible' : p.robust ? 'Robusto' : 'No robusto'}</td></tr>)}</tbody></table></div> : <p>No disponible</p>}
      <h3>Monte Carlo estrés</h3>{mc ? <table><tbody>{fields.map(([label,key]) => <tr key={key}><th>{label}</th><td>{fmt(mc[key], key === 'n_sims' ? 0 : 2)}</td></tr>)}<tr><th>Riesgo de ruina</th><td>{typeof mc.risk_of_ruin === 'number' && Number.isFinite(mc.risk_of_ruin) ? formatFractionPct(mc.risk_of_ruin).replace(/^\+/, '') : 'No disponible'}</td></tr></tbody></table> : <p>No disponible</p>}
      <p className="campaign-report-note">Diagnósticos de solo lectura; no constituyen aprobación.</p></>}
    </section>
    <section id="report-scenarios"><h2>Escenarios de robustez</h2>{scenarios?.present && scenarios.details ? <DetailsBlock details={scenarios.details} /> : <p>No disponible</p>}</section>
  </>
}
