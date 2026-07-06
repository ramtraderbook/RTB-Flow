# Proposal: CVD Percentile Normalization

## Intent

Add `cvd_percentile_{tf}` — a rank-based normalization of the raw cumulative CVD.
This is the shared z-score/percentile backlog item surfaced by the Delta/CVD and
Absorption forensic audits: absorption and imbalance already percentile their
metrics, and per-bar delta has normalized variants (ratio/strength), but the raw
CVD cumulative level had no normalization. A threshold on `cvd_5m` compares
against absolute BTC values that drift with volatility/session, so it is not
regime-invariant (the OSS BackQuant pattern).

## Decision: percentile-rank, not z-score

The codebase convention (AbsorptionDetector, ImbalanceCalculator) is **rank-based
percentile**, chosen deliberately over z-score for robustness to outliers and
independence from a normality assumption. `cvd_percentile` follows that
convention for consistency — not the z-score BackQuant used.

## Scope

### In Scope
- `CVDCalculator.get_cvd_percentile(tf)` + `cvd_percentile_{tf}` key in
  `get_all_indicators`, applied identically in both engines (byte-parity).
- Publish it from the canonical Nautilus `CVDActor` (new `CVDSnapshot` field +
  `RegistryAdapter.set_snapshot` flat key).
- Semantic-catalog entries for all 5 TFs so the LLM Generator can use it.
- Tests: rank correctness, tie handling, `<5 prior` guard, no-look-ahead
  (current bar excluded from its own population), Legacy↔Nautilus parity.

### Out of Scope
- z-score variant; normalizing other raw metrics (delta_accum) — backlog.

## Design

- Ranks the last **closed** bar's CVD against the **prior** closed bars in the
  deque window (`CVD_HISTORY_BARS` = 96/64/24/42/30 per TF). Window = the deque
  maxlen (no hardcoded 20 — avoids the absorption `LOOKBACK` naming footgun).
- Prior-bars-only → no look-ahead. `None` until ≥5 prior bars (unstable rank),
  matching the absorption/imbalance guard.
- 100 = current CVD is the highest in the recent window (buying-accumulation
  extreme); 0 = lowest (selling extreme). Rank-based → regime-invariant.
- Reset behavior: after a daily/weekly/quarterly CVD reset the running CVD drops,
  so early post-reset bars naturally rank low — honest, matches the raw CVD reality.

## Success Criteria
- `cvd_percentile_{tf}` published in canonical Nautilus, byte-identical to Legacy.
- Rank excludes the current bar (no look-ahead); `None` under 5 prior bars.
- Existing CVD parity + no-wall-clock + catalog-consistency tests still pass.
