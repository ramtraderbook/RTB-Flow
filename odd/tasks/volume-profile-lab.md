# Volume-profile intraday research family (Setup Lab)

Research-only extension of Setup Lab to test causal daily Volume Profile levels (prior day, developing current day, naked VPOCs), events (rejection, accepted breakout, failed breakout, VPOC magnet) and predeclared flow confirmations (delta, CVD divergence, relative volume, daily VWAP side/confluence) on 5m/15m/1h signal bars with 1m execution and taker/maker entry models.

## Specs

- S1. Owner request (verbatim): «revisamos operwriva de Volume profile diario? Ejemplo: rebotes en VAH VAL VPOC. Rupturas (breakout). VP actual dia. VP dia anterior... combinar con VWAP diario. CVD. Delta. Volumen.... crea un diseño o planificación para que realices pruebas en estos temas...» Approval (verbatim): «Sí, ejecutalo completo». Approved timeframes: 5m, 15m and 1h.
- S2. Levels, causal only: prior UTC day profile VAH/VAL/VPOC (70% value area); developing current-day profile VAH/VAL/VPOC recomputed with data up to the event minute; naked VPOCs of the previous 5 days not yet traded through. Use 1m bars with volume assigned to price buckets finer than the existing $25 (choose a bucket that scales with price, e.g. 0.02% of price or $10, document it); reuse the existing value_area helper approach if sound.
- S3. Events on 5m, 15m, 1h signal bars: (a) rejection at a level: bar high/low touches the level and closes back on the original side (trade with the rejection); (b) breakout with acceptance: close beyond prior VAH/VAL (or developing) and stays beyond for N ∈ {1, 2} subsequent closes (trade with the breakout); (c) failed breakout: closes beyond then back inside within N bars (trade back inside); (d) VPOC magnet: inside the value area, trade toward the VPOC when distance ≥ 1 ATR. Each with a structural target option (opposite boundary/VPOC) plus the existing ATR/R exit grid.
- S4. Flow confirmations, each a separate predeclared filter (and a "none" control): delta of the event bar (sum over its 1m bars of taker_buy_volume − (volume − taker_buy_volume)) in favor of / against the trade; CVD divergence (price makes a new session extreme while session CVD does not); relative volume of the event bar vs the trailing 20-day average for the same UTC hour (≥ 1.5×); daily VWAP side (price on the trade-favorable side of session VWAP) and confluence (level within 0.5 ATR of session VWAP). klines_1m has taker_buy_volume from 2020; missing/invalid values = unknown, never zero.
- S5. Keep total hypotheses bounded and predeclared (≤ ~6,000 including the exit grid; prune sensibly, document the grid), design-only thresholds, BH over the whole family, day-block bootstrap, exit-grid robustness, existing costs and both entry models (taker default; maker via existing flags).
- S6. Report per-dimension gross/net summaries (by level, event, timeframe, confirmation, side) so the owner sees where gross concentrates, not only survivors.
- S7. Tests with small synthetic fixtures: causality of every level and feature (no future minutes, developing profile uses only past data), naked VPOC bookkeeping, event definitions, delta/CVD from taker_buy_volume, unknown handling, determinism, existing families byte-identical (differential on prior_breakout and value_area). Update docs/SETUP_LAB.md.

## Tasks

- T1. S2, S4: implement causal level/feature inputs in Setup Lab (profiles, developing profile, naked VPOC bookkeeping, taker_buy_volume/delta/CVD, relative volume, daily VWAP) with optional unknown-preserving source column loading.
- T2. S3, S5: add predeclared `vp_levels` family events/variants/grid and structural targets using the existing exit simulator; keep family size bounded ~6,000 rows and existing families unchanged.
- T3. S4, S5: add predeclared confirmation filter variants and none control, unknown counters, design-only thresholds/costs/maker compatibility.
- T4. S6: add per-dimension gross/net summaries to SUMMARY.md for vp_levels only.
- T5. S7: parent runs full design/holdout commands (taker + maker) on real data; worker provides exact commands and smoke runtime/RAM estimate.
- T6. S7: parent validation of differential existing-family outputs (prior_breakout, value_area), reports, docs and tests.

## Log

- L1. Owner: request quoted in S1; approval quoted in S1; timeframes 5m/15m/1h approved.
