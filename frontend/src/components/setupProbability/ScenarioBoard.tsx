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
 * spe-dynamic-conditional-probabilities, JD C1 CRITICAL FIX
 * (architecture/spe-dynamic-conditional-jd) — a book's dynamic/sequential
 * (conditional) cells are NEVER paired against a base scenario card:
 * base.p_hat and a conditional cell's p_hat can measure DIFFERENT outcomes
 * over DIFFERENT populations (base is opening-context-conditioned; the
 * conditional aggregates ALL days matching its own precondition, regardless
 * of opening context), so pairing them as "Base X% -> Y%" is a meaningless/
 * misleading shift. The ONLY honest "dynamic shift" base is the SAME
 * conditional cell's attached `unconditional` counterpart (same family, SAME
 * outcome, ALL qualifying days, no precondition filter —
 * `stats/conditional.py::aggregate_unconditional_same_outcome`). Every
 * dynamic/sequential cell (from every scenario's `conditional[]`, including
 * `confirmation === 'conditional-only'` entries whose own top-level p_hat
 * literally IS the conditional cell's value) is rendered ONCE, deduplicated
 * by `cell_key`, in its own clearly-labeled "Probabilidad dinámica" section
 * — never inside a base scenario card. When `unconditional` is missing or
 * itself `INSUFFICIENT_DATA`, the cell renders standalone (its own P̂/N/CI +
 * precondition + outcome label), with NO arrow — never inventing a base.
 *
 * spe-ui-upgrade FRONT 2 (data-viz) — each `ScenarioCard`'s plain-number P̂
 * header is now a compact `ProbabilityCIBar` (the SAME text label,
 * `formatProbability`-formatted, so nothing here duplicates); each
 * `DynamicProbabilityCard` gets a `DynamicShiftBars` two-bar viz UNDER its
 * existing "Sin condicionar: X% -> Y%" text line (reinforcing, not
 * replacing it).
 *
 * spe-ui-explainers — EXPLANATORY DETAIL only, no functional change: (1)
 * every `ScenarioCard` now shows the OUTCOME it measures as a subtitle
 * (previously only the opening CONTEXT — the card title — was visible, so
 * two cards sharing a title but measuring different outcomes were
 * indistinguishable) plus a one-line plain-language interpretation; (2)
 * every `DynamicProbabilityCard` gets a plain-language interpretation line
 * under its existing shift; (3) `title=` tooltips on the context term, the
 * outcome term, P̂/N/CI and the confirmation label; (4) a collapsible
 * "¿Cómo leo esto?" help panel (`./HelpPanel`), hidden by default. None of
 * this touches data/fetch/state — every addition reads fields the hooks
 * already normalize.
 *
 * spe-ui-explainers (freshness-tolerance usability fix) — a MILDLY stale
 * book anchor (`context.book_stale`, `live_context.py::
 * LIVE_BOOK_MAX_STALE_DAYS`) used to hard-degrade the ENTIRE board to empty
 * every day from 00:00 UTC until the daily refresh finished, and any time
 * it failed. Now the backend classifies normally and still returns
 * scenarios in that case — this renders a prominent AMBER warning banner
 * (`context.book_stale_note`, honest N-days-old disclosure) ABOVE the
 * (still-rendered) scenario cards, visually distinct from the RED hard-
 * degraded/STALE empty state below (`context.degraded`, unrelated live-DATA
 * problem — registry stale/WS-reconnecting — which still blanks the board).
 */
import { formatNumber } from '../../utils/format'
import InsufficientDataBadge, { StatusPill } from './InsufficientDataBadge'
import { openingContextDescription, outcomeLabel, preconditionBadgeLabel, preconditionLabel } from './conditionalLabels'
import ProbabilityCIBar, { formatProbability } from './charts/ProbabilityCIBar'
import DynamicShiftBars from './charts/DynamicShiftBars'
import HelpPanel from './HelpPanel'
import {
  useLiveScenarios,
  type ConditionalCell,
  type LiveScenarioEntry,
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
  // spe-ui-explainers (freshness-tolerance fix) — amber WARNING banner for a
  // mildly-stale book anchor, deliberately distinct from the RED hard-
  // degraded/STALE empty state (`contextStrip`'s `badge(WARNING)` used for
  // the degraded case reuses the same token color but a different shape —
  // this is a full-width bordered banner, not an inline pill, so the two
  // honesty states are never visually confusable).
  bookStaleBanner: {
    display: 'flex',
    alignItems: 'center' as const,
    gap: 8,
    padding: '8px 10px',
    border: `1px solid ${WARNING}`,
    borderRadius: 6,
    background: 'rgba(245,158,11,0.10)',
    fontSize: 11,
    color: TEXT_PRIMARY,
  },
  bookStaleIcon: { color: WARNING, fontWeight: 'bold' as const, fontSize: 13 },
  scopeNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const, marginTop: -2 },
  grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 10 },
  card: (dim: boolean) => ({
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    opacity: dim ? 0.65 : 1,
  }),
  cardHeader: { display: 'flex', justifyContent: 'space-between' as const, alignItems: 'flex-start' as const, gap: 8 },
  cardTitleGroup: { display: 'flex', flexDirection: 'column' as const, gap: 2 },
  setupText: { color: TEXT_PRIMARY, fontSize: 11, fontWeight: 'bold' as const, lineHeight: 1.4 },
  // spe-ui-explainers — the OUTCOME this card measures, distinct from the
  // context title above it (the bug from user feedback: three cards
  // titled "ABOVE PRIOR VAH" with different %, no visible label for WHICH
  // outcome each one measures).
  outcomeSubtitle: { color: ACCENT, fontSize: 10, fontStyle: 'italic' as const, lineHeight: 1.3 },
  interpretationLine: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 6, lineHeight: 1.5 },
  pHat: { fontSize: 24, fontWeight: 'bold' as const, color: TEXT_PRIMARY, fontFamily: MONO, marginTop: 6 },
  meta: { color: TEXT_MUTED, fontSize: 10, marginTop: 2 },
  ciLine: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 4, fontFamily: MONO },
  confirmMeter: { display: 'flex', alignItems: 'center' as const, gap: 6, marginTop: 8, fontSize: 10 },
  dot: (color: string) => ({ width: 8, height: 8, borderRadius: '50%', background: color, display: 'inline-block' }),
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  loading: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  // spe-dynamic-conditional-probabilities — the dedicated "Probabilidad
  // dinámica" section (JD C1 CRITICAL FIX): its own header + grid, entirely
  // separate from the base-scenario grid above.
  sectionHeader: { display: 'flex', alignItems: 'center' as const, gap: 8, marginTop: 4 },
  sectionTitle: { color: TEXT_PRIMARY, fontSize: 12, fontWeight: 'bold' as const },
  sectionSubtitle: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const },
  dynamicGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 10 },
  dynamicCard: {
    border: `1px solid ${ACCENT}`,
    borderRadius: 8,
    padding: 12,
    background: 'rgba(167,139,250,0.10)',
  },
  conditionalOnlyBadgeRow: { marginTop: 6 },
  conditionalBadgeRow: { display: 'flex', alignItems: 'center' as const, gap: 6, marginBottom: 6, flexWrap: 'wrap' as const },
  conditionalOutcomeLabel: { color: TEXT_PRIMARY, fontSize: 11, fontWeight: 'bold' as const, marginBottom: 4 },
  basisNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const },
  conditionalShiftLine: { fontSize: 11, lineHeight: 1.7 },
  conditionalArrow: (color: string) => ({ color, fontWeight: 'bold' as const, margin: '0 4px' }),
  conditionalUpdatedValue: (color: string) => ({
    fontFamily: MONO,
    fontWeight: 'bold' as const,
    fontSize: 13,
    color,
  }),
  // spe-ui-upgrade
  refreshBtn: {
    marginLeft: 'auto' as const,
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_SECONDARY,
    fontSize: 10,
    padding: '2px 8px',
    cursor: 'pointer',
  },
  preconditionChip: {
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '2px 8px',
    borderRadius: 4,
    fontWeight: 'bold' as const,
    color: 'white',
    background: ACCENT,
    fontSize: 9,
    letterSpacing: '0.04em',
  },
  basisDisclosure: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const },
  // spe-ui-explainers
  dynamicInterpretationLine: { color: TEXT_MUTED, fontSize: 10, marginTop: 6, lineHeight: 1.5, fontStyle: 'italic' as const },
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
  const title = confirmed
    ? 'La celda estratificada coincide con el bucket de volumen/delta en vivo actual.'
    : 'Pendiente de confirmación: todavía no se comprobó ese estrato (volumen/delta) contra el contexto en vivo.'
  return (
    <div style={styles.confirmMeter} title={title}>
      <span style={styles.dot(color)} aria-hidden="true" />
      <span style={{ color: TEXT_SECONDARY }}>{label}</span>
    </div>
  )
}

