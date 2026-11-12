# Issue #270 + replay-history audit — volume profile seeding, refresh and naked VPOC history

Audit (6 read-only explorers over every Nautilus actor/calculator, 2026-11-11) confirmed three producer defects that change SAVED cache days or live values. Fixed together so the Cribado hash changes once. Honest, gated limitations (values published as None until converged) are documented, not "fixed".

## Specs

- S1 (#270). Trade-based volume profiles 4h/1D/1W are seeded ONLY with closed data inside the CURRENT calendar bar (4h bar, UTC day, ISO week from Monday 00:00), never a rolling tail and never the forming bar. Nautilus: from closed 1m klines in [bar_start, replay_start). Legacy: from closed 5m klines (4h, 1D) and closed 1h klines (1W) since the bar start. After a restart the daily VPOC/VAH/VAL are inside the day's traded range (the #270 symptom cannot occur).
- S2. Kline-based profiles 1M (720×1h), 6M (180×1d), 1Y (365×1d) are refreshed at every UTC daily close from data closed up to that close, in Nautilus (was: seeded once per chunk, frozen for up to 210 replay days) and in legacy (1M already; 6M/1Y now too). Same cadence in both engines.
- S3. Naked VPOC history is seeded before replay (Nautilus) from closed 1m klines: for each past 4h/day/week/month period within the tracker caps, compute the period VPOC with the same bucketing as the live profile and keep it only if price did not trade through it afterwards up to the seed point. Lists are then continued live. Owner choice (verbatim): "Sembrarlos desde velas de 1 minuto (recomendado)". It is an approximation (1m resolution vs trade-by-trade) and is documented as such.
- S4. Documented as known, honest limitations (no code change): technical EMA200/EMA50 1D, MACD/ADX 1D, EMA200 4h and changepoint 1D publish None until their convergence thresholds (ADR-0012); OI history unavailable before 2026-02-13; trade_velocity_bucket_count is a since-start counter.
- S5. Cache-hash surface change, owner-authorized ("para el cacheo, soluciona todo, verifica, testea, dia del juicio"). Cache job-98 stopped with 0 saved days. Relaunch only with explicit owner authorization; confirm whether the backend needs a restart.

## Tasks

- [x] T1 (S1) VP trade-based seed by calendar bar — Nautilus actor + legacy module; tests. Route: inline. Commits: 1261fc1, 4e6f1fe
- [x] T2 (S2) Daily refresh of 1M/6M/1Y kline profiles — trade-built replay refresh and legacy daily refresh; tests. Route: inline. Commits: 1261fc1, 4e6f1fe
- [x] T3 (S3) Naked VPOC seed from closed 1m klines (VP 4h/daily/weekly; Footprint 5m..1D); per-minute touches and full history. Commits: 1261fc1, 4e6f1fe, 3bbf12f
- [x] T4 (S4) Usage §3.3 documents seed approximations and honest-None limits. Commits: 1261fc1, 8cd1555
- [x] T5 Regression + real-data check + native reviews + Judgment Day; producer hash 671fa38ee0a9f268; operational dry-run passed. Evidence: commits 13e8467, 41c4bd4, 4d5fd39, b219f39, 99e723d, b630c5c and results/judgment_day_producer_b219f39/. This completes code verification, NOT cache execution or independent launcher proof.

## Log

- L1 (user, verbatim): "acepto tu recomendacion y por favor verifica correctamente para no perder tiempo... asi que para el cacheo, soluciona todo, verifica, testea, dia del juicio. me confirmas para reniciar el backend si es necesario y con mi autorizacion empiezas el cacheo..."
- L2 (user choice, verbatim): "Sembrarlos desde velas de 1 minuto (recomendado)"
- L3 (evidence): volume_profile_actor.py:128-151 rolling seeds k5m[-48:]/k1h[-24:]/k1h[-168:]; kline profiles only in on_start (no refresh); legacy module.py:769 refreshes 1M at daily close; NakedVPOCTracker caps 30 4h/30 daily/12 weekly/6 monthly start empty (actor:156); footprint naked cap 50/TF starts empty.

- Final evidence (2026-11-12): Legacy full suite 2744 passed (job-106); Nautilus full suite including slow tests 6447 passed / 65 skipped (job-110), both exit 0. Native review review-0e69596eba4aedf4 approved and acknowledged for b630c5c. Independent synthetic native SL/TP proof: 22 cases, 44 CLI executions; retained original helper error and offline OrderFilled analysis. The producer JD used two correction rounds; its original escalated stop is retained, with missing proof subsequently supplied under a separate human-authorized bounded request (no third JD round). Operational supervisor dry-run job-109 exited 0 for both parts, daily_files=0; independent launcher proof remains separately blocked. Backend restart belongs to the owner; cache launch still needs explicit owner authorization.
- Review slices: initial seed implementation 1261fc1; JD seed corrections 4e6f1fe; footprint advisory 3bbf12f; closed-bar seeding 13e8467; VPIN anchoring 41c4bd4; trade-count population 4d5fd39; docs 8cd1555; unreadable-input handling b219f39; boundary/cascade fixes 99e723d; test-harness repairs b630c5c. No new indicator changes after the final full suites.
