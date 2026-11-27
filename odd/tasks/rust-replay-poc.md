# Rust PoC for Nautilus Replay acceleration

Experimental, isolated investigation (worktree `rust-poc`, branch `exp/rust-replay-poc`, base `ba68cf0c` = code used by the active cache rebuild, code_hash `ccbd18b643bcba36`).
No production integration is authorized. Output: GO/NO-GO report `RTB_FLOW_RUST_POC_RENDIMIENTO_FIDELIDAD_RESULTADOS.md`.

## Specs

- S1 Active cache protection: "No detener ni reiniciar constructores de caché." "No modificar el worktree utilizado por esos procesos." "No escribir en los directorios de caché existentes." "No ejecutar benchmarks pesados si compiten con procesos operativos." "No alterar el entorno Python productivo." "No instalar dependencias en el entorno de producción." Active build: PIDs 655604 / 342020, worktree `../cache-rebuild`, inputs `master/results/cache300_build_20260101_20260331_a2/input_view` (read-only), venv `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus` (use read-only, never pip install into it).
- S2 Isolation: "La PoC debe residir en un worktree o directorio experimental independiente." All PoC artifacts under `rust-poc/experiments/rust_poc/` (code, results, binaries). No edits to any hashed file (`backend_nautilus/indicators/general|orderflow|technical/`, `registry/adapter.py`, the 12 `_HASHED_SPECIFIC_FILES`, `backtest/config.py`). "No manipular manualmente el `code_hash` para forzar compatibilidad."
- S3 Phase 0 profile: "Número de llamadas. Tiempo acumulado dentro de la función. Tiempo del Replay completo correspondiente a ella. Porcentaje real sobre el tiempo total. Tamaño típico de sus estructuras de entrada." "No confundas tiempo inclusivo de `cProfile` con tiempo exclusivo ni con tiempo de reloj sin instrumentación."
- S4 Amdahl gate: "`Speedup_total = 1 / ((1 - p) + p / s)`" "Si el límite teórico es demasiado bajo, descarta la migración antes de escribir código." Decision table: "< 10 % → NO_GO; 10–20 % → GO_CONDICIONAL; ≥ 20–25 % → GO_CANDIDATE". Only one candidate (Volume Profile first, BarStats alternative). Else `STOP_PRE_POC`.
- S5 Parity: "`PARITY_EXACT_PASS`" — floats bit-exact, same tie-breaks (VPOC tie favors lower price), same summation order (total volume sums dict values in insertion order). No tolerances.
- S6 Microbenchmark must include "Preparación de argumentos. Conversión de estructuras. Cruce Python–Rust. Ejecución del cálculo. Reconstrucción de los resultados Python."
- S7 Replay comparison via `scripts/benchmark_nautilus_replay.py`, 3 alternated pairs, 3 days first, injection only via experimental bootstrap with explicit proof of substitution; byte-identical trades.json/equity.json, registry write hashes.
- S8 Report `RTB_FLOW_RUST_POC_RENDIMIENTO_FIDELIDAD_RESULTADOS.md` sections A–L; "No registrar como PASS aquello que no se ejecutó." 300-day numbers labeled `PROYECCIÓN_NO_VALIDADA`.

## Tasks

- T1 S1,S3,S4 — Phase 0: current-code profile of VP/BarStats kernels on a short real window (low-overhead timers, one extra process), Amdahl bound, selection matrix. Route: parent (worker attempts did not execute). DONE. Commit: see L10
- T2 S2,S5,S6 — (only if T1 passes gate) Rust toolchain in user profile, PyO3 kernel, differential parity, microbenchmark. Route: parent. DONE. Commit: see L10
- T3 S7 — (only if T2 shows gain) integrated paired Replay. Route: parent. DONE. Commit: see L10
- T4 S8 — Report + decision. Route: parent. DONE (NO_GO compute-only). Commit: see L10

## Log

