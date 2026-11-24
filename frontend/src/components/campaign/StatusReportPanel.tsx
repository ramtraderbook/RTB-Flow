/**
 * StatusReportPanel — renders `CandidateStatusReport`
 * (`GET /api/campaigns/{c}/candidates/{n}/report`): the candidate's current
 * state plus one panel per known `gate_id`, in the backend's canonical
 * order (`stages` array — this component never reorders/re-sorts it).
 *
 * HARD RULE (per launch prompt): `integrity_checked` is surfaced
 * PROMINENTLY, not buried in a tooltip — every stage card shows a large,
 * unmissable "RE-VERIFICADO" / "SIN RE-VERIFICAR" badge with an inline
 * explanation of why (see `integrityChecked.ts`).
 *
 * A 409 (`ReportIntegrityError`) means the WHOLE report refused to render —
 * `ApiErrorBanner` already renders that distinctly; this component only
 * ever receives a `report` once that refusal did NOT happen.
 */
import type { CandidateStatusReport, StagePanel, OatSummary } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'
import DetailsBlock from './DetailsBlock'
import { gateLabel } from './gateLabels'
import { integrityCheckedExplanation } from './integrityChecked'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { formatTimestamp } from '../../utils/formatNumber'
import { formatNumber } from '../../utils/format'
import {
  BORDER,
  TEXT_PRIMARY,
  TEXT_SECONDARY,
  TEXT_MUTED,
  POSITIVE,
  WARNING,
  NEGATIVE,
  MONO,
  verdictChrome,
  stateChrome,
} from './campaignTheme'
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
  header: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 },
  stateBadge: (bg: string, fg: string) => ({
    display: 'inline-block',
    padding: '3px 10px',
    borderRadius: 4,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.05em',
    color: fg,
    background: bg,
  }),
  stageGrid: { display: 'flex', flexDirection: 'column' as const, gap: 8 },
  stageCard: (highlight: boolean) => ({
    border: `1px solid ${highlight ? BORDER : '#0d1520'}`,
    borderRadius: 6,
    padding: 10,
    opacity: highlight ? 1 : 0.6,
  }),
  stageHeader: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' as const, marginBottom: 6 },
  stageLabel: { color: TEXT_PRIMARY, fontSize: 12, fontWeight: 'bold' as const },
  gateIdMono: { color: TEXT_MUTED, fontSize: 9, fontFamily: MONO },
  verdictBadge: (bg: string, fg: string) => ({
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.05em',
    color: fg,
    background: bg,
  }),
  absentBadge: {
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.05em',
    color: TEXT_MUTED,
    background: '#1f2937',
  },
  // Distinct from `absentBadge` — a stage absent under a TERMINAL candidate
  // state (CANDIDATE_REJECTED / APPROVED_FOR_REAL) is unreachable, not
  // merely "not there yet"; the operator must not infer the two are the
  // same via badge color alone (Judgment Day finding H).
  unreachableBadge: {
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.05em',
    color: TEXT_MUTED,
    background: 'transparent',
    border: `1px dashed ${TEXT_MUTED}`,
  },
  // A candidate can only reach `APPROVED_FOR_REAL` by passing EVERY gate —
  // so a stage still `present: false` there is not "unreachable" (that
  // reading only applies to the absorbing reject state), it is MISSING
  // EVIDENCE: an integrity anomaly. Deliberately louder/alarm-styled than
  // `unreachableBadge`'s calm dashed outline (Judgment Day round 2
  // finding D).
  missingEvidenceBadge: {
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.05em',
    color: '#450a0a',
    background: NEGATIVE,
  },
  // Prominent integrity_checked badge — this is the point of the whole
  // component, deliberately styled bigger/bolder than the verdict badge.
  integrityBadge: (checked: boolean) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '3px 10px',
    borderRadius: 4,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    color: checked ? '#052e16' : '#1c1400',
    background: checked ? POSITIVE : WARNING,
  }),
  integrityExplanation: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 4, marginBottom: 6, lineHeight: 1.4 },
  metaRow: { color: TEXT_MUTED, fontSize: 9, marginBottom: 6 },
  guardWarning: { color: NEGATIVE, fontWeight: 'bold' as const, marginLeft: 4 },
}

/** The absorbing reject state — once reached, the ladder can no longer
 * progress, so any stage still `present: false` here is unreachable, not
 * merely pending. */
const REJECTED_TERMINAL_STATE = 'CANDIDATE_REJECTED'
/** The terminal SUCCESS state — a candidate only gets here by passing
 * EVERY gate, so a stage still `present: false` here is not "unreachable",
 * it is MISSING EVIDENCE: an integrity anomaly worth an alarm, not a
 * low-key dashed badge (Judgment Day round 2 finding D). */
const APPROVED_TERMINAL_STATE = 'APPROVED_FOR_REAL'

