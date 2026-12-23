# Research-validation strategies

This directory holds research-validation strategies that are **NOT** loaded by
Lab, the Generator, or live trading by default, and are **NOT** for paper/live.

`macro_entry_gate_enabled: false` is intentional: the strategy allows all four
market modes, so the gate filters nothing by mode, and keeping it off keeps the
dependency plan to just two actors (`OHLCVActor` + `TechnicalIndicatorsActor`).

The rule needs at least 20 days of aggTrades tape **before** `--signal-start`
(prior 20 completed daily Donchian bars). Long ranges should be split into
shards (e.g. 8 shards) and compared against the independent oracle.

Run only with an explicit strategies directory, for example:

```
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/run_backtest_nautilus.py \
  --strategy research_long_daily_donchian20_h12 \
  --strategies-dir backend/signals/research_strategies \
  --from 2025-11-01 --signal-start 2025-12-01 --to 2026-12-20 \
  --capital 1000 --leverage 1 --output <dir>
```
