/**
 * SensitivityHeatmap — client-side 1D per-param stability grid derived from
 * a `WfoReport.folds[]`. For each param key, collects the CHOSEN value per
 * fold (`fold.params[key]`) across all folds and computes:
 *   - numeric params: coefficient of variation `CV = std/|mean|` — low CV
 *     (stable, green) vs high CV (unstable, red).
 *   - non-numeric params: categorical mode share (fraction of folds sharing
 *     the most common value) — high share (stable, green) vs low share
 *     (unstable, red).
 *
 * This is a param-STABILITY view (PLAN §7 intent), not a what-if
 * cross-product. If `candidate_params` is empty/absent across ALL folds,
 * the run did no param search — render an honest empty-state instead of a
 * blank/zero grid (a blank grid would falsely imply "perfectly stable").
 */
import { formatNumber } from '../../utils/formatNumber'

interface FoldLike {
  fold_id?: number
  params?: Record<string, unknown> | null
  candidate_params?: Array<Record<string, unknown>> | null
}

interface SensitivityHeatmapProps {
  folds?: FoldLike[] | null
}

const styles = {
  card: {
    border: '1px solid var(--color-border)',
    borderRadius: 8,
    padding: 12,
  },
  title: {
    color: 'var(--color-text-secondary)',
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  empty: { color: 'var(--color-text-muted)', fontSize: 11, padding: 8 },
  row: {
    display: 'flex',
    alignItems: 'center' as const,
    gap: 10,
    marginBottom: 6,
  },
  paramLabel: { color: 'var(--color-text-secondary)', fontSize: 11, minWidth: 140, fontFamily: 'monospace' },
  cell: (bg: string) => ({
    flex: 1,
    height: 20,
    borderRadius: 4,
    background: bg,
    display: 'flex',
    alignItems: 'center' as const,
    justifyContent: 'center' as const,
    fontSize: 10,
    fontWeight: 'bold' as const,
    color: '#0f172a',
  }),
  metricNote: { color: 'var(--color-text-muted)', fontSize: 9, minWidth: 90, textAlign: 'right' as const },
}

// Stability color scale — reuses the semantic green/amber/red palette (not
// VERDICT_COLORS directly since this is a continuous metric, not a
// discrete verdict enum), tuned for on-cell dark text legibility.
const STABLE_COLOR = '#16a34a'
const CAUTION_COLOR = '#fbbf24'
const UNSTABLE_COLOR = '#dc2626'
// A single observation cannot demonstrate stability — reuse the same
// neutral gray as VERDICT_COLORS.INCONCLUSIVE (never green) so a n=1 param
// is never misread as "proven stable".
const NEUTRAL_COLOR = '#4b5563'

const CV_STABLE_MAX = 0.15
const CV_CAUTION_MAX = 0.5

const MODE_SHARE_STABLE_MIN = 0.85
const MODE_SHARE_CAUTION_MIN = 0.6

function isNumericValue(v: unknown): v is number {
  return typeof v === 'number' && !Number.isNaN(v)
}

function computeNumericStability(values: number[]): { cv: number | null; color: string; label: string } {
  if (values.length === 0) return { cv: null, color: UNSTABLE_COLOR, label: '—' }
  const mean = values.reduce((a, b) => a + b, 0) / values.length
  if (values.length === 1) {
    return { cv: null, color: NEUTRAL_COLOR, label: 'n=1 (no concluyente)' }
  }
  const variance = values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length
  const std = Math.sqrt(variance)
  const cv = mean === 0 ? (std === 0 ? 0 : Infinity) : Math.abs(std / mean)
  let color = UNSTABLE_COLOR
  let label = 'inestable'
  if (cv <= CV_STABLE_MAX) {
    color = STABLE_COLOR
    label = 'estable'
  } else if (cv <= CV_CAUTION_MAX) {
    color = CAUTION_COLOR
    label = 'moderado'
  }
  const cvText = Number.isFinite(cv) ? formatNumber(cv, 2) : '∞'
  return { cv, color, label: `CV ${cvText} (${label})` }
}

function computeCategoricalStability(values: unknown[]): { share: number; color: string; label: string } {
  if (values.length === 0) return { share: 0, color: UNSTABLE_COLOR, label: '—' }
  if (values.length === 1) {
    return { share: 1, color: NEUTRAL_COLOR, label: 'n=1 (no concluyente)' }
  }
  const counts = new Map<string, number>()
  for (const v of values) {
    const key = String(v)
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  const maxCount = Math.max(...counts.values())
  const share = maxCount / values.length
  let color = UNSTABLE_COLOR
  let label = 'inestable'
  if (share >= MODE_SHARE_STABLE_MIN) {
    color = STABLE_COLOR
    label = 'estable'
  } else if (share >= MODE_SHARE_CAUTION_MIN) {
    color = CAUTION_COLOR
    label = 'moderado'
  }
  return { share, color, label: `cuota modal ${formatNumber(share * 100, 0)}% (${label})` }
}

export default function SensitivityHeatmap({ folds }: SensitivityHeatmapProps) {
  const foldList = Array.isArray(folds) ? folds : []

  const hasAnyCandidateParams = foldList.some(
    (f) => Array.isArray(f.candidate_params) && f.candidate_params.length > 0
  )

  if (!hasAnyCandidateParams) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Mapa de sensibilidad</div>
        <div style={styles.empty}>sin búsqueda de parámetros — parámetros fijos</div>
      </div>
    )
  }

  // Collect the CHOSEN value per fold for each param key that appears in
  // at least one fold's `params`.
  const paramKeys = new Set<string>()
  for (const f of foldList) {
    if (f.params && typeof f.params === 'object') {
      for (const k of Object.keys(f.params)) paramKeys.add(k)
    }
  }

  if (paramKeys.size === 0) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Mapa de sensibilidad</div>
        <div style={styles.empty}>no hay parámetros elegidos disponibles en los folds</div>
      </div>
    )
  }

  const rows = Array.from(paramKeys).sort().map((key) => {
    const rawValues = foldList
      .map((f) => (f.params ? f.params[key] : undefined))
      .filter((v) => v !== undefined && v !== null)

    const allNumeric = rawValues.length > 0 && rawValues.every(isNumericValue)

    if (allNumeric) {
      const stats = computeNumericStability(rawValues as number[])
      return { key, color: stats.color, label: stats.label }
    }
    const stats = computeCategoricalStability(rawValues)
    return { key, color: stats.color, label: stats.label }
  })

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Mapa de sensibilidad</div>
      {rows.map((row) => (
        <div key={row.key} style={styles.row}>
          <span style={styles.paramLabel}>{row.key}</span>
          <div style={styles.cell(row.color)}>{row.label}</div>
        </div>
      ))}
    </div>
  )
}
