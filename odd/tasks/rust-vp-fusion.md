# Volume Profile fusion — final isolated experiment
Branch exp/rust-replay-poc; preserve 414f4206 and all existing results. No production edits.
## Specs
S1 «Preserva los resultados originales y no sobrescribas los benchmarks de la primera PoC.» New sources and evidence only, under experiments/rust_poc/final/.
S2 «No significa que debas ejecutar las cuatro funciones Rust en todas las publicaciones.» Fuse trade publications only; canonical kline caches, close/reset, taps and mutable object behavior unchanged. Preserve CPython compensated sum and exact ordering; no fast math.
S3 «No utilizar tolerancias arbitrarias en el veredicto final.» Differential tests for all named edge cases, seeded random, real data and temporal/cache boundaries. Exact float bits and publication structure. Compare Python A, previous Rust B, fused C incl. conversion, allocation, traversals, return and total.
S4 «Si existe competencia significativa por CPU o RAM, aplaza los benchmarks intensivos.» No heavy runs with active contention; never alter cache or external processes. Separate fidelity and timing, fresh alternating pairs, March 9–11 scenario. Registry, orders/fills and economic artifacts.
S5 «Si la mediana de la mejora del Replay completo frente a Python es inferior al 15 %, cerrar la línea Rust con `NO_GO`.» Any favorable decision requires independent verification and Judgment Day; report uncertainties, cost and conditional next steps, no production actions.
## Tasks
T1 S1–2 map and bound — parent
T2 S1–2 implement isolated fused kernel and publication adapter — worker
T3 S3 differential harness and A/B/C microbench — worker
T4 S4–5 controlled replay if eligible and final report — parent
## Log
Baseline 414f4206, clean worktree, previous results on disk. Builders 655604/342020 present. Volume_profile.py:1138–1164 shares sorted levels for three trade profiles. Per full publication, six redundant volume-list extractions and three duplicate scans of interior extrema removable; B already crosses once per TF, not four times. Kline selection uses cached candidates (618–625); no historic recomputation. Prior exclusive upper bound for named functions (282.7+149.1+93.9+45.3)/1946.7=29.33%, strictly overstates accessible fraction: nearest includes kline work; naked tracking excluded. Actual fused gain unmeasured.

- Reopened by owner on 2026-11-26: «No necesitas detener Lab para compilar el componente experimental independiente.» Source and tests permitted now. One controlled experimental release build only after path, pressure and process-tree cap verification; no full Replay until verified successful cache completion. No service, production, cache changes or publishing. Latest report RTB_FLOW_RUST_POC_DECISION_FINAL.md.
