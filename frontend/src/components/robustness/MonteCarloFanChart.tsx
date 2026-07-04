/**
 * MonteCarloFanChart — renders the `montecarlo` block of a RobustnessReport
 * as a null-distribution SUMMARY: a ~68% null-distribution band
 * (null_sharpe_mean ± 1·std — NOT a confidence interval) plus the observed
 * Sharpe as a reference marker.
 *
 * IMPORTANT (honesty constraint): `montecarlo` contains ONLY scalar fields
 * (no per-permutation arrays of simulated outcomes). Keep all copy in this
 * file scoped to the null-distribution summary — never describe this as a
 * chart of individual simulated trajectories.
 */
import {
  ComposedChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
} from 'recharts'
import { formatNumber } from '../../utils/formatNumber'

interface MonteCarloBlock {
  n_permutations?: number
  method?: string
  null_sharpe_mean?: number
  null_sharpe_std?: number
  observed_sharpe?: number
  percentile_rank?: number
  p_value?: number
  maxdd_p95?: number
  maxdd_p99?: number
}

interface MonteCarloFanChartProps {
  montecarlo?: MonteCarloBlock | null
}

const styles = {
  empty: {
    height: 200,
    display: 'flex',
    alignItems: 'center' as const,
    justifyContent: 'center' as const,
    borderRadius: 6,
    fontFamily: 'monospace',
    fontSize: 12,
  },
  wrapper: { borderRadius: 6, padding: 8 },
  caption: { color: '#9ca3af', fontSize: 10, marginBottom: 6 },
  footer: {
    display: 'flex',
    gap: 14,
    marginTop: 6,
    color: '#9ca3af',
    fontSize: 10,
    flexWrap: 'wrap' as const,
  },
  footerLabel: { color: '#6b7280' },
}

function CustomTooltip({ active, payload }: { active?: any; payload?: any }) {
  if (!active || !payload?.length) return null
  const p = payload[0].payload
  return (
    <div className="bg-panel-alt border border-border" style={{
      borderRadius: 4,
      padding: '6px 8px',
      color: '#e5e7eb',
      fontFamily: 'monospace',
      fontSize: 11,
    }}>
      <div>band low: {formatNumber(p.low)}</div>
      <div>band high: {formatNumber(p.high)}</div>
    </div>
  )
}

export default function MonteCarloFanChart({ montecarlo }: MonteCarloFanChartProps) {
  if (!montecarlo) {
    return (
      <div className="bg-panel-alt border border-border text-fg-muted" style={styles.empty}>
        Sin resultado Monte Carlo disponible
      </div>
    )
  }

  const {
    null_sharpe_mean = 0,
    null_sharpe_std = 0,
    observed_sharpe,
    percentile_rank,
    p_value,
    maxdd_p95,
    maxdd_p99,
  } = montecarlo

  const low = null_sharpe_mean - null_sharpe_std
  const high = null_sharpe_mean + null_sharpe_std

  // Two-point band so Recharts can draw the CI area as a flat Area chart.
  const data = [
    { x: 0, low, high },
    { x: 1, low, high },
  ]

  return (
    <div className="bg-panel-alt border border-border" style={styles.wrapper}>
      <div style={styles.caption}>
        Null-distribution summary — permutation null Sharpe band, not per-path equity
      </div>
      <div style={styles.caption}>
        {/* G9 (judgment-day round 1): Sharpe is order-invariant under
            trade-order permutation, so the band drawn above is near-flat/
            degenerate by construction — it is NOT the Monte Carlo test
            statistic. The actual test statistic is Max Drawdown
            (percentile_rank / p_value above are computed on MaxDD); see the
            MaxDD p95/p99 figures below for the real headline numbers. */}
        Note: the Sharpe band above is order-invariant (permutation cannot change
        it) — the real Monte Carlo test statistic is Max Drawdown, see MaxDD p95/p99 below.
      </div>
      <div style={{ height: 180 }}>
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={data} margin={{ top: 12, right: 10, bottom: 6, left: 0 }}>
            <CartesianGrid stroke="var(--color-border)" strokeDasharray="3 3" />
            <XAxis dataKey="x" tick={false} stroke="#334155" />
            <YAxis
              tickFormatter={(v) => formatNumber(v)}
              tick={{ fill: '#64748b', fontSize: 10 }}
              stroke="#334155"
              width={56}
            />
            <Tooltip content={<CustomTooltip />} />
            <Area
              type="monotone"
              dataKey="high"
              stroke="none"
              fill="#818cf8"
              fillOpacity={0.2}
              isAnimationActive={false}
            />
            {/* Mask area: hides the portion of the "high" band below "low" so
                only the [low, high] band renders. Uses the panel-alt token
                (this chart's own wrapper background) instead of a hardcoded
                hex so it stays consistent with the dark-trading theme. */}
            <Area
              type="monotone"
              dataKey="low"
              stroke="none"
              fill="var(--color-panel-alt)"
              fillOpacity={1}
              isAnimationActive={false}
            />
            {observed_sharpe != null && (
              <ReferenceLine
                y={observed_sharpe}
                ifOverflow="extendDomain"
                stroke="#22d3ee"
                strokeDasharray="4 4"
                label={{ value: 'OBSERVED', fill: '#22d3ee', fontSize: 10, position: 'right' }}
              />
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div style={styles.footer}>
        <span><span style={styles.footerLabel}>Percentile rank:</span> {formatNumber(percentile_rank)}</span>
        <span><span style={styles.footerLabel}>p-value:</span> {formatNumber(p_value, 4)}</span>
        <span><span style={styles.footerLabel}>MaxDD p95:</span> {formatNumber(maxdd_p95)}</span>
        <span><span style={styles.footerLabel}>MaxDD p99:</span> {formatNumber(maxdd_p99)}</span>
      </div>
    </div>
  )
}
