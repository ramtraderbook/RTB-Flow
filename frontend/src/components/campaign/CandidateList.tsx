/**
 * CandidateList — lists the candidates of the selected campaign
 * (`GET /api/campaigns/{c}/candidates`), showing each candidate's current
 * ladder state, and lets the operator select one to inspect further.
 */
import type { Candidate } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { formatTimestamp } from '../../utils/formatNumber'
import {
  BORDER,
  ROW_ALT,
  TEXT_PRIMARY,
  TEXT_SECONDARY,
  TEXT_MUTED,
  ACCENT,
  NEGATIVE,
  MONO,
  stateChrome,
} from './campaignTheme'
import type { UseCampaignCandidatesResult } from './useCampaignData'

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
  // See `CampaignList.tsx` styles.row — `background` is resolved from
  // BOTH the active-selection and zebra-stripe flags here (active wins),
  // instead of merging two objects that would let the stripe silently
  // overwrite the selection fill on odd rows. Judgment Day finding I.
  row: (active: boolean, striped: boolean) => ({
    display: 'flex',
    flexDirection: 'column' as const,
    gap: 2,
    padding: '6px 8px',
    borderRadius: 4,
    cursor: 'pointer',
    background: active ? `${ACCENT}22` : striped ? ROW_ALT : 'transparent',
    border: `1px solid ${active ? ACCENT : 'transparent'}`,
  }),
  id: { color: TEXT_PRIMARY, fontSize: 11, fontFamily: MONO },
  meta: { color: TEXT_MUTED, fontSize: 9 },
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 8 },
  badge: (bg: string, fg: string) => ({
    display: 'inline-block',
    padding: '1px 6px',
    borderRadius: 3,
    fontSize: 9,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    color: fg,
    background: bg,
    width: 'fit-content',
  }),
  guardWarning: (active: boolean) => ({ color: active ? TEXT_PRIMARY : NEGATIVE, fontWeight: 'bold' as const, marginLeft: 4 }),
}

/** `candidate.yaml_path` is a server-provided string rendered verbatim —
 * routed through `redactReservedWindowKeys` before rendering, same
 * defense-in-depth as every other server-provided payload in this feature
 * (Judgment Day round 2 finding B). */
function GuardedYamlPath({ path, active }: { path: string; active: boolean }) {
  const { value, redacted } = redactReservedWindowKeys(path)
  return (
    <>
      {value}
      {redacted && (
        <span
          role="alert"
          title="Se ocultó una clave reservada de la ventana OOS embebida en esta ruta — nunca debería aparecer aquí; repórtelo como un bug."
          style={styles.guardWarning(active)}
        >
          ⚠{active && <span aria-hidden="true" style={{ color: NEGATIVE }}>●</span>}
        </span>
      )}
    </>
  )
}

export default function CandidateList({
  state,
  selectedCandidateId,
  onSelect,
}: {
  state: UseCampaignCandidatesResult
  selectedCandidateId: string | null
  onSelect: (candidateId: string) => void
}) {
  const { data, loading, error } = state

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Candidatos</div>

      {loading && <div style={styles.empty}>Cargando candidatos…</div>}
      {!loading && error && <ApiErrorBanner error={error} />}
      {!loading && !error && (!data || data.length === 0) && (
        <div style={styles.empty}>Seleccione una campaña, o la campaña no tiene candidatos.</div>
      )}
      {!loading && !error && data && data.length > 0 && (
        <div role="listbox" aria-label="Candidatos" style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          {data.map((candidate: Candidate, i) => {
            const chrome = stateChrome(candidate.state)
            return (
              <div
                key={candidate.candidate_id}
                role="option"
                tabIndex={0}
                onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(candidate.candidate_id) } }}
                aria-selected={candidate.candidate_id === selectedCandidateId}
                style={styles.row(candidate.candidate_id === selectedCandidateId, i % 2 === 1)}
                onClick={() => onSelect(candidate.candidate_id)}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={styles.id}>{candidate.candidate_id}</span>
                  <span style={styles.badge(chrome.bg, chrome.fg)}>{candidate.state}</span>
                </div>
                {candidate.yaml_path !== null && (
                  <span style={styles.meta}>
                    <GuardedYamlPath path={candidate.yaml_path} active={candidate.candidate_id === selectedCandidateId} />
                  </span>
                )}
                <span style={styles.meta}>
                  Creado {formatTimestamp(candidate.created_at_ms)} · Actualizado{' '}
                  {formatTimestamp(candidate.updated_at_ms)}
                  {candidate.inferred_parameters_approved === true && candidate.owner_approval_ts_ms != null
                    ? ` · Aprobado por owner ${formatTimestamp(candidate.owner_approval_ts_ms)}`
                    : ' · Sin aprobación de owner'}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
