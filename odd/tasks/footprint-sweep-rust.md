# Footprint and Sweep native prototypes

Isolated Rust experiments for the two most expensive remaining Nautilus actors, following the BarStats ladder. Worktree `.worktrees/footprint-rust`, branch `exp/footprint-rust` from master `d9d5beb9`. No production binding, cache-hashed edit, merge, rebuild or Lab change is authorized by this document.

## Specs

- S1 (owner, verbatim): "Sí, Footprint primero; Sweep después" — "Prototipo aislado de Footprint; si gana con paridad exacta, sigo con Sweep antes de pedirte integrarlos juntos."
- S2 Evidence basis: real-day profile 2026-08-01 on master `d9d5beb9` (`results/actor_profile/` in `.worktrees/barstats-native-integration`): plain wall 122.1 s; FootprintActor 20.65 s (16.3%), SweepActor 15.61 s (12.3%). `footprint._build_profile` runs 393,900 times per day (full rebuild per publish).
- S3 Fidelity (CLAUDE.md): exact equality of every value the unchanged actor publishes, in the same order and cadence, including checkpoint pickle continuation. No change to `backend_nautilus/indicators/orderflow/*` during the experiment (hashed). Python classes remain the oracles.
- S4 Gate to propose integration: exact ordered actor stream (synthetic oracle with boundaries, seeding and checkpoint), then fresh Replay and scratch Cribado on the manifest-verified Aug 1/4 pilot copies with byte-identical outputs and a repeatable wall-time reduction. Any integration needs itemized owner authorization for the hashed files.

## Tasks

- [x] T1 [S1,S3] Footprint: isolated native calculator under `experiments/footprint_rust/` with a runtime swap of `FootprintActor._calc`, an ordered actor-stream oracle (seeded synthetic ticks, kline seeding, period close/open, naked VPOC tracker, checkpoint) and a synthetic timing. Route: bounded worker.
- [x] T2 [S4] Footprint real-data pilot (Aug 1/4 Replay pairs, Aug 1–2 scratch Cribado and resume). Route: parent. Commit `b1c70fd1` (prototype) + harness; job 189 on master `d9d5beb9` tree.
- [x] T3 [S1,S3] Sweep: same as T1 under `experiments/sweep_rust/`. Route: after T2 verdict.
- [x] T4 [S4] Sweep real-data pilot. Route: parent.
- [ ] T5 Combined integration proposal to the owner (itemized hashed files, cache impact, evidence).

## Log

- L1 (owner, verbatim): "si vamos!! y luego peefil de loa demas paea confirmae na migración"
- L2 (owner choice): "Sí, Footprint primero; Sweep después"
- L3 Real-day ranking (2026-08-01, 399,219 ticks): Footprint 16.3%, Sweep 12.3%, Volume Profile glue 11.9%, PriceLevels 7.1%, Aggressive 6.2%, VWAP multiperiod 5.4%, OHLCV 5.2%, Imbalance 4.7%, BarStats (native) 4.6%. Engram #15633.
- L4 (standing clarification, as in rust-vp-and-cache-speed.md L8): the CLAUDE.md rule "Nunca hacer build después de cambios" refers to the operational FRONTEND bundle (npm build) of the operational checkout. It does not apply to compiling the experimental Rust crate in this isolated worktree: `cargo build/test --offline --locked` under `experiments/footprint_rust/` (and later `experiments/sweep_rust/`) is authorized and REQUIRED by T1/T3. Do not stop for that rule.
- L5 T1 evidence (`b1c70fd1`): native `build_profile`/`build_scalars` (CPython `sum`, first maximum in price order, identical value-area loop, key objects reused) under a `FootprintCalculator` subclass that keeps state, history, seeding, naked-VPOC tracking and pickling in Python; empty/zero-volume buckets fall back to Python. Oracle drives the real `FootprintActor.on_trade_tick/_publish_live_indicators/on_bar`: 20,000 synthetic ticks, 769,316 ordered writes identical uninterrupted and after a mid-stream checkpoint through `state_checkpoint._Pickler` (plain `pickle` cannot serialize the lambda `defaultdict` of either class); synthetic actor median 16.50→11.61 s (−29.6%).
- L6 T2 evidence (job 189, manifest-verified Aug pilot copies, diagnostic YAML reading `footprint_poc_delta_live_5m` and `footprint_vpoc_live_15m`, both met and not met): Aug 1 Replay median 57.03→47.80 s (−16.2%), Aug 4 116.16→94.21 s (−18.9%), native lane faster in all four timed pairs; observed pairs equal in ordered writes (5,738,671 / 6,474,889), 47/50 entries and trades, 133/132 `OrderFilled` events, metrics, ledgers, equity and execution evidence. Aug 1–2 scratch Cribado one uninterrupted pair 299.99→277.39 s (−7.5%), 576 snapshots identical (excluding `metadata.cache_dir`); controlled stop after the day-1 checkpoint and fresh-process resume at Aug 2 exact in both lanes; staged inputs intact.
- L7 T3 evidence (Sweep): native `analyze_window` (100 ms window, CPython `sum`/`round`), `window_stats` and `percentile_stats` under a `SweepDetector` subclass that keeps detection state, debounce, snapshots, follow-through and pickling in Python; `add_trade` passes the deque directly instead of a per-tick list copy. RED (module missing) then GREEN; helper parity over 20,000 random windows. Actor oracle (real `SweepActor.on_trade_tick/on_bar`, synthetic bursts): 40,000 ticks, 370,324 ordered writes identical uninterrupted and after a production-pickler checkpoint, 10,578 publishes with an active sweep; synthetic median 1.975→1.666 s (−15.6%).
- L8 T4 evidence (job 191, same pilot copies; diagnostic YAML `sweep_count_5m > 20` and `sweep_count_15m > 0`, condition 1 met and not met): Aug 1 Replay median 50.98→44.99 s (−11.8%), Aug 4 108.85→94.38 s (−13.3%), native lane faster in all four timed pairs; observed pairs equal in ordered writes (3,419,286 / 4,335,344), 50/50 entries and trades, 148/129 `OrderFilled` events, metrics, ledgers, equity and execution evidence. Aug 1–2 scratch Cribado one pair 290.41→276.89 s (−4.7%), 576 identical snapshots, exact checkpoint resume in both lanes; inputs intact.

