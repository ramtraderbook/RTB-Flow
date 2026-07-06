# Proposal — Paso 6 Fase C: Stress Scenarios

## 1. Problem & Product Value

### The pain
A strategy earns a `VALIDATED` verdict from a single fresh Nautilus replay (Step 1 of
the promotion ladder) under **one** assumption of execution cost: the fees and slippage
configured for that run. But real markets are not a single point. Fees change (funding
regime shifts, tier changes, promo periods ending), and slippage on a scalping/intraday
edge is not a constant — under stress it can be several times worse than the baseline
assumed. An edge that only survives at the exact baseline cost is **fragile**: it looks
promotable, but it dies the moment execution gets more expensive than the backtest
assumed.

We already learned this lesson once with latency (Step 2b): a strategy that only trades
profitably at latency 0 is a mirage. Fee and slippage sensitivity is the same class of
fragility, on the cost axis instead of the timing axis. Today nothing forces a finalist
to prove it keeps its edge when execution gets more expensive.

### The product value
Fase C adds a **stress-scenario check** that reruns a `VALIDATED` strategy's backtest
under adverse execution conditions — a fee shock and a 5× slippage shock — and compares
each result against the clean baseline. It emits a robustness verdict
(`ROBUST` / `CAUTION` / `REJECT`) that answers one trading question: **does this edge
survive when execution gets more expensive, or was the edge an artifact of optimistic
cost assumptions?**

This slots cleanly into the promotion ladder **between `VALIDATED` (Step 1) and paper
(Step 3)**, right alongside the existing latency stress (Step 2b). Catching a
cost-fragile strategy here — before it ever touches paper or capital — is exactly the
cheap-insurance the robustness family (Paso 6) exists to provide. A fee bump that turns
a +5 % run into a −1 % run is something you want to discover in a two-minute rerun, not
in a live paper account.

## 2. Scope (in-scope)

- **Two adverse execution scenarios**, each a single fresh `nautilus_trade_fill` replay
  of the same strategy/window with a multiplied execution parameter, via the existing
  guarded replay seam:
  - **fee-shock** — rerun with a multiplied `--fees-pct` (and `--maker-fees-pct` where
    applicable). The backtester already exposes these; no data or signal is touched.
  - **slippage-×5** — rerun with a multiplied `--slippage-pct` (default multiplier 5×).
    Pure execution parameter, no microstructure touched.
- **The runner** (`backend_nautilus/analysis/scenarios/runner.py`): guarded reruns that
  reuse `fold_runner`'s two fidelity guardrails verbatim (see §4). Baseline + N scenarios
  = N+1 fresh replays.
- **The report + verdict** (`report.py`): pure function producing per-scenario
  baseline-vs-stressed metrics, degradation, per-scenario pass/fail, and an overall
  `promotion_gate` verdict (`ROBUST` / `CAUTION` / `REJECT`). **Emitted and documented,
  not server-enforced.**
- **The CLI** (`scripts/run_scenarios_nautilus.py`): mirrors `latency_stress_sweep.py`
  and the WFO runner UX — dry-run, cost estimate, confirmation, `summary.json` +
  `SUMMARY.md`, and an exit-code contract.
- **The ladder doc update** (`docs/STRATEGY_PROMOTION_WORKFLOW.md`): a new stress-scenario
  step documented as a pre-paper check, consistent with how Step 2b (latency) is
  documented — a required manual gate, not a server-side block.

## 3. Non-goals (explicit)

- **Vol-spike scenarios — DEFERRED (fidelity).** There is no volatility execution
  parameter. "Stressing volatility" would mean synthesizing or amplifying aggTrades,
  which manipulates the exact microstructure the Módulo 3.1 indicators read
  (delta/absorption/imbalance/sweep) — a direct violation of the inviolable
  backtest↔live fidelity rule. If ever pursued, it may ONLY be done as a rerun over a
  **real high-volatility historical window** (a human window choice), never as data
  synthesis. Out of scope for this change.
- **Latency / entry-delay — already shipped as Step 2b.** `scripts/latency_stress_sweep.py`
  already does this (fresh replays, retention/sign-flip verdict at the 50 ms / 50 % tier).
  Fase C **references** it and does NOT reimplement it. A future unification of latency
  into a single scenarios contract is noted as a **non-goal-for-now**.
- **NO hard server-side promotion block.** The verdict is emitted in the report and
  documented in the ladder. It does NOT hard-gate promotion server-side.
- **NO `generator_routes.py` changes.** The production-promotion path
  (`_classify_result` / `save_strategy_to_production` / `record_fresh_promotion`) is not
  touched by this change.
- **NO frontend.**
- **NO price-level / aggTrades synthesis** of any kind.

## 4. Fidelity guards (first-class)

Fidelity is the reason fee/slippage stress is *safe* and vol-spike is not: multiplying
`--fees-pct` / `--slippage-pct` are **pure execution parameters** — no aggTrade, no
signal, no indicator input is touched. Every scenario is the exact same replay the
strategy already passed, with a more adverse cost. The runner MUST preserve, verbatim,
the two guardrails that `fold_runner._build_replay_argv` / `run_segment` already enforce:

1. **Argv guard (guardrail #1).** The stressed argv is built by the same
   `_build_replay_argv`-style seam: `--use-nautilus-cache` is **not a parameter** and
   cannot be injected; `--execution-mode nautilus_trade_fill` and `--mode precise` are
   hard-coded. A belt-and-suspenders explicit raise rejects any argv that carries the
   cache flag or lacks the canonical mode. Only the fee/slippage multipliers vary.
2. **Read-back guard (guardrail #2).** After each replay, the produced `metrics.json` is
   read back and hard-checked: `execution_mode == "nautilus_trade_fill"`,
   `validation_status == "VALIDATED"`, and the strategy/date-window identity matches the
   request — rejecting a stale `metrics.json` left in a reused deterministic output dir.
- **Fail-closed per non-VALIDATED stressed cell.** A stressed cell that is not itself
  `result_class=VALIDATED` / `execution_mode=nautilus_trade_fill` is **never averaged
  into** the verdict; it is surfaced and fails closed (mirrors Step 2b's
  non-promotable-cell handling).
- **Explicit `ScenarioError` raises — never bare `assert`.** Asserts are stripped under
  `python -O`; every fidelity/config violation raises an explicit `ScenarioError` that
  aborts the whole run (mirrors `WfoError`).
- **Tests write to `tmp_path`** — no pollution of `results/`.

## 5. Cost

- **N+1 fresh replays** per run (baseline + N scenarios). For the two default scenarios
  that is 3 replays over the chosen window — cheap versus Familia B (WFO does trials ×
  folds). Scenarios are independent and parallelizable.
- Roughly minutes per scenario over a short window (order of the Step 2b sweep cost).
- The CLI provides **dry-run + cost estimate + confirmation** before launching replays,
  matching the WFO runner UX.

## 6. Success criteria (measurable)

- `scripts/run_scenarios_nautilus.py --strategy X --from D1 --to D2` (with a mocked
  subprocess in tests) emits a scenarios report containing, **per scenario**: baseline
  metrics, stressed metrics, degradation (PnL retention, ΔPnL pp, Δsharpe, Δwin-rate,
  sign-flip), and a per-scenario pass/fail — plus an **overall `promotion_gate`** verdict
  (`ROBUST` / `CAUTION` / `REJECT`).
- **Verdict rule** (mirrors Step 2b): a scenario PASSES iff **(no sign flip: net PnL
  stays positive)** AND **(PnL retention ≥ threshold, default 50 % of baseline)**.
  Metrics read via `load_run` (`total_pnl_pct`, `sharpe`, `max_drawdown_pct`,
  `profit_factor`, `win_rate`).
- **Both fidelity guards proven by tests** — argv never carries `--use-nautilus-cache`
  and always carries `nautilus_trade_fill`; a stale/mismatched `metrics.json` read-back
  raises `ScenarioError`; a non-VALIDATED stressed cell fails closed and is never
  averaged in.
- **Determinism** — same inputs → byte-identical report (frozen contracts, numpy→python
  casting per the Familia A/B convention).
- **No `results/` pollution** — all tests write to `tmp_path`; the real CLI writes only
  under its `--output-base`.
- **Exit-code contract** — PASS / FAIL / INCONCLUSIVE / arg-error mapped to process exit
  codes (mirror Step 2b) so automation trusts it without parsing `SUMMARY.md`.
- **Ladder doc** — `STRATEGY_PROMOTION_WORKFLOW.md` gains a stress-scenario step
  documenting the gate as a pre-paper check.

## 7. Proposed module layout

```
backend_nautilus/analysis/scenarios/
  contracts.py   # ScenarioSpec, ScenarioResult, ScenarioReport, ScenarioError (explicit raises)
  runner.py      # guarded reruns: _build_replay_argv-style argv w/ fee/slippage multipliers
                 #  + read-back guards (#1 no-cache/nautilus_trade_fill, #2 exec_mode/
                 #    validation_status/identity); fail-closed per non-VALIDATED cell
  report.py      # pure build_report -> per-scenario degradation + promotion_gate verdict
scripts/run_scenarios_nautilus.py   # CLI: dry-run, estimate, confirm, summary.json + SUMMARY.md, exit codes
```

Reuse: `backend_nautilus/analysis/loader.py::load_run`,
`backend_nautilus/analysis/wfo/fold_runner.py` (guarded seam + read-back pattern),
`scripts/latency_stress_sweep.py` (verdict/degradation/CLI precedent).

## 8. Open questions / risks

- **Threshold calibration.** The 50 % retention floor is inherited from Step 2b as the
  starting policy. Whether fee/slippage stress warrants a different floor (or a
  `CAUTION` band between `ROBUST` and `REJECT`) should be calibrated against a real
  robust-vs-fragile pair, as Step 2b was. Design/spec phase to fix the exact band
  boundaries.
- **Multiplier defaults.** fee-shock multiplier and slippage-×5 default (5×) are the
  proposed starting values; the exact fee multiplier is a design decision.
- **Three-way verdict mapping.** `ROBUST` / `CAUTION` / `REJECT` is a superset of Step
  2b's binary PASS/FAIL/INCONCLUSIVE — the exact mapping (e.g. what makes `CAUTION` vs
  `REJECT`) is deferred to spec/design.
- **INCONCLUSIVE baseline.** As in Step 2b, a 0-trade or non-positive baseline yields
  INCONCLUSIVE, not a pass — there is no positive edge to stress.
```
