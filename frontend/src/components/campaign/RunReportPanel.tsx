/**
 * RunReportPanel — renders `RunReport`
 * (`GET /api/campaigns/{c}/candidates/{n}/run-report`).
 *
 * HARD RULE #1 (per launch prompt): NEVER render the reserved out-of-sample
 * dates. The API deliberately does not return `oos_from`/`oos_to` — only
 * `oos_status` (`reserved`/`revealed`/`consumed`). This component renders
 * ONLY the in-sample window (`is_from`/`is_to`) and the OOS *status* badge —
 * there is no field, tooltip, derived label, or debug dump anywhere in this
 * file that could show or let an operator derive the OOS dates. Two
 * Judgment Day rounds already closed this leak server-side
 * (`reporting.py::_reject_reserved_window_leak`); `in_sample_metrics` is
 * additionally passed through the client-side `DetailsBlock` redaction guard
 * before rendering, and `inferred_parameters_json` — the one arbitrary
 * server-provided JSON blob rendered verbatim in this file — is passed
 * through the same `redactReservedWindowKeys` guard directly (it is a
 * string, not a mapping, so it relies on the guard's stringified-JSON
 * detection), as a second, independent layer.
 *
 * HARD RULE #3: `unsatisfiable_risk_skips` renders as the LITERAL string
 * `not_modeled` (the API guarantees it always is that exact literal — this
 * component still never coerces/formats it as a number, `0`, `—`, or `N/A`)
 * with a short explanation of why: RTB-Flow sizes by convergence
 * percent-of-capital, `fixed_cash_risk` is a declared non-goal, so there is
 * structurally no real skip counter — reporting `0` would falsely claim
 * "this rule ran and skipped nothing".
 */
import type { RunReport } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'
import DetailsBlock from './DetailsBlock'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { formatTimestamp } from '../../utils/formatNumber'
import { BORDER, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_MUTED, NEGATIVE, MONO, oosStatusChrome } from './campaignTheme'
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
  section: { marginBottom: 10 },
  sectionLabel: { color: TEXT_MUTED, fontSize: 10, marginBottom: 3 },
  windowRow: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' as const },
  windowValue: { color: TEXT_PRIMARY, fontSize: 12, fontFamily: MONO },
  oosBadge: (bg: string, fg: string) => ({
    display: 'inline-block',
    padding: '3px 10px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    color: fg,
    background: bg,
  }),
  oosNote: { color: TEXT_MUTED, fontSize: 9, marginTop: 3 },
  riskBadge: {
    display: 'inline-block',
    padding: '3px 10px',
    borderRadius: 4,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.02em',
    color: '#e5e7eb',
    background: '#374151',
    fontFamily: MONO,
  },
  riskNote: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 4, lineHeight: 1.4 },
  paramsMono: {
    color: TEXT_PRIMARY,
    fontSize: 10,
    fontFamily: MONO,
    wordBreak: 'break-all' as const,
    whiteSpace: 'pre-wrap' as const,
  },
  redactWarning: {
    color: NEGATIVE,
    fontSize: 10,
    fontWeight: 'bold' as const,
    marginBottom: 4,
  },
  approvedBadge: (approved: boolean) => ({
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    color: approved ? '#052e16' : '#1c1400',
    background: approved ? '#22c55e' : '#f59e0b',
  }),
}

export default function RunReportPanel({ state }: { state: UseCandidateArtifactsResult['runReport'] }) {
  const { data, loading, error } = state

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Reporte de run</div>

      {loading && <div style={styles.empty}>Cargando reporte de run…</div>}
      {!loading && error && <ApiErrorBanner error={error} />}
      {!loading && !error && !data && (
        <div style={styles.empty}>Seleccione un candidato para ver su reporte de run.</div>
      )}
      {!loading && !error && data && <RunReportBody report={data} />}
    </div>
  )
}

