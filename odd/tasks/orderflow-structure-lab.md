# Order-flow structure intraday research (Setup Lab)

Research-only Setup Lab unit for Market Profile structure (IB, day type/shape, VA migration, LVN/HVN, poor extremes, weekly/session profiles) plus predeclared regime filters and trade-management exits. Footprint absorption/exhaustion is a later unit.

## Specs

- S1. Owner request (verbatim): «que mas.podemos.probar de orderflow y volumen profile?» Owner selected (verbatim options): «Estructura del Market Profile: Tipo de día, Initial Balance, migración del VA, LVN/HVN, máximos y mínimos pobres y perfiles por sesión. 6 años de datos.», «Footprint: absorción y agotamiento: Absorción, agotamiento, desequilibrios apilados y órdenes grandes con aggTrades, unos 412 días.», «Régimen y gestión de la operación: Aplicado a lo que ya probamos: filtros de régimen y salidas por nivel, invalidación o trailing.» This unit covers Market Profile structure plus regime and trade management; footprint is a later unit.
- S2. Structure features, causal only, from 1m klines with taker_buy_volume (2020–2026): per UTC session (Asia 00–08, Europe 08–13, US 13–21) and per UTC day: Initial Balance (first 60 min of the session) high/low and IB extensions (1.0×, 1.5× IB range); day type classified only with completed data (balance vs trend, profile shape P/b/D via the location of the developing VPOC within the range) usable only for the NEXT session/day decisions; value-area migration (today's developing VA vs yesterday's: higher, lower, overlapping); LVN/HVN of the prior day profile (local minima/maxima of the smoothed volume histogram, documented); poor highs/lows of the prior day (no excess: last N minutes at the extreme show volume above a threshold / no tail, document the rule); composite weekly profile VAH/VAL/VPOC (prior 5 UTC days).
- S3. Events on 5m/15m/1h: IB breakout with acceptance and IB breakout failure; IB extension target; LVN fast-traverse (enter on close beyond an LVN toward the next HVN); HVN rejection; poor high/low retest (trade toward the unfinished extreme, target the extreme); weekly composite VAH/VAL rejection; session-profile (prior session) VAH/VAL rejection.
- S4. Regime filters (predeclared, each vs "none"): realized-volatility regime (trailing 20-day percentile, design-only thresholds, low/high), daily trend (sign of trailing 5-day return), prior-day type (balance vs trend), VA migration direction aligned vs against the trade.
- S5. Trade management variants (in addition to the existing ATR/R grid, applied to a predeclared subset, not every combination): structural exit at the opposite level/target; invalidation exit (close back beyond the triggering level); ATR trailing stop after +1R; hold to session close. Simulation must remain causal on 1m OHLC with the existing stop-first ambiguity rule.
- S6. Bounded predeclared grid (≤ ~6,000 rows total including exits; prune and document), design-only thresholds, BH over the family, day-block bootstrap, exit-grid robustness, both entry models (taker default; maker flags existing). Per-dimension gross/net summaries in SUMMARY.md (by event, level, timeframe, regime filter, management mode, side).
- S7. Tests with small synthetic fixtures: causality of every feature (IB only after the hour completes; day type only from completed days; developing VA migration uses only past minutes; LVN/HVN/poor extremes from completed prior day), session boundaries, each event definition, each management exit, determinism, existing families byte-identical (differential on prior_breakout and vp_levels). Update docs/SETUP_LAB.md.

## Tasks

- T1. Market Profile structure family (S2–S5): causal features/events/regime filters/management exits and bounded predeclared grid.
- T2. Footprint absorption/exhaustion from aggTrades (S1 option 2): later unit.
- T3. Parent runs full design/holdout (taker + maker cross) and reports results.

## Log

- L1. Owner request (verbatim): «que mas.podemos.probar de orderflow y volumen profile?» Owner selected: «Estructura del Market Profile: Tipo de día, Initial Balance, migración del VA, LVN/HVN, máximos y mínimos pobres y perfiles por sesión. 6 años de datos.», «Footprint: absorción y agotamiento: Absorción, agotamiento, desequilibrios apilados y órdenes grandes con aggTrades, unos 412 días.», «Régimen y gestión de la operación: Aplicado a lo que ya probamos: filtros de régimen y salidas por nivel, invalidación o trailing.» This unit covers Market Profile structure plus regime and trade management; footprint is a later unit.
