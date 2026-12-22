# L2 zone trigger — feasibility study

Tests whether an order-book (L2) trigger at structural zones adds edge over the same zone without a trigger.
Branch `research/l2-zone-trigger` from `origin/master` 6b0db5c1, worktree `.worktrees/l2-zone-trigger`.
Research only: no Cribado-hashed file is edited, nothing is promoted, no service is restarted.

## Specs

- S1 — Strategy shape, owner's words: «data L2 como gatillo, para tomar la decisiones de apertura pero evaluando en zona de interés como VAl VAh o VPOc.... y sosteniento algunos minutos para conseguir ganar sobre las comisiones». Zones are the prior complete UTC day's VAH, VAL and VPOC as Setup Lab `vp_levels` computes them (`profile_levels`).
- S2 — Backtest scope, owner's words: «como manejamos el backtesting? en especial backtesting data L2 (ordeness pasivas y agresivas)». Passive orders come from the reconstructed `@depth@100ms` book; aggressive orders come from aggTrades.
- S3 — L2 window features. A new module `backend_nautilus/analysis/setup_lab/l2_windows.py` reads raw L2 for a list of `[start_ms, end_ms]` windows from absolute `--l2-root` directories and returns one row per second with:
  - `ts_ms`, `mid`, `spread_bps`;
  - bid and ask depth (BTC) within 5, 10 and 25 bps of mid, and the imbalance `(bid - ask) / (bid + ask)` for each band;
  - the largest resting level per side within 25 bps: price, quantity and age in seconds;
  - per side, the change in 10 bps depth over the trailing 10 s and 60 s;
  - `usable`: false when the window has a declared gap, a cold start, a failed U/u/pu continuity check, an empty or crossed book.
  Rows with `usable = false` never produce a trigger. Each window warm-starts from checkpoints and is read in chunks of at most 20 minutes; a whole day is never loaded at once. Reuse by import only: `backend/recorder/depth_l2_reconstructor.py`, `backend/recorder/depth_l2_gaps.py`, the book-shock reader in `backend_nautilus/analysis/book_shock/runner.py`, and the depth trackers under `backend_nautilus/indicators/depth/`. Features at second `t` use only data with timestamp `<= t`.
- S4 — One-day benchmark. Run S3 on the real historical root `D:/RTB-Flow/results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw` for 2026-10-05, over 3-minute windows ending at each 1m close where the bar's high/low range contains a prior-day VAH, VAL or VPOC. Report window count, wall time, rows per second, peak RSS, usable-row fraction, and output Parquet size. Output goes under `D:/RTB-Flow/results/setup_lab/l2_zone_trigger_bench/`.
- S5 — Family `l2_zone_trigger` (frozen before any result is seen):
  - Zone event: a 1m bar whose range contains the level. LONG at VAL, SHORT at VAH; at VPOC, LONG when the bar opened above it and SHORT when it opened below.
  - Variants, evaluated on the 60 s before the 1m close, entry at the next 1m open: `none` (control); `absorb` (aggressive volume against the trade side in the top design quintile while own-side 10 bps depth keeps at least 70% of its level 60 s earlier); `pull` (opposite-side 10 bps depth falls at least 30% in 60 s); `stack` (own-side 10 bps depth rises at least 30% in 60 s); `imbalance` (10 bps imbalance at least 0.3 in the trade direction); `absorb_pull` (both).
  - Exits: target 30 or 45 bps, stop 15 or 20 bps, timeout 15, 30 or 60 minutes; stop-first on same-bar ambiguity.
  - Costs: taker 13 bps round trip and maker entry with fill rule `cross`.
  - Windows: design 2026-06-18..2026-09-30, holdout 2026-10-01..2026-12-13.
  - Existing families' outputs stay byte-identical.
- S7 — Feature build for the study. A resumable builder computes the S3 features for every S5 zone-event window of a date range, one Parquet per UTC day, under an output directory outside the worktree. Overlapping or adjacent windows of a day are merged before reading, so no second is reconstructed twice. Days run in parallel with `--workers`; a day already built with the same inputs is skipped. Each day needs at least 120 s of feature history before the first decision second of a window. The family reads this directory and never reconstructs L2 during the screen.
- S6 — Verdict rule (frozen): the L2 line continues only if some non-control variant is a Setup Lab survivor, or beats the `none` control of the same zone, side and exit by at least 13 bps gross in both windows with at least 30 holdout trades. Otherwise the intraday L2 line is closed and neither the full 1 s tape nor the event-driven strategy mode is built.

## Tasks

- [x] T1 — S3, S4 — writer `gentle-ai-worker` — commit: `feat(setup-lab): add causal L2 window features` on this branch
- [ ] T2 — S5, S7 — writer `gentle-ai-worker`, after T1 — commit: pending
- [ ] T3 — S5, S6 — run both windows, verdict per S6 — parent — commit: pending

## Log

- L1 (owner, 2026-12-22, verbatim): «hola, verifica el contexto de esta chat, mi necesidad y la recomendacion final y si estas de acuerdo pues procede con la implementacion!! sino estas pues me avisas!! analiza la idea y la mejoras para alcanzar mi objetivo!!»
- L2 (parent): the no-L2 zone baseline already exists and is null: Setup Lab `vp_levels`, `mp_structure` and `footprint` had 0 survivors and about −2..+4 bps holdout gross (PRs #404–#406). It serves as the control; no new baseline study is run.
- L3 (parent): the S5 variants and thresholds were chosen by the parent, not taken from the owner's own DOM patterns. The owner may amend them before T2 runs; after T3 starts they are frozen.
- L5 (T1 evidence, 2026-10-05 on the historical root): 83 three-minute windows, 15,023 rows, 99.63% usable, 869.5 s wall (17.3 rows/s), peak RSS 1.54 GiB, 1.29 MiB Parquet. 83 × 181 = 15,023, so overlapping windows were reconstructed more than once; S7 adds merging and per-day parallelism. Spot check by the parent: 6 tests passed. Risk: none (new files and one docs section).
- L4 (explorer evidence): VA rejections were ~5.6/day and VPOC ~7.1/day on 5m in 2020–2023, so ~180 L2 days give on the order of 1,000+ events per zone type. Historical L2 is uncertified; native roots have no declared-gap reports.
