/**
 * MonteCarloFanChart — renders the `montecarlo` block of a RobustnessReport.
 *
 * HIERARCHY (this reform): the DECISION statistics — Max Drawdown p95/p99,
 * percentile rank, p-value — are the protagonists (prominent stat grid at the
 * top with interpretation), because the permutation test's real statistic is
 * Max Drawdown. The null-Sharpe band chart is DEMOTED to a small, secondary,
 * explicitly-decorative strip: Sharpe is order-invariant under trade-order
 * permutation, so that band is near-flat by construction and carries no
 * decision signal. The honesty disclaimer to that effect is always in the DOM.
 *
 * IMPORTANT (honesty constraint): `montecarlo` contains ONLY scalar fields
 * (no per-permutation arrays). Keep all copy scoped to the null-distribution
 * summary — never describe this as a chart of individual simulated
 * trajectories.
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
import {
  BORDER,
  TEXT_SECONDARY,
  TEXT_MUTED,
  TEXT_PRIMARY,
  POSITIVE,
  WARNING,
  MONO,
} from './robustnessTheme'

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
    height: 120,
    display: 'flex',
    alignItems: 'center' as const,
    justifyContent: 'center' as const,
    borderRadius: 6,
    fontFamily: MONO,
    fontSize: 12,
  },
  wrapper: { borderRadius: 6, padding: 10 },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  statGrid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(auto-fit, minmax(110px, 1fr))',
    gap: 8,
    marginBottom: 8,
  },
  statCell: {
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: '6px 8px',
  },
  statLabel: { color: TEXT_MUTED, fontSize: 9, letterSpacing: '0.03em' },
  statValue: { color: TEXT_PRIMARY, fontFamily: MONO, fontSize: 14, fontWeight: 'bold' as const },
  statHint: (color: string) => ({ color, fontSize: 9, marginTop: 2 }),
  chartLabel: { color: TEXT_MUTED, fontSize: 9, marginTop: 6, marginBottom: 2, textTransform: 'uppercase' as const, letterSpacing: '0.04em' },
  caption: { color: TEXT_MUTED, fontSize: 9, marginBottom: 4, fontStyle: 'italic' as const },
}

function CustomTooltip({ active, payload }: { active?: any; payload?: any }) {
  if (!active || !payload?.length) return null
  const p = payload[0].payload
  return (
    <div className="bg-panel-alt border border-border" style={{
      borderRadius: 4,
      padding: '6px 8px',
      color: TEXT_PRIMARY,
      fontFamily: MONO,
      fontSize: 11,
    }}>
      <div>banda inf: {formatNumber(p.low)}</div>
      <div>banda sup: {formatNumber(p.high)}</div>
    </div>
  )
}

// Threshold guides shown inline so a trader reads robust-vs-fragile without a stats book.
function percentileHint(rank?: number): { text: string; color: string } {
  if (rank == null || Number.isNaN(rank)) return { text: 'sin datos', color: TEXT_MUTED }
  if (rank >= 95) return { text: 'fuerte (≥95)', color: POSITIVE }
  if (rank >= 90) return { text: 'límite (90–95)', color: WARNING }
  return { text: 'débil (<90)', color: TEXT_MUTED }
}

function pValueHint(p?: number): { text: string; color: string } {
  if (p == null || Number.isNaN(p)) return { text: 'sin datos', color: TEXT_MUTED }
  if (p <= 0.05) return { text: 'significativo (≤0,05)', color: POSITIVE }
  return { text: 'no significativo (>0,05)', color: WARNING }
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
  const data = [
    { x: 0, low, high },
    { x: 1, low, high },
  ]

  const pctHint = percentileHint(percentile_rank)
  const pHint = pValueHint(p_value)

  return (
    <div className="bg-panel-alt border border-border" style={styles.wrapper}>
      <div style={styles.title}>Monte Carlo — Test de permutación</div>

      {/* Decision statistics — the protagonists. */}
      <div style={styles.statGrid}>
        <div style={styles.statCell}>
          <div style={styles.statLabel}>RANGO PERCENTIL</div>
          <div style={styles.statValue}>{formatNumber(percentile_rank)}</div>
          <div style={styles.statHint(pctHint.color)}>{pctHint.text}</div>
        </div>
        <div style={styles.statCell}>
          <div style={styles.statLabel}>VALOR P</div>
          <div style={styles.statValue}>{formatNumber(p_value, 4)}</div>
          <div style={styles.statHint(pHint.color)}>{pHint.text}</div>
        </div>
        <div style={styles.statCell}>
          <div style={styles.statLabel}>MAXDD P95</div>
          <div style={styles.statValue}>{formatNumber(maxdd_p95)}</div>
          <div style={styles.statHint(TEXT_MUTED)}>drawdown de cola (p95)</div>
        </div>
        <div style={styles.statCell}>
          <div style={styles.statLabel}>MAXDD P99</div>
          <div style={styles.statValue}>{formatNumber(maxdd_p99)}</div>
          <div style={styles.statHint(TEXT_MUTED)}>peor caso (p99)</div>
        </div>
      </div>

      <div style={styles.caption}>
        Resumen de la distribución nula — banda de Sharpe nula por permutación, no equity por trayectoria.
      </div>
      {/* G9 (judgment-day round 1): Sharpe is order-invariant under trade-order
          permutation, so the band below is near-flat/degenerate by construction
          — it is NOT the test statistic. The real statistic is Max Drawdown
          (percentile_rank / p_value above are computed on MaxDD). */}
      <div style={styles.caption}>
        Nota: la banda de Sharpe de abajo es invariante al orden (la permutación no la cambia); el
        estadístico real del test Monte Carlo es el Max Drawdown, ver MaxDD p95/p99 arriba.
      </div>

      <div style={styles.chartLabel}>Banda de Sharpe nula (decorativa)</div>
      <div style={{ height: 96 }}>
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={data} margin={{ top: 10, right: 10, bottom: 4, left: 0 }}>
            <CartesianGrid stroke="var(--color-border)" strokeDasharray="3 3" />
            <XAxis dataKey="x" tick={false} stroke={BORDER} />
            <YAxis
              tickFormatter={(v) => formatNumber(v)}
              tick={{ fill: TEXT_MUTED, fontSize: 10 }}
              stroke={BORDER}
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
    </div>
  )
}
