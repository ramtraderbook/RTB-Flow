import { redactReservedWindowKeys } from '../reservedWindowGuard'

type Event = { id?: number; kind?: string; stage?: string; at_ms?: number; payload?: { verdict?: string; reason?: string } | null }
type Alert = { run_id?: number; stage?: string; status?: string; reasons?: string[]; uncertainty?: string[] }
export type Observability = { events?: Event[]; alerts?: Alert[] | null; events_table?: string }
const safe = (v: unknown) => typeof v === 'string' ? redactReservedWindowKeys(v).value : 'No disponible'
const time = (v: unknown) => { if (typeof v !== 'number' || !Number.isFinite(v)) return 'No disponible'; const d = new Date(v); return Number.isNaN(d.getTime()) ? 'No disponible' : d.toISOString() }
export default function ObservabilityPanel({ data, error, loading }: { data?: Observability | null; error?: boolean; loading?: boolean }) {
  return <section id="report-observability"><h2>Observabilidad</h2>
    {error ? <p>Error al cargar observabilidad</p> : loading ? <p>Cargando observabilidad…</p> : !data ? <p>Observabilidad no disponible</p> : <>
      {data.events_table && <p>{safe(data.events_table)}</p>}
      <h3>Eventos de campaña</h3>{Array.isArray(data.events) && data.events.length ? <div className="report-table-scroll"><table><thead><tr><th>Tipo</th><th>Etapa</th><th>Veredicto</th><th>Razón</th><th>Hora UTC</th></tr></thead><tbody>{data.events.map((event, i) => <tr key={event.id ?? i}><td>{safe(event.kind)}</td><td>{safe(event.stage)}</td><td>{safe(event.payload?.verdict)}</td><td>{safe(event.payload?.reason)}</td><td>{time(event.at_ms)}</td></tr>)}</tbody></table></div> : <p>Sin eventos registrados</p>}
      <h3>Alertas abiertas</h3>{!Array.isArray(data.alerts) ? <p>Alertas no disponibles</p> : !data.alerts.length ? <p>Sin alertas abiertas</p> : <ul>{data.alerts.map((alert, i) => <li key={i} style={{ color: alert.status === 'stalled' ? '#ef4444' : '#f59e0b' }}><strong>{safe(alert.status)}</strong> · {safe(alert.stage)} · {[...(alert.reasons || []), ...(alert.uncertainty || [])].map((reason, j) => <span key={j}>{j > 0 ? ', ' : ''}{safe(reason)}</span>)}</li>)}</ul>}
      <p>Solo lectura; las alertas no modifican estados ni relanzan procesos.</p>
    </>}
  </section>
}
