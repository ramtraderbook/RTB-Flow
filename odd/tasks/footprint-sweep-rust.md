# Footprint and Sweep native prototypes

Isolated Rust experiments for the two most expensive remaining Nautilus actors, following the BarStats ladder. Worktree `.worktrees/footprint-rust`, branch `exp/footprint-rust` from master `d9d5beb9`. No production binding, cache-hashed edit, merge, rebuild or Lab change is authorized by this document.

## Specs

- S1 (owner, verbatim): "Sí, Footprint primero; Sweep después" — "Prototipo aislado de Footprint; si gana con paridad exacta, sigo con Sweep antes de pedirte integrarlos juntos."
- S2 Evidence basis: real-day profile 2026-08-01 on master `d9d5beb9` (`results/actor_profile/` in `.worktrees/barstats-native-integration`): plain wall 122.1 s; FootprintActor 20.65 s (16.3%), SweepActor 15.61 s (12.3%). `footprint._build_profile` runs 393,900 times per day (full rebuild per publish).
- S3 Fidelity (CLAUDE.md): exact equality of every value the unchanged actor publishes, in the same order and cadence, including checkpoint pickle continuation. No change to `backend_nautilus/indicators/orderflow/*` during the experiment (hashed). Python classes remain the oracles.
- S4 Gate to propose integration: exact ordered actor stream (synthetic oracle with boundaries, seeding and checkpoint), then fresh Replay and scratch Cribado on the manifest-verified Aug 1/4 pilot copies with byte-identical outputs and a repeatable wall-time reduction. Any integration needs itemized owner authorization for the hashed files.

## Tasks

- [ ] T1 [S1,S3] Footprint: isolated native calculator under `experiments/footprint_rust/` with a runtime swap of `FootprintActor._calc`, an ordered actor-stream oracle (seeded synthetic ticks, kline seeding, period close/open, naked VPOC tracker, checkpoint) and a synthetic timing. Route: bounded worker.
- [ ] T2 [S4] Footprint real-data pilot (Aug 1/4 Replay pairs, Aug 1–2 scratch Cribado and resume). Route: parent.
- [ ] T3 [S1,S3] Sweep: same as T1 under `experiments/sweep_rust/`. Route: after T2 verdict.
- [ ] T4 [S4] Sweep real-data pilot. Route: parent.
- [ ] T5 Combined integration proposal to the owner (itemized hashed files, cache impact, evidence).

## Log

- L1 (owner, verbatim): "si vamos!! y luego peefil de loa demas paea confirmae na migración"
- L2 (owner choice): "Sí, Footprint primero; Sweep después"
- L3 Real-day ranking (2026-08-01, 399,219 ticks): Footprint 16.3%, Sweep 12.3%, Volume Profile glue 11.9%, PriceLevels 7.1%, Aggressive 6.2%, VWAP multiperiod 5.4%, OHLCV 5.2%, Imbalance 4.7%, BarStats (native) 4.6%. Engram #15633.
- L4 (standing clarification, as in rust-vp-and-cache-speed.md L8): the CLAUDE.md rule "Nunca hacer build después de cambios" refers to the operational FRONTEND bundle (npm build) of the operational checkout. It does not apply to compiling the experimental Rust crate in this isolated worktree: `cargo build/test --offline --locked` under `experiments/footprint_rust/` (and later `experiments/sweep_rust/`) is authorized and REQUIRED by T1/T3. Do not stop for that rule.
