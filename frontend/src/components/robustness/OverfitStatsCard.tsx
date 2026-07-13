/**
 * OverfitStatsCard — renders `overfit_stats` (DSR / PBO / PSR + sharpe/skew/
 * kurtosis/n_trials) with a short plain-language interpretation per metric.
 * Null-safe: never renders the literal string "null"/"undefined".
 *
 * Granular-selection aware (this reform): when the run did NOT select `dsr`
 * and/or `pbo` (see `analysesRun` / `pbo_status: 'not_selected'`), the card
 * shows an explicit neutral "not selected" — distinct from "insufficient
 * data" (selected but degenerate) and never mistaken for a failure.
 */
import { formatNumber } from '../../utils/formatNumber'
import { DSR_MIN } from '../../utils/robustnessVerdict'
import {
  BORDER,
  TEXT_MUTED,
  TEXT_SECONDARY,
  TEXT_PRIMARY,
  NEUTRAL,
  MONO,
} from './robustnessTheme'

interface OverfitStats {
  n_trials?: number | null
  // G2 (HIGH, judgment-day): renamed from `sharpe` — this is a
  // PER-OBSERVATION Sharpe (no sqrt(365) annualization), the scale the DSR
  // formula requires internally. It is NOT comparable to an annualized
  // Sharpe shown elsewhere in the UI (a ~19.1x scale difference on the
  // same data) — labeled explicitly below to avoid confusion.
  sharpe_per_obs?: number | null
  // Legacy key (pre-G2, schema familia_a/7 robustness.json artifacts on disk):
  // carried the SAME per-observation Sharpe value under the old name `sharpe`.
  // Read as a fallback below so older artifacts don't render a blank Sharpe —
  // mirrors the legacy pbo_status handling in this file.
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
  // G1 (judgment-day, CRITICAL): 'computed_single_config_proxy' was itself
  // renamed to 'is_oos_degradation_proxy' (pbo.py no longer claims to be a
  // Bailey CSCV PBO probability). H4 (HIGH, fix R2, root fix): renamed
  // AGAIN to 'single_config_diagnostic' — no enumeration scheme rescues a
  // single-config PBO (proven empirically this session); it is a
  // HIGH-VARIANCE diagnostic only, never a gate. All THREE legacy strings
  // are kept in the union and rendered identically to the current one below.
  // 'not_selected' (this reform): PBO was not part of the requested analyses.
  pbo_status?:
    | 'computed'
    | 'computed_single_config_proxy'
    | 'is_oos_degradation_proxy'
    | 'single_config_diagnostic'
    | 'insufficient_data'
    | 'not_selected'
  pbo_n_splits?: number | null
}

interface OverfitStatsCardProps {
  overfitStats: OverfitStats
  /** Which analyses actually ran (from RobustnessReport.analyses_run). When
   * present, a metric whose analysis is absent renders "not selected". */
  analysesRun?: string[] | null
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
  notSelected: { color: NEUTRAL, fontWeight: 'bold' as const, fontStyle: 'italic' as const },
  interpretation: { color: TEXT_SECONDARY, fontSize: 10, marginTop: -2, marginBottom: 6 },
  thresholds: { color: TEXT_MUTED, fontSize: 9, marginTop: -2, marginBottom: 8 },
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
  if (dsr == null || Number.isNaN(dsr)) return 'no calculable (n_trades < 3 o n_trials < 2)'
  if (dsr > DSR_MIN) return 'probablemente real'
  return 'débil tras la deflación'
}

function pboInterpretation(pbo: number | null | undefined, pboStatus?: string): string {
  // H4 (HIGH, fix R2, root fix): this metric is a HIGH-VARIANCE diagnostic
  // on a SINGLE configuration, never a reliable overfit measure — no
  // enumeration scheme rescues it (proven empirically this session:
  // averaging over all anchor blocks re-pins it at 0.5, temporal
  // walk-forward has even higher variance std~0.34, the block-0 anchor used
  // here has std~0.16 and swings 0->1 depending on which block is
  // anchored). It is NOT part of the promotion verdict (DSR is the sole
  // gate, see robustnessVerdict.ts) — no threshold-based "systematic
  // degradation" claim is made here anymore.
  if (pboStatus === 'insufficient_data') return 'splits insuficientes'
  if (pbo == null || Number.isNaN(pbo)) return 'splits insuficientes'
  return 'diagnóstico de alta varianza — no apto para gating'
}

