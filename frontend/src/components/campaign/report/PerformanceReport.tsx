import { useState } from 'react'
import type { CandidatePerformance, Metrics } from '../campaignApi'
import { redactReservedWindowKeys } from '../reservedWindowGuard'
import { formatNumber, formatTimestamp } from '../../../utils/formatNumber'

const safe = (s: unknown) => typeof s === 'string' ? redactReservedWindowKeys(s).value : 'No disponible'
const finite = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n)
const fmt = (n: unknown, decimals = 2) => finite(n) ? formatNumber(n, decimals) : 'No disponible'
function fillModelLabel(model: { prob_fill_on_limit?: number; prob_slippage?: number; seed?: number }) {
  const parts: string[] = []
  for (const [label, value] of [['Límite', model.prob_fill_on_limit], ['Slippage', model.prob_slippage]] as const) {
    if (finite(value) && value >= 0 && value <= 1) parts.push(`${label}: ${fmt(value * 100)}%`)
  }
  if (Number.isSafeInteger(model.seed)) parts.push(`Semilla: ${fmt(model.seed, 0)}`)
  return parts.join(' · ') || 'No disponible'
}
const signClass = (n: unknown) => finite(n) && n !== 0 ? n > 0 ? 'report-positive' : 'report-negative' : ''
const duration = (n: unknown) => {
  if (!finite(n)) return 'No disponible'
  const minutes = Math.round(n / 60)
  if (n >= 86400) return `${formatNumber(n / 86400, 1)} días`
  if (minutes >= 60) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`
  return `${minutes}m`
}
const shortDate = (n: unknown) => {
  if (!finite(n) || !Number.isFinite(new Date(n).getTime())) return 'No disponible'
  const d = new Date(n)
  const pad = (v: number) => String(v).padStart(2, '0')
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
const exits: Record<string, string> = { max_hold_time: 'Tiempo máximo', stop_loss: 'Stop loss', take_profit_1: 'TP1', take_profit_2: 'TP2', trailing_stop: 'Trailing stop' }
const exitLabel = (value: unknown) => typeof value === 'string' ? exits[value] ?? safe(value) : 'No disponible'
const statuses = { snapshot_verified: 'verificado por snapshot', digest_verified: 'hash verificado, sin vínculo al Replay', source_bound: 'vinculado al directorio fuente, sin snapshot', unavailable: 'No disponible' }
const labels: Record<string, string> = {
  total_pnl: 'PnL neto (USD)', total_pnl_haircut: 'PnL con haircut (USD)', total_pnl_pct: 'PnL neto (%)', profit_factor: 'Factor de beneficio', profit_factor_haircut: 'Factor de beneficio con haircut', win_rate: 'Aciertos (%)', expectancy: 'Expectativa (USD)', gross_profit: 'Beneficio bruto (USD)', gross_loss: 'Pérdida bruta (USD)',
  max_drawdown_pct: 'Drawdown máx. (%)', max_drawdown_abs: 'Drawdown máx. (USD)', max_drawdown_pct_mtm: 'Drawdown mark-to-market (%)', sharpe_ratio: 'Sharpe', sortino_ratio: 'Sortino', sqn: 'SQN', calmar_ratio: 'Calmar', total_fees: 'Comisiones (USD)', total_funding: 'Funding (USD)', max_stagnation_days: 'Estancamiento máximo',
  total_trades: 'Operaciones', winners: 'Ganadoras', losers: 'Perdedoras', avg_win: 'Ganancia media (USD)', avg_loss: 'Pérdida media (USD)', avg_trade: 'Operación media (USD)', avg_rr: 'Riesgo / beneficio medio', avg_duration_seconds: 'Duración media', median_duration_seconds: 'Duración mediana', max_consecutive_wins: 'Racha ganadora máxima', max_consecutive_losses: 'Racha perdedora máxima',
}
const counts = new Set(['total_trades', 'winners', 'losers', 'max_consecutive_wins', 'max_consecutive_losses'])
const signed = new Set(['total_pnl', 'total_pnl_haircut', 'total_pnl_pct', 'expectancy', 'gross_profit', 'avg_win', 'avg_loss', 'avg_trade', 'total_funding'])
const groups: [string, string[]][] = [
  ['Rentabilidad', ['total_pnl','total_pnl_haircut','total_pnl_pct','profit_factor','profit_factor_haircut','win_rate','expectancy','gross_profit','gross_loss']],
  ['Riesgo', ['max_drawdown_pct','max_drawdown_abs','max_drawdown_pct_mtm','sharpe_ratio','sortino_ratio','sqn','calmar_ratio','total_fees','total_funding','max_stagnation_days']],
  ['Operaciones y duración', ['total_trades','winners','losers','avg_win','avg_loss','avg_trade','avg_rr','avg_duration_seconds','median_duration_seconds','max_consecutive_wins','max_consecutive_losses']],
]
function MetricsTable({ metrics, keys }: { metrics: Metrics | undefined; keys: string[] }) {
  return <table><tbody>{keys.map(key => { const value = metrics?.[key]; return <tr key={key}><th>{labels[key] ?? key}</th><td className={signed.has(key) ? signClass(value) : ''}>{key.endsWith('_seconds') ? duration(value) : key === 'max_stagnation_days' && finite(value) ? `${fmt(value, 1)} días` : fmt(value, counts.has(key) ? 0 : 2)}</td></tr> })}</tbody></table>
}
function Equity({ replay }: { replay: NonNullable<CandidatePerformance['replay']> }) {
  const points = replay.equity.points.filter(p => finite(p.equity) && finite(p.t)).sort((a,b) => a.t - b.t)
  if (replay.equity.status === 'unavailable' || !points.length) return <p>Curva de equity: No disponible</p>
  const values = points.map(p => p.equity), baseline = replay.equity.initial_capital
  const scale = finite(baseline) ? [...values, baseline] : values
  const min = Math.min(...scale), max = Math.max(...scale), range = max - min || 1
  let peak = -Infinity
  const drawdown = values.map(v => { peak = Math.max(peak, v); return peak > 0 ? (peak - v) / peak : 0 })
  const maxDd = Math.max(...drawdown, 0)
  const x = (t: number) => points.length === 1 ? 0 : (t - points[0].t) / (points[points.length - 1].t - points[0].t || 1) * 800
  const equityPath = values.map((v,i) => `${i ? 'L' : 'M'} ${x(points[i].t)} ${160 - (v-min)/range*160}`).join(' ')
  const ddPath = `M 0 0 ${drawdown.map((v,i) => `L ${x(points[i].t)} ${v / (maxDd || 1) * 60}`).join(' ')} L ${x(points[points.length-1].t)} 0 Z`
  return <><p>Curva de equity: {statuses[replay.equity.status]} · Ventana IS {safe(replay.window.from)} – {safe(replay.window.to)}</p><div className="report-equity-chart"><div className="report-equity-ticks">{[max, min + range * .75, min + range * .5, min + range * .25, min].map((v,i) => <span key={i}>{fmt(v)}</span>)}</div><svg viewBox="0 0 800 160" preserveAspectRatio="none" role="img" aria-label="Equity">{finite(baseline) && <line data-baseline="initial-capital" x1="0" x2="800" y1={160-(baseline-min)/range*160} y2={160-(baseline-min)/range*160} stroke="#94a3b8" strokeDasharray="5 5" />}<path data-series="equity" d={equityPath} fill="none" stroke="#22c55e" vectorEffect="non-scaling-stroke" /></svg></div><div className="report-chart-labels"><span>{formatTimestamp(points[0].t)}</span><span>{finite(baseline) ? `Capital inicial ${fmt(baseline)}` : 'Capital inicial: No disponible'}</span><span>{formatTimestamp(points[points.length-1].t)}</span></div><div className="report-drawdown"><div className="report-chart-labels"><span>Drawdown 0,00%</span><span>Drawdown máx. (serie muestreada): {fmt(maxDd * 100)}%</span>{finite(replay.metrics.max_drawdown_pct) && <span>Drawdown máx. verificado: {fmt(replay.metrics.max_drawdown_pct)}%</span>}</div><svg viewBox="0 0 800 60" preserveAspectRatio="none" role="img" aria-label="Drawdown"><path data-series="drawdown" d={ddPath} fill="rgba(239,68,68,.3)" stroke="#ef4444" vectorEffect="non-scaling-stroke" /></svg></div></>
}
function Breakdown({ title, entries, reasons }: { title: string; entries?: Record<string, unknown>; reasons?: boolean }) {
  const rows = entries ? Object.entries(entries).filter(([,v]) => v && typeof v === 'object') : []
  const maxPnl = Math.max(1, ...rows.map(([, v]) => { const n = (v as Record<string, unknown>).total_pnl; return finite(n) ? Math.abs(n) : 0 }))
  return <div><h3>{title}</h3>{rows.length ? <div className="report-table-scroll"><table><thead><tr>{['Motivo','Trades','Aciertos %','PnL total','PnL medio','Duración media'].map(h => <th key={h}>{h}</th>)}</tr></thead><tbody>{rows.map(([key,value]) => { const v = value as Record<string, unknown>; return <tr key={key}><th>{reasons ? exitLabel(key) : safe(key)}</th><td>{fmt(v.trades ?? v.count,0)}</td><td>{fmt(v.win_rate)}</td><td className={signClass(v.total_pnl)}>{fmt(v.total_pnl)} {finite(v.total_pnl) && <span className="report-bar" style={{ width: `${Math.abs(v.total_pnl)/maxPnl*80}px`, background: v.total_pnl < 0 ? '#ef4444' : '#22c55e' }} />}</td><td className={signClass(v.avg_pnl)}>{fmt(v.avg_pnl)}</td><td>{duration(v.avg_duration_seconds)}</td></tr> })}</tbody></table></div> : <p>No disponible</p>}</div>
}
type Trade = NonNullable<CandidatePerformance['replay']>['trades']['rows'][number]
function Trades({ trades }: { trades: NonNullable<CandidatePerformance['replay']>['trades'] }) {
  const [limit, setLimit] = useState(25)
  const fields: { key: keyof Trade; title: string; display: (t: Trade) => string }[] = [
    { key: 'entry_time_ms', title: 'Entrada', display: t => shortDate(t.entry_time_ms) }, { key: 'exit_time_ms', title: 'Salida', display: t => shortDate(t.exit_time_ms) }, { key: 'side', title: 'Lado', display: t => safe(t.side) }, { key: 'entry_price', title: 'Precio entrada', display: t => fmt(t.entry_price) }, { key: 'exit_price', title: 'Precio salida', display: t => fmt(t.exit_price) }, { key: 'quantity', title: 'Cantidad', display: t => fmt(t.quantity) }, { key: 'pnl_net', title: 'PnL (USD)', display: t => fmt(t.pnl_net) }, { key: 'pnl_pct', title: 'PnL %', display: t => fmt(t.pnl_pct) }, { key: 'exit_reason', title: 'Motivo', display: t => exitLabel(t.exit_reason) }, { key: 'duration_s', title: 'Duración', display: t => duration(t.duration_s) }, { key: 'market_mode', title: 'Modo', display: t => safe(t.market_mode) },
  ]
  const visible = fields.filter(field => trades.rows.some(row => row[field.key] != null))
  if (!trades.rows.length) return <p>Operaciones: {statuses[trades.status]} · No disponible</p>
  return <><p>Operaciones: {statuses[trades.status]}</p><div className="report-table-scroll"><table aria-label="Operaciones" className="report-nowrap"><thead><tr>{visible.map(f => <th key={f.key}>{f.title}</th>)}</tr></thead><tbody>{[...trades.rows].reverse().slice(0,limit).map((row,i) => <tr key={i}>{visible.map(f => <td key={f.key} className={f.key === 'pnl_net' || f.key === 'pnl_pct' ? signClass(row[f.key]) : ''}>{f.display(row)}</td>)}</tr>)}</tbody></table></div>{limit < trades.rows.length && <button onClick={() => setLimit(n => n + 50)}>Ver más</button>}</>
}
export default function PerformanceReport({ data, oosStatus }: { data: CandidatePerformance; oosStatus?: string | null }) {
  const r = data.replay
  const executionLabels: Record<string,string> = { execution_mode: 'Modo de ejecución', exit_model: 'Modelo de salida', fill_model: 'Modelo de fills', capital: 'Capital (USD)', leverage: 'Apalancamiento', slippage_pct: 'Slippage (%)', fees_pct: 'Comisiones (%)', maker_fees_pct: 'Comisiones maker (%)', funding_modeled: 'Funding modelado' }
  const translations: Record<string,string> = { nautilus_trade_fill: 'Replay Nautilus (SimulatedExchange)', native_bracket: 'Brackets nativos intrabar' }
  return <>
    <section id="report-balance"><h2>El recorrido del balance</h2>{r ? <Equity replay={r} /> : <p>Curva de equity: No disponible</p>}</section>
    <div id="report-metrics">{r ? <div className="report-metric-grid">{groups.map(([title,keys]) => <section key={title}><h2>{title}</h2><MetricsTable metrics={r.metrics} keys={keys} /></section>)}</div> : <section><h2>Métricas</h2><p>No disponible</p></section>}</div>
    <section id="report-breakdowns"><h2>Desglose</h2>{r ? <><Breakdown title="Por motivo de salida" entries={r.breakdowns.by_exit_reason} reasons /><Breakdown title="Por modo de mercado" entries={r.breakdowns.by_market_mode} /><Breakdown title="Por convergencia" entries={r.breakdowns.by_convergence_score} /></> : <p>No disponible</p>}</section>
    <section id="report-operation"><h2>Cómo opera</h2>{r && Object.keys(r.execution).length ? <table><tbody>{Object.entries(r.execution).map(([key,val]) => <tr key={key}><th>{executionLabels[key] ?? safe(key)}</th><td>{finite(val) ? `${fmt(val)}${key.endsWith('_pct') ? '%' : ''}` : val == null ? 'No disponible' : typeof val === 'boolean' ? val ? 'Sí' : 'No' : typeof val === 'string' ? translations[val] ?? safe(val) : key === 'fill_model' && typeof val === 'object' ? fillModelLabel(val) : 'No disponible'}</td></tr>)}</tbody></table> : <p>No disponible</p>}</section>
    <section id="report-trades"><h2>Últimas operaciones</h2>{r ? <Trades trades={r.trades} /> : <p>No disponible</p>}</section>
    <section id="report-wfo"><h2>Folds walk-forward</h2>{data.wfo ? <><p>{safe(data.wfo.verdict)}</p><p>El decay es informativo; los folds con IS no positivo no son puntuables.</p><table><thead><tr><th>Fold</th><th>Decay</th><th>IS PnL</th><th>OOS PnL</th></tr></thead><tbody>{data.wfo.folds.map((fold,i) => <tr key={i}><td>{safe(String(fold.fold_id))}</td><td>{fold.decay_scoreable === false ? 'no puntuable' : finite(fold.decay_pct) ? `${fmt(fold.decay_pct * 100)}%` : 'No disponible'}</td>{[fold.is_metrics.total_pnl,fold.oos_metrics.total_pnl].map((n,j) => <td key={j} className={signClass(n)}>{fmt(n)} {finite(n) && <span className="report-bar" style={{ width: `${100 * Math.abs(n) / Math.max(1,Math.abs(fold.is_metrics.total_pnl || 0),Math.abs(fold.oos_metrics.total_pnl || 0))}px`, background: n < 0 ? '#ef4444' : '#22c55e' }} />}</td>)}</tr>)}</tbody></table></> : <p>No disponible</p>}</section>
    <section id="report-oos" aria-label="OOS"><h2>OOS</h2>{data.oos ? <><p>Estado: {['reserved','revealed','consumed'].includes(data.oos.status) ? safe(data.oos.status) : 'No disponible'} · Veredicto: {['PASS','FAIL','INCONCLUSIVE'].includes(data.oos.verdict) ? safe(data.oos.verdict) : 'No disponible'}</p><MetricsTable metrics={data.oos.metrics} keys={['total_pnl','total_pnl_haircut','total_trades','profit_factor','win_rate','max_drawdown_pct']} /></> : <p>OOS sin métricas publicadas para este candidato{oosStatus === 'reserved' ? ' — ventana reservada sellada' : oosStatus === 'revealed' || oosStatus === 'consumed' ? ' — ventana ya revelada/consumida en la campaña' : ''}</p>}</section>
  </>
}
