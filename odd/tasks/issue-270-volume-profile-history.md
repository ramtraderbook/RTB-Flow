# Issue #270 + replay-history audit — volume profile seeding, refresh and naked VPOC history

Audit (6 read-only explorers over every Nautilus actor/calculator, 2026-11-11) confirmed three producer defects that change SAVED cache days or live values. Fixed together so the Cribado hash changes once. Honest, gated limitations (values published as None until converged) are documented, not "fixed".

## Specs

- S1 (#270). Trade-based volume profiles 4h/1D/1W are seeded ONLY with closed data inside the CURRENT calendar bar (4h bar, UTC day, ISO week from Monday 00:00), never a rolling tail and never the forming bar. Nautilus: from closed 1m klines in [bar_start, replay_start). Legacy: from closed 5m klines (4h, 1D) and closed 1h klines (1W) since the bar start. After a restart the daily VPOC/VAH/VAL are inside the day's traded range (the #270 symptom cannot occur).
- S2. Kline-based profiles 1M (720×1h), 6M (180×1d), 1Y (365×1d) are refreshed at every UTC daily close from data closed up to that close, in Nautilus (was: seeded once per chunk, frozen for up to 210 replay days) and in legacy (1M already; 6M/1Y now too). Same cadence in both engines.
- S3. Naked VPOC history is seeded before replay (Nautilus) from closed 1m klines: for each past 4h/day/week/month period within the tracker caps, compute the period VPOC with the same bucketing as the live profile and keep it only if price did not trade through it afterwards up to the seed point. Lists are then continued live. Owner choice (verbatim): "Sembrarlos desde velas de 1 minuto (recomendado)". It is an approximation (1m resolution vs trade-by-trade) and is documented as such.
- S4. Documented as known, honest limitations (no code change): technical EMA200/EMA50 1D, MACD/ADX 1D, EMA200 4h and changepoint 1D publish None until their convergence thresholds (ADR-0012); OI history unavailable before 2026-02-13; trade_velocity_bucket_count is a since-start counter.
- S5. Cache-hash surface change, owner-authorized ("para el cacheo, soluciona todo, verifica, testea, dia del juicio"). Cache job-98 stopped with 0 saved days. Relaunch only with explicit owner authorization; confirm whether the backend needs a restart.

## Tasks

- [ ] T1 (S1) VP trade-based seed by calendar bar — Nautilus actor + legacy module; tests. Route: inline. Commit: pending
- [ ] T2 (S2) Daily refresh of 1M/6M/1Y kline profiles — Nautilus actor + legacy module; tests. Route: inline. Commit: pending
- [ ] T3 (S3) Naked VPOC seed from 1m klines (Nautilus VP tracker; footprint 4h/1D); tests. Route: inline. Commit: pending
- [ ] T4 (S4) Docs: BACKTEST_INDICATOR_TIERS / usage limitations. Route: inline. Commit: pending
- [ ] T5 Regression + real-data check + native review + Judgment Day; new code_hash; prepare relaunch. Route: inline. Commit: n/a

## Log

- L1 (user, verbatim): "acepto tu recomendacion y por favor verifica correctamente para no perder tiempo... asi que para el cacheo, soluciona todo, verifica, testea, dia del juicio. me confirmas para reniciar el backend si es necesario y con mi autorizacion empiezas el cacheo..."
- L2 (user choice, verbatim): "Sembrarlos desde velas de 1 minuto (recomendado)"
- L3 (evidence): volume_profile_actor.py:128-151 rolling seeds k5m[-48:]/k1h[-24:]/k1h[-168:]; kline profiles only in on_start (no refresh); legacy module.py:769 refreshes 1M at daily close; NakedVPOCTracker caps 30 4h/30 daily/12 weekly/6 monthly start empty (actor:156); footprint naked cap 50/TF starts empty.
