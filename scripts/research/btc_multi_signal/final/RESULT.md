## V13 final sweep (PROTOCOL_V13_FINAL.md, sealed 2026-12-26T01:24:41Z, sha256 f0860295253b2da2bc39659be365449953d6c0c2e622ebc462b7b707020e60e6; copy in reference/ byte-identical)
**Reproduction (tol 0.01).** A base 22.7237% / 1.5158 (dd 16.105%, 215 stag d, 171 trades); S base 20.683% / 1.2651 / dd 11.323% (120 d, 192); v1 2024-26 19.3206% / 1.3163 / dd 26.2906%, stagnation 564 d, 221 trades; retrained 2024-01 base_dom vs pred_v3 max abs diff 2.8e-17.
**Data/causality.** Garbage-future test bit-identical before cutoff (max abs diff 0.0) for A–F and H on both series; brute-force random-row checks pass for A–F on both; spot outages: 15 intervals >1 h listed (footprint and klines), 4 short gaps 2–60 min, 240 pre-listing minutes; missing footprint hours stay missing (NaN).
**Decisions.** `scripts/research/btc_multi_signal/final/DECISIONS.md` written before any return number, plus declared correction 2026-12-26T03:40Z: my first distance divisor `d` was dimensionless (`vol*sqrt24`), saturating A/B distances at ±8 and making B_count5d identically 0 (its Z all NaN); fixed alone to the frozen `sc` scale `price*vol*sqrt24` (only A/B/H features changed; buggy run kept in `buggy_dimensionless_d/`, both numbers in DECISIONS; gates/rules unchanged).
### Step 1 — A (2021-2023 walk-forward, no DOM) and S (2018-02..2019-12 spot, trained once 2020-2023)
| Cand | A ann% | A Sharpe | A DD% | A stag | A tr | A PF | S ann% | S Sharpe | S DD% | S stag | S tr | S PF | comb stag | mean gain | eligible |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| base | 22.7237 | 1.5158 | 16.105 | 215 | 171 | 2.008 | 20.6828 | 1.2651 | 11.323 | 120 | 192 | 1.620 | 215 | - | - |
| A | 20.3531 | 1.3193 | 24.297 | 410 | 140 | 1.888 | 2.0389 | 0.1497 | 14.335 | 518 | 221 | 1.053 | 518 | -0.6560 | no |
| B | 22.5989 | 1.5141 | 21.220 | 353 | 152 | 1.967 | 16.2023 | 0.8558 | 18.502 | 287 | 171 | 1.468 | 353 | -0.2055 | no |
| C | 25.0321 | 1.6600 | 12.993 | 211 | 175 | 2.108 | 11.7166 | 0.7811 | 12.326 | 208 | 204 | 1.348 | 211 | -0.1699 | no |
| D | 21.6633 | 1.4752 | 13.355 | 210 | 174 | 1.964 | 19.2853 | 1.1583 | 11.622 | 135 | 191 | 1.559 | 210 | -0.0737 | no |
| E | 24.5923 | 1.6607 | 17.759 | 259 | 159 | 2.164 | 12.8756 | 0.8279 | 11.809 | 124 | 202 | 1.327 | 259 | -0.1461 | no |
| F | 23.9722 | 1.5793 | 14.174 | 208 | 150 | 2.252 | 11.4361 | 0.6894 | 12.375 | 168 | 181 | 1.301 | 284 | -0.2561 | no |
| G | 22.5425 | 1.4651 | 18.420 | 216 | 130 | 2.159 | 20.3238 | 1.2253 | 10.690 | 168 | 155 | 1.715 | 216 | -0.0452 | no |
| H | 18.9280 | 1.2233 | 26.068 | 353 | 140 | 1.831 | 6.7687 | 0.3948 | 17.913 | 287 | 154 | 1.182 | 353 | -0.5814 | no |
| I | 15.1123 | 1.3125 | 13.576 | 215 | 169 | 2.235 | 21.0857 | 1.4111 | 9.475 | 168 | 153 | 2.552 | 215 | -0.0287 | no |
**Selection:** NONE eligible (`selection.json` timestamp 2026-12-26T03:46:02Z, chosen null). A/S gain rule (`>=+0.05` on A, `>=0` on S): A/B/C/E/F/H/I fail A (C/E/F positive on A but S −0.44/−0.48/−0.58); D fails A (−0.041); G fails both (−0.051/−0.040). Combined stagnation is also longer than base 215 for A/B/C/E/F/G/H (I equals 215, D 210) — no candidate passes all three conditions.
### 2024-2026 table (descriptive only; Step 2 gates and 100 fakes skipped, no p-value)
| Run | ann% | Sharpe | DD% | stag d | trades | PF |
|---|---:|---:|---:|---:|---:|---:|
| v1 frozen | 19.3206 | 1.3163 | 26.2906 | 564 | 221 | 1.648 |
| A | 19.4741 | 1.2952 | 20.4674 | 447 | 217 | 1.659 |
| B | 18.7082 | 1.2769 | 18.1812 | 467 | 203 | 1.656 |
| C | 19.7427 | 1.3134 | 26.1139 | 498 | 223 | 1.671 |
| D | 20.9246 | 1.4279 | 25.4298 | 554 | 207 | 1.727 |
| E | 18.1075 | 1.2258 | 29.4410 | 559 | 223 | 1.581 |
| F | 19.4570 | 1.2850 | 21.9644 | 454 | 204 | 1.683 |
| G | 21.2209 | 1.4258 | 26.0542 | 556 | 182 | 1.807 |
| H | 16.0781 | 1.0966 | 15.7021 | 447 | 208 | 1.548 |
| I | 20.1029 | 1.6020 | 14.6843 | 441 | 167 | 2.422 |
**Verdict:** **NO IMPROVEMENT** (nothing eligible; the rest descriptive). G1–G6 not evaluated; no fake shift was run and no p-value exists.
**What weakens the conclusion:** the 2018-2019 spot window (S) rejects almost every family (only D, G, I stay near base; C/E/F look strong on A but collapse on S), so the A-window gains (C +0.144, E +0.145, F +0.064) do not generalise; 2024-2026 was already seen by earlier studies and is descriptive here; the I/D/G 2024-2026 rows look better than v1 (e.g. I Sharpe 1.60, dd 14.7) but were never eligible in Step 1, so no gate protects them; spot has no funding and assumes shorting; 2018-2019 spot outages and 2026-12-15 window end limit S/B; v1's 2024-2026 DD is concentrated; the distance-unit bug is declared with both numbers; the BLAS livelock workaround for cached B_H used the identical frozen fit functions (DECISIONS operational note). Outputs: `D:/RTB-Flow/results/multi_signal/final/v13/` (results.json, tables.md, data_proofs.json, reproduction.json, step1.json, selection.json, step2.json, pred/, buggy_dimensionless_d/).