export default function OverfitStatsCard({ overfitStats, analysesRun }: OverfitStatsCardProps) {
  const {
    n_trials, skew, kurtosis,
    dsr, psr_benchmark, pbo, pbo_status, pbo_n_splits,
  } = overfitStats || {}
  // Round-2 re-judge fix: read the per-observation Sharpe from the new
  // `sharpe_per_obs` key, falling back to the legacy `sharpe` key so pre-G2
  // (schema familia_a/7) robustness.json artifacts still render the same
  // value instead of a blank — mirrors the legacy pbo_status handling below.
  const sharpe_per_obs = overfitStats?.sharpe_per_obs ?? overfitStats?.sharpe

  // A metric counts as "not selected" only when we have an explicit
  // analyses_run list that omits it (or the backend flagged pbo_status).
  const dsrSelected = analysesRun == null || analysesRun.includes('dsr')
  const pboSelected =
    pbo_status !== 'not_selected' && (analysesRun == null || analysesRun.includes('pbo'))

  const showPboValue =
    pboSelected && pbo_status !== 'insufficient_data' && pbo != null && !Number.isNaN(pbo)

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Estadísticos de sobreajuste</div>

      <div style={styles.row}>
        <span style={styles.label}>N trials</span>
        <span style={styles.value}>{n_trials == null ? '—' : formatNumber(n_trials, 0)}</span>
      </div>
      <div style={styles.row}>
        {/* G2 (HIGH, judgment-day): labeled explicitly as per-trade/
            unannualized — this is a DIFFERENT scale than any annualized
            Sharpe shown elsewhere (x sqrt(365) ~= 19.1x on the same data). */}
        <span style={styles.label}>Sharpe (por trade, sin anualizar)</span>
        <span style={styles.value}>{formatNumber(sharpe_per_obs)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>Asimetría</span>
        <span style={styles.value}>{formatNumber(skew)}</span>
      </div>
      <div style={styles.row}>
        <span style={styles.label}>Curtosis</span>
        <span style={styles.value}>{formatNumber(kurtosis)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>DSR</span>
        {dsrSelected ? (
          <span style={styles.value}>
            {dsr == null || Number.isNaN(dsr) ? 'no calculable' : formatNumber(dsr)}
          </span>
        ) : (
          <span style={styles.notSelected}>no seleccionado</span>
        )}
      </div>
      {dsrSelected ? (
        <>
          <div style={styles.interpretation}>{dsrInterpretation(dsr)}</div>
          <div style={styles.thresholds}>Robusto cuando DSR &gt; {formatNumber(DSR_MIN, 1)} (tras la deflación).</div>
        </>
      ) : (
        <div style={styles.interpretation}>DSR no formó parte de los análisis solicitados.</div>
      )}

      <div style={styles.row}>
        <span style={styles.label}>PSR benchmark</span>
        <span style={styles.value}>{formatNumber(psr_benchmark)}</span>
      </div>

      <div style={styles.row}>
        <span style={styles.label}>PBO</span>
        {!pboSelected ? (
          <span style={styles.notSelected}>no seleccionado</span>
        ) : (
          <span style={styles.value}>
            {pbo_status === 'insufficient_data'
              ? 'datos insuficientes'
              : showPboValue
                ? formatNumber(pbo)
                : 'datos insuficientes'}
          </span>
        )}
      </div>
      {!pboSelected ? (
        <div style={styles.interpretation}>PBO no formó parte de los análisis solicitados.</div>
      ) : (
        <>
          <div style={styles.interpretation}>{pboInterpretation(pbo, pbo_status)}</div>
          {/* H4 (HIGH, fix R2, root fix): NO threshold-based "systematic
              degradation" claim anymore — PBO is not part of the promotion
              verdict (DSR is the sole gate, robustnessVerdict.ts). This line
              points to Familia B rather than repeating the diagnostic
              disclaimer above verbatim. */}
          <div style={styles.thresholds}>
            Un PBO multi-config confiable requiere la matriz de trials del optimizador (Familia B).
          </div>
        </>
      )}
      {pboSelected &&
        (pbo_status === 'single_config_diagnostic' ||
          pbo_status === 'is_oos_degradation_proxy' ||
          pbo_status === 'computed_single_config_proxy' ||
          pbo_status === 'computed') && (
          // G11 (judgment-day round 1): this PBO is a single-config
          // auto-consistency proxy, NOT a full multi-config CSCV — must not
          // be mistaken for one.
          //
          // Round-3 fix (FIX B, judgment-day): legacy `robustness.json` files
          // (pre G11) can carry `pbo_status: 'computed'` — the same
          // single-config-proxy semantics under the old status name. Treat it
          // identically to `computed_single_config_proxy` so legacy artifacts
          // don't silently lose the disclaimer.
          //
          // H4 (HIGH, fix R2, root fix): the current status string is now
          // 'single_config_diagnostic' — all THREE older strings are legacy
          // aliases of the exact same semantics and render the same caveat.
          <div style={styles.interpretation}>proxy de configuración única, no un PBO multi-config completo</div>
        )}

      <div style={styles.row}>
        <span style={styles.label}>PBO n splits</span>
        <span style={styles.value}>{pbo_n_splits == null ? '—' : formatNumber(pbo_n_splits, 0)}</span>
      </div>
    </div>
  )
}
