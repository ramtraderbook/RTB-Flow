# Proposal — Paso 6 Familia B: Walk-Forward Optimization SPIKE (fixed params)

**Change:** `paso6-wfo-spike`
**Phase:** Propose
**Status:** Draft for review
**Artifact store:** hybrid (engram `sdd/paso6-wfo-spike/proposal` + this file)

---

## 1. Problem & product value

### The trading problem

RTB-Flow promotes YAML strategies through a ladder: Cribado screening → fresh Replay
Nautilus (VALIDATED) → paper → real capital. A strategy can look excellent on a single
backtest window and still be **overfit**: its edge lives only in the exact slice of history
it was measured on. If such a strategy reaches paper/real, it bleeds money because the
"edge" was noise fitted to one regime.

**Walk-Forward Optimization (WFO)** is the standard defense: split history into consecutive
in-sample (IS) / out-of-sample (OOS) folds, and check whether performance *survives* on the
OOS data the strategy never "saw". A strategy that decays sharply from IS to OOS is a red
flag before any capital is risked.

WFO belongs to **Familia B** of the Paso 6 robustness plan (`docs/PASO6_ROBUSTNESS_PLAN.md`
§3, §9). Familia A (Monte Carlo / bootstrap / what-if / DSR / PBO post-processors over
existing `trades.json`) was just completed and merged to master — **zero fidelity risk**
because it never touches the engine.

### Why a SPIKE, and why now

Familia B is categorically different from Familia A: **it requires fresh Nautilus replays**.
Cribado (cache) PnL is forbidden here — the fidelity rule (`CLAUDE.md` § Fidelity) demands
tick-by-tick `nautilus_trade_fill` fills for any PnL that gates promotion. That makes the
fresh-replay-per-fold orchestration the **fidelity-critical, cost-heavy unknown** of the
whole family.

Full Fase 6B compounds this risk: WFO with 6 folds × 30 Optuna trials = **~180 fresh replays
per strategy** (`docs/PASO6_ROBUSTNESS_PLAN.md` §3). Building that on top of an unproven
orchestration seam is reckless. So we **de-risk the dangerous part in isolation first**:

> Prove that we can drive fresh `nautilus_trade_fill` replays per fold, collect IS/OOS
> metrics, enforce every fidelity guard, and bound the cost — with **FIXED strategy params
> and NO Optuna** — before a single line of parameter-search machinery is written.

The product value of the spike is a **trustworthy WFO verdict primitive**: a small,
auditable tool that tells Ramiro "this strategy's OOS performance survives / decays / dies"
using only fidelity-correct fills. Everything expensive and speculative (Optuna, multi-
strategy, MCPT) is deferred until the seam is proven cheap-to-reason-about and safe.

---

## 2. Scope of this change

A **3-fold, fixed-parameter WFO spike** implemented as a new module
`backend_nautilus/analysis/wfo/`, sibling to the existing Familia A `stats/`. It reuses
Familia A's `loader.py::load_run` and the `contracts.py` dataclass+JSON pattern — no new
result-reading code, no coupling to the producer.

The spike decomposes into five work units:

- **B1 — `wfo/purged_folds.py`**: pure date-math fold generator. Given a window, `k_folds`,
  and IS/OOS/purge/embargo day counts, emit deterministic `FoldSpec`s (IS range, OOS range).
  Stdlib `datetime` only — no I/O, no RNG. This is the statistical backbone.
- **B2 — `wfo/fold_runner.py`**: the fresh-replay orchestrator. For each fold, run one
  subprocess per IS and OOS segment against `scripts/run_backtest_nautilus.py`, using
  `--execution-mode nautilus_trade_fill` (the default) and **never** `--use-nautilus-cache`.
  Reuse the `_run_compat_baseline_for_parity` subprocess pattern (L1031-1066), swapping the
  execution mode. Collect each segment's metrics via Familia A's `load_run`.
- **B3 — `wfo/report.py`**: `WfoReport` dataclass → `wfo.json`. Per-fold `is_metrics`,
  `oos_metrics`, `decay_pct`, plus `oos_profitable_count` and a simple verdict
  (PASS/WARNING/FAIL). **`dsr` is nulled** — DSR deflates by trial count and there are no
  trials in a fixed-param spike (`docs/PASO6_ROBUSTNESS_PLAN.md` §3 coupling note). The
  shape is a **subset of the full 6B `wfo` contract** (§8 of the plan) so 6B extends, not
  rewrites.
- **B4 — `scripts/run_wfo_nautilus.py`**: CLI mirroring `run_robustness.py`. Flags:
  `--strategy`, `--from`, `--to`, `--k-folds` (default 3), IS/OOS/purge/embargo overrides,
  `--dry-run`. Before launching any replay it **prints the fold plan + estimated wall-time
  and requires explicit confirmation** (runaway-cost guard).
- **B5 — determinism & fidelity tests**: fold-boundary determinism (same inputs → same
  boundaries), purge/embargo correctness, and the fidelity guards below (argv never contains
  `--use-nautilus-cache`; read-back asserts `execution_mode`).

**Reuse, do not rebuild:** `backend_nautilus/analysis/loader.py::load_run`,
`backend_nautilus/analysis/contracts.py` (dataclass+cast+JSON), the subprocess precedent in
`run_backtest_nautilus.py` and `backtest_routes.py`.

---

## 3. Non-goals (explicit — sequenced for full Fase 6B)

- **NO Optuna / no parameter search.** Params are FIXED from the YAML. Optuna is not
  installed and stays out. (Full 6B adds `wfo/optimizer.py`.)
