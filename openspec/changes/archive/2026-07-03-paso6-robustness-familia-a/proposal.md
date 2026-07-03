# Proposal — Paso 6 Robustness Module (Familia A)

Change: `paso6-robustness-familia-a`
Project: RTB-Flow-v1.0
Status: PROPOSED
Artifact store: hybrid (engram `sdd/paso6-robustness-familia-a/proposal` + this file)

---

## 1. Problem & product value

RTB-Flow hunts trading edge at scale: the Generator produces hundreds of candidate
YAML strategies, the Nautilus engine backtests them, and the promotion ladder
(`docs/STRATEGY_PROMOTION_WORKFLOW.md`) walks a strategy from SCREENING (Cribado) to
VALIDATED (fresh Replay Nautilus) to paper, testnet, and finally real capital.

Today there is a **gap in that ladder between Step 1 (VALIDATED by a fresh Replay
Nautilus) and paper**. A strategy can pass a single backtest with a good Sharpe and
still be a statistical mirage: the "edge" may be one lucky trade, an unrepresentative
trade ordering, sensitivity to a single fee assumption, or the byproduct of having
tried many variants until one looked good (backtest overfitting). Promoting such a
strategy to paper — and eventually to **real capital** — burns time and risks money on
noise.

**This module answers one product question before a finalist reaches paper: "Is this
edge robust, or did we get lucky / overfit?"** It computes, over an already-validated
backtest, a bootstrap confidence band on PnL and drawdown, a Monte Carlo distribution
from permuting trade order, what-if stress on outliers/fees/missed signals, and the
deflated/probabilistic Sharpe statistics that penalize an edge for how many trials it
took to find. The output is a structured verdict that gates promotion.

This is the natural, highest-ROI next step for the project (Step "Paso 6" in
CLAUDE.md) and it can be delivered against real local data **today** — 104
`results/nautilus_*/` artifact dirs already exist.

## 2. Scope of THIS change — Familia A only

Familia A is the **decoupled, zero-fidelity-risk post-processing layer**. It only
READS the JSON artifacts already written by the canonical engine
(`scripts/run_backtest_nautilus.py::_save_outputs()`, L574-625):
`trades.json`, `metrics.json`, `equity.json`. It touches NOTHING in the indicator
actors, the signal engine, or the depth module, and it runs no new backtests.

Because it lives OUTSIDE the indicator/signal pipeline, the sim-time vs wall-clock
fidelity rules do not apply here. The applicable inviolable rule is **"the backtester
must be deterministic"**: every resampling/permutation MUST use a seeded numpy RNG,
and the seed MUST be echoed into the output artifact so any run is byte-reproducible.

Ordered decomposition delivered by this change (detail belongs to the tasks phase, not
here):

- **A1** — `contracts.py` (report dataclasses) + artifact loader for `trades.json` /
  `metrics.json` / `equity.json`.
- **A2** — `stats/bootstrap.py` — seeded confidence intervals (PnL / drawdown).
- **A3** — `stats/montecarlo.py` — trade-order permutation distribution (the
  defensible half of the MCPT question; see §4b).
- **A4** — `stats/dsr.py` — Deflated Sharpe Ratio via `math.erf` normal CDF; requires
  an explicit `--n-trials` (see §4a).
- **A5** — `stats/whatif.py` — trade-level what-if (ex-outlier, top-3 exclusion,
  high-fee, missed-signal).
- **A6** — `stats/pbo.py` — PBO / CSCV combinatorial (highest input burden, longest
  history requirement; sequenced LAST, subject to §5 empirical check).
- **A7** — `runner.py` orchestrator + `scripts/run_robustness.py` CLI → `report.json`.
- **A8** — backend API routes (launch / poll / result) mirroring the Generator's
  subprocess-worker pattern.

Reuse the exact returns convention already used by the engine
(`backend_nautilus/backtest/metrics.py` L128): per-trade `pnl_net / initial_capital`,
`ddof=1` std, `sharpe * sqrt(250)`. Familia A must not invent a second returns
definition.

## 3. Roadmap & explicit non-goals-for-now

Ordering rule: **zero fidelity risk + already-available inputs first.** Everything that
requires fresh Nautilus replays (cost explosion) or unresolved fidelity tensions is
sequenced AFTER Familia A ships. The following are documented, sequenced, and
explicitly OUT OF SCOPE for this change:

- **Familia B — WFO + Optuna (deferred).** Walk-forward optimization with purge+embargo,
  Optuna TPE parameter search, per-fold verdicts. Each fold/trial is a full fresh Replay
  Nautilus (Cribado is forbidden for PnL), so 6 folds x 30 trials = ~180 fiel replays per
  strategy — the cost explodes. Optuna is NOT installed in any venv. Requires its own SDD
  change.
- **Familia B — MCPT-over-raw-price (deferred, unresolved fidelity tension).** See §4b.
- **Fase C — stress scenarios + ladder integration (deferred).** `scenarios/runner.py`
  reruns with fee/slippage/vol/entry-drift multipliers, then wires the `promotion_gate`
  into the ladder. Also depends on fresh replays.
