## V12 — manage the open trade better (sealed study; NO IMPROVEMENT)

**Owner request (verbatim).** «podemos replicar la decisión que se tomó en estas operaciones para que sea más repetitivo y aumentar la rentabilidad del modelo».

**Seal.** `PROTOCOL_V12_MANAGEMENT.md` sha256 `a9884ccfedbac302d1d25ea7eff340973a4c747cf65a3719c641383f077fb5d8` matches its `.sha256`; byte-identical copy in `scripts/research/btc_multi_signal/reference/`. Ambiguity readings were fixed before any rule result in `scripts/research/btc_multi_signal/management/DECISIONS.md` (unmodified imports: `stress/pipeline`, `stress/evaluate`, `drought/drought_core`).
**Reproduction (tolerance 0.02; trades exact, all pass).** 2018-19: annual 20.683 / Sharpe 1.2651 / dd 11.323 / 192 trades (declared 20.68 / 1.265 / 11.32 / 192); 2021-23: 21.837 / 1.4692 / 15.276 / 171 (21.84 / 1.469 / 15.28 / 171); 2024-26: 19.321 / 1.3163 / 26.291 / 221 (19.32 / 1.316 / 26.29 / 221).
**In-sample eligibility (Sharpe not lower AND annual/drawdown higher in BOTH).** 2018-19 only R2 and R5 pass; 2021-23 only R1 and R6 pass. No rule passes both → selection `null` (timestamped `2026-12-25T15:11:17Z`), verdict **NO IMPROVEMENT**; OOS is descriptive only. Mean Sharpe gain: R1 -0.0957, R2 +0.0197, R3 -0.0288, R4 -0.0716, R5 -0.1182, R6 -0.1853.

**Descriptive table (net of 6.5 bps costs and funding; annual %, Sharpe, max drawdown %, annual/DD, longest stagnation days, trades, win rate %, profit factor).**

| Window | Rule | Annual | Sharpe | DD | Ann/DD | Stagn | Trades | WR | PF |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2018-19 | frozen | 20.683 | 1.2651 | 11.323 | 1.827 | 120 | 192 | 55.73 | 1.62 |
| 2018-19 | R1 | 13.850 | 0.9774 | 15.252 | 0.908 | 198 | 192 | 52.60 | 1.48 |
| 2018-19 | R2 | 21.905 | 1.3535 | 11.323 | 1.935 | 117 | 192 | 55.73 | 1.68 |
| 2018-19 | R3 | 26.370 | 1.2506 | 12.946 | 2.037 | 159 | 192 | 54.69 | 1.75 |
| 2018-19 | R4 | 18.299 | 1.1473 | 13.446 | 1.361 | 192 | 192 | 55.73 | 1.55 |
| 2018-19 | R5 | 25.917 | 1.3211 | 11.243 | 2.305 | 160 | 192 | 52.60 | 2.06 |
| 2018-19 | R6 | 15.910 | 0.8815 | 17.769 | 0.895 | 197 | 192 | 51.56 | 1.51 |
| 2021-23 | frozen | 21.837 | 1.4692 | 15.276 | 1.430 | 216 | 171 | 48.54 | 2.00 |
| 2021-23 | R1 | 19.940 | 1.5655 | 8.497 | 2.347 | 185 | 171 | 45.03 | 2.02 |
| 2021-23 | R2 | 19.277 | 1.4201 | 12.301 | 1.567 | 215 | 171 | 46.78 | 1.85 |
| 2021-23 | R3 | 26.374 | 1.4261 | 18.845 | 1.400 | 215 | 171 | 47.37 | 2.12 |
| 2021-23 | R4 | 21.134 | 1.4437 | 15.115 | 1.398 | 215 | 171 | 47.95 | 1.97 |
| 2021-23 | R5 | 21.471 | 1.1767 | 21.611 | 0.993 | 216 | 171 | 37.43 | 1.89 |
| 2021-23 | R6 | 24.258 | 1.4822 | 11.664 | 2.080 | 182 | 171 | 43.86 | 2.12 |
| 2024-26 | frozen | 19.321 | 1.3163 | 26.291 | 0.735 | 564 | 221 | 47.06 | 1.65 |
| 2024-26 | R1 | 13.260 | 1.1049 | 23.774 | 0.558 | 575 | 221 | 39.82 | 1.47 |
| 2024-26 | R2 | 10.627 | 0.8578 | 26.829 | 0.396 | 575 | 221 | 42.99 | 1.34 |
| 2024-26 | R3 | 24.943 | 1.3803 | 31.907 | 0.782 | 564 | 221 | 46.61 | 1.79 |
| 2024-26 | R4 | 13.892 | 0.9967 | 21.229 | 0.654 | 566 | 221 | 46.61 | 1.48 |
| 2024-26 | R5 | 18.946 | 1.1088 | 41.907 | 0.452 | 580 | 221 | 39.82 | 1.64 |
| 2024-26 | R6 | 17.352 | 1.1465 | 30.638 | 0.566 | 575 | 221 | 39.37 | 1.58 |