- **NO refactor of `run_backtest_nautilus.py::main()`** into an importable callable. It has
  19 `sys.exit` calls and heavy global side effects — **subprocess only**. Making it
  importable is a separate, riskier change.
- **NO multi-strategy.** One strategy per spike run (chosen at run time via `--strategy`).
- **NO price-level MCPT** (the §5 fidelity tension of the plan — permuting the aggTrades
  stream). The spike does not touch it; it remains an explicit 6B design decision.
- **NO Fase 6C scenarios** (fee/slippage/vol stress reruns).
- **NO frontend.** No `WfoFoldsTable`, no panel, no API route. CLI + JSON artifact only.

---

## 4. Fidelity guards (first-class requirements, not nice-to-haves)

These are the reason the spike exists. Each is a hard requirement with a test.

1. **Cache is forbidden.** The orchestrator MUST NEVER put `--use-nautilus-cache` in any
   subprocess argv, and MUST ALWAYS pass `--execution-mode nautilus_trade_fill`. Unit test
   asserts the constructed argv. (Cribado PnL is approximate — `CLAUDE.md` § Terminología.)
2. **Post-run read-back.** After each segment completes, the orchestrator reads back that
   fold's `metrics.json` and **hard-fails** if `execution_mode != "nautilus_trade_fill"`
   **or** `validation_status != "VALIDATED"`. This guards the `--planner-mode` warn escape
   hatch (L1334 / `_annotate_result_class` L1568) — a warn-classified run must never silently
   feed a WFO verdict.
3. **Purge + embargo correctness.** Assert `is_to(after purge) + embargo_days < oos_from`
   for every fold. An off-by-one here is a **statistical fidelity break**: OOS leaks IS
   through lookback-window indicators (VWAP, delta accumulators, percentiles). Gaps are
   logged into `wfo.json` for audit.
4. **Runaway-cost guard.** The CLI prints estimated wall-time (day-count × measured
   ~161 s/day) and the fold plan, and requires confirmation (or `--dry-run`) before
   launching. Each segment subprocess gets a timeout **scaled to its day-count**, so a hung
   replay cannot silently burn hours.

---

## 5. Open questions (each with a recommended default)

1. **Anchored vs rolling folds** → **recommend rolling** (the plan's JSON contract §8 has
   `"anchored": false`). Rolling IS windows are the WFO default and match the doc contract.
2. **Exact window** → **recommend 2026-02-13 → 2026-05-31** (~108 days, OI-safe per the
   well-seeded OI range 2026-02-13→2026-06-21; known-working slice).
3. **IS/OOS/purge/embargo split** → **recommend 10 IS / 5 OOS / 1 purge / 1 embargo days**.
   At 3 folds this is ~45 replay-days ≈ ~2h for one strategy — a tolerable one-off.
4. **Which strategy** → **plan is strategy-agnostic**; the strategy is chosen at run time via
   `--strategy`. The spike does not hardcode one.
5. **Real ~2h 3-fold run: CI test or manual one-off?** → **recommend manual, documented
   one-off**. CI only gets a short **mocked / 1–2-day smoke** so the pipeline stays fast; the
   full-cost run is executed by hand and its wall-cost + verdict recorded.

---

## 6. Success criteria (measurable)

The spike is DONE when:

1. `run_wfo_nautilus.py --strategy X --from 2026-02-13 --to 2026-05-31 --k-folds 3` produces
   a `wfo.json` containing **3 folds**, each with `is_metrics`, `oos_metrics`, and
   `decay_pct`, plus an overall `verdict`.
2. Every fold's PnL comes from a **fresh `nautilus_trade_fill` replay**, verified by
   `execution_mode` read-back (guard #2). No Cribado anywhere.
3. Fold boundaries are **deterministic** (unit-tested: same inputs → identical ranges) and
   **purge/embargo-correct** (unit-tested: `is_to+embargo < oos_from`).
4. Fidelity guard tests pass: constructed argv **never** contains `--use-nautilus-cache` and
   always contains `nautilus_trade_fill`.
5. The measured wall-cost of the real 3-fold run is **documented** (folds × days × ~161 s/day).

---

## 7. Risks & assumptions

- **Cost is the real risk, not correctness.** ~2h per real 3-fold run for one strategy. The
  cost guard + 1-strategy scope + manual-one-off recommendation contain it.
- **Subprocess brittleness.** `main()` is not importable; we depend on the CLI contract of
  `run_backtest_nautilus.py` (arg names, output dir layout, `metrics.json` fields). If that
  CLI changes, the orchestrator breaks — mitigated by the read-back assertions failing loud.
- **Doc-debt flag (not fixed here):** `CLAUDE.md` L237 says "69 days aggTrades" — stale.
  Actual data is ~516 contiguous days (2025-01-01→2026-05-31). Flagged for a separate doc fix.
- **Small OOS windows** (5 days) yield few trades → noisy metrics. Acceptable for a spike
  whose goal is proving the *mechanism*, not producing a promotion verdict. Full 6B tunes
  window sizes.

---

## 8. Where this fits

This is the **de-risking spike for Fase 6B** in `docs/PASO6_ROBUSTNESS_PLAN.md` §9. It
delivers the reusable, fidelity-safe fresh-replay-per-fold seam that full 6B (Optuna,
multi-trial, MCPT decision, UI) builds directly on top of — without rewriting the fold
generator, the orchestrator, or the report contract.
</content>
</invoke>