/** spe-ui-explainers — plain-language read of a base scenario card, e.g.
 * "De las 538 aperturas históricas ABOVE PRIOR VAH, en 33,3% rompió ambos
 * extremos de la VA." `null` (never fabricated) when there's no honest P̂
 * or outcome to describe yet. */
function scenarioInterpretationLine(entry: LiveScenarioEntry): string | null {
  if (entry.status === 'INSUFFICIENT_DATA' || entry.p_hat == null || !entry.outcome_key) return null
  const contextRaw = entry.filters?.opening_context
  const contextText = contextRaw ? String(contextRaw).replace(/_/g, ' ') : entry.cell_key
  return `De las ${formatNumber(entry.n, 0)} aperturas históricas ${contextText}, en ${formatProbability(entry.p_hat)} ${outcomeLabel(entry.outcome_key)}.`
}

/** spe-ui-explainers — plain-language read of a dynamic/sequential shift,
 * e.g. "Al abrir, P(romper VAL) = 63,5%. Como HOY ya rompió el VAH, esa
 * probabilidad se actualiza a 37,1%." `null` (never fabricated) when there
 * is no honest unconditional base or the conditional cell itself has no P̂
 * yet. */
function dynamicInterpretationLine(cond: ConditionalCell): string | null {
  const unconditional = cond.unconditional
  if (!unconditional || unconditional.p_hat == null || cond.p_hat == null || cond.status === 'INSUFFICIENT_DATA') {
    return null
  }
  const outcome = outcomeLabel(cond.outcome_key)
  return `Al abrir, P(${outcome}) = ${formatProbability(unconditional.p_hat)}. Como HOY ${preconditionLabel(cond.precondition)}, esa probabilidad se actualiza a ${formatProbability(cond.p_hat)}.`
}