/** `stage.artifact_path` is a server-provided string rendered verbatim —
 * routed through `redactReservedWindowKeys` before rendering, same
 * defense-in-depth as every other server-provided payload in this feature
 * (Judgment Day round 2 finding B). */
function GuardedArtifactPath({ path }: { path: string }) {
  const { value, redacted } = redactReservedWindowKeys(path)
  return (
    <>
      {` · ${value}`}
      {redacted && (
        <span
          role="alert"
          title="Se ocultó una clave reservada de la ventana OOS embebida en esta ruta — nunca debería aparecer aquí; repórtelo como un bug."
          style={styles.guardWarning}
        >
          ⚠
        </span>
      )}
    </>
  )
}

function SensitivitySummary({ stage }: { stage: StagePanel }) {
  const details = stage.present ? stage.details : null
  const criteria = details?.criteria as Record<string, Record<string, unknown>> | undefined
  const dsr = criteria?.dsr
  const pbo = criteria?.pbo
  const stress = stage.present ? stage.mc_stress : null
  const oat = details?.oat as OatSummary | undefined
  const number = (v: unknown, decimals = 2) => typeof v === 'number' && Number.isFinite(v) ? formatNumber(v, decimals) : 'no disponible'
  const percent = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? `${formatNumber(v * 100)}%` : 'no disponible'
  return <div style={{ color: TEXT_SECONDARY, fontSize: 11, fontFamily: MONO, lineHeight: 1.6 }}>
    <div>DSR: {number(dsr?.value)} · Umbral: {number(dsr?.bound)} · PBO (diagnóstico): {number(pbo?.value)} · Ensayos: {number(details?.n_trials, 0)}</div>
    {stress ? <>
      <div>Monte Carlo estrés · Simulaciones: {number(stress.n_sims, 0)}</div>
      <div>Probabilidad de ruina: {percent(stress.risk_of_ruin)}</div>
      <div>Drawdown P50 / P80 / P90 / P95: {number(stress.drawdown_p50)} / {number(stress.drawdown_p80)} / {number(stress.drawdown_p90)} / {number(stress.drawdown_p95)}</div>
      <div>PnL final P10 / P50 / P90: {number(stress.final_profit_p10)} / {number(stress.final_profit_p50)} / {number(stress.final_profit_p90)}</div>
      <div>Parámetros de estrés: no disponible en el artefacto.</div>
    </> : <div>Monte Carlo estrés: no disponible</div>}
    {oat && (oat as { status?: string }).status === 'skipped' ? <div>OAT: omitido (DSR no pasó)</div> : oat ? <>
      <div>OAT: {oat.verdict ?? 'no disponible'} · robustos {number(oat.n_robust, 0)}/{number(oat.n_neighbours, 0)} (umbral {number(oat.threshold)})</div>
      <div>Criterio: {oat.criterion ?? 'retention-v1'}</div>
      {oat.criterion === 'distribution-v1' && <div>Fracción rentable: {percent(oat.profitable_fraction)} · Mediana PnL: {number(oat.median_pnl)} · P25 PnL: {number(oat.p25_pnl)} · Umbrales: {number(oat.min_profitable_fraction)} / {number(oat.min_median_retention)}</div>}
      <div style={{ overflowX: 'auto' }}><table aria-label="OAT" style={{ textAlign: 'left', borderSpacing: '8px 2px' }}>
        <thead><tr><th>Parámetro</th><th>Valor</th><th>Trades</th><th>PnL</th><th>Robusto</th></tr></thead>
        <tbody>{(oat.points ?? []).map((point, index) => <tr key={point.point_id ?? index}>
          <td>{point.parameter ?? 'no disponible'}</td><td>{typeof point.value === 'string' ? point.value : number(point.value)}</td>
          <td>{number(point.trades, 0)}</td><td>{number(point.pnl)}</td><td>{point.robust == null ? 'no disponible' : point.robust ? 'sí' : 'no'}</td>
        </tr>)}</tbody>
      </table></div>
    </> : <div>{!stage.present ? 'OAT: pendiente (la sensibilidad todavía no corrió)' : stage.verdict === 'PASS' || stage.verdict === 'FAIL' ? 'OAT: no declarado en los parámetros aprobados' : 'OAT: no verificable (la etapa no terminó)'}</div>}
    <div>Diagnósticos de solo lectura; no constituyen aprobación.</div>
  </div>
}

