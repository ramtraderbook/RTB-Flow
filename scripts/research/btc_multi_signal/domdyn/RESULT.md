## V11 DOM dynamics (result, 2026-12-25)

Protocol `PROTOCOL_V11_DOM_DYNAMICS.md` sha256 `82af5e9cb05409629a199f8a4cdfc43e3a1a28a60d751c7c24ae13600dc8fe85` (sealed line `2026-12-25T14:57:38Z`), byte-identical copy in `scripts/research/btc_multi_signal/reference/`; `DECISIONS.md` written before any return number. **Verdict: NO IMPROVEMENT** (no in-sample eligible candidate; OOS gates not evaluated; 100 fakes skipped per protocol).

**Data:** Binance bookDepth 2023-01-01..2026-12-18, 1,444/1,448 daily zips SHA-256 verified against `.CHECKSUM` (zips parsed in memory, none kept; 4 days HTTP 404: 2023-02-08, 2023-02-09, 2024-04-18, 2026-10-08), stored as compact daily parquet in `results/research_data/btcusdt/bookdepth_30s`. Rebuild proof: 8 seeded random days (incl. 2025-04-20 frozen period) max abs diff `0.0`, `n` exact; full rebuild all 1,444 days matches `dom_hourly.parquet` index (34,453 h), values max abs diff `0.0`, `n` exact. Footprint 1,448/1,448 `.sz.parquet` days present; 20 incomplete 5-min bins set missing; stale books (>=10 min unchanged) and the frozen 2025-04-16..05-19 period treated as missing.

**Reproduction:** v1 on 2024-01-01..2026-12-15: annual `19.320595%`, Sharpe `1.3163465`, max DD `26.290560%` (all within 0.01 of 19.321/1.3163/26.291); retrained `base_dom` month 2024-01 max abs difference vs `pred_v3` `2.78e-17` (<=1e-9). Real-data garbage-future causality proof at 2025-01-15 12:00 UTC: 44,196 rows, NaN mismatch 0, max abs diff `0.0`.

| Window | Series | Annual % | Sharpe | Max DD % | Longest stagnation d | Trades | Profit factor |
|---|---|---:|---:|---:|---:|---:|---:|
| IN 2024-01-01..2025-06-30 | v1 | 27.059 | 1.972 | 13.386 | 134.67 | 111 | 1.175 |
| IN | C1 (all 15) | 22.215 | 1.598 | 15.626 | 149.00 | 112 | 1.141 |
| IN | C2 (HOLD/PULL/RECOVER 9) | 25.768 | 1.869 | 14.499 | 144.33 | 110 | 1.166 |
| OUT 2025-07-01..2026-12-15 | v1 | 11.358 | 0.728 | 24.567 | 499.33 | 111 | 1.063 |
| OUT | C1 (all 15) | 10.658 | 0.682 | 26.516 | 499.17 | 112 | 1.058 |
| OUT | C2 (HOLD/PULL/RECOVER 9) | 12.869 | 0.823 | 24.234 | 499.17 | 105 | 1.070 |

**Selection (IN SAMPLE):** eligible iff Sharpe >= v1+0.05 (`2.022`) and annual >= v1 (`27.059%`); C1 `1.598`/`22.215%` and C2 `1.869`/`25.768%` both fail; `chosen=null`, timestamped `selection.json` at `2026-12-25T15:36:26Z` before any OOS number. No candidate -> gates not evaluated, 100 fakes not run, rest descriptive.
**Gates (not evaluated; chosen=null):** G1 N/A (descriptive C2 OOS Sharpe gain `+0.0950` < `+0.10`, annual `+1.511pp`); G2 N/A (descriptive C2 DD `24.234%` <= v1 `24.567%`); G3 N/A (0/100 fakes); G4 N/A; G5 N/A. Verdict `NO IMPROVEMENT`.

**What weakens the conclusion:** 15 columns were never computed before, but both periods were seen by earlier studies and this is idea 11 on these years; one run, no tuning; 4 missing bookDepth days and 20 incomplete flow bins; 6,812 hours have `n<120` snapshots; stale/frozen periods are missing, so DOM measures are absent there; only ~50% of feature cells are finite; candidate 5-seed models use frozen pipeline with `n_jobs=3` (month reproduction `2.78e-17`). OOS C2 is descriptively better than v1 but was not eligible in sample and no luck/robustness gate was run, so it is not evidence of improvement. Outputs: `D:/RTB-Flow/results/multi_signal/domdyn/v11/`.