interface DynamicProbabilityItem {
  studyId: string
  studyVersion: string
  dataRange: string
  cond: ConditionalCell
}

/**
 * DynamicProbabilityCard — JD C1 CRITICAL FIX: one dynamic/sequential
 * (conditional) cell, entirely self-contained. The ONLY valid "shift" is
 * `unconditional.p_hat -> cond.p_hat` — the SAME outcome, never a base
 * scenario card of a DIFFERENT outcome. Colors the arrow green/red by that
 * same-outcome comparison only; `NEUTRAL` when either side is unavailable
 * (never a guessed direction). Missing/insufficient `unconditional` renders
 * standalone (own P̂/N/CI + precondition + outcome label), no arrow.
 */
function DynamicProbabilityCard({ item }: { item: DynamicProbabilityItem }) {
  const { cond, studyId, studyVersion, dataRange } = item
  const insufficientCond = cond.status === 'INSUFFICIENT_DATA'
  const unconditional = cond.unconditional
  const hasHonestBase = unconditional != null && unconditional.p_hat != null

  const shiftColor =
    !hasHonestBase || insufficientCond || cond.p_hat == null
      ? NEUTRAL
      : cond.p_hat > (unconditional as NonNullable<typeof unconditional>).p_hat!
        ? POSITIVE
        : cond.p_hat < (unconditional as NonNullable<typeof unconditional>).p_hat!
          ? NEGATIVE
          : NEUTRAL

  return (
    <div
      className="bg-panel"
      style={styles.dynamicCard}
      data-testid={`conditional-shift-${cond.cell_key}`}
    >
      <div style={styles.conditionalBadgeRow}>
        <span style={styles.badge(ACCENT)} data-testid="precondition-badge">
          {preconditionBadgeLabel(cond.precondition)}
        </span>
        {cond.precondition_basis && (
          <span style={styles.basisNote} data-testid="precondition-basis-note">
            base de detección en vivo distinta a la ventana minada
          </span>
        )}
      </div>
      <div style={styles.conditionalOutcomeLabel}>{outcomeLabel(cond.outcome_key)}</div>

      {hasHonestBase ? (
        <div style={styles.conditionalShiftLine}>
          <span style={{ color: TEXT_SECONDARY }}>Sin condicionar: </span>
          <span style={{ fontFamily: MONO, color: TEXT_PRIMARY }}>
            {formatProbability((unconditional as NonNullable<typeof unconditional>).p_hat)}
          </span>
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
      ) : (
        <div style={styles.conditionalShiftLine}>
          <span style={{ color: TEXT_SECONDARY }}>Dado que {preconditionLabel(cond.precondition)}: </span>
          {insufficientCond ? (
            <InsufficientDataBadge n={cond.n} />
          ) : (
            <span style={styles.conditionalUpdatedValue(NEUTRAL)}>
              {formatProbability(cond.p_hat)} (N = {formatNumber(cond.n, 0)}, CI [
              {formatProbability(cond.ci_low)} – {formatProbability(cond.ci_high)}])
            </span>
          )}
        </div>
      )}

      {/* spe-ui-upgrade FRONT 2 — reinforces the text shift above with a
          tiny two-bar viz + arrow+label; self-guards to `null` when there's
          no honest unconditional base (standalone branch above). */}
      <DynamicShiftBars
        uncondPHat={unconditional?.p_hat}
        uncondN={unconditional?.n}
        uncondStatus={unconditional?.status}
        condPHat={cond.p_hat}
        condN={cond.n}
        condStatus={cond.status}
        condLabel={outcomeLabel(cond.outcome_key)}
      />

      {/* spe-ui-explainers — plain-language read of the shift above; `null`
          (nothing rendered) whenever the honest inputs it needs aren't
          available, same honesty discipline as the rest of this card. */}
      {dynamicInterpretationLine(cond) && (
        <div style={styles.dynamicInterpretationLine} data-testid={`dynamic-interpretation-${cond.cell_key}`}>
          {dynamicInterpretationLine(cond)}
        </div>
      )}

      <div style={styles.meta}>
        {studyId} · {studyVersion} · {dataRange}
      </div>
    </div>
  )
}