**Gates.** Not evaluated: with `chosen = null` the protocol applies no G1–G5 (`None: NO IMPROVEMENT, the rest is descriptive`). Reference only: OOS frozen net over 2025-05-02..2026-11-18 is +1.140% (R1 -12.357, R2 -16.329, R3 +0.230, R4 -2.620, R5 -16.395, R6 -15.708).
**Ten best trades (descriptive).** 2018-19 top10 sum 61.54 of total 39.44: R1 turns the top trade 2018-11-15 +16.98 into -0.37 and top10 to 46.10; R6 same -0.37, top10 56.33; R2 leaves top10 unchanged (61.54); R3 raises it to 78.56 (winner 23.89); R4 56.54 (2019-05-09 +10.13→+5.06); R5 72.81. 2021-23 (67.64 of 65.50): R1/R2/R4 keep the same top10 (67.64); R3/R5/R6 lift winners about 1.5x to 88.28/89.56/88.28 (winner 12.34→18.01/18.08/18.01). 2024-26 (72.15 of 57.11): R1/R2/R6 cut 2026-10-18 +8.70→-0.32/-1.24/-0.32 and 2026-11-22 +6.99→-0.29/-0.92/-0.29; R4 turns 2024-06-06 +10.79→-0.53 and 2026-10-18→+0.12; R3/R5 raise top10 to 96.83/94.37. Every rule and period still has top10 > total (share 1.07–2.01).
**Causality.** Perturbing future data from 2025-06-01 (pc×1.37, o5×1.21, funding +10, predictions×-2) changed 2687 frozen positions after the cutoff and 2274–2687 managed decisions per rule; before the cutoff max |Δposition| = 0.0 and max |ΔPnL fully before| = 0.0 for all six rules (3102 decisions). Tests: 24 synthetic tests pass (every rule by hand, reopening, cap, costs, causality, selection, gates/verdict boundaries, order).
**Weakens.** No rule was eligible on both in-sample windows; the two in-sample periods disagree (R2/R5 help 2018-19, R1/R6 help 2021-23, R3/R4 fail Sharpe in both), so the OOS table is descriptive and cannot confirm any rule. OOS rules R1/R2/R4/R6 lose big winners to earlier stops; R3/R5 enlarge size and drawdown; top-10 concentration is unchanged or worse everywhere.
**Files/commands.** Outputs: `D:/RTB-Flow/results/multi_signal/management/v12/` (`tables.md`, `summary.json`, `selection.json`, `top10.json`, `causality.json`, `gates.json`). Run: research python `-X utf8 -B scripts/research/btc_multi_signal/management/run_v12.py`; tests: `.venv-nautilus` python `-B -m pytest -p no:cacheprovider backend_nautilus/tests/analysis/test_multi_signal_management.py`.
