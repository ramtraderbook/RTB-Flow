/**
 * BootstrapCard — renders `result.bootstrap` (pnl_ci_low/high, pnl_median,
 * maxdd_ci_low/high, sharpe_ci_low/high, n_resamples).
 *
 * FIX 3 (judgment-day): the launch form has a "Bootstrap CI" checkbox +
 * `n_resamples` input, and the backend computes/returns the block, but no
 * component ever rendered it — the user paid the compute cost and saw
 * nothing. Follows the same pattern as `OverfitStatsCard`/`MonteCarloFanChart`:
 * mono numbers, robustnessTheme palette, europe-formatted via `formatNumber`,
 * a short honest interpretation line, and a neutral (not red) "not selected"
 * state when `bootstrap` is null because the analysis wasn't requested.
 */
import { formatNumber } from '../../utils/formatNumber'
import {
  BORDER,
  TEXT_MUTED,
  TEXT_SECONDARY,
  TEXT_PRIMARY,
  NEUTRAL,
  MONO,
} from './robustnessTheme'

interface BootstrapBlock {
  n_resamples?: number | null
  pnl_ci_low?: number | null
  pnl_ci_high?: number | null
  pnl_median?: number | null
  maxdd_ci_low?: number | null
  maxdd_ci_high?: number | null
  sharpe_ci_low?: number | null
  sharpe_ci_high?: number | null
}

interface BootstrapCardProps {
  /** `result.bootstrap` — null/undefined when the analysis wasn't selected. */
  bootstrap?: BootstrapBlock | null
}

const styles = {
  card: {
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
  },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  row: {
    display: 'flex',
    justifyContent: 'space-between' as const,
    gap: 12,
    marginBottom: 6,
    fontSize: 11,
  },
  label: { color: TEXT_MUTED },
  value: { color: TEXT_PRIMARY, fontWeight: 'bold' as const, fontFamily: MONO },
  interpretation: { color: TEXT_SECONDARY, fontSize: 10, marginTop: -2, marginBottom: 6 },
  notSelected: {
    border: `1px dashed ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    color: NEUTRAL,
    fontSize: 11,
    fontStyle: 'italic' as const,
  },
}

function ciRange(low?: number | null, high?: number | null): string {
  if (low == null || high == null || Number.isNaN(low) || Number.isNaN(high)) return '—'
  return `${formatNumber(low)} … ${formatNumber(high)}`
}

function pnlInterpretation(low?: number | null): string {
  if (low == null || Number.isNaN(low)) return 'no calculable'
  return low > 0
    ? 'IC inferior de PnL > 0 — el edge sobrevive al remuestreo'
    : 'IC inferior de PnL <= 0 — el edge no sobrevive al remuestreo'
}

export default function BootstrapCard({ bootstrap }: BootstrapCardProps) {
  if (!bootstrap) {
    return (
      <div className="bg-panel" style={styles.notSelected}>
        Bootstrap CI — no seleccionado en esta ejecución.
      </div>
    )
  }

  const {
    n_resamples,
    pnl_ci_low,
    pnl_ci_high,
    pnl_median,
    maxdd_ci_low,
    maxdd_ci_high,
    sharpe_ci_low,
    sharpe_ci_high,
  } = bootstrap

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Bootstrap CI</div>

      <div style={styles.row}>
        <span style={styles.label}>N remuestreos</span>
        <span style={styles.value}>{n_resamples == null ? '—' : formatNumber(n_resamples, 0)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>PnL mediana</span>
        <span style={styles.value}>{formatNumber(pnl_median)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>PnL — IC (2,5–97,5%)</span>
        <span style={styles.value}>{ciRange(pnl_ci_low, pnl_ci_high)}</span>
      </div>
      <div style={styles.interpretation}>{pnlInterpretation(pnl_ci_low)}</div>

      <div style={styles.row}>
        <span style={styles.label}>Sharpe — IC (2,5–97,5%)</span>
        <span style={styles.value}>{ciRange(sharpe_ci_low, sharpe_ci_high)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>MaxDD — IC (2,5–97,5%)</span>
        <span style={styles.value}>{ciRange(maxdd_ci_low, maxdd_ci_high)}</span>
      </div>
    </div>
  )
}
