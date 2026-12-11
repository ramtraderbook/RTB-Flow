import { formatNumber } from '../../utils/format'

type Risk = {
  attempts: { iterations: number | null; candidates: number | null; rejections: Record<string, number> }
  robustness: { fase_c: string; wfo_oos: string; dsr: string; pbo: string }
  sample_warnings: string[]
  replay_approval: string
}

const states: Record<string, string> = { validated: 'validado', rejected: 'rechazado', stale_or_unbound: 'obsoleto o no vinculado', missing: 'sin evidencia', approved: 'aprobado' }
const warnings: Record<string, string> = { low_trades: 'pocos trades (<30)', short_window: 'ventana corta (<30 días)', trades_unknown: 'cantidad de trades desconocida', window_unknown: 'ventana desconocida' }
const stageLabels: Record<string, string> = {
  llm_response: 'Respuesta LLM', parse: 'Parse YAML', validation: 'Validación',
  duplicate: 'Duplicadas', backtest: 'Backtest', screening: 'Cribado',
}
const count = (value: number | null) => value === null ? 'desconocido' : value === 0 ? '0' : formatNumber(value, 0)
const figures = { fontVariantNumeric: 'tabular-nums' as const }

export default function SearchRiskCard({ risk }: { risk: Risk }) {
  const rejections = Object.entries(risk.attempts.rejections).map(([key, value]) => `${stageLabels[key] ?? key}: ${count(value)}`).join(' · ') || 'sin datos'
  return <section className="gen-detail-card gen-search-risk" aria-label="Riesgo de búsqueda" style={{ border: '1px solid #1e293b', background: '#111827', padding: 10, color: '#94a3b8', fontSize: 12 }}>
    <strong style={{ color: '#e2e8f0' }}>Riesgo de búsqueda · solo lectura</strong>
    <div style={figures}>Iteraciones hasta esta: {count(risk.attempts.iterations)} · estrategias persistidas hasta esta iteración: {count(risk.attempts.candidates)} (no pases de Cribado ni el total del run)</div>
    <div style={figures}>Rechazos por etapa hasta esta iteración: {rejections}</div>
    <div>Fase C: {states[risk.robustness.fase_c] ?? 'sin evidencia'}</div>
    <div>WFO/OOS: sin evidencia vinculada</div><div>DSR: sin evidencia vinculada</div><div>PBO: sin evidencia vinculada</div>
    <div>Replay completo: {states[risk.replay_approval] ?? 'sin evidencia'}</div>
    {risk.sample_warnings.map((warning) => <div key={warning} style={{ color: '#f59e0b' }}>{warnings[warning] ?? warning}</div>)}
  </section>
}
