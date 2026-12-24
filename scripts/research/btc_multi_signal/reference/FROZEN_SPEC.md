# Frozen candidate: btc_multi_signal v1 (2026-12-24)
Data and features: data.py + model.py (BASE, 101 features) + v3.py (31 DOM features). Models: ridge and boosted trees (mean of 5 seeds), targets 8/24/72 h, monthly walk-forward retraining on the past only, 73 h purge.
Signal: mean of the six standardized predictions, as in v3eval.py `sig('base_dom')`.
Position: mean of the 12 threshold rules (entry 0.80/0.85/0.90/0.95 x exit 0.40/0.50/0.60), each sized min(1, 20%/30-day volatility) at its own entry, decided every 4 h, executed 5 minutes later (v4avg.py). No threshold is chosen.
Research result 2024-01..2026-12-15 net of 6.5 bps per unit and funding: +19.3%/yr, Sharpe 1.32, drawdown 26.3%, years 28/1/29. DOM gain over 60 shifted fake DOMs: annual p 0.033, Sharpe p 0.066.
No change to rules, features or hyperparameters from here on.