function ScenarioCard({ entry }: { entry: LiveScenarioEntry }) {
  const insufficient = entry.status === 'INSUFFICIENT_DATA'
  const contextRaw = entry.filters?.opening_context
  const hasOutcome = Boolean(entry.outcome_key)
  const interpretation = scenarioInterpretationLine(entry)

  return (
    <div className="bg-panel" style={styles.card(insufficient)} data-testid={`scenario-card-${entry.cell_key}`}>
      <div style={styles.cardHeader}>
        <div style={styles.cardTitleGroup}>
          <span
            style={styles.setupText}
            title={contextRaw ? `Contexto de apertura: ${openingContextDescription(String(contextRaw))}` : undefined}
          >
            {setupTextFor(entry)}
          </span>
          {/* spe-ui-explainers — the OUTCOME this card measures. Previously
              missing: cards sharing the same context title (opening TYPE)
              but measuring different outcomes were indistinguishable. */}
          {hasOutcome && (
            <span
              style={styles.outcomeSubtitle}
              title="Resultado que mide esta tarjeta (outcome) — distinto del contexto de apertura del título de arriba"
              data-testid={`scenario-outcome-${entry.cell_key}`}
            >
              {outcomeLabel(entry.outcome_key)}
            </span>
          )}
        </div>
        <StatusPill status={entry.status} />
      </div>

      {insufficient ? (
        <div style={{ marginTop: 8 }}>
          <InsufficientDataBadge n={entry.n} />
        </div>
      ) : (
        <>
          <div
            style={{ marginTop: 6 }}
            title="P̂ — frecuencia empírica observada (proporción histórica de veces que ocurrió el resultado), con el intervalo de confianza Wilson 95% dibujado como whisker"
          >
            <ProbabilityCIBar
              compact
              pHat={entry.p_hat}
              ciLow={entry.ci_low}
              ciHigh={entry.ci_high}
              n={entry.n}
              status={entry.status}
              label={setupTextFor(entry)}
            />
          </div>
          <div style={styles.meta} title="N — tamaño de muestra: cantidad de eventos históricos evaluados para esta celda">
            N = {formatNumber(entry.n, 0)}
          </div>
          <div
            style={styles.ciLine}
            title="CI — intervalo de confianza Wilson 95%: rango donde probablemente cae la verdadera proporción, dado N"
          >
            CI [{formatProbability(entry.ci_low)} – {formatProbability(entry.ci_high)}]
            {entry.ci_method && <span style={{ color: TEXT_MUTED }}> ({entry.ci_method})</span>}
          </div>
          {interpretation && (
            <div style={styles.interpretationLine} data-testid={`scenario-interpretation-${entry.cell_key}`}>
              {interpretation}
            </div>
          )}
        </>
      )}

      {/* JD C4 SUGGESTION: the confirmation meter (volume/delta filter) is a
          base-scenario concept — `conditional-only` entries never reach this
          component (they're rendered exclusively via `DynamicProbabilityCard`
          in the dedicated section below), so it is always applicable here. */}
      <ConfirmationMeter confirmation={entry.confirmation} />

      <div style={styles.meta}>
        {entry.study_id} · {entry.study_version} · {entry.data_range}
      </div>
    </div>
  )
}

