/**
 * ScenarioStressTable — renders a `ScenarioReport` (schema `scenarios/2`):
 * one row per `scenarios[]` (fee/slippage stress test) plus a header
 * advisory badge for `promotion_gate` (ROBUST/CAUTION/REJECT/INCONCLUSIVE).
 *
 * IMPORTANT: the badge is a READ-ONLY ADVISORY, mirroring the documented
 * `docs/STRATEGY_PROMOTION_WORKFLOW.md` Step 2c stance — it renders
 * `promotion_gate` verbatim (never recomputes the gate math) and NEVER
 * triggers a promotion action or blocks anything in this component. There
 * is no button, no disabled state, no side effect tied to the gate value.
 * Null-safe throughout: never renders the literal "null"/"undefined".
 */
import { formatNumber, formatPct, formatFractionPct } from '../../utils/formatNumber'
import { VERDICT_COLORS } from '../../utils/robustnessVerdict'
import { POSITIVE, NEGATIVE, TEXT_MUTED, ROW_ALT, MONO } from './robustnessTheme'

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

interface ScenarioResult {
  name: string
  fees_multiplier?: number | null
  slippage_multiplier?: number | null
  baseline_metrics?: SegmentMetrics | null
  stressed_metrics?: SegmentMetrics | null
  degradation_pct?: number | null
  retention_pct?: number | null
  sign_flipped?: boolean | null
  passed?: boolean | null
}

interface ScenarioReport {
  schema_version?: string
  generated_at?: string
  run?: Record<string, unknown>
  scenarios?: ScenarioResult[] | null
  passed_count?: number | null
  failed_count?: number | null
  promotion_gate?: 'ROBUST' | 'CAUTION' | 'REJECT' | 'INCONCLUSIVE' | string | null
  inconclusive?: boolean | null
  baseline_metrics?: SegmentMetrics | null
}

interface ScenarioStressTableProps {
  report?: ScenarioReport | null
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
    marginBottom: 4,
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
  interpretation: { color: '#6b7280', fontSize: 10, fontStyle: 'italic' as const, marginBottom: 8 },
  disclaimer: { color: '#6b7280', fontSize: 9, fontStyle: 'italic' as const, marginBottom: 8 },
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
  // Decision text uses the pure semantic colors (§2), not the lighter
  // #4ade80/#f87171 background variants.
  passText: { color: POSITIVE, fontWeight: 'bold' as const },
  failText: { color: NEGATIVE, fontWeight: 'bold' as const },
  legend: { color: TEXT_MUTED, fontSize: 9, marginTop: 8, lineHeight: 1.5 },
  empty: { color: '#6b7280', fontSize: 11, padding: 8 },
}

function gateBadgeColors(gate?: string | null) {
  if (!gate) return VERDICT_COLORS.INCONCLUSIVE
  return VERDICT_COLORS[gate as keyof typeof VERDICT_COLORS] || VERDICT_COLORS.INCONCLUSIVE
}

function interpretationFor(gate?: string | null): string {
  switch (gate) {
    case 'ROBUST':
      return 'Retention held up (>=80%) across all fee/slippage stress scenarios — advisory only, does not gate promotion.'
    case 'CAUTION':
      return 'Some scenarios show degraded retention — review before promoting, does not gate promotion.'
    case 'REJECT':
      return 'A sign flip or retention below 50% occurred in at least one scenario — advisory flag, does not gate promotion.'
    case 'INCONCLUSIVE':
      return 'Not enough data to judge (non-positive baseline PnL, zero trades, or no scenarios run).'
    default:
      return 'Unknown gate value.'
  }
}

export default function ScenarioStressTable({ report }: ScenarioStressTableProps) {
  if (!report) {
    return (
      <div className="bg-panel" style={styles.card}>
        <div style={styles.title}>Scenario Stress Test</div>
        <div style={styles.empty}>No scenario report available</div>
      </div>
    )
  }

  const { scenarios, passed_count, failed_count, promotion_gate } = report
  const colors = gateBadgeColors(promotion_gate)
  const scenarioList = Array.isArray(scenarios) ? scenarios : []

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Scenario Stress Test</div>

      <div style={styles.header}>
        <span style={styles.badge(colors.bg, colors.fg)}>{promotion_gate || 'INCONCLUSIVE'}</span>
        <span style={styles.summary}>
          <span style={styles.summaryLabel}>Passed: </span>
          <span style={styles.summaryValue}>{passed_count == null ? '—' : formatNumber(passed_count, 0)}</span>
        </span>
        <span style={styles.summary}>
          <span style={styles.summaryLabel}>Failed: </span>
          <span style={styles.summaryValue}>{failed_count == null ? '—' : formatNumber(failed_count, 0)}</span>
        </span>
      </div>

      <div style={styles.interpretation}>{interpretationFor(promotion_gate)}</div>
      <div style={styles.disclaimer}>
        Advisory only — this badge does not block or enable paper/testnet/real promotion.
      </div>

      {scenarioList.length === 0 ? (
        <div style={styles.empty}>No scenarios in this report</div>
      ) : (
        <div style={styles.tableWrap}>
          <table style={styles.table}>
            <thead>
              <tr>
                <th style={styles.th}>Scenario</th>
                <th style={styles.th}>Fees x</th>
                <th style={styles.th}>Slippage x</th>
                <th style={styles.th}>Retention%</th>
                <th style={styles.th}>Degradation%</th>
                <th style={styles.th}>Sign flip</th>
                <th style={styles.th}>Passed</th>
              </tr>
            </thead>
            <tbody>
              {scenarioList.map((s, i) => (
                <tr key={s.name} style={i % 2 === 1 ? styles.rowAlt : undefined}>
                  <td style={styles.td}>{s.name}</td>
                  <td style={styles.td}>{formatNumber(s.fees_multiplier, 1)}</td>
                  <td style={styles.td}>{formatNumber(s.slippage_multiplier, 1)}</td>
                  <td style={styles.td}>{formatFractionPct(s.retention_pct)}</td>
                  <td style={styles.td}>{formatFractionPct(s.degradation_pct)}</td>
                  <td style={styles.td}>{s.sign_flipped ? 'yes' : s.sign_flipped == null ? '—' : 'no'}</td>
                  <td style={styles.td}>
                    {s.passed == null ? (
                      '—'
                    ) : s.passed ? (
                      <span style={styles.passText}>PASS</span>
                    ) : (
                      <span style={styles.failText}>FAIL</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {scenarioList.length > 0 && (
        <div style={styles.legend}>
          <div>
            <strong>Retention%</strong>: stressed PnL as a fraction of baseline PnL. ≥ 80% = robust to the
            fee/slippage shock; 50–80% = fragile; &lt; 50% or a sign flip = fails the scenario.
          </div>
          <div>
            <strong>Degradation%</strong>: the complement (how much PnL the stress erased). A sign flip
            (profit → loss) is the hardest fail — the edge did not survive realistic costs.
          </div>
        </div>
      )}
    </div>
  )
}
