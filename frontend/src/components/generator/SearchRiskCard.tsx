import { formatNumber } from '../../utils/format'

type Risk = {
  attempts: { iterations: number | null; candidates: number | null; rejections: Record<string, number> }
  robustness: { fase_c: string; wfo_oos: string; dsr: string; pbo: string }
  sample_warnings: string[]
  replay_approval: string
}

const states: Record<string, string> = { validated: 'validado', rejected: 'rechazado', stale_or_unbound: 'obsoleto o no vinculado', missing: 'sin evidencia', approved: 'aprobado' }
const warnings: Record<string, string> = { low_trades: 'pocos trades (<30)', short_window: 'ventana corta (<30 días)', trades_unknown: 'cantidad de trades desconocida', window_unknown: 'ventana desconocida' }
const count = (value: number | null) => value === null ? 'desconocido' : value === 0 ? '0' : formatNumber(value, 0)

export default function SearchRiskCard({ risk }: { risk: Risk }) {
  return <section className="gen-detail-card gen-search-risk" aria-label="Riesgo de búsqueda" style={{ border: '1px solid var(--color-border)', background: 'var(--color-panel)', borderRadius: 10, padding: 10, color: 'var(--color-text-secondary)', fontSize: 11 }}>
    <strong>Riesgo de búsqueda · solo lectura</strong>
    <div>Iteraciones: {count(risk.attempts.iterations)} · candidatas: {count(risk.attempts.candidates)}</div>
    <div>Rechazos por etapa: {Object.entries(risk.attempts.rejections).map(([key, value]) => `${key}: ${count(value)}`).join(' · ') || 'sin datos'}</div>
    <div>Fase C: {states[risk.robustness.fase_c] ?? 'sin evidencia'}</div>
    <div>WFO/OOS: sin evidencia vinculada</div><div>DSR: sin evidencia vinculada</div><div>PBO: sin evidencia vinculada</div>
    <div>Replay completo: {states[risk.replay_approval] ?? 'sin evidencia'}</div>
    {risk.sample_warnings.map((warning) => <div key={warning} style={{ color: 'var(--color-warning)' }}>{warnings[warning] ?? warning}</div>)}
  </section>
}
