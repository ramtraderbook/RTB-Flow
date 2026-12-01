# Rust Volume Profile prototype and cache-build speed
Branch `exp/rust-vp-actor` from master `7e5a984f`. Two owner-approved lines: (A) an isolated Rust port of the Volume Profile computation with an exact-parity oracle, and (B) measuring the Cribado cache build to cut its wall time. Nothing here edits the installed cache, Lab, live, or any hashed file; every artifact stays in this worktree or a scratch cache directory. Any production adoption needs a separate owner decision naming files and cache days lost.

## Specs

- S1: "si migramos solo volumen profile, y obviamente no. Verificamos y comprobamos y antes de migrar estamos seguros de no perder la fidelidad." — Rust VP only; parity proven before anything else.
- S2: "antes de aprobar la migración debemos estar seguros de el tiempo que vamos a reducir, que el tiempo valga la pena, y que no hayamos perdido fidelidad, determinismo y que los resultados de backtesting de paper y de operativa real sean semejantes." — pre-declared speed threshold (>=30% less single-replay wall time), determinism x3, and the same code path reachable by paper/live before adoption is proposed.
- S3: "no importa si nos demoramos mucho tiempo. La cuestión es disminuir el tiempo, siendo eficientes... sin perder ni olvidar los objetivos del programa".
- S4: "deberíamos optimizar el tiempo de cacheo, porque invertir cuatro días sin interrupción en un cacheo de datos es algo un poco inviable" — measure build throughput, resume behavior, workers and chunk geometry; quantify a realistic 300-day rebuild.
- S5: "si es que migramos a Rots. el volumen profile, vamos a perder la data ya cacheada... Pero para hacerlo debemos estar seguros de que va a funcionar" — the installed 300/300-day cache (hash `ccbd18b643bcba36`) stays valid until the owner approves one bundled rebuild.

## Tasks

- [x] T1 [S4] Done. Historical: 181d ≈ 39 h continuous (12.9 min/day); 39d ≈ 19.65 h (30.2 min/day — short ranges pay the 60-day warmup per 30-day chunk; the installed 300 files were RENAMED on 11-27 from the parity-verified prior build, not rebuilt). Scratch pilot 2026-08-01..06, chunk 3/warmup 6, shared host: 1 worker 4,891 s vs 2 workers 3,284 s (−32.9%); snapshots identical 6/6 days (only `metadata.cache_dir` differs — spurious path echo). Production-geometry 300d estimate: 840 day-replays (chunk0 cold 30 + 9×90); at the pilot's ~272 s/day-replay ≈ 63.5 h serial, ≈ 13−16 h with 8 workers (RAM ~2-3 GiB per engine, fits 64 GiB); warmup is 540/840 = 64% of the work. Numbers are shared-host; a quiet-host rebuild should beat them.
- [x] T2 [S1] Done (crate, 3 stateful classes, actor surface, typed fail-closed contract, 22 pytest + cargo green, 100k ops bit-exact x2).
- [ARCHIVED original text] T2 [S1] Rust VP crate: port `_VPCalculator` compute/classify/nodes/touch kernels as a whole-actor-call boundary with a typed fail-closed contract (reject non-float inputs, no silent fallback); PyO3 wheel built with the existing gnu toolchain into this worktree only. Route: worker with tests; prior PoC code in `rust-poc` worktree is reference material, not a dependency.
- [x] T3 [S1] Done: real-replay parity byte-identical in every A/B (21 and 94 trades); differential + determinism synthetic oracle green.
- [ARCHIVED original text] T3 [S1] Parity oracle: randomized + real-tape differential (every published VP value over full days, several windows including 4h/day boundaries and volatile days) against the untouched Python module; determinism x3. Bit-exact or NO-GO.
- [x] T4 [S2] Done: clean 7d A/B -24.0% (below the pre-declared 30% gate); slower architectures measured and discarded; final report `docs/research/RUST_VP_AND_CACHE_SPEED_2026_12.md`. Owner decision pending on adoption.
- [ARCHIVED original text] T4 [S2] Measurement: alternated A/B replays (7d and 30d, quiet host) with the pre-declared >=30% threshold; report numbers to the owner. No adoption work in this program.
- [x] T5 [S4] Done, decisive negative: same range (Aug 4-5, warmup 3) built with chunk-days 1 vs 2 gives day 1 IDENTICAL but day 2 different in 288/288 snapshots (adx/atr/bb/bar_stats/absorption/whale keys) — each chunk layout gives days a different continuous-history depth, so chunk geometry is part of output identity. Warmup overhead cannot be cut by enlarging chunks without changing cached values; any rebuild must keep the installed 30/60 geometry. Parallel workers remain safe (T1: identical payloads).

