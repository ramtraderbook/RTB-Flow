/**
 * CellDetail — drilldown for a single Probability Book cell: the P̂/CI
 * "core mark" chart (`ProbabilityCIBar`) + full N/CI disclosure, MFE/MAE
 * bps + time-to-touch range-stat bars (mean/std/p50/p90), a seasonal
 * (Study F) hit-rate-by-month bar chart, and — when this context has
 * sibling outcomes in the same book — a grouped outcome-comparison chart
 * (spec.md "Scenario Board and Study Explorer UI").
 *
 * spe-ui-upgrade FRONT 2 (data-viz) — replaced the numeric-only header and
 * the seasonal "not available" placeholder with real inline-SVG charts
 * (`./charts/*`), fed by `chartData.ts`'s pure grouping helpers off the
 * optional `cells`/`seasonalBuckets` props (both `undefined`-safe — callers
 * that don't pass them keep rendering exactly as before, minus the charts).
 *
 * `status: 'INSUFFICIENT_DATA'` NEVER renders a fabricated P̂ — it renders
 * `InsufficientDataBadge` instead (spec.md "INSUFFICIENT_DATA cell renders
 * honestly"); `ProbabilityCIBar` itself also degrades honestly (grey/
 * hatched, `—` label, never a fabricated 0%-width bar).
 *
 * spe-dynamic-conditional-probabilities — a cell whose `cell_key` contains
 * the `f"{context}|{precondition}::{outcome_key}"` literal `|` is a
 * dynamic/sequential (conditional) cell (`stats/conditional.py`). It is
 * rendered with an extra "condicional" line spelling out the precondition
 * that must have already fired + the outcome this cell measures, so the
 * cell_key's compact `on|onl_first::touch_onh` shorthand is legible without
 * requiring the operator to decode the convention by eye.
 */
import { useMemo } from 'react'
import { formatNumber } from '../../utils/format'
import InsufficientDataBadge, { StatusPill, DegradedNote } from './InsufficientDataBadge'
import { isConditionalCellKey, outcomeLabel, preconditionLabel } from './conditionalLabels'
import { findOutcomeSiblings } from './chartData'
import type { SeasonalBucket } from './chartData'
import ProbabilityCIBar, { formatProbability } from './charts/ProbabilityCIBar'
import RangeStatBar from './charts/RangeStatBar'
import SeasonalBars from './charts/SeasonalBars'
import OutcomeComparisonBars from './charts/OutcomeComparisonBars'
import type { NormalizedCell } from '../../hooks/useSetupProbability'
import { TEXT_MUTED, TEXT_SECONDARY, TEXT_PRIMARY, BORDER, MONO, ACCENT } from './setupProbabilityTheme'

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
  headerRow: { display: 'flex', alignItems: 'center' as const, gap: 10, flexWrap: 'wrap' as const, marginBottom: 8 },
  pHat: { fontSize: 22, fontWeight: 'bold' as const, color: TEXT_PRIMARY, fontFamily: MONO },
  meta: { color: TEXT_MUTED, fontSize: 10 },
  ciLine: { color: TEXT_SECONDARY, fontSize: 11, marginBottom: 8, fontFamily: MONO },
  filtersLine: { color: TEXT_MUTED, fontSize: 10, marginBottom: 10 },
  descGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 8 },
  descCard: { border: `1px solid ${BORDER}`, borderRadius: 6, padding: 8 },
  descTitle: { color: TEXT_SECONDARY, fontSize: 10, fontWeight: 'bold' as const, marginBottom: 4 },
  descRow: { display: 'flex', justifyContent: 'space-between' as const, fontSize: 10, fontFamily: MONO },
  descLabel: { color: TEXT_MUTED },
  descValue: { color: TEXT_PRIMARY },
  // spe-ui-upgrade FRONT 2 — standalone section headers above a chart
  // block (outcome comparison / seasonal), same visual weight as
  // `descTitle` but not nested inside a `descCard`.
  descTitleStandalone: {
    color: TEXT_SECONDARY,
    fontSize: 10,
    fontWeight: 'bold' as const,
    marginBottom: 4,
  },
  seasonalPlaceholder: {
    marginTop: 10,
    border: `1px dashed ${BORDER}`,
    borderRadius: 6,
    padding: 10,
    color: TEXT_MUTED,
    fontSize: 10,
  },
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 8 },
  // spe-dynamic-conditional-probabilities
  conditionalNote: {
    marginBottom: 10,
    padding: '6px 10px',
    border: `1px solid ${ACCENT}`,
    borderRadius: 6,
    fontSize: 10,
    color: TEXT_SECONDARY,
  },
  conditionalBadge: {
    display: 'inline-flex',
    alignItems: 'center' as const,
    padding: '2px 8px',
    borderRadius: 4,
    fontWeight: 'bold' as const,
    color: 'white',
    background: ACCENT,
    fontSize: 9,
    letterSpacing: '0.04em',
    marginRight: 6,
  },
}

function DescriptiveCard({
  title,
  unit,
  stat,
}: {
  title: string
  unit: string
  stat?: { mean: number | null; std: number | null; p50: number | null; p90: number | null } | null
}) {
  return (
    <div style={styles.descCard} className="bg-panel">
      <div style={styles.descTitle}>
        {title} <span style={{ color: TEXT_MUTED, fontWeight: 'normal' as const }}>({unit})</span>
      </div>
      <RangeStatBar stat={stat} unit={unit} label={`${title} (${unit})`} />
    </div>
  )
}

