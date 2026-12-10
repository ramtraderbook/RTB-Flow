# campaign-monte-carlo

Campaign Monte Carlo engine and gate adapted from RTB-MT5 `backend/src/rtb/robustness/` and `campaign/montecarlo_gate.py`, for BTC perpetuals. Engine first; report/UI later (owner decision). Design first, owner approval before code.

## Specs

- S1 (user, verbatim, 2026-12-10): "Después tenemos que pasar análisis de sensibilidad después da igual forewald y después de montecarlos."
- S2 (owner choice, 2026-12-10): "Motor primero, informe al final".
- S3 (owner pattern): design for approval before code ("Sí, pero primero el diseño").
- S4 (binding, CLAUDE.md): MC consumes fresh Replay Nautilus trades, never Cribado; deterministic (explicit seed); evidence hash-bound and re-derivable; no edits to the Cribado hashed surface without owner authorization; nothing approves trading; perps economics (funding every 8h, maker/taker fees per leg, 24/7) instead of FX swap/spread.

## Tasks

- T1 — S1-S4 — worker (design doc `odd/tasks/campaign-monte-carlo-design.md`, no code) — commit: pending
- T2 — S1-S4 — worker (implementation, after owner approval) — commit: pending

## Log

- L1 (2026-12-10, user): "Hola! Qué estamos haciendo? ... Después tenemos que pasar análisis de sensibilidad después da igual forewald y después de montecarlos."
- L3 (T1 done, 4048243c): design in odd/tasks/campaign-monte-carlo-design.md.
- L4 (owner decisions, 2026-12-10, verbatim): "Opt-in (Recomendado)" · "Sí, ambos (Recomendado)" (both exit models, integrity first then worst verdict) · "Piloto propuesto (Recomendado)" (DD P90 <= 30% of capital, profit P10 >= 0, min 30 trades else INCONCLUSIVE, 1,000 simulations, dropout 10%, ruin reported not gated) · "Declarados por operador (Recomendado)" (fee/slippage/funding stress ranges declared with source; without verifiable exposure data the gate is INCONCLUSIVE; block bootstrap deferred with warning). T2 authorized after the true-WFO units.
- L2 (evidence, explorer mxhgl0jl): MT5 robustness engine combines cost perturbation, reorder, bootstrap with replacement and dropout (`results/mt5-src/backend/src/rtb/robustness/engine.py:110-115,170-207,400-480`), reports DD P50/80/90/95, profit P10/50/90, ruin probability, losing streak and expectancy intervals, and gates via a declared `MonteCarloRiskPolicy` (`robustness/config.py:287-350`, `campaign/montecarlo_gate.py:1-20`) with persisted versioned methods, seed, risk policy and sourced cost stress (`robustness/config.py:~350-440`, `costs.py:1-10,~147-185`). Flow: trade-order permutation (`backend_nautilus/analysis/stats/montecarlo.py:90-180`) and separate stress paths (`:55-86`), diagnostic only; the campaign sensitivity gate uses only DSR (`backend_nautilus/campaign/gates/analysis_gates.py:369-418`); stress parameters not persisted (`docs/CAMPAIGN_PIPELINE.md:57-59`). Block bootstrap and per-simulation retest are missing in both.