## Tasks (adoption phase, owner-approved 2026-12-01)

- [ ] T6 [S1,S2] Native packaging: crate source + built pyd + SHA-pinned fail-closed loader under `backend_nautilus/native/` (not cache-hashed); `volume_profile.py` switches its three internal classes to the Rust ones and the fused publication; Python implementations stay as the parity reference. Hashed edit authorized by L6.
- [ ] T7 [S2] Deferred semantic fixes bundled: `actor_planner.py` native mapping for `value_area_state_*`; `oi_tracker_actor.py` percentile range fix. RED tests first; independent behaviors, own commits.
- [ ] T8 [S1] Permanent randomized Python-vs-Rust parity test in `backend_nautilus/tests` (fast, every suite run).
- [x] T9 [S2] Ladder: PR gates 189 passed GATE_PASS; determinism selection 98 passed; final 7d A/B vs pristine master on 2 fixtures, 2 alternated pairs each: byte-identical trades/equity (94 and 240 trades) with medians 894.8->708.7 s (-20.8%) and 888.5->677.8 s (-23.7%); legacy probe 2 passed; parent spot check 23 passed; independent verifier: no code blockers, items 1-4 met by inspection with path:line evidence (its own pytest run was environment-blocked; parent probes stand), advisories: Ubuntu-only retired workflow recipes cannot load the Windows pyd; two Nautilus fixes share one commit. Broad suite first run: 8,202 passed, 6 failed (single root cause: native classes not picklable broke cache-build checkpoint resume). Fixed in `60b096b1` (deterministic __getstate__/__setstate__, shared-tracker identity preserved, repinned pyd eb9988b9..., code_hash c179840c224bf59c; 39 checkpoint+parity tests green). Repin spot: 2d replay byte-identical to the known control digests; gates re-run GATE_PASS; broad suite re-run on 60b096b1: 8,211 passed, 0 failed, 57 skipped.
- [x] T9 complete. 
- [ ] T10 STOP: present evidence; the owner separately decides rebuild (~13-16 h, 8 workers, 30/60 geometry), merge and deploy. Installed cache files are not deleted; rollback revalidates them.

## Log

