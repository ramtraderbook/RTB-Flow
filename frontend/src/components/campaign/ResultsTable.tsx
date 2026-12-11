import type { ResultIndex } from './campaignApi'
import { reportUrl } from './reportUrl'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { stateChrome, verdictChrome } from './campaignTheme'
import { formatNumber } from '../../utils/formatNumber'
import { tfColor } from '../../utils/colors'
import { GATE_LABELS } from './gateLabels'

const safe = (s: string | null | undefined) => s ? redactReservedWindowKeys(s).value : 'No disponible'
const number = (n: number | null | undefined, decimals = 2, suffix = '') => typeof n === 'number' && Number.isFinite(n) ? formatNumber(n, decimals) + suffix : 'No disponible'
const pnlClass = (n: number | null | undefined) => typeof n === 'number' && Number.isFinite(n) ? n > 0 ? 'campaign-positive' : n < 0 ? 'campaign-negative' : '' : ''
const gateLabels: Record<string,string> = { optimization: 'OPT', approved_for_paper: 'PAPR', paper: 'PPR', testnet: 'TEST', approved_for_real: 'REAL', static: 'STAT', static_validation: 'STAT', smoke: 'SMK', semantic: 'SEM', semantic_verification: 'SEM', cribado: 'CRIB', replay: 'RPL', wfo: 'WFO', true_wfo: GATE_LABELS.true_wfo, sensitivity: 'SENS', monte_carlo: GATE_LABELS.monte_carlo, scenarios: 'SCN', latency: 'LAT', oos: 'OOS' }
function windowLabel(from: string | null, to: string | null) {
  const a = from?.match(/^(\d{4})-(\d{2})-(\d{2})$/), b = to?.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!a || !b) return 'No disponible'
  return `${a[3]}/${a[2]}${a[1] === b[1] ? '' : `/${a[1].slice(2)}`}–${b[3]}/${b[2]}/${b[1].slice(2)}`
}
export default function ResultsTable({ rows }: { rows: ResultIndex[] }) {
  return <div className="campaign-results-scroll"><table className="campaign-results-table"><thead><tr>{['Candidato', 'Campaña', 'Estrategia/TF', 'Resultado', 'Replay', 'Trades', 'PnL neto', 'PnL c/haircut', 'PF', 'WR', 'DD máx %', 'Sharpe', 'Ventana IS', 'Etapas'].map((h,i) => <th key={h} className={i >= 5 && i <= 11 ? 'numeric' : ''}>{h}</th>)}</tr></thead><tbody>
    {rows.map(row => { const s = row.kind === 'candidate_result' ? row.summary : null; return <tr key={JSON.stringify([row.campaign_id, row.candidate_id, row.kind, row.gate_result_id])}>
      <td><span>{safe(row.candidate_id)}</span><div><a href={`${reportUrl(row.campaign_id, row.candidate_id)}?layout=table`}>Informe</a></div>{row.kind === 'gate_attempt' && <div>Intento histórico #{row.gate_result_id} · {safe(row.gate_id)} · {safe(row.verdict)} · vigencia desconocida</div>}{row.summary_error === 'integrity' && <div role="alert">Error de integridad</div>}</td>
      <td>{safe(row.campaign_id)}</td><td>{row.configurations.length ? row.configurations.map(c => <div key={c.config_id}>{safe(c.strategy_id)} / <span style={{ color: tfColor(c.primary_timeframe) }}>{safe(c.primary_timeframe)}</span></div>) : 'No disponible'}</td>
      <td>{row.kind === 'candidate_result' && row.candidate_outcome ? <span className="campaign-stage-chip campaign-outcome-chip" style={{ background: stateChrome(row.candidate_outcome).bg, color: stateChrome(row.candidate_outcome).fg }}>{safe(row.candidate_outcome)}</span> : 'No disponible'}</td><td>{safe(row.kind === 'gate_attempt' ? row.gate_id === 'replay' ? row.verdict : null : s?.replay_verdict)}</td><td className="numeric">{number(s?.total_trades, 0)}</td><td className={`numeric ${pnlClass(s?.total_pnl)}`}>{number(s?.total_pnl, 2, ' USD')}</td><td className={`numeric ${pnlClass(s?.total_pnl_haircut)}`}>{number(s?.total_pnl_haircut, 2, ' USD')}</td><td className="numeric">{number(s?.profit_factor)}</td><td className="numeric">{number(s?.win_rate, 2, '%')}</td><td className="numeric">{number(s?.max_drawdown_pct, 2, '%')}</td><td className="numeric">{number(s?.sharpe_ratio)}</td><td>{s ? windowLabel(s.window_from, s.window_to) : 'No disponible'}</td><td>{s && Object.keys(s.stages).length ? Object.entries(s.stages).map(([gate, verdict]) => { const chrome = verdictChrome(verdict); return <span className="campaign-stage-chip" key={gate} title={`${safe(gate)}: ${safe(verdict)}`} style={{ background: chrome.bg, color: chrome.fg }}>{gateLabels[gate] ?? safe(gate).slice(0, 6).toUpperCase()}</span> }) : 'No disponible'}</td>
    </tr> })}
  </tbody></table></div>
}
