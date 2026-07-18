/**
 * ScenarioBoard — GET /live/scenarios rendered as cards (P̂/N/CI/status +
 * confirmation meter), with a live-context strip on top (opening type,
 * prior VAH/VAL/VPOC, volume_z/delta_z buckets) from GET /live/context.
 *
 * Honesty (spec.md "Live Scenario Classification and Freshness", "Scenario
 * Board and Study Explorer UI"):
 *   - a stale/WS-reconnecting snapshot degrades to an explicit stale badge,
 *     never a guessed classification (`context.degraded`, backend-computed).
 *   - `status: 'INSUFFICIENT_DATA'` cards render `InsufficientDataBadge`,
 *     never a fabricated P̂.
 *   - the confirmation meter renders the backend's `confirmation` field
 *     verbatim (`confirmed` | `confirmation-pending`) — it is never
 *     recomputed client-side.
 *
 * ONH/ONL/IB/gap badges are NOT rendered here: the live `LiveContext`
 * payload (Batch 3) only carries Study B's opening-context fields
 * (opening_context, prior VAH/VAL/VPOC, volume_z/delta_z buckets) — Studies
 * A/C/D (overnight/IB/gap) land in Batch 5. Showing those badges today
 * would mean fabricating data that doesn't exist on the wire yet, which the
 * project's honesty contract forbids; an explicit note says so instead.
 *
 * spe-dynamic-conditional-probabilities — a scenario's `conditional` array
 * (see `useSetupProbability.ts`'s `ConditionalCell`) carries the SAME
 * book's dynamic/sequential cell(s) for TODAY's already-realized
 * precondition (ONL/ONH touched first, VAH/VAL broken first). When present,
 * the card renders the base P̂ (this scenario's own, computed at the OPEN)
 * ALONGSIDE the updated conditional P̂ — never one overwriting the other,
 * so the intraday shift stays visible instead of silently replacing the
 * number the operator already saw. `confirmation === 'conditional-only'`
 * is a DIFFERENT case: Study A/C books have no independent unconditional
 * match (their base filter key isn't `opening_context` — see
 * `live_context.match_scenarios`'s own docstring), so this scenario's own
 * `p_hat`/`ci`/`status` ARE already the conditional cell's values — no
 * separate "base" exists to show side-by-side, only the active-precondition
 * badge.
 */
import { formatNumber } from '../../utils/format'
import InsufficientDataBadge, { StatusPill } from './InsufficientDataBadge'
import { preconditionBadgeLabel, preconditionLabel } from './conditionalLabels'
import {
  useLiveScenarios,
  type LiveScenarioEntry,
  type ConditionalCell,
} from '../../hooks/useSetupProbability'
import {
  TEXT_MUTED,
  TEXT_SECONDARY,
  TEXT_PRIMARY,
  BORDER,
  MONO,
  POSITIVE,
  NEGATIVE,
  WARNING,
  NEUTRAL,
  ACCENT,
} from './setupProbabilityTheme'

const styles = {
  wrap: { display: 'flex', flexDirection: 'column' as const, gap: 10 },
  contextStrip: {
    display: 'flex',
    flexWrap: 'wrap' as const,
    alignItems: 'center' as const,
    gap: 10,
    padding: '8px 10px',
    border: `1px solid ${BORDER}`,
    borderRadius: 6,
    fontSize: 10,
  },
  contextItem: { color: TEXT_SECONDARY },
  contextLabel: { color: TEXT_MUTED },
  contextValue: { color: TEXT_PRIMARY, fontFamily: MONO },
  badge: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '2px 8px',
    borderRadius: 4,
    fontWeight: 'bold' as const,
    color: 'white',
    background: color,
    fontSize: 9,
    letterSpacing: '0.04em',
  }),
  staleNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const },
  scopeNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const, marginTop: -2 },
  grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 10 },
  card: (dim: boolean) => ({
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    opacity: dim ? 0.65 : 1,
  }),
  cardHeader: { display: 'flex', justifyContent: 'space-between' as const, alignItems: 'flex-start' as const, gap: 8 },
  setupText: { color: TEXT_PRIMARY, fontSize: 11, fontWeight: 'bold' as const, lineHeight: 1.4 },
  pHat: { fontSize: 24, fontWeight: 'bold' as const, color: TEXT_PRIMARY, fontFamily: MONO, marginTop: 6 },
  meta: { color: TEXT_MUTED, fontSize: 10, marginTop: 2 },
  ciLine: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 4, fontFamily: MONO },
  confirmMeter: { display: 'flex', alignItems: 'center' as const, gap: 6, marginTop: 8, fontSize: 10 },
  dot: (color: string) => ({ width: 8, height: 8, borderRadius: '50%', background: color, display: 'inline-block' }),
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  loading: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  // spe-dynamic-conditional-probabilities
  conditionalOnlyBadgeRow: { marginTop: 6 },
  conditionalBlock: {
    marginTop: 8,
    padding: '8px 10px',
    border: `1px solid ${ACCENT}`,
    borderRadius: 6,
    background: 'rgba(167,139,250,0.10)',
  },
  conditionalBadgeRow: { display: 'flex', marginBottom: 6 },
  conditionalShiftLine: { fontSize: 11, lineHeight: 1.7 },
  conditionalArrow: (color: string) => ({ color, fontWeight: 'bold' as const, margin: '0 4px' }),
  conditionalUpdatedValue: (color: string) => ({
    fontFamily: MONO,
    fontWeight: 'bold' as const,
    fontSize: 13,
    color,
  }),
}

