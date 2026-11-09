# Session null baseline — first report (2020-01-01 → 2026-11-07)

**Question.** Do the study H frequencies say more than a level-blind walker built from real BTC days?

**Short answer.** Mostly no. One clear exception: the day **closes inside the prior-day Value Area more often than chance**, and correspondingly less often outside it. Touching the VPOC and breaking VAH or VAL happen about as often as volatility alone explains.

Study I method and fields: [SESSION_NULL_BASELINE.md](SESSION_NULL_BASELINE.md). Frequencies are historical descriptions, not trading recommendations.

## Inputs

- 1-minute klines 2020-01-01 → 2026-11-07, `--source klines`, `min_n` 50, K 200, seed 1: 2,503 days requested, 2,449 complete, 54 missing context.
- Real levels, variant M4: 17,618 samples, 270 without a walker result (first ~40 days of 2020 and gaps), 448 tested cells.
- Book `I__2020-01-01_2026-11-07__0e8da476__ae92abf2`; H reference `H__2020-01-01_2026-11-07__431a399c__d2b520cc`. The H identity differs from the live book only through versioning (code hash and `min_n` in the identity); the statistics are pinned by tests.

## Choosing the walker (placebo)

With levels shifted to fake positions, a well-calibrated walker should match reality.

| Variant | Walker | Cells with \|z\| > 1.96 | Mean edge |
|---|---|---|---|
| M1 | each bar from a different day | 38.4 % | −2.72 pp |
| M2 | M1, volatility-scaled | 36.2 % | −2.87 pp |
| M3 | one real day's remainder, mirrored half the time | 14.5 % | −0.45 pp |
| M4 | M3, volatility-scaled | 12.1 % (seed 1), 14.5 % (seed 2) | −0.42 / +0.25 pp |

No variant reached the planned 8 %. The walker forgets how the day reached its state, while real prices keep some memory of their own path; that path memory exists with or without levels. The study therefore compares real levels with the placebo (decision recorded before real levels were read). The planned "mean |edge| < 1.5 pp" criterion was unattainable: sampling noise alone gives about 2.4 pp on these cells.

## Results with the real levels (M4)

Pre-registered global rule: share of cells with |z| > 1.96 — ≥ 25 % clear, 15–25 % weak or unclear, ≤ 15 % no evidence.

- **Real levels: 16.1 %** versus 12.1 % and 14.5 % with fake levels → **weak or unclear** overall.

By outcome (not pre-registered, shown for explanation):

| Outcome | Real: mean edge / share \|z\| > 1.96 | Placebo seed 1 | Placebo seed 2 |
|---|---|---|---|
| close_inside | **+2.9 pp / 41 %** | −2.7 pp / 22 % | −1.7 pp / 28 % |
| close_below | −2.6 pp / 16 % | +2.0 pp / 16 % | +0.4 pp / 13 % |
| close_above | −0.3 pp / 12 % | +0.6 pp / 5 % | +1.3 pp / 10 % |
| reach_vpoc | +0.1 pp / 12 % | −1.9 pp / 3 % | +0.8 pp / 11 % |
| reach_above | +0.2 pp / 6 % | −0.1 pp / 9 % | +1.3 pp / 15 % |
| reach_below | −0.7 pp / 16 % | −0.4 pp / 12 % | +0.5 pp / 8 % |
| reach_inside | +0.3 pp / 9 % | −0.5 pp / 17 % | −0.8 pp / 16 % |

With fake levels the walker over-predicts closing "inside"; with the real levels reality closes inside **more** than the walker. The difference between the two, about 5 points on average, is the measurable pull of the prior-day Value Area on the close.

### Cells that pass the per-cell rule

Rule: |z| above 2.682 (95th percentile of |z| over both placebo books) and a Benjamini–Hochberg verdict other than `like_chance`. 13 of 448 cells:

| State (opening\|now\|visited) | Block | Outcome | n | Real | Walker | Edge | Years with same sign |
|---|---|---|---|---|---|---|---|
| above\|above\|above+inside | 0 | close_inside | 278 | 40.3 % | 28.9 % | +11.4 | 7 of 7 |
| inside\|below\|inside+below | 3 | close_inside | 372 | 26.1 % | 18.3 % | +7.8 | 7 of 7 |
| inside\|below\|inside+below | 2 | close_inside | 451 | 33.3 % | 25.1 % | +8.1 | 7 of 7 |
| above\|inside\|above+inside+below | 1 | reach_inside | 51 | 92.2 % | 98.7 % | −6.5 | 4 of 7 |
| inside\|inside\|inside | 1 | close_inside | 523 | 56.2 % | 48.2 % | +8.0 | 6 of 7 |
| inside\|below\|above+inside+below | 3 | reach_below | 253 | 95.3 % | 98.2 % | −3.0 | 5 of 7 |
| inside\|inside\|inside | 0 | close_inside | 1,417 | 39.3 % | 35.0 % | +4.4 | 6 of 7 |
| above\|inside\|above+inside | 0 | close_inside | 321 | 39.9 % | 30.9 % | +8.9 | 6 of 7 |
| inside\|inside\|inside | 1 | close_below | 523 | 18.7 % | 25.1 % | −6.3 | 5 of 7 |
| inside\|below\|inside+below | 3 | close_below | 372 | 72.0 % | 78.7 % | −6.7 | 6 of 7 |
| inside\|above\|above+inside | 2 | reach_above | 503 | 97.0 % | 98.8 % | −1.7 | 6 of 7 |
| inside\|inside\|inside+below | 3 | close_inside | 273 | 69.6 % | 60.2 % | +9.4 | 7 of 7 |
| below\|below\|below | 0 | close_below | 339 | 53.4 % | 62.0 % | −8.6 | 6 of 7 |

Seven of the thirteen are "closes inside" with a positive edge, consistent in six or seven of seven years. The remaining six mostly mirror the same pull (fewer closes below) or are tiny differences close to certainty (97–99 %).

## Plain-language summary

- The Value Area of the previous day **does** pull the close: when BTC is inside it, or has been inside, the day ends inside more often than a random walk with BTC's real moves would predict — by roughly 4 to 11 points depending on the situation.
- The VPOC touch and the VAH/VAL breaks **do not** show an advantage over volatility: those percentages are about what any price would do given its distance and the time left.
- Overall the evidence is moderate, not dramatic: 16 % of the comparisons differ, against 12–15 % with fake levels.

## Limits

- The walker forgets the path of the day; part of any difference may be path memory rather than the levels, which is why results are read against the placebo.
- One walker family, one seed for real levels, one data source (klines approximation of the profile).
- The by-outcome table was not part of the pre-registered rules; it explains the result but should be confirmed (e.g. a later out-of-sample year).
