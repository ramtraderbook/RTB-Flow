/**
 * ApiErrorBanner — renders the 3 real, distinct failure modes of the
 * campaign read-only API legibly (never a generic "something went wrong"
 * toast):
 *   404 — campaign/candidate not found
 *   409 — `ReportIntegrityError`: the report REFUSED to render because the
 *         persisted evidence contradicts itself. This is a meaningful
 *         integrity signal, not a transient failure.
 *   503 — campaign schema not initialized (or not fully migrated) yet
 *   (anything else, incl. network failure) — generic banner with the raw detail
 *
 * `error.detail` is server-composed text (e.g. a 409 `ReportIntegrityError`
 * describing an evidence contradiction) — routed through
 * `redactReservedWindowKeys` before rendering, same defense-in-depth as
 * every other server-provided payload in this feature (see Judgment Day
 * finding D).
 */
import type { ApiError } from './campaignApi'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { NEGATIVE, WARNING, TEXT_SECONDARY, BORDER } from './campaignTheme'

const styles = {
  banner: (color: string) => ({
    border: `1px solid ${color}55`,
    borderRadius: 6,
    padding: '8px 10px',
    fontSize: 11,
    color,
    background: `${color}11`,
  }),
  title: { fontWeight: 'bold' as const, marginBottom: 2 },
  detail: { color: TEXT_SECONDARY, fontSize: 10 },
  redactWarning: { color: NEGATIVE, fontSize: 10, fontWeight: 'bold' as const, marginBottom: 2 },
}

function GuardedDetail({ detail }: { detail: string }) {
  const { value, redacted } = redactReservedWindowKeys(detail)
  return (
    <>
      {redacted && (
        <div role="alert" style={styles.redactWarning}>
          Se ocultó una clave reservada de la ventana OOS embebida en este mensaje de error —
          nunca debería aparecer aquí; repórtelo como un bug.
        </div>
      )}
      <div style={styles.detail}>{value}</div>
    </>
  )
}

export default function ApiErrorBanner({ error }: { error: ApiError }) {
  if (error.status === 404) {
    return (
      <div role="alert" style={styles.banner(WARNING)}>
        <div style={styles.title}>No encontrado (404)</div>
        <GuardedDetail detail={error.detail} />
      </div>
    )
  }
  if (error.status === 409) {
    return (
      <div role="alert" style={styles.banner(NEGATIVE)}>
        <div style={styles.title}>
          Reporte rehusado — evidencia inconsistente (409, ReportIntegrityError)
        </div>
        <div style={styles.detail}>
          El sistema encontró una contradicción en la evidencia persistida y se
          NEGÓ a renderizar este reporte en vez de mostrar un panel
          potencialmente engañoso. Esto no es un error transitorio de red —
          repórtelo.
        </div>
        <GuardedDetail detail={error.detail} />
      </div>
    )
  }
  if (error.status === 503) {
    return (
      <div role="alert" style={{ ...styles.banner(WARNING), borderColor: BORDER }}>
        <div style={styles.title}>Schema de campañas no inicializado (503)</div>
        <GuardedDetail detail={error.detail} />
      </div>
    )
  }
  return (
    <div role="alert" style={styles.banner(NEGATIVE)}>
      <div style={styles.title}>
        {error.status ? `Error (${error.status})` : 'Error de red'}
      </div>
      <GuardedDetail detail={error.detail} />
    </div>
  )
}