function formatProbability(p: number | null | undefined): string {
  if (p == null || Number.isNaN(p)) return '—'
  return formatNumber(p * 100, 1) + '%'
}

function formatBucket(b: string | null | undefined): string {
  return b || '—'
}

function setupTextFor(entry: LiveScenarioEntry): string {
  const opening = entry.filters?.opening_context
  const bucket = entry.filters?.volume_z_bucket
  const base = opening ? String(opening).replace(/_/g, ' ') : entry.cell_key
  return bucket ? `${base} · volumen ${bucket}` : base
}

function ConfirmationMeter({ confirmation }: { confirmation?: string | null }) {
  const confirmed = confirmation === 'confirmed'
  const color = confirmed ? POSITIVE : NEUTRAL
  const label = confirmed ? 'confirmado (filtro de volumen/delta en línea)' : 'pendiente de confirmación'
  return (
    <div style={styles.confirmMeter}>
      <span style={styles.dot(color)} aria-hidden="true" />
      <span style={{ color: TEXT_SECONDARY }}>{label}</span>
    </div>
  )
}

/**
 * ConditionalShift — the "dynamic/sequential" (conditional) probability
 * block: base P̂ (already rendered above by `ScenarioCard`) alongside the
 * UPDATED conditional P̂ for TODAY's already-realized precondition. Colors
 * the shift green when the conditional P̂ rose vs base, red when it fell —
 * `NEUTRAL` when either side is unavailable (never a guessed direction).
 * `status: 'INSUFFICIENT_DATA'` on the CONDITIONAL cell renders
 * `InsufficientDataBadge` for just that half — the base P̂ above is left
 * untouched (spec: "Never present the base as if it were the live-updated
 * number when a precondition is active").
 */
function ConditionalShift({ base, cond }: { base: LiveScenarioEntry; cond: ConditionalCell }) {
  const insufficientCond = cond.status === 'INSUFFICIENT_DATA'
  const shiftColor =
    insufficientCond || base.p_hat == null || cond.p_hat == null
      ? NEUTRAL
      : cond.p_hat > base.p_hat
        ? POSITIVE
        : cond.p_hat < base.p_hat
          ? NEGATIVE
          : NEUTRAL

  return (
    <div style={styles.conditionalBlock} data-testid={`conditional-shift-${cond.cell_key}`}>
      <div style={styles.conditionalBadgeRow}>
        <span style={styles.badge(ACCENT)} data-testid="precondition-badge">
          {preconditionBadgeLabel(cond.precondition)}
        </span>
      </div>
      <div style={styles.conditionalShiftLine}>
        <span style={{ color: TEXT_SECONDARY }}>Base: </span>
        <span style={{ fontFamily: MONO, color: TEXT_PRIMARY }}>{formatProbability(base.p_hat)}</span>
        <span style={styles.conditionalArrow(shiftColor)}>→</span>
        <span style={{ color: TEXT_SECONDARY }}>Dado que {preconditionLabel(cond.precondition)}: </span>
        {insufficientCond ? (
          <InsufficientDataBadge n={cond.n} />
        ) : (
          <span style={styles.conditionalUpdatedValue(shiftColor)}>
            {formatProbability(cond.p_hat)} (N = {formatNumber(cond.n, 0)}, CI [
            {formatProbability(cond.ci_low)} – {formatProbability(cond.ci_high)}])
          </span>
        )}
      </div>
    </div>
  )
}