/** Collects every scenario's `conditional[]` entries (base scenarios AND
 * `conditional-only` scenarios alike) into ONE deduplicated-by-`cell_key`
 * list — a book resolves its conditional cell(s) ONCE and attaches the SAME
 * array to every scenario it produces, so naive concatenation would render
 * duplicates. */
function collectDynamicProbabilityItems(scenarios: LiveScenarioEntry[]): DynamicProbabilityItem[] {
  const byCellKey = new Map<string, DynamicProbabilityItem>()
  for (const entry of scenarios) {
    for (const cond of entry.conditional ?? []) {
      if (!cond?.cell_key || byCellKey.has(cond.cell_key)) continue
      byCellKey.set(cond.cell_key, {
        studyId: entry.study_id,
        studyVersion: entry.study_version,
        dataRange: entry.data_range,
        cond,
      })
    }
  }
  return Array.from(byCellKey.values())
}

export default function ScenarioBoard() {
  const { context, scenarios, loading, isStale, error, refetch } = useLiveScenarios()

  // JD C1 CRITICAL FIX — `conditional-only` scenarios (Study A/C books) have
  // no independent unconditional match; their own top-level p_hat/ci/status
  // literally ARE their sole conditional cell's values (see
  // `live_context.match_scenarios` docstring), so they never belong in the
  // base-scenario grid — only in the dedicated dynamic-probability section
  // below (reached via `collectDynamicProbabilityItems`, which reads every
  // scenario's `conditional[]` regardless of this filter).
  const baseScenarios = scenarios.filter((s) => s.confirmation !== 'conditional-only')
  const dynamicItems = collectDynamicProbabilityItems(scenarios)

  // spe-ui-upgrade — active-precondition chips render on the context strip
  // itself (not just inside the "Probabilidad dinámica" cards below) so the
  // dynamic section's context is visible at a glance even before scrolling
  // to it, or when no matching conditional cell exists yet for either.
  const activePreconditions = context
    ? ([context.on_precondition, context.va_precondition].filter(Boolean) as string[])
    : []

  // Phase 1 (`live_context.py` "Batch 5 extension"): IB/gap are honestly
  // `null`/`"unavailable_live"` until a live tracker exists — driven off the
  // backend's OWN basis fields instead of a hardcoded absence claim, so this
  // note flips automatically (and starts showing real values) the moment a
  // future live IB/gap tracker ships without any frontend change.
  const ibUnavailable = !context || !context.ib_basis || context.ib_basis === 'unavailable_live'
  const gapUnavailable = !context || !context.gap_basis || context.gap_basis === 'unavailable_live'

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
            <span style={styles.contextItem} title="precio actual — NO el precio de apertura del día (price_basis)">
              <span style={styles.contextLabel}>precio: </span>
              <span style={styles.contextValue}>{formatNumber(context.price)}</span>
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
            <span style={styles.contextItem} data-testid="live-context-onh">
              <span style={styles.contextLabel}>ONH: </span>
              <span style={styles.contextValue}>{formatNumber(context.onh)}</span>
            </span>
            <span style={styles.contextItem} data-testid="live-context-onl">
              <span style={styles.contextLabel}>ONL: </span>
              <span style={styles.contextValue}>{formatNumber(context.onl)}</span>
            </span>
            {context.opening_vs_on && (
              <span style={styles.contextItem} data-testid="live-context-opening-vs-on">
                <span style={styles.contextLabel}>apertura vs ON: </span>
                <span style={styles.contextValue}>{context.opening_vs_on}</span>
              </span>
            )}
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>volume_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.volume_z_bucket)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>delta_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.delta_z_bucket)}</span>
            </span>
            {activePreconditions.map((p) => (
              <span key={p} style={styles.preconditionChip} data-testid={`live-precondition-chip-${p}`}>
                HOY YA OCURRIÓ: {preconditionBadgeLabel(p)}
              </span>
            ))}
          </>
        ) : (
          <span style={styles.contextItem}>{loading ? 'Cargando contexto…' : 'Sin contexto disponible'}</span>
        )}
        <button type="button" style={styles.refreshBtn} onClick={() => refetch()} data-testid="scenario-board-refresh">
          ⟳ Actualizar
        </button>
      </div>

      {/* spe-ui-explainers (freshness-tolerance fix) — mild book-vintage
          staleness WARNS instead of hiding: the scenarios below still
          render normally, this banner just discloses the anchor is N days
          old. Only shown when NOT hard-degraded (a hard-degraded context
          never carries `book_stale`, but the guard is explicit for
          clarity/robustness). */}
      {context && !context.degraded && context.book_stale && (
        <div style={styles.bookStaleBanner} role="alert" data-testid="live-context-book-stale-banner">
          <span style={styles.bookStaleIcon} aria-hidden="true">⚠</span>
          <span>{context.book_stale_note || `Ancla de hace ${context.book_stale_days ?? '?'} día(s).`}</span>
        </div>
      )}

      {/* spe-ui-explainers — collapsible help, hidden by default (non-invasive). */}
      <HelpPanel testIdPrefix="scenario-board" />

      {context && context.on_basis && (
        <div style={styles.basisDisclosure} data-testid="live-context-on-basis-note">
          ONH/ONL: detección en vivo contra el día UTC completo previo (<span style={{ fontFamily: MONO }}>{context.on_basis}</span>) —
          superset de la ventana overnight configurable que usó el minado offline. La divergencia se
          disclosa acá, nunca se presenta como la misma ventana.
        </div>
      )}

      {/* JD C5 SUGGESTION (kept) + spe-ui-upgrade: this note used to be a
          static hardcoded claim — now it's driven by the backend's OWN
          `ib_basis`/`gap_basis` fields, so it stops claiming "no tracker" the
          moment a future live IB/gap tracker actually ships a real basis. */}
      <div style={styles.scopeNote} data-testid="live-context-ib-gap-note">
        {ibUnavailable ? (
          'IB todavía no tiene tracker en vivo (Fase 1) — no se muestra acá para no fabricar datos que el backend todavía no publica.'
        ) : (
          <>
            IB: alto {formatNumber(context?.ib_high)} · bajo {formatNumber(context?.ib_low)} (
            {context?.ib_basis})
          </>
        )}{' '}
        {gapUnavailable ? (
          'Gap todavía no tiene tracker en vivo (Fase 1) — mismo motivo.'
        ) : (
          <>
            Gap: {formatNumber(context?.gap)} (precio {formatNumber(context?.gap_price)}, mitad{' '}
            {formatNumber(context?.half_gap_price)}, tipo {context?.opening_type || '—'}, {context?.gap_basis})
          </>
        )}{' '}
        ONH/ONL SÍ se incorporan vía la sección "Probabilidad dinámica" cuando su precondición ya ocurrió hoy.
      </div>

      {error && !context && (
        <div style={{ color: '#fca5a5', fontSize: 11 }} role="alert">
          {error}
        </div>
      )}

      {loading && scenarios.length === 0 ? (
        <div style={styles.loading}>Cargando escenarios…</div>
      ) : baseScenarios.length === 0 && dynamicItems.length === 0 ? (
        <div style={styles.empty} data-testid="scenario-board-empty">
          {context?.degraded
            ? 'Sin escenarios: el contexto en vivo está degradado (ver arriba).'
            : 'Sin escenarios activos para el contexto actual — puede que aún no haya Probability Books construidos, o que ninguna celda coincida con la apertura de hoy.'}
        </div>
      ) : (
        <>
          {baseScenarios.length > 0 && (
            <div style={styles.grid}>
              {baseScenarios.map((s) => (
                <ScenarioCard key={`${s.study_id}:${s.cell_key}`} entry={s} />
              ))}
            </div>
          )}

          {dynamicItems.length > 0 && (
            <>
              <div style={styles.sectionHeader}>
                <span style={styles.sectionTitle}>Probabilidad dinámica</span>
                <span style={styles.sectionSubtitle}>
                  — dado que ya ocurrió la precondición marcada hoy, la probabilidad se actualiza
                </span>
              </div>
              <div style={styles.dynamicGrid} data-testid="dynamic-probability-section">
                {dynamicItems.map((item) => (
                  <DynamicProbabilityCard key={item.cond.cell_key} item={item} />
                ))}
              </div>
            </>
          )}
        </>
      )}
    </div>
  )
}
