/**
 * WfoFoldsTable — renders a `WfoReport` (schema `familia_b_wfo/4`): one row
 * per fold (IS/OOS windows + key metrics + decay + per-fold DSR) plus a
 * report-level header (verdict badge, median_decay_pct, oos_profitable_count).
 *
 * The UI RENDERS `verdict` verbatim via `VERDICT_COLORS` — it NEVER
 * recomputes the PASS/WARNING/FAIL math (that lives in wfo/report.py).
 * Null-safe throughout: never renders the literal "null"/"undefined".
 */
import { formatNumber, formatPct, formatFractionPct } from '../../utils/formatNumber'
import { VERDICT_COLORS, DSR_MIN } from '../../utils/robustnessVerdict'
import { WARNING, TEXT_MUTED, ROW_ALT, MONO } from './robustnessTheme'

interface SegmentMetrics {
  total_pnl_pct?: number | null
  total_pnl?: number | null
  total_trades?: number | null
  win_rate?: number | null
  sharpe_ratio?: number | null
  execution_mode?: string | null
  validation_status?: string | null
  source_dir?: string | null
  profit_factor?: number | null
  calmar_ratio?: number | null
  max_drawdown_pct?: number | null
  exit_model?: string | null
}

interface OverfitStats {
  dsr?: number | null
  [key: string]: unknown
}

interface FoldResult {
  fold_id: number
  is_metrics?: SegmentMetrics | null
  oos_metrics?: SegmentMetrics | null
  decay_pct?: number | null
  is_window?: [string, string] | null
  oos_window?: [string, string] | null
  gap_days?: number | null
  params?: Record<string, unknown> | null
  candidate_params?: Array<Record<string, unknown>> | null
  n_completed_trials?: number | null
  overfit_stats?: OverfitStats | null
  seed?: number | null
  decay_scoreable?: boolean | null
}

interface WfoReport {
  schema_version?: string
  generated_at?: string
  run?: Record<string, unknown>
  decay_metric?: string
  fitness_metric?: string
  folds?: FoldResult[] | null
  oos_profitable_count?: number | null
  median_decay_pct?: number | null
  verdict?: 'PASS' | 'WARNING' | 'FAIL' | string | null
  dsr?: number | null
  dsr_incomplete?: boolean | null
  decay_incomplete?: boolean | null
}

interface WfoFoldsTableProps {
  report?: WfoReport | null
}

const styles = {
  card: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: 12,
  },
  title: {
    color: '#9ca3af',
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  header: {
    display: 'flex',
    alignItems: 'center' as const,
    gap: 12,
    flexWrap: 'wrap' as const,
    marginBottom: 10,
  },
  badge: (bg: string, fg: string) => ({
    display: 'inline-block',
    padding: '4px 12px',
    borderRadius: 4,
    fontSize: 12,
    fontWeight: 'bold' as const,
    letterSpacing: '0.06em',
    color: fg,
    background: bg,
    width: 'fit-content',
  }),
  summary: { color: '#9ca3af', fontSize: 11 },
  summaryLabel: { color: '#6b7280' },
  summaryValue: { color: '#e5e7eb', fontWeight: 'bold' as const },
  incompleteNote: { color: WARNING, fontSize: 10, marginBottom: 8 },
  tableWrap: { overflowX: 'auto' as const },
  table: { width: '100%', borderCollapse: 'collapse' as const, fontSize: 10 },
  th: {
    textAlign: 'left' as const,
    color: '#6b7280',
    fontWeight: 'bold' as const,
    padding: '4px 6px',
    borderBottom: '1px solid #1f2937',
    whiteSpace: 'nowrap' as const,
  },
  td: {
    color: '#e5e7eb',
    padding: '4px 6px',
    borderBottom: '1px solid #1f2937',
    whiteSpace: 'nowrap' as const,
    fontFamily: MONO,
  },
  rowAlt: { background: ROW_ALT },
  legend: { color: TEXT_MUTED, fontSize: 9, marginTop: 8, lineHeight: 1.5 },
  empty: { color: '#6b7280', fontSize: 11, padding: 8 },
}

function formatWindow(window?: [string, string] | null): string {
  if (!window || !Array.isArray(window) || window.length !== 2) return '—'
  const [start, end] = window
  return `${start || '—'} → ${end || '—'}`
}

function verdictBadgeColors(verdict?: string | null) {
  if (!verdict) return VERDICT_COLORS.INCONCLUSIVE
  return VERDICT_COLORS[verdict as keyof typeof VERDICT_COLORS] || VERDICT_COLORS.INCONCLUSIVE
}

