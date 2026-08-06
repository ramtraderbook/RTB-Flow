/**
 * TransitionLogTable — renders the FULL append-only transition log
 * (`GET /api/campaigns/{c}/candidates/{n}/transitions`) of a candidate, in
 * write order. Every row is a `campaign_transitions` insert that already
 * happened — this table never summarizes/collapses it into "current state
 * only" (that view lives in `CandidateList`/`StatusReportPanel`).
 */
import type { Transition } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { formatTimestamp } from '../../utils/formatNumber'
import { BORDER, ROW_ALT, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_MUTED, NEGATIVE, MONO } from './campaignTheme'
import type { UseCandidateArtifactsResult } from './useCampaignData'

const styles = {
  card: { border: `1px solid ${BORDER}`, borderRadius: 8, padding: 12 },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 8 },
  tableWrap: { overflowX: 'auto' as const },
  table: { width: '100%', borderCollapse: 'collapse' as const, fontSize: 10 },
  th: {
    textAlign: 'left' as const,
    color: TEXT_MUTED,
    fontWeight: 'bold' as const,
    padding: '4px 6px',
    borderBottom: `1px solid ${BORDER}`,
    whiteSpace: 'nowrap' as const,
  },
  td: {
    color: TEXT_PRIMARY,
    padding: '4px 6px',
    borderBottom: `1px solid ${BORDER}`,
    whiteSpace: 'nowrap' as const,
    fontFamily: MONO,
  },
  rowAlt: { background: ROW_ALT },
  guardWarning: { color: NEGATIVE, fontWeight: 'bold' as const, marginLeft: 4 },
}

/** `transition.actor`/`transition.reason` are server-provided strings
 * (`driver.py:699-702` already interpolates arbitrary subprocess
 * `spawn_error` text into `reason`, so this is NOT bounded in practice even
 * though today's callers only ever compose static strings) — routed
 * through `redactReservedWindowKeys` before rendering verbatim, same
 * defense-in-depth as every other server-provided payload in this feature
 * (Judgment Day round 2 finding B). */
function GuardedCell({ text }: { text: string | null | undefined }) {
  if (text == null || text === '') return <>—</>
  const { value, redacted } = redactReservedWindowKeys(text)
  return (
    <>
      {value}
      {redacted && (
        <span
          role="alert"
          title="Se ocultó una clave reservada de la ventana OOS embebida en este campo — nunca debería aparecer aquí; repórtelo como un bug."
          style={styles.guardWarning}
        >
          ⚠
        </span>
      )}
    </>
  )
}

export default function TransitionLogTable({ state }: { state: UseCandidateArtifactsResult['transitions'] }) {
  const { data, loading, error } = state

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Historial de transiciones</div>

      {loading && <div style={styles.empty}>Cargando transiciones…</div>}
      {!loading && error && <ApiErrorBanner error={error} />}
      {!loading && !error && (!data || data.length === 0) && (
        <div style={styles.empty}>Seleccione un candidato, o el candidato no tiene transiciones registradas.</div>
      )}
      {!loading && !error && data && data.length > 0 && (
        <div style={styles.tableWrap}>
          <table style={styles.table}>
            <thead>
              <tr>
                <th style={styles.th}>#</th>
                <th style={styles.th}>Desde</th>
                <th style={styles.th}>Hasta</th>
                <th style={styles.th}>Timestamp</th>
                <th style={styles.th}>Actor</th>
                <th style={styles.th}>Motivo</th>
                <th style={styles.th}>Gate result id</th>
              </tr>
            </thead>
            <tbody>
              {data.map((transition: Transition, i) => (
                <tr key={transition.id} style={i % 2 === 1 ? styles.rowAlt : undefined}>
                  <td style={styles.td}>{transition.id}</td>
                  <td style={styles.td}>{transition.from_state}</td>
                  <td style={styles.td}>{transition.to_state}</td>
                  <td style={styles.td}>{formatTimestamp(transition.ts_ms)}</td>
                  <td style={styles.td}><GuardedCell text={transition.actor} /></td>
                  <td style={styles.td}><GuardedCell text={transition.reason} /></td>
                  <td style={styles.td}>{transition.gate_result_id ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
