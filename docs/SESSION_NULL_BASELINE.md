# Session null baseline (study I)

Study I asks whether the study H frequencies say more than chance. For every H sample it also computes what a "level-blind walker" would have done: a price path built from real BTC 5-minute bars that knows nothing about the prior-day Value Area. If the real share and the walker's share match, the levels add nothing beyond volatility; if they differ consistently, the levels carry information.

Study I is opt-in and offline. Build it with `--study I` using `scripts/build_probability_book.py` (default variant `M4`, chosen by the placebo control; see the [report](SESSION_NULL_BASELINE_REPORT.md)); the daily refresh excludes it from its default and `all` selections (use `--studies I` explicitly). Frequencies are historical descriptions, not trading recommendations.

## Method

- **Samples and outcomes.** Exactly those of study H: the same days, states, six-hour blocks and the seven outcomes, evaluated by the same rules (5-minute closes for locations, bar range for the VPOC touch, later bars only).
- **The walker.** From the sample bar's close, the rest of the UTC day is simulated by drawing whole 5-minute bars (close, high and low relative to the bar open) from the same 5-minute slot of the complete days in the 60 calendar days before the sample day. At least 40 such days are required; otherwise the sample is counted as `null_unavailable` and left out of both sides. Nothing from the sample day after the sample, nor from later days, is used.
- **Variants.** `M1` draws every later bar from an independently chosen pool day. `M3` follows the whole remainder of one pool day from the same slot, mirrored (up and down swapped) for half of the draws; it keeps the short-term memory and shape of real days and removes inherited drift. `M2` and `M4` are `M1` and `M3` multiplied by the ratio between the realized volatility of the 144 five-minute returns ending at the sample bar and the median of the same measure, at the same slot, across the pool days.
- **Placebo finding.** On the full 2020–2026 history with placebo seed 1, `M1` and `M2` failed calibration: they overstate how far price travels (touching the VPOC about 8 points too often) and inherit the trailing trend. `M3` and `M4` were added for that reason.
- **Paths.** `--null-k` paths per sample (default 200), with a seed derived from the build seed, day, block, state and variant, so builds are reproducible.
- **Placebo.** `--null-placebo-seed` shifts the three levels together by a seeded amount between 0.5 and 2 Value Area widths, up or down, on both the observed and the walker side. Against fake levels a well-calibrated walker should match reality; the placebo run is used to choose the variant before reading real results.

## Statistics per cell

For each state, block and outcome with at least `min_n` usable samples:

| Field | Meaning |
|---|---|
| `n`, `n_success`, `p_hat` | Observed days and share, as in H (restricted to samples with a walker result) |
| `expected`, `p_null` | Sum and mean of the walker's per-day shares on the same days |
| `edge` | `p_hat − p_null` |
| `variance` | `Σ p(1 − p) × (1 + 1/K)`, with `p` clipped to `[0.5/K, 1 − 0.5/K]` |
| `z` | `(n_success − expected) / √variance` |
| `q` | Benjamini–Hochberg adjusted two-sided p-value across every tested cell of the book |
| `verdict` | `above_chance` / `below_chance` when `q ≤ 0.05`, else `like_chance` |
| `years_same_sign`, `years_opposite_sign` | Years whose own edge has the same / opposite sign as the overall edge |

Cells below `min_n` are `INSUFFICIENT_DATA` with every statistic `null`. The `session_null` book field also records provenance (variant, K, seed, pool rules, placebo seed), the placebo calibration of the variant (`placebo_reference`: report, placebo seeds, share of |z| > 1.96 and the 95th-percentile |z|; `null` for variants without one) and the `book_id` that study H produces for the same range and settings.

## Limits

- The walker keeps intraday seasonality and fat tails, but not autocorrelation between consecutive bars or any reaction to round numbers or other levels.
- `M2` adapts to the recent volatility only through one scale factor.
- A `like_chance` verdict means no difference was detected with this sample, not proof that none exists.
