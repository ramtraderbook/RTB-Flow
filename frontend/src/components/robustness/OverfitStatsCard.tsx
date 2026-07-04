/**
 * OverfitStatsCard — renders `overfit_stats` (DSR / PBO / PSR + sharpe/skew/
 * kurtosis/n_trials) with a short plain-language interpretation per metric.
 * Null-safe: never renders the literal string "null"/"undefined".
 */
import { formatNumber } from '../../utils/formatNumber'
import { DSR_MIN, PBO_MAX } from '../../utils/robustnessVerdict'

interface OverfitStats {
  n_trials?: number | null
  sharpe?: number | null
  skew?: number | null
  kurtosis?: number | null
  dsr?: number | null
  psr_benchmark?: number | null
  pbo?: number | null
  // Round-2 fix (FIX 5, judgment-day): keep 'computed' in the union even
  // though the backend no longer emits it — legacy robustness.json files
  // already on disk (pre G11) can still carry it, and narrowing this type
  // without a corresponding runtime fallback would silently mis-render
  // those older artifacts.
  pbo_status?: 'computed' | 'computed_single_config_proxy' | 'insufficient_data'
  pbo_n_splits?: number | null
}

interface OverfitStatsCardProps {
  overfitStats: OverfitStats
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
  row: {
    display: 'flex',
    justifyContent: 'space-between' as const,
    gap: 12,
    marginBottom: 6,
    fontSize: 11,
  },
  label: { color: '#6b7280' },
  value: { color: '#e5e7eb', fontWeight: 'bold' as const },
  interpretation: { color: '#9ca3af', fontSize: 10, marginTop: -2, marginBottom: 6 },
}

function dsrInterpretation(dsr?: number | null): string {
  // G8 (judgment-day round 1): the backend guard (stats/dsr.py) returns
  // dsr=None on n_trades<3 (closed trade count), not n_trials<3 (declared
  // trials/configs, a separate DSR-deflation input) — the old copy
  // conflated the two.
  //
  // Round-2 fix: dsr=None can ALSO now come from `report.py`'s n_trials<2
  // aggregation guard (n_trials here meaning declared trials/configs across
  // folds, a different guard than the per-fold n_trades<3 one above) — a
  // single-cause message ("n_trades < 3") would misattribute the OTHER
  // guard's cause. Use a cause-agnostic message covering both possible
  // triggers instead of guessing which one fired.
  if (dsr == null || Number.isNaN(dsr)) return 'not computable (n_trades < 3 or n_trials < 2)'
  if (dsr > DSR_MIN) return 'likely genuine'
  return 'weak after deflation'
}

function pboInterpretation(pbo: number | null | undefined, pboStatus?: string): string {
  if (pboStatus === 'insufficient_data') return 'not enough splits'
  if (pbo == null || Number.isNaN(pbo)) return 'not enough splits'
  if (pbo < PBO_MAX) return 'low overfit probability'
  return 'high overfit probability'
}

export default function OverfitStatsCard({ overfitStats }: OverfitStatsCardProps) {
  const {
    n_trials, sharpe, skew, kurtosis,
    dsr, psr_benchmark, pbo, pbo_status, pbo_n_splits,
  } = overfitStats || {}

  const showPboValue = pbo_status !== 'insufficient_data' && pbo != null && !Number.isNaN(pbo)

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Overfit Stats</div>

      <div style={styles.row}>
        <span style={styles.label}>N trials</span>
        <span style={styles.value}>{n_trials == null ? '—' : formatNumber(n_trials, 0)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>Sharpe</span>
        <span style={styles.value}>{formatNumber(sharpe)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>Skew</span>
        <span style={styles.value}>{formatNumber(skew)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>Kurtosis</span>
        <span style={styles.value}>{formatNumber(kurtosis)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>DSR</span>
        <span style={styles.value}>
          {dsr == null || Number.isNaN(dsr) ? 'not computable' : formatNumber(dsr)}
        </span>
      </div>
      <div style={styles.interpretation}>{dsrInterpretation(dsr)}</div>

      <div style={styles.row}>
        <span style={styles.label}>PSR benchmark</span>
        <span style={styles.value}>{formatNumber(psr_benchmark)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>PBO</span>
        <span style={styles.value}>
          {pbo_status === 'insufficient_data'
            ? 'insufficient data'
            : showPboValue
              ? formatNumber(pbo)
              : 'insufficient data'}
        </span>
      </div>
      <div style={styles.interpretation}>{pboInterpretation(pbo, pbo_status)}</div>
      {(pbo_status === 'computed_single_config_proxy' || pbo_status === 'computed') && (
        // G11 (judgment-day round 1): this PBO is a single-config
        // auto-consistency proxy, NOT a full multi-config CSCV — must not
        // be mistaken for one.
        //
        // Round-3 fix (FIX B, judgment-day): legacy `robustness.json` files
        // (pre G11) can carry `pbo_status: 'computed'` — the same
        // single-config-proxy semantics under the old status name. Treat it
        // identically to `computed_single_config_proxy` so legacy artifacts
        // don't silently lose the disclaimer.
        <div style={styles.interpretation}>single-config proxy, not a full multi-config PBO</div>
      )}

      <div style={styles.row}>
        <span style={styles.label}>PBO n splits</span>
        <span style={styles.value}>{pbo_n_splits == null ? '—' : formatNumber(pbo_n_splits, 0)}</span>
      </div>
    </div>
  )
}