- **Frontend F1-F6 (deferred, mostly).** RobustnessPanel, MonteCarloFanChart,
  OverfitStatsCard, VerdictBadge, ScenarioStressTable, WfoFoldsTable, SensitivityHeatmap,
  page/tab wiring. This change delivers the backend + CLI + API contract that the UI will
  later consume; the UI itself is a follow-up change. (A8 API routes are in-scope
  precisely so the later frontend has a stable contract to bind to.)

## 4. Design decisions recorded now (not deferred)

**(a) DSR "N trials" is user-supplied, never silently defaulted.** DSR and PBO deflate
the Sharpe by how many configurations were tried to find this one. There is no trials
registry in the system to read that count from. Silently defaulting `n_trials = 1`
would produce a dishonestly inflated DSR. Decision: `--n-trials` is an explicit,
required input for the DSR block; the value is echoed into `report.json`. Until Familia
B (the optimizer) exists, the fully honest DSR/PBO story is only partial — Familia A
still delivers standalone value via bootstrap CIs, Monte Carlo, and what-if, and reports
DSR conditioned on the user-declared trial count.

**(b) MCPT is trade-level only in Familia A; price-level permutation is a Familia B
fidelity decision.** "System permutation" has two meanings. Permuting the ALREADY
GENERATED trades (order shuffle / skip / resample) is trivial post-processing and IS in
scope (A3). Classic MCPT (Masters/Aronson) permutes the underlying PRICE series and
re-runs the strategy over each permutation to get a p-value — that requires synthesizing
a fake aggTrades stream and feeding it through Nautilus. Permuting bar returns and
rebuilding ticks BREAKS microstructure (delta, absorption, imbalance — exactly what the
3.1 indicators read), colliding head-on with the inviolable fidelity rule. Decision:
Familia A does trade-level permutation only (defensible); price-level MCPT is deferred to
a Familia B design decision, NOT treated as a checkbox.

**(c) numpy + stdlib only, zero new dependencies.** scipy is NOT installed anywhere
(verified: `import scipy` -> ModuleNotFoundError in `.venv-nautilus`). Familia A uses
`math.erf` for the DSR normal CDF, `itertools` for PBO/CSCV combinatorics, and
`numpy.random.default_rng` for seeded bootstrap/Monte Carlo. No scipy, no Optuna, no new
installs.

## 5. Open questions (each with a recommended default)

1. **CLI: single-dir vs batch.** Recommend: single `results/nautilus_*/` dir per
   invocation for the first slice; add batch later.
2. **Where `report.json` lives.** Recommend: alongside its source as
   `results/<run>/robustness.json`, so the robustness output travels with the backtest it
   describes (vs a separate `results/robustness/<id>/` tree).
3. **Route file location.** Recommend: `backend_nautilus/api/robustness_routes.py`
   (canonical engine owns the analysis of its own artifacts).
4. **Pytest discovery tree.** Recommend: tests under `backend_nautilus/tests/` using its
   existing `pytest.ini` (root `pytest.ini` collects only `backend/tests`).
5. **Monte Carlo fan chart component.** Recommend: a NEW `MonteCarloFanChart` component
   rather than reusing `EquityCurveChart` — `equity.json` is a list of dicts
   (`{trade_id, timestamp, equity, peak, drawdown_pct, pnl_net}`), while EquityCurveChart
   (TypeScript, `.tsx`) expects `[ts, equity]` tuples. (Frontend is deferred anyway; this
   just records the decision so the later UI change doesn't assume a drop-in reuse.)
6. **PBO minimum trade-count.** Recommend: run an empirical min-trade / min-history check
   BEFORE locking A6 scope — PBO/CSCV needs enough trades to split into meaningful
   combinatorial submatrices; short backtests may not qualify, in which case A6 emits an
   explicit "insufficient data" verdict rather than a misleading number.

## 6. Success criteria (measurable)

The change is done when ALL of the following hold:

1. Given ANY existing `results/nautilus_*/` dir, `scripts/run_robustness.py` emits a
   valid `report.json` containing at minimum `montecarlo`, `overfit_stats`, and `whatif`
   blocks (plus run identity + echoed seed + echoed `n_trials`).
2. **Seeded determinism:** two runs with the same inputs and seed produce byte-identical
   `report.json` (mirrors `backend/tests/test_backtest_determinism.py` — run twice, assert
   `json.dumps(sort_keys=True)` byte-identical).
3. Tests green under the chosen discovery tree.
4. **Zero new dependencies** (numpy + stdlib only).
5. **Zero touch** to indicator actors, signal engine, or depth module — the module
   imports nothing from `indicators/`, `signals/`, or `depth/` and runs no backtests.
6. A8 exposes launch/poll/result routes so a later frontend change has a stable contract.

---

Module location: `backend_nautilus/analysis/` — decoupled post-processing layer, reads
JSON artifacts only.