- L1 (owner, verbatim): "no importa si nos demoramos mucho tiempo. La cuestión es disminuir el tiempo, siendo eficientes, siendo óptimos, y sin perder ni olvidar los objetivos del programa... deberíamos optimizar el tiempo de cacheo, porque invertir cuatro días sin interrupción en un cacheo de datos es algo un poco inviable. Estos dos pendientes graves tenemos disminuir el tiempo del backtesting y disminuir el tiempo del cacheo."
- L2 (owner): approved "Sí, las dos (Recomendado)": Rust VP stage A plus cache measurement, both isolated, rebuild only after approving numbers.
- L3 (facts): installed `cache_build_report.json`: 39 days (2026-07-25..09-01) took 70,750 s ≈ 19.65 h ≈ 30.2 min/day, 135.6M ticks, with 60-day warmup per 30-day chunk. Historical 181 days ≈ 39 h ≈ 12.9 min/day (larger range amortizes warmup better). Build CLI already has `--workers` (default min(8, cpu)), atomic per-day saves, checkpoint/resume (loss bounded to ~1 day with a valid checkpoint), and serial-vs-parallel payload-equality tests. Host: i5-13500, 14 cores/20 threads, 64 GiB. Rust toolchain present at `~/.cargo/bin` (gnu target); PyO3 0.27.2 used by the prior PoC.
- L4 (prior Rust campaign): only VP kernels were ported; phase B was bit-exact over 709M registry writes (needed CPython>=3.12 Neumaier `sum()` replication); fused C gave −28%/−33% on two windows; failures came from non-native inputs (numpy.float32, NaN) — closed by a typed fail-closed contract. NO_GO was insufficient gain vs cache invalidation, not fidelity.
- L5 (owner): "Adoptarlo igual, con plan de integración (Recomendado)" — adoption approved subject to the integration plan.
- L6 (owner, authorization): "Apruebo implementar, pero el rebuild lo decido yo después" — authorizes editing exactly `backend_nautilus/indicators/general/volume_profile.py`, `backend_nautilus/backtest/actor_planner.py`, `backend_nautilus/indicators/general/oi_tracker_actor.py` on this isolated branch, acknowledging the 300 installed cache days stop being reusable on deploy (recoverable by rollback; files not deleted). Rebuild, merge and deploy are a SEPARATE owner decision after evidence (T10).
- L8 (standing clarification for every worker): the CLAUDE.md rule "Nunca hacer build después de cambios" refers to the FRONTEND bundle (npm build) of the operational checkout. It has never applied to compiling the native crate in this isolated worktree: `cargo build/test` inside `backend_nautilus/native/` is authorized and REQUIRED for this program. Do not stop for that rule.
- L7 (owner, 2026-12-01): "dime que otra parte del motor de backtesting, indicadores o motor de cacheo podemos migrar a rust... la migración es valida solo cuando nos ayuda a disminuir el tiempo de backtesting y cacheo sin perder fidelidad ni determinismo... tenemos que migrar todo lo que me recomiende para luego realizar un solo cacheo." Phase 2 adoption wave authorized: BarStats, OHLCV, VWAP, Delta+CVD calculators, each gated by byte-identical real A/B; single rebuild at the end covers everything; Lab stays on 7e5a984f meanwhile. Judgment Day launched over the merged session range 74e1365c..e3f2b9f3 (judges A/B running).

## Tasks (phase 2 wave)

- [ ] T11 BarStats calculator to Rust (hashed: indicators/general/bar_stats.py + bar_stats_actor.py bindings), differential oracle, real A/B byte-identical and not slower.
- [ ] T12 OHLCV calculator to Rust, same gates.
- [ ] T13 VWAP to Rust, same gates.
- [ ] T14 Delta + CVD to Rust, same gates.
- [ ] T15 Revisit the VP per-tick batched crossing with a REAL A/B (synthetic said slower; decide on replay evidence).
- [ ] T16 Final combined A/B + suite + Judgment Day for the wave; then STOP: single owner-ordered rebuild covering everything.

## Post-judgment delivery

- [ ] T17 [S2,S5] Remove the native loader's global temporary-file sweep without weakening verified loading; verify PR #305 at the new exact head. Route: parent implementation and independent verifier. Risk: items 2, 4. Commit: pending.
- L9 (owner, verbatim): "ok contijua resuelve y cumple los objetivos establecidos"
- Delivery evidence: 307f0cf5 loaded in 12/12 fresh parallel imports, but in private test storage its prefix/age sweep deleted a file never created by the loader. The replacement holds a Windows read handle denying write and replacement from hashing through native module creation and execution. Focused RED: 3 failed. GREEN: 22 passed, including four fresh subprocesses importing the pinned artifact while another process holds the read handle; fixture-owned temporary paths unchanged. Independent static verification found no blocker; its linked-worktree runtime probes were unavailable. Artifact and candidate cache identity `71d97a5112bbd6be` are unchanged. Implementation slice is `backend_nautilus/native/vp_native.py`, its tests and usage README; this does not change the terminal Judgment Day verdict or authorize a cache rebuild.