interface CellDetailProps {
  cell: NormalizedCell | null
  studyId?: string | null
  studyFamily?: string | null
  loading?: boolean
  error?: string | null
  /** spe-ui-upgrade FRONT 2 — the book's other (non-conditional) cells, used
   * ONLY to find `cell`'s outcome siblings for `OutcomeComparisonBars`
   * (`chartData.ts::findOutcomeSiblings`). Optional — omitted callers just
   * never render that section (never fabricated). */
  cells?: NormalizedCell[]
  /** spe-ui-upgrade FRONT 2 — Study F's unstratified month buckets for
   * `SeasonalBars` (`chartData.ts::buildSeasonalBuckets`), pre-computed by
   * the caller (which holds the full book). Optional — omitted/empty falls
   * back to the honest placeholder text. */
  seasonalBuckets?: SeasonalBucket[]
}

export default function CellDetail({
  cell,
  studyId,
  studyFamily,
  loading,
  error,
  cells,
  seasonalBuckets,
}: CellDetailProps) {
  // Hooks run unconditionally (before the early loading/error/empty
  // returns below) — `findOutcomeSiblings` already handles a `null` `cell`
  // honestly (returns `[]`), so this is safe at every render.
  const outcomeSiblings = useMemo(() => findOutcomeSiblings(cell, cells || []), [cell, cells])

  if (loading) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Detalle de celda</div>
        <div style={styles.empty}>Cargando…</div>
      </div>
    )
  }
  if (error) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Detalle de celda</div>
        <div style={{ ...styles.empty, color: '#fca5a5' }} role="alert">
          {error}
        </div>
      </div>
    )
  }
  if (!cell) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Detalle de celda</div>
        <div style={styles.empty}>Seleccione una celda de la tabla para ver el detalle.</div>
      </div>
    )
  }

  const isInsufficient = cell.status === 'INSUFFICIENT_DATA'
  const isSeasonal = studyFamily === 'seasonal' || studyId === 'F'
  const isConditional = isConditionalCellKey(cell.cell_key) || cell.filters?.conditional === true

  return (
    <div className="bg-panel" style={styles.card} data-testid="cell-detail">
      <div style={styles.title}>Detalle de celda</div>

      {isConditional && (
        <div style={styles.conditionalNote} data-testid="cell-detail-conditional-note">
          <span style={styles.conditionalBadge}>CONDICIONAL</span>
          Precondición: <strong>{preconditionLabel(cell.precondition)}</strong> · Resultado medido:{' '}
          <strong>{outcomeLabel(cell.outcome_key)}</strong>
        </div>
      )}

      <div
        style={styles.headerRow}
        title="P̂ — frecuencia empírica observada (proporción de veces que ocurrió el resultado), con el intervalo de confianza Wilson 95% dibujado como whisker"
      >
        <ProbabilityCIBar
          pHat={cell.p_hat}
          ciLow={cell.ci_low}
          ciHigh={cell.ci_high}
          n={cell.n}
          status={cell.status}
          label="P̂"
        />
        <StatusPill status={cell.status} />
        <span style={styles.meta} title="N — tamaño de muestra (cantidad de eventos históricos evaluados)">
          N = {formatNumber(cell.n, 0)}
          {cell.n_success != null && (
            <> ({formatNumber(cell.n_success, 0)} de {formatNumber(cell.n, 0)})</>
          )}
        </span>
      </div>

      {isInsufficient ? (
        <InsufficientDataBadge n={cell.n} />
      ) : (
        <div
          style={styles.ciLine}
          title="CI — intervalo de confianza Wilson 95% (rango donde probablemente cae la verdadera proporción)"
        >
          CI [{formatProbability(cell.ci_low)} – {formatProbability(cell.ci_high)}]
          {cell.ci_method && <span style={{ color: TEXT_MUTED }}> ({cell.ci_method})</span>}
        </div>
      )}

      {cell.status === 'DEGRADED' && <DegradedNote />}

      <div style={styles.filtersLine}>
        cell_key: <span style={{ fontFamily: MONO }}>{cell.cell_key}</span>
        {cell.filters && Object.keys(cell.filters).length > 0 && (
          <> · filtros: {Object.entries(cell.filters).map(([k, v]) => `${k}=${String(v)}`).join(', ')}</>
        )}
      </div>

      {outcomeSiblings.length > 0 && (
        <div style={{ marginBottom: 10 }}>
          <div style={styles.descTitleStandalone}>Comparación de resultados (mismo contexto)</div>
          <OutcomeComparisonBars
            items={outcomeSiblings.map((s) => ({
              key: s.cell_key,
              label: outcomeLabel(String(s.filters?.outcome_key ?? s.outcome_key ?? '')),
              p_hat: s.p_hat,
              ci_low: s.ci_low,
              ci_high: s.ci_high,
              n: s.n,
              status: s.status,
            }))}
          />
        </div>
      )}

      <div style={styles.descGrid}>
        <DescriptiveCard title="MFE" unit="bps" stat={cell.descriptives?.mfe_bps} />
        <DescriptiveCard title="MAE" unit="bps" stat={cell.descriptives?.mae_bps} />
        <DescriptiveCard title="Tiempo a touch" unit="min" stat={cell.descriptives?.time_to_touch_min} />
      </div>

      {isSeasonal &&
        (seasonalBuckets && seasonalBuckets.length > 0 ? (
          <div style={{ marginTop: 10 }}>
            <div style={styles.descTitleStandalone}>Estacionalidad (Study F) — tasa de acierto por mes</div>
            <SeasonalBars buckets={seasonalBuckets} />
          </div>
        ) : (
          <div style={styles.seasonalPlaceholder}>
            Desglose estacional: no hay buckets de Study F en esta página del libro todavía. No se
            fabrica un gráfico vacío haciéndolo pasar por datos reales.
          </div>
        ))}
    </div>
  )
}
