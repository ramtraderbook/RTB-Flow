# D — hybrid Volume Profile experiment
Base 58b891ca; production and C2 evidence read-only.
## Specs
S1 «RUST_FASTPATH_ELIGIBLE»: exact built-in types, validated state including caches, deterministic dispatch independent of mode. Preserve canonical evaluation order, exceptions and fallback without converting data; no stale eligibility cache. Binary unavailable must be explicit and traceable.
S2 «DIFFERENTIAL_PARITY_EXACT_PASS»: cover numpy.float32 HVN 999999910 vs 999999930, NumPy quantities, float/int subclasses, int/bool, Decimal/Fraction, mixed mutations, native NaN/inf/zeros/subnormal, ties and finite profiles, warmup/reset/rebuild/period transitions; count actual routes. Compare A/C2/D costs, guard/conversion/native/return/fallback separately where measurable.
S3 «REPLAY_PARITY_EXACT_PASS»: March 9–11 then March 12–21, both fidelity gates before timings; 3 alternating pairs each, same diagnostic configuration as C2. Record binary + dispatcher hashes, aggregate route counts/reasons, timestamps/events, economic artifacts. Fail closed under pressure and only stop own experiment. No cache/operational changes, push or merge.
S4 Independent verification; Judgment Day before GO. Thresholds <15 NO_GO, 15–20 conditional, 20–25 economic review, >25 GO_CANDIDATE. New report experiments/rust_poc/RTB_FLOW_RUST_HYBRID_FINAL_VALIDATION.md, sections A–O. Economic scenarios 10/20/50/100 if favorable.
## Tasks
T1 S1 — parent: hybrid dispatcher using existing binary C2 unchanged, identifiable D adapter+binary pair.
T2 S2 — worker: differential state and microbench.
T3 S3 — worker: staged isolated Replay instrumentation and safe runner.
T4 S4 — parent: evidence, review, decision.
## Log
Owner: «Autorizo implementar y evaluar la variante D: Rust fusionado con despacho estricto y fallback al código Python canónico.» Existing local changes run_final.sh and poc_mode.txt not ours. Initial observed RAM free 29.54 GiB. No build needed if C2 exact measured binary reused.