export default function WfoFoldsTable({ report }: WfoFoldsTableProps) {
  if (!report) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>WFO Folds</div>
        <div style={styles.empty}>No WFO report available</div>
      </div>
    )
  }

  const {
    folds,
    verdict,
    median_decay_pct,
    oos_profitable_count,
    dsr,
    dsr_incomplete,
    decay_incomplete,
  } = report

  const colors = verdictBadgeColors(verdict)
  const foldList = Array.isArray(folds) ? folds : []

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>WFO Folds</div>

      <div style={styles.header}>
        <span style={styles.badge(colors.bg, colors.fg)}>{verdict || 'INCONCLUSIVE'}</span>
        <span style={styles.summary}>
          <span style={styles.summaryLabel}>Median decay: </span>
          <span style={styles.summaryValue}>{formatFractionPct(median_decay_pct)}</span>
        </span>
        <span style={styles.summary}>
          <span style={styles.summaryLabel}>OOS profitable: </span>
          <span style={styles.summaryValue}>
            {oos_profitable_count == null ? '—' : formatNumber(oos_profitable_count, 0)}
          </span>
        </span>
        <span style={styles.summary}>
          <span style={styles.summaryLabel}>DSR: </span>
          <span style={styles.summaryValue}>{dsr == null || Number.isNaN(dsr) ? '—' : formatNumber(dsr)}</span>
        </span>
      </div>

      {(dsr_incomplete || decay_incomplete) && (
        <div style={styles.incompleteNote}>
          {dsr_incomplete && decay_incomplete
            ? 'DSR and decay are incomplete — verdict may be downgraded'
            : dsr_incomplete
              ? 'DSR is incomplete — verdict may be downgraded'
              : 'Decay is incomplete — verdict may be downgraded'}
        </div>
      )}

      {foldList.length === 0 ? (
        <div style={styles.empty}>No folds in this report</div>
      ) : (
        <div style={styles.tableWrap}>
          <table style={styles.table}>
            <thead>
              <tr>
                <th style={styles.th}>Fold</th>
                <th style={styles.th}>IS window</th>
                <th style={styles.th}>OOS window</th>
                <th style={styles.th}>IS PnL%</th>
                <th style={styles.th}>OOS PnL%</th>
                <th style={styles.th}>IS Sharpe</th>
                <th style={styles.th}>OOS Sharpe</th>
                <th style={styles.th}>IS WR</th>
                <th style={styles.th}>OOS WR</th>
                <th style={styles.th}>IS MaxDD%</th>
                <th style={styles.th}>OOS MaxDD%</th>
                <th style={styles.th}>Decay%</th>
                <th style={styles.th}>Fold DSR</th>
              </tr>
            </thead>
            <tbody>
              {foldList.map((fold, i) => {
                const isM = fold.is_metrics || {}
                const oosM = fold.oos_metrics || {}
                const foldDsr = fold.overfit_stats?.dsr
                return (
                  <tr key={fold.fold_id} style={i % 2 === 1 ? styles.rowAlt : undefined}>
                    <td style={styles.td}>{fold.fold_id}</td>
                    <td style={styles.td}>{formatWindow(fold.is_window)}</td>
                    <td style={styles.td}>{formatWindow(fold.oos_window)}</td>
                    <td style={styles.td}>{formatPct(isM.total_pnl_pct)}</td>
                    <td style={styles.td}>{formatPct(oosM.total_pnl_pct)}</td>
                    <td style={styles.td}>{formatNumber(isM.sharpe_ratio)}</td>
                    <td style={styles.td}>{formatNumber(oosM.sharpe_ratio)}</td>
                    <td style={styles.td}>{formatPct(isM.win_rate)}</td>
                    <td style={styles.td}>{formatPct(oosM.win_rate)}</td>
                    <td style={styles.td}>{formatPct(isM.max_drawdown_pct)}</td>
                    <td style={styles.td}>{formatPct(oosM.max_drawdown_pct)}</td>
                    <td style={styles.td}>{formatFractionPct(fold.decay_pct)}</td>
                    <td style={styles.td}>
                      {foldDsr == null || Number.isNaN(foldDsr) ? '—' : formatNumber(foldDsr)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      {foldList.length > 0 && (
        <div style={styles.legend}>
          <div>
            <strong>Decay%</strong>: OOS-vs-IS performance drop (fraction). Near 0% = the edge holds
            out-of-sample; ≤ -50% = the edge mostly evaporates OOS (fragile / likely overfit).
          </div>
          <div>
            <strong>Fold DSR</strong>: per-fold Deflated Sharpe. Robust when &gt; {formatNumber(DSR_MIN, 1)};
            a dash means &lt; 3 closed trades in that fold (not computable), not a failure.
          </div>
        </div>
      )}
    </div>
  )
}