- L1 User request (2026-11-25): "RTB-FLOW — PRUEBA DE CONCEPTO RUST PARA ACELERACIÓN DEL MOTOR DE BACKTESTING" full spec §1–§23 (in conversation); key line: "Prefiero un NO-GO temprano y bien fundamentado que una migración Rust de varias semanas que solamente reduzca un 3 % el tiempo total."
- L2 Env (2026-11-25 ~19:20): 14 cores/20 threads i5-13500, 63.8 GiB RAM (23 GiB free), C: 64 GiB free, CPU ~55 % busy. Python 3.14.4 MSC AMD64, nautilus_trader 1.227.0. NO rustc/cargo/rustup and NO MSVC Build Tools installed. Cache build alive: checkpoints 18:54 (p1) / 19:16 (p2).
- L4 Parent decision (S1 interpretation, 2026-11-25): a single replay process for the Phase 0 PROFILE (1 of 20 threads, ~3 GiB of 23 GiB free, no shared files, cache builds are single-threaded and memory-guarded at 6 GiB free) is NOT a heavy competing benchmark; it is allowed with a guard: abort if free RAM < 12 GiB or if either cache checkpoint file's mtime (stat only, never open) is older than 45 minutes (normal cadence ~20–25 min per simulated day), checked every 5 minutes. A checkpoint file disappearing is NOT an abort reason by itself if a day artifact appeared in the same cache dir (chunk completion deletes it). Profile SHARES tolerate host noise; paired wall-time benchmarks (T3) stay deferred until the cache builds finish.
- L5 T1 DONE (parent, job-1): OFF 1,902.9 s / ON 1,946.7 s, trades+equity sha256 identical; portable VP kernels p=0.336 (compute 14.5 %, classify_shape 7.7 %, scan_node_candidates 4.8 %, check_touched 4.3 %, nearest_from_candidates 2.3 %); BarStats mostly dict building. Gate passed → VP Design A, compute first. Evidence: experiments/rust_poc/results/phase0_profile.md. CPython 3.14 sum() of floats is Neumaier-compensated (sum([1e16,1.0,-1e16]) == 1.0).
- L6 T2 DONE (parent): rustc/cargo 1.100.0 x86_64-pc-windows-gnu (user profile, no MSVC), pyo3 0.27.2 + generate-import-lib, crate experiments/rust_poc/rtb_rust_poc, .pyd in experiments/rust_poc/build. Parity PARITY_EXACT_PASS: 3,613 cases / 7,372 comparisons (unit edge cases, 3,000 seeded random profiles, 300,000 real 2026-03-09 aggTrades with 4h resets), CPython-sum fuzz 200k arrays bit-exact, identity of vpoc/vah/val objects kept, 0 fallbacks, deterministic. Micro (include_profile=False): speedup 3.4x@8, 7.3x@128, 9.0x@256, 8.5x@512, 9.5x@1024 levels, Python adapter glue ~0.6-2.2 us/call; Rust core ~40 ns/level dominated by PyO3 dict reads. Projected Replay saving compute-only (p=0.145, s~8.5): ~12.8 % (projection). Evidence results/t2_parity.json, t2_bench.json. T3 injection: root sitecustomize.py (experimental branch only) with RUST_POC_INSTALLED / RUST_POC_CALLS markers.
- L7 T3 attempt 1 (20:38): L4 guard tripped at 10 min (free RAM 12.54 GiB) because two external flutter_tester processes (~9.5 GiB) started; benchmark children stopped, no artifacts; cache checkpoints still advancing (20:32/20:43). Relaunch waits (bounded 8 h) until free RAM >= 16 GiB for 10 consecutive minutes; guard unchanged.
- L8 T3 attempt 2 (20:58–21:3x): guard tripped on p2 checkpoint age 50 min, but the builder was healthy: p2 is now in its SAVED range (days 2026-05-31..06-03 written 19:25–20:43, ~20–30 min each, larger days slower) and CPU time advanced 10 s per 10 s at 21:33. The mtime threshold was a false positive. Guard replaced (parent decision, superseding L4's 45-min rule): RAM >= 12 GiB; each builder PID alive with CPU time advancing between 5-min checks (or exited after chunk completion); checkpoint age <= 120 min. Liveness by CPU progress is a stricter stall signal than file age.
- L9 T3 DONE (job-5): fidelity pair with --hash-registry PARITY_OK (709,061,630 registry writes, same sha256 8a9e46f1…cbebc0; trades/equity/stable metrics identical, 27 trades) −9.8 %; timing pairs −9.6 / −5.1 / −9.0 % (median −9.0 %), baseline spread 1,279–1,404 s; RUST_POC_CALLS compute=1,856,878 fallbacks=0 on every candidate. T4 report: experiments/rust_poc/RTB_FLOW_RUST_POC_RENDIMIENTO_FIDELIDAD_RESULTADOS.md, decision NO_GO for compute-only; optional bounded follow-up (remaining VP kernels in one call, cut <15 %) is an owner decision.
- L10 Commit d447c39f on exp/rust-replay-poc holds T1–T4 code, scripts, crate and report. Result evidence under experiments/rust_poc/results/ is gitignored by the repo-wide results/ rule and stays on disk in the rust-poc worktree; the .pyd build output is ignored.
- L3 Historical (odd/tasks/replay-speed-and-l2-continuity.md:26): actor callback shares VP 45.7 %, BarStats 21.3 % (denominator = timed callbacks, ~84 % of run); later VP gains −14.0 % / −8.3 %, BarStats/VP phase −5.2 % → current shares unknown, must be remeasured.

- Fase final: ver `odd/tasks/rust-vp-fusion.md` y `experiments/rust_poc/RTB_FLOW_RUST_POC_FASE_FINAL_RESULTADOS.md`. INCONCLUSIVE: mapa estático, sin candidato compilado, sin tests ni Replay nuevos. Evidencia previa preservada.

- Excepción del owner: fuentes fusionadas y harness A/B/C preparados bajo final/, no compilados. PAUSADO_POR_RECURSOS; ver experiments/rust_poc/RTB_FLOW_RUST_POC_DECISION_FINAL.md.

- Build controlado en primer plano: timeout 30 s, sin DLL ni reintento; 2 tests de oráculo pasaron, comparación C pendiente.

- 2026-11-26: C compilado (28,6 s, -j1 idle) y paridad A=B=C en tests + 300k ticks reales; micro 12-17x vs A, 6-8x vs B en publicación completa. Pendiente: tests de install()/publicación/fronteras y Replay A/B/C tras cacheo.

- Job-7 completado: 23,80 % vs Python, 18,62 % vs B. Revisión + contraprueba NaN: NO_GO_FIDELITY para C medido. Ver decisión final.

- C2: reproducción histórica 12/2020 diferencias, parche de mínimo estricto en la rama; ver odd/tasks/rust-c2-fidelity.md y RTB_FLOW_RUST_POC_CORRECCION_FIDELIDAD_RESULTADOS.md. Compilación pendiente de RAM.

- C2: job-8 completado con paridad observada y 27,94 % mediano; job-9 arrancado sobre 12–21 marzo.

- Job-9 y revisión cerrados: 32,67 % mediano en 10 días; NO_GO_FIDELITY para C2 como reemplazo general (tipos numéricos no nativos).

- Variante D: dispatcher híbrido aislado + C2 conservado. Gate diferencial falló por lectura anticipada de shape frente a mutación intermedia; sin Replay D. Decisión NO_GO_FIDELITY: experiments/rust_poc/RTB_FLOW_RUST_HYBRID_FINAL_VALIDATION.md.

- 2026-11-27 — CLOSED_NO_GO por decisión del owner. Inicio: perfilado noviembre 2026 y B (8,99 %); C fusionado y rechazo NaN; C2 corrige NaN (27,94/32,67 %), revisión independiente y Judgment Day detectan incompatibilidad NumPy; D resuelve esos casos por fallback pero falla el orden observable al mutar el perfil, sin Replay D. Informe oficial: experiments/rust_poc/RTB_FLOW_RUST_CAMPAIGN_FINAL_CLOSURE.md. Inventario y copia local verificados; sin nuevas pruebas. Commit de cierre: el que introduce dicho informe (git log --diff-filter=A --format=%H -- experiments/rust_poc/RTB_FLOW_RUST_CAMPAIGN_FINAL_CLOSURE.md).
