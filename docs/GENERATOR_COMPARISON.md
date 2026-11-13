# Strategy generator — comparison with similar open-source projects

Sources were consulted on 2026-11-12 (READMEs and primary docs). "Active" is inferred from main branches and published docs, not from a commit-by-commit audit. Absences below mean "not described in the consulted sources", not proven absence. Our side is described from `docs/LLM_GENERATOR.md`, `docs/GENERATOR_REPLAY_RECOVERY.md`, `docs/STRATEGY_PROMOTION_WORKFLOW.md` and `docs/PASO6_ROBUSTNESS_PLAN.md`.

## Projects compared

| Project | What maps to our pipeline | Overfitting / feedback / validation / recovery / UI |
|---|---|---|
| [Microsoft RD-Agent](https://github.com/microsoft/RD-Agent/blob/main/README.md) | Agent loop for factor mining and joint factor/model optimization: hypothesis → implementation → execution → learning. | Feedback loop confirmed; no DSR/PBO-equivalent control or execution-fill validation described. Has a UI for logs/traces. |
| [Microsoft Qlib](https://github.com/microsoft/qlib/blob/main/docs/component/recorder.rst) | Quant research framework; model/backtest workflows. | Per-experiment Recorder for metrics, parameters and artifacts (MLflow UI). No equivalent anti-snooping control or tick-level fill fidelity described. |
| [Freqtrade](https://github.com/freqtrade/freqtrade/blob/develop/docs/lookahead-analysis.md) | Strategy optimization and analysis for candle-based strategies. | Hyperopt; **lookahead analysis** (baseline vs perturbed backtests, reports biased indicators/signals) and **recursive analysis** (warm-up sensitivity). No market-realistic fill approval. |
| [Jesse](https://github.com/jesse-ai/jesse/blob/master/README.md) | Optuna optimization with cross-validation, Monte Carlo and significance tests. | Advertises anti-overfitting via shuffling/simulation; research UI. DSR/PBO parity and run recovery not verified. |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/backtesting/index.md) | Event-driven replay and simulated exchange — our own validation engine. | Not a generator, multiple-testing control or candidate UI by itself. |
| [QuantConnect LEAN](https://github.com/QuantConnect/Lean/blob/master/readme.md) | Event-driven backtest/live and local optimization. | Integrated walk-forward, LLM loop and PBO/DSR not shown in the consulted source. |
| [vectorbt](https://github.com/polakowo/vectorbt/blob/master/README.md) | Fast vectorized research, parameter sweeps, portfolio analysis. | Good for exploration/visualization; not an aggTrade replay equivalent (some features are PRO-only). |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents/blob/main/README.md) | LLM agents producing analyses and trading decisions; per-ticker backtests. | Keeps memory/reflections across runs; warns results vary with models/data. No portfolio/fill simulator comparable to Replay Nautilus. |
| [AlphaAgent-Quant](https://github.com/YtyNolan/AlphaAgent-Quant) | Factor mining with idea/factor/evaluation agents; regularization against duplication and overfit. | Closest analogue to our hypothesis/feedback loop; fill-level validation, run persistence and detailed UI not verified. |

Consulted but excluded: [FinRL](https://github.com/AI4Finance-Foundation/FinRL/blob/master/README.md) (DRL train/test/trade workflow) and [FinGPT](https://github.com/AI4Finance-Foundation/FinGPT) (models/datasets), not comparable generators. No verifiable official repository found for [Alpha-GPT](https://arxiv.org/abs/2308.00016).

## Where we are ahead

- **Screening never approves.** Cribado only decides candidacy (activity gate, optional approximate prefilter); approval requires a fresh full-window Replay Nautilus with the same YAML/window and the operator's filters re-applied on faithful fills. None of the compared generators separates a fast screen from a fill-realistic approval this strictly.
- **Explicit anti-snooping tooling** in Paso 6: bootstrap/Monte Carlo, DSR/PBO, purged WFO/Optuna with fresh replays and stress scenarios — more explicit than what the consulted sources describe for most projects.
- **Structured LLM loop**: semantic archetypes, filtered catalog, validation rules, exact rejection feedback, persisted iterations, per-run budget.
- **Operational recovery and honesty**: worker leases with restart reconciliation, Replay tracking that survives reload and backend restart, content-verified input evidence for new Replays (old/cache runs stay `unknown`).

## Where we are behind or carry risk

- **No dedicated lookahead/leakage check** for generated strategies (Freqtrade has one). Semantic and integrity checks do not prove absence of leakage.
- **Learning across runs** is limited: feedback is mostly per-iteration; RD-Agent/AlphaAgent evolve hypotheses across results.
- **Prefilter error is unmeasured**: the approximate Cribado financial prefilter can discard candidates a Replay would approve; the false-negative rate is not measured.
- **UI-launched Replay uses fixed slippage/fees** (0.01% / 0.055%), not the run's economics.
- **Experiment registry**: robustness history is best-effort, not an integrated experiment/artifact registry like Qlib's Recorder/MLflow.

## Recommendations (proposals — not implemented)

| # | Recommendation | Motivated by | Benefit | Cribado hash surface |
|---|---|---|---|---|
| 1 | Add a lookahead/leakage audit for candidate YAMLs (perturbed-window comparison of signal timestamps), as an isolated tool. | Freqtrade lookahead analysis | Catch temporal-availability bugs before spending a Replay | **Possible** if it touches hashed actors; keep it an isolated audit tool to avoid it |
| 2 | **Implemented**: measure prefilter false negatives by replaying a sample of prefilter-rejected candidates offline and recording the rate; see [guide](PREFILTER_FALSE_NEGATIVES.md). | Our own documented gap | Calibrate the prefilter without trusting Cribado PnL | No (analysis/CLI outside the hashed surface) |
| 3 | Register every experiment with a reproducible identity (prompt/model, YAML, data window, filters, artifacts) and allow cross-run comparison. | Qlib Recorder | Auditability; explain why results changed | No |
| 4 | Show a "search risk" card per candidate: number of trials, OOS coverage, DSR/PBO/WFO status, sample warnings. | Jesse; our Paso 6 | Operator does not mistake a shortlist for robust evidence | No |
| 5 | Cross-run deduplication by semantic YAML/thesis fingerprint, exposing similarity and the reason. | AlphaAgent-Quant | Less LLM/backtest spend on cosmetic variants | No (generator only) |
| 6 | Use the run's fees/slippage for the UI-launched Replay and record any difference in the verdict. | NautilusTrader fidelity; our documented gap | Approval reflects the operator's configuration | **Review**: changes near the runner/config may touch hashed files — inspect before editing |
| 7 | Keep the rule: fast screening never becomes approval and no bar-based engine replaces the fill-level validator. | vectorbt / Freqtrade as research/UX references only | Protects the core fidelity rule | No |

Already done since the research started: Replay tracking that survives reload and backend restart (originally listed as a gap from an outdated doc line, now corrected).
