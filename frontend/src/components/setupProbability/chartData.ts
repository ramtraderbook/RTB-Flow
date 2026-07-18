/**
 * chartData.ts — pure helpers that turn `NormalizedCell[]` into the shapes
 * the SPE chart primitives (`./charts/*`) consume (change: spe-ui-upgrade
 * FRONT 2 — data-viz). Kept separate from the primitives so the SAME
 * grouping logic (outcome-comparison siblings, seasonal buckets) is shared
 * by every consumer (`CellDetail`, `StudyExplorer`) instead of being
 * re-derived ad hoc per component, and is independently testable.
 *
 * Never fabricates: an absent/`null` field on a `NormalizedCell` stays
 * absent/`null` in the derived chart data too.
 */
import { isConditionalCellKey } from './conditionalLabels'
import type { CellStatus, NormalizedCell } from '../../hooks/useSetupProbability'

// ── Outcome comparison (grouped P̂ bars across a context's outcomes) ─────

function nonOutcomeFilterKey(filters: Record<string, unknown> | undefined | null): string {
  return Object.entries(filters || {})
    .filter(([k]) => k !== 'outcome_key')
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => `${k}=${String(v)}`)
    .join('|')
}

/** Sibling cells sharing every filter EXCEPT `outcome_key` with `cell` —
 * the honest base for an "outcome comparison" (dataviz rule 3: "for a
 * selected context, grouped horizontal P̂ bars across its outcomes").
 * Never mixes a conditional (dynamic/sequential) cell into a base-cell
 * comparison, or vice versa. Returns `[]` (never a single-item
 * "comparison") when there's nothing to compare. */
export function findOutcomeSiblings(
  cell: NormalizedCell | null | undefined,
  allCells: NormalizedCell[],
): NormalizedCell[] {
  if (!cell || isConditionalCellKey(cell.cell_key)) return []
  const key = nonOutcomeFilterKey(cell.filters)
  const seen = new Set<string>()
  const out: NormalizedCell[] = []
  for (const c of allCells || []) {
    if (isConditionalCellKey(c.cell_key)) continue
    if (nonOutcomeFilterKey(c.filters) !== key) continue
    const outcomeKey = String(c.filters?.outcome_key ?? '')
    if (!outcomeKey || seen.has(outcomeKey)) continue
    seen.add(outcomeKey)
    out.push(c)
  }
  return out.length > 1 ? out : []
}

// ── Seasonal buckets (Study F — month/weekday/hour hit-rate bars) ────────

export type SeasonalBucketType = 'month' | 'weekday' | 'hour'

export interface SeasonalBucket {
  key: string
  label: string
  p_hat: number | null
  ci_low: number | null
  ci_high: number | null
  n: number
  status: CellStatus
}

const MONTH_LABELS = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
const WEEKDAY_LABELS = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']

function bucketLabel(bucketType: SeasonalBucketType, value: string): string {
  const idx = Number(value)
  if (bucketType === 'month' && idx >= 1 && idx <= 12) return MONTH_LABELS[idx - 1]
  if (bucketType === 'weekday' && idx >= 0 && idx <= 6) return WEEKDAY_LABELS[idx]
  if (bucketType === 'hour' && Number.isFinite(idx)) return `${value}h`
  return value
}

/** Study F's UNSTRATIFIED (all-years) buckets for one `bucket_type`
 * (`backend/probability/runner.py::_mine_study_f` +
 * `stats/aggregation.py`'s `(base_items, outcome_key, None, None)` group)
 * — excludes the per-year stratified cells (`filters.year` present), which
 * are a DIFFERENT, narrower aggregate. Sorted by bucket value (numeric
 * month/weekday/hour order, never alphabetic — "10" must sort after "9").
 *
 * JD FIX U8 — also filters by a single `outcomeKey` (and excludes
 * conditional/dynamic cells) so a future second seasonal outcome can't
 * silently mix two outcomes into the same bucket list / collide React
 * `key`s. `outcomeKey` is optional (backward-compatible) only so existing
 * single-outcome callers keep working without a required prop bump; every
 * NEW caller should pass it explicitly. */
export function buildSeasonalBuckets(
  cells: NormalizedCell[],
  bucketType: SeasonalBucketType,
  outcomeKey?: string | null,
): SeasonalBucket[] {
  const out: SeasonalBucket[] = []
  for (const c of cells || []) {
    if (isConditionalCellKey(c.cell_key)) continue
    const f = c.filters || {}
    if (f.bucket_type !== bucketType) continue
    if (f.year != null) continue
    if (outcomeKey != null && String(f.outcome_key ?? '') !== outcomeKey) continue
    const bucketValue = String(f.bucket_value ?? '')
    out.push({
      key: bucketValue,
      label: bucketLabel(bucketType, bucketValue),
      p_hat: c.p_hat,
      ci_low: c.ci_low,
      ci_high: c.ci_high,
      n: c.n,
      status: c.status,
    })
  }
  return out.sort((a, b) => Number(a.key) - Number(b.key))
}