function OptimizationSummary({ stage }: { stage: StagePanel }) {
  const d = stage.details as Record<string, unknown> | null
  if (!d) return null
  const winner = d.winner as { point_id?: string; objective?: number } | null
  const number = (v: unknown, decimals = 0) => typeof v === 'number' && Number.isFinite(v) ? formatNumber(v, decimals) : 'no disponible'
  return <div style={{ color: TEXT_SECONDARY, fontSize: 11, lineHeight: 1.6 }}>
    <div>Veredicto: {String(d.verdict ?? 'no disponible')} · Ganador: {winner?.point_id ?? 'ninguno'} · Objetivo: {number(winner?.objective, 2)}</div>
    <div>Lista corta: {Array.isArray(d.shortlist) ? d.shortlist.join(', ') : 'no disponible'}</div>
    <div>Descartados por Cribado: {number(d.discarded_by_prefilter)} · Fuera de la lista corta: {number(d.not_shortlisted)} · Ejecuciones: {number(d.dispatch_count)}</div>
    <div>Configuración: {String(d.base_config_id ?? 'no disponible')} → {String(d.promoted_config_id ?? 'no disponible')}</div>
  </div>
}

function StageCard({ stage, currentState }: { stage: StagePanel; currentState: string }) {
  // `present` and `verdict` are independent fields in the API shape —
  // `present: true, verdict: null` is a valid combination. `verdictChrome`
  // already handles `null`/`undefined` (falls back to INCONCLUSIVE chrome),
  // so call it unconditionally rather than gating on `stage.verdict` and
  // risking a null-deref on `chrome!.bg`/`chrome!.fg` below (Judgment Day
  // finding E).
  const chrome = verdictChrome(stage.verdict)
  const explanation = integrityCheckedExplanation(stage)
  const isRejectedTerminal = currentState === REJECTED_TERMINAL_STATE
  const isApprovedTerminal = currentState === APPROVED_TERMINAL_STATE

  return (
    <div className="bg-panel" style={styles.stageCard(stage.present)} data-testid={`stage-${stage.gate_id}`}>
      <div style={styles.stageHeader}>
        <span style={styles.stageLabel}>{gateLabel(stage.gate_id)}</span>
        <span style={styles.gateIdMono}>{stage.gate_id}</span>
        {stage.present ? (
          <span style={styles.verdictBadge(chrome.bg, chrome.fg)}>{stage.verdict}</span>
        ) : isApprovedTerminal ? (
          <span
            role="alert"
            style={styles.missingEvidenceBadge}
            data-testid={`missing-evidence-badge-${stage.gate_id}`}
          >
            ⚠ EVIDENCIA FALTANTE
          </span>
        ) : isRejectedTerminal ? (
          <span style={styles.unreachableBadge} data-testid={`unreachable-badge-${stage.gate_id}`}>
            INALCANZABLE
          </span>
        ) : (
          <span style={styles.absentBadge}>AUSENTE</span>
        )}
        {stage.present && (
          <span
            style={styles.integrityBadge(stage.integrity_checked)}
            data-testid={`integrity-badge-${stage.gate_id}`}
          >
            {stage.integrity_checked ? '✓ RE-VERIFICADO' : '⚠ SIN RE-VERIFICAR'}
          </span>
        )}
      </div>

      {stage.present && <div style={styles.integrityExplanation}>{explanation}</div>}
      {stage.gate_id === 'sensitivity' && <SensitivitySummary stage={stage} />}
      {stage.gate_id === 'optimization' && stage.present && <OptimizationSummary stage={stage} />}

      {stage.present && (
        <>
          <div style={styles.metaRow}>
            {stage.produced_at_ms != null ? `Producido ${formatTimestamp(stage.produced_at_ms)} · ` : ''}
            Enlazado a transición: {stage.linked_to_transition ? 'sí' : 'no'}
            {stage.artifact_path ? <GuardedArtifactPath path={stage.artifact_path} /> : ''}
            {stage.artifact_sha256 ? ` · sha256 ${stage.artifact_sha256.slice(0, 12)}…` : ''}
          </div>
          <DetailsBlock details={stage.details} />
        </>
      )}
    </div>
  )
}

export default function StatusReportPanel({ state }: { state: UseCandidateArtifactsResult['report'] }) {
  const { data, loading, error } = state

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Reporte de estado</div>

      {loading && <div style={styles.empty}>Cargando reporte…</div>}
      {!loading && error && <ApiErrorBanner error={error} />}
      {!loading && !error && !data && (
        <div style={styles.empty}>Seleccione un candidato para ver su reporte de estado.</div>
      )}
      {!loading && !error && data && (
        <StatusReportBody report={data} />
      )}
    </div>
  )
}

function StatusReportBody({ report }: { report: CandidateStatusReport }) {
  const chrome = stateChrome(report.current_state)
  return (
    <>
      <div style={styles.header}>
        <span style={{ color: TEXT_MUTED, fontSize: 10 }}>Estado actual:</span>
        <span style={styles.stateBadge(chrome.bg, chrome.fg)}>{report.current_state}</span>
      </div>
      <div style={styles.stageGrid}>
        {report.stages.map((stage) => (
          <StageCard key={stage.gate_id} stage={stage} currentState={report.current_state} />
        ))}
      </div>
    </>
  )
}