function ScenarioCard({ entry }: { entry: LiveScenarioEntry }) {
  const insufficient = entry.status === 'INSUFFICIENT_DATA'
  const conditionalEntries = entry.conditional ?? []
  // `confirmation === 'conditional-only'` (research_routes.py) means THIS
  // scenario's own p_hat/ci/status ARE the conditional cell's own values —
  // Study A/C books have no independent unconditional match, so there is
  // no separate "base" to show side-by-side (see module docstring).
  const isConditionalOnly = entry.confirmation === 'conditional-only'

  return (
    <div className="bg-panel" style={styles.card(insufficient)} data-testid={`scenario-card-${entry.cell_key}`}>
      <div style={styles.cardHeader}>
        <span style={styles.setupText}>{setupTextFor(entry)}</span>
        <StatusPill status={entry.status} />
      </div>

      {isConditionalOnly && (
        <div style={styles.conditionalOnlyBadgeRow}>
          <span style={styles.badge(ACCENT)} data-testid="precondition-badge">
            {preconditionBadgeLabel(conditionalEntries[0]?.precondition)}
          </span>
        </div>
      )}

      {insufficient ? (
        <div style={{ marginTop: 8 }}>
          <InsufficientDataBadge n={entry.n} />
        </div>
      ) : (
        <>
          <div style={styles.pHat}>{formatProbability(entry.p_hat)}</div>
          <div style={styles.meta}>N = {formatNumber(entry.n, 0)}</div>
          <div style={styles.ciLine}>
            CI [{formatProbability(entry.ci_low)} – {formatProbability(entry.ci_high)}]
            {entry.ci_method && <span style={{ color: TEXT_MUTED }}> ({entry.ci_method})</span>}
          </div>
        </>
      )}

      <ConfirmationMeter confirmation={entry.confirmation} />

      {/* A genuine base match (not conditional-only) WITH a fired
          precondition — render the base above unchanged AND the updated
          conditional P̂ side by side, never overwriting one with the other. */}
      {!isConditionalOnly &&
        conditionalEntries.map((cond) => <ConditionalShift key={cond.cell_key} base={entry} cond={cond} />)}

      <div style={styles.meta}>
        {entry.study_id} · {entry.study_version} · {entry.data_range}
      </div>
    </div>
  )
}

export default function ScenarioBoard() {
  const { context, scenarios, loading, isStale, error } = useLiveScenarios()

  return (
    <div style={styles.wrap}>
      <div style={styles.contextStrip} data-testid="live-context-strip">
        {context?.degraded ? (
          <>
            <span style={styles.badge(WARNING)} data-testid="live-context-stale-badge">
              STALE
            </span>
            <span style={styles.contextItem}>{context.degraded_reason || 'contexto no disponible'}</span>
          </>
        ) : context ? (
          <>
            <span style={styles.badge(POSITIVE)}>LIVE</span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>apertura: </span>
              <span style={styles.contextValue}>{context.opening_context || '—'}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VAH prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_vah)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VAL prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_val)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VPOC prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_vpoc)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>volume_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.volume_z_bucket)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>delta_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.delta_z_bucket)}</span>
            </span>
          </>
        ) : (
          <span style={styles.contextItem}>{loading ? 'Cargando contexto…' : 'Sin contexto disponible'}</span>
        )}
      </div>
      <div style={styles.scopeNote}>
        ONH/ONL, IB y gap se incorporan con los Estudios A/C/D (pendientes) — no se muestran acá para
        no fabricar datos que el backend todavía no publica.
      </div>

      {error && !context && (
        <div style={{ color: '#fca5a5', fontSize: 11 }} role="alert">
          {error}
        </div>
      )}

      {loading && scenarios.length === 0 ? (
        <div style={styles.loading}>Cargando escenarios…</div>
      ) : scenarios.length === 0 ? (
        <div style={styles.empty} data-testid="scenario-board-empty">
          {context?.degraded
            ? 'Sin escenarios: el contexto en vivo está degradado (ver arriba).'
            : 'Sin escenarios activos para el contexto actual — puede que aún no haya Probability Books construidos, o que ninguna celda coincida con la apertura de hoy.'}
        </div>
      ) : (
        <div style={styles.grid}>
          {scenarios.map((s) => (
            <ScenarioCard key={`${s.study_id}:${s.cell_key}`} entry={s} />
          ))}
        </div>
      )}
    </div>
  )
}
