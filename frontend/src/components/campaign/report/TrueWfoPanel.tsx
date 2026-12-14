import { formatNumber } from '../../../utils/formatNumber'
import { redactReservedWindowKeys } from '../reservedWindowGuard'

type Metrics = { pnl?: number | null; pnl_pct?: number | null; decay?: number | null }
type TrainMetrics = { trades?: number | null; pnl_haircut?: number | null; objective?: number | null }
type Fold = { train_window?: string[]; forward_window?: string[]; selected_point_id?: string | null; train_objective?: number | null; train_selection_verdict?: string | null; train?: Record<string, TrainMetrics>; forward?: Record<string, Metrics> }
export type TrueWfoEvidence = { rule?: string; verdict?: string; folds?: Fold[]; partial?: boolean; stopped_at?: { fold?: number; stage?: string }; reason?: string; selection_trials?: number; dsr?: { dsr?: number | null; n_trials?: number; n_returns?: number } | null }
export type SearchCost = { validation_runs?: number; selection_trials?: number; scope_note?: string }
const safe = (v: unknown) => typeof v === 'string' ? redactReservedWindowKeys(v).value : 'No disponible'
const num = (v: unknown, digits = 2) => typeof v === 'number' && Number.isFinite(v) ? formatNumber(v, digits) : 'No disponible'
const windowText = (v?: string[]) => Array.isArray(v) && v.length === 2 ? `${safe(v[0])} – ${safe(v[1])}` : 'No disponible'
export default function TrueWfoPanel({ data, searchCost, error, loading }: { data?: TrueWfoEvidence | null; searchCost?: SearchCost | null; error?: boolean; loading?: boolean }) {
  return <section id="report-true-wfo"><h2>True WFO</h2>
    {error ? <p>Error al cargar true WFO</p> : loading ? <p>Cargando true WFO…</p> : !data ? <p>No true WFO evidence</p> : <>
      <p>Veredicto global: {safe(data.verdict)}</p>
      {data.partial && <p>Parada: fold {num(data.stopped_at?.fold, 0)} · {safe(data.stopped_at?.stage)} · {safe(data.reason)}</p>}
      <p>Selecciones de folds: {num(data.selection_trials, 0)} · Validaciones (base de datos): {num(searchCost?.validation_runs, 0)} · {safe(searchCost?.scope_note)}</p>
      <p>DSR: {num(data.dsr?.dsr, 4)} · Trials DSR: {num(data.dsr?.n_trials, 0)} · Retornos: {num(data.dsr?.n_returns, 0)}</p>
      {Array.isArray(data.folds) && data.folds.length ? <div className="report-table-scroll"><table><thead><tr><th>Train</th><th>Forward</th><th>Punto</th><th>Train selection verdict</th><th>Native train trades / PnL haircut / objective</th><th>Legacy train trades / PnL haircut / objective</th><th>Native forward PnL / % / decay</th><th>Legacy forward PnL / % / decay</th></tr></thead><tbody>{data.folds.map((fold, i) => <tr key={i}><td style={{ whiteSpace: 'nowrap', minWidth: 180 }}>{windowText(fold.train_window)}</td><td style={{ whiteSpace: 'nowrap', minWidth: 180 }}>{windowText(fold.forward_window)}</td><td style={{ whiteSpace: 'nowrap', minWidth: 70 }}>{safe(fold.selected_point_id)}</td><td>{safe(fold.train_selection_verdict)}</td>{(['native','legacy'] as const).map(model => <td key={model}>{num(fold.train?.[model]?.trades, 0)} / {num(fold.train?.[model]?.pnl_haircut)} / {num(fold.train?.[model]?.objective)}</td>)}{(['native','legacy'] as const).map(model => <td key={model}>{num(fold.forward?.[model]?.pnl)} / {num(fold.forward?.[model]?.pnl_pct)} / {num(fold.forward?.[model]?.decay)}</td>)}</tr>)}</tbody></table></div> : <p>Folds no disponibles</p>}
      <p>Diagnóstico de solo lectura; no constituye aprobación.</p>
    </>}
  </section>
}
