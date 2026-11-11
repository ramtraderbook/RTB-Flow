# Issue #269 — previous-period price levels are empty or partial after a (re)start

Both engines' `PriceLevelTracker` publish `price_prev_high_{period}`/`price_prev_low_{period}` (daily, weekly, monthly, quarterly, semiannual, annual). The previous-period values were only ever set at a rollover, from whatever the process had seen in memory; seeding filled only the CURRENT annual/semiannual/monthly/weekly high/low from rolling tails of daily klines (not calendar periods) and never daily/quarterly or any previous period. After a start, previous levels were empty until the first rollover and PARTIAL (labelled as full) until the second. In the Nautilus cache the 60-day warmup masks daily/weekly/monthly but not quarterly/semiannual/annual.

## Specs

- S1. Seeding from CLOSED daily klines uses calendar boundaries. Given closed daily klines up to the day before the reference day R (R = last kline day + 1), for every period P: current-period high/low = max/min over the closed days inside P's current calendar period (empty if the period starts at R); previous-period high/low = max/min over P's previous calendar period ONLY if every day of that period is present; otherwise the previous level stays unavailable. The forming (incomplete) day is never used.
- S2. A previous-period level is published only when that whole period was observed: completely seeded, or accumulated live from its first day. At a rollover whose closing period was not complete (process started mid-period without a complete seed), the new previous level is unavailable (Nautilus: None; legacy: 0.0 as today for unavailable), never a partial range.
- S3. Legacy and Nautilus implement the same algorithm (agnostic, same code path in live and backtest; sim-time only, no wall clock). Legacy requests enough daily history to cover the previous calendar year (limit 1000) and drops Binance's forming kline; its SQLite fallback also drops the last cached kline.
- S4. `/api/research/live/context` never reports `on_basis: "prior_full_utc_day"` from a partial prior day: with S1+S2 the prior-day levels are either the full prior UTC day or unavailable (`onh/onl = null`).
- S5. This edits the Cribado hash surface (`backend_nautilus/indicators/general/`, `backend_nautilus/data/klines_1d.py` only if needed). Owner explicitly stopped the running cache to fix this first ("para el cacheo y solucionar por completo el problema. solucion profunda"). No saved cache days are lost (0 saved).

## Tasks

- [x] T1 (S1, S2, S3) Nautilus tracker seed + completeness, actor seeding via aggregate_klines_1d with enough history; tests RED→GREEN. Route: inline. Commit: de42ceb, b29b65e — RED 6 FAIL → GREEN 7 PASS; parity tests updated to the new contract.
- [x] T2 (S1, S2, S3) Legacy tracker + module seeding (API and SQLite paths); tests. Route: inline. Commit: de42ceb, b29b65e — RED 8 FAIL on origin/master → GREEN 15 PASS (incl. jd_batch3).
- [x] T3 (S4) Covered through the tracker: live_context reads price_prev_*_daily and already emits on_basis=None when unavailable (live_context.py:612-621); no live_context code change. Commit: n/a
- [x] T4 Regression: Nautilus 314 PASS/7 skip (job-96, on de42ceb); native review review-aa0bb7d2866f52b7 approved+burned, advisory R3-001 fixed in b29b65e; code_hash 36d620cded57f36d; cache relaunched job-98 from b29b65e. Legacy full suite job-97 pending at time of writing. Commit: n/a

## Log

- L1 (user, verbatim): "analiza este tema: https://github.com/ramtraderbook/RTB-Flow-v1.0/issues/269"
- L2 (user, verbatim): "para el cacheo y solucionar por complwto el problema. solucion profunda para que exissta ni de pérdidas de tiempo en el futuro"
- L3 (evidence): legacy module.py:213-216/359-362 and Nautilus price_levels_actor.py:162-165 seed only current annual/semiannual/monthly/weekly from rolling tails; _prev_* set only at rollover (price_levels.py update). Audit (explorer) found no other previous-calendar-period state in backend_nautilus/indicators/**; naked VPOCs accrue from replay by design (documented, FIFO-capped). aggregate_klines_1d already excludes the incomplete day (I-8). Cache job-95 stopped after ~14h warmup with 0 saved days.