/** `inferred_parameters_json` is an arbitrary server-composed JSON string
 * rendered verbatim — unlike `in_sample_metrics` (already a parsed mapping
 * routed through `DetailsBlock`'s redaction), this is a raw string, so it
 * is routed through `redactReservedWindowKeys` directly here (defense-in-
 * depth, same as `DetailsBlock`; see Judgment Day finding B). */
function InferredParametersJson({ raw }: { raw: string }) {
  const { value, redacted } = redactReservedWindowKeys(raw)
  return (
    <>
      {redacted && (
        <div role="alert" style={styles.redactWarning}>
          Se ocultó una clave reservada de la ventana OOS embebida en los parámetros inferidos —
          nunca debería aparecer aquí; repórtelo como un bug.
        </div>
      )}
      <div style={styles.paramsMono}>{value}</div>
    </>
  )
}

function RunReportBody({ report }: { report: RunReport }) {
  const oosChrome = oosStatusChrome(report.oos_status)

  return (
    <>
      <div style={styles.section}>
        <div style={styles.sectionLabel}>Ventana in-sample (IS) — el único rango de fechas que este reporte expone</div>
        <div style={styles.windowRow}>
          <span style={styles.windowValue}>
            {report.is_from} → {report.is_to}
          </span>
          <span style={styles.oosBadge(oosChrome.bg, oosChrome.fg)}>OOS: {oosChrome.label}</span>
        </div>
        <div style={styles.oosNote}>
          El reporte nunca expone las fechas de la ventana out-of-sample reservada — solo su estado.
          Consultarlas gastaría la única mirada OOS de la campaña.
        </div>
      </div>

      <div style={styles.section}>
        <div style={styles.sectionLabel}>Métricas in-sample (último SMOKE persistido)</div>
        <DetailsBlock details={report.in_sample_metrics} emptyLabel="Sin evidencia SMOKE persistida todavía" />
      </div>

      <div style={styles.section}>
        <div style={styles.sectionLabel}>Skips por riesgo-en-cash insatisfacible</div>
        <span style={styles.riskBadge} data-testid="unsatisfiable-risk-skips">
          {report.unsatisfiable_risk_skips}
        </span>
        <div style={styles.riskNote}>
          El motor de señales de RTB-Flow siempre sizea por convergencia / porcentaje de capital —
          un modo de riesgo fijo en cash (<code>fixed_cash_risk</code>) es un no-objetivo declarado y
          nunca se traduce a comportamiento real del motor. Por eso NO existe un contador real de
          entradas saltadas por esa regla: <code>not_modeled</code> significa "esta regla nunca corrió",
          no "corrió y no saltó nada" (que sería lo que un <code>0</code> falsamente afirmaría).
        </div>
      </div>

      <div style={styles.section}>
        <div style={styles.sectionLabel}>Parámetros inferidos</div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
          <span style={styles.approvedBadge(report.inferred_parameters_approved)}>
            {report.inferred_parameters_approved ? 'APROBADOS POR OWNER' : 'PENDIENTES DE APROBACIÓN'}
          </span>
          {report.owner_approval_ts_ms != null && (
            <span style={{ color: TEXT_MUTED, fontSize: 9 }}>
              {formatTimestamp(report.owner_approval_ts_ms)}
            </span>
          )}
        </div>
        {report.inferred_parameters_json ? (
          <InferredParametersJson raw={report.inferred_parameters_json} />
        ) : (
          <div style={{ color: TEXT_MUTED, fontSize: 10, fontStyle: 'italic' }}>Parámetros no disponibles o aún no inferidos.</div>
        )}
      </div>

      <div style={styles.section}>
        <div style={styles.sectionLabel}>YAML minteado</div>
        {report.minted_yaml_sha256 ? (
          <span style={styles.windowValue}>{report.minted_yaml_sha256}</span>
        ) : (
          <span style={{ color: TEXT_MUTED, fontSize: 10, fontStyle: 'italic' }}>
            Todavía no MINTED — sin hash de YAML congelado.
          </span>
        )}
      </div>
    </>
  )
}
