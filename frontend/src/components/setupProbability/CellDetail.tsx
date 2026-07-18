/**
 * CellDetail — drilldown for a single Probability Book cell: full P̂/N/CI
 * disclosure, MFE/MAE bps + time-to-touch descriptives (mean/std/p50/p90),
 * and a year-by-year breakdown placeholder for seasonal (Study F) cells
 * (spec.md "Scenario Board and Study Explorer UI" — "year-by-year breakdown
 * for seasonal cells"; Study F itself lands in Batch 5, so this renders an
 * honest "not available for this study" placeholder rather than a
 * fabricated table until that data exists on the wire).
 *
 * `status: 'INSUFFICIENT_DATA'` NEVER renders a fabricated P̂ — it renders
 * `InsufficientDataBadge` instead (spec.md "INSUFFICIENT_DATA cell renders
 * honestly").
 *
 * spe-dynamic-conditional-probabilities — a cell whose `cell_key` contains
 * the `f"{context}|{precondition}::{outcome_key}"` literal `|` is a
 * dynamic/sequential (conditional) cell (`stats/conditional.py`). It is
 * rendered with an extra "condicional" line spelling out the precondition
 * that must have already fired + the outcome this cell measures, so the
 * cell_key's compact `on|onl_first::touch_onh` shorthand is legible without
 * requiring the operator to decode the convention by eye.
 */
import { formatNumber } from '../../utils/format'
import InsufficientDataBadge, { StatusPill, DegradedNote } from './InsufficientDataBadge'
import { isConditionalCellKey, outcomeLabel, preconditionLabel } from './conditionalLabels'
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

function formatProbability(p: number | null | undefined): string {
  if (p == null || Number.isNaN(p)) return '—'
  return formatNumber(p * 100, 1) + '%'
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
      {!stat ? (
        <div style={{ color: TEXT_MUTED, fontSize: 10 }}>—</div>
      ) : (
        <>
          <div style={styles.descRow}>
            <span style={styles.descLabel}>media</span>
            <span style={styles.descValue}>{formatNumber(stat.mean)}</span>
          </div>
          <div style={styles.descRow}>
            <span style={styles.descLabel}>desvío</span>
            <span style={styles.descValue}>{formatNumber(stat.std)}</span>
          </div>
          <div style={styles.descRow}>
            <span style={styles.descLabel}>p50</span>
            <span style={styles.descValue}>{formatNumber(stat.p50)}</span>
          </div>
          <div style={styles.descRow}>
            <span style={styles.descLabel}>p90</span>
            <span style={styles.descValue}>{formatNumber(stat.p90)}</span>
          </div>
        </>
      )}
    </div>
  )
}

interface CellDetailProps {
  cell: NormalizedCell | null
  studyId?: string | null
  studyFamily?: string | null
  loading?: boolean
  error?: string | null
}

export default function CellDetail({ cell, studyId, studyFamily, loading, error }: CellDetailProps) {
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

      <div style={styles.headerRow}>
        <span style={styles.pHat}>{isInsufficient ? '—' : formatProbability(cell.p_hat)}</span>
        <StatusPill status={cell.status} />
        <span style={styles.meta}>N = {formatNumber(cell.n, 0)}</span>
      </div>

      {isInsufficient ? (
        <InsufficientDataBadge n={cell.n} />
      ) : (
        <div style={styles.ciLine}>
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

      <div style={styles.descGrid}>
        <DescriptiveCard title="MFE" unit="bps" stat={cell.descriptives?.mfe_bps} />
        <DescriptiveCard title="MAE" unit="bps" stat={cell.descriptives?.mae_bps} />
        <DescriptiveCard title="Tiempo a touch" unit="min" stat={cell.descriptives?.time_to_touch_min} />
      </div>

      {isSeasonal && (
        <div style={styles.seasonalPlaceholder}>
          Desglose año-por-año (estacional): no disponible en esta respuesta todavía — el Study F
          (Batch 5) publicará el detalle por año cuando esté implementado. No se fabrica una tabla
          vacía haciéndola pasar por datos reales.
        </div>
      )}
    </div>
  )
}
