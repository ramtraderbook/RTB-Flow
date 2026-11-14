# Lookahead audit

Run with the Nautilus interpreter, a candidate YAML and an isolated input root:

```text
python -B scripts/audit_strategy_lookahead.py --yaml candidate.yaml --from 2026-01-01 --to 2026-01-03 --data-dir /path/to/input --cutoffs 3 --output /path/to/report.json
```

`--strategy NAME` selects a YAML from `backend/signals/strategies` instead of `--yaml`. Dates are inclusive UTC; cutoffs divide the observed first-to-last aggTrade timestamp range evenly, not the calendar window. If the observed range is too short, the audit fails rather than constructing empty prefixes. The tool runs a fresh baseline and one fresh Replay per cutoff with inputs strictly before that cutoff, then compares accepted entry-signal timestamp/side observations strictly before it. It reports the first differing cutoff and timestamp with expected and observed sides. Outputs and copied input files live in automatically cleaned system temporary directories; the requested JSON report is separate and must not be inside the input root or the repository's `data/` or `results/`. Exit codes: 0 clean, 1 divergence, 2 invalid input or Replay failure. A Replay error writes a JSON report with `status: error` and its message when the validated output path is writable.

Supported input layout is `btcusdt/<feed>/YYYY-MM-DD.parquet`, with feed directories `aggTrades`, `oi_history`, `liquidations`, `klines_1m`, `net_positions` and `depth_snapshots`. Only files dated inside the inclusive requested window are copied or clipped; `funding_rate` is ignored. Temporary disk cost remains approximately (cutoffs + 1) × the window's input size, plus Replay outputs. Funding settlement is disabled in all runs. Unsupported feed directories and symlinks fail closed; raw L2 is not supported. Klines spanning a cutoff are excluded because their OHLC contains later data. Every requested day needs an aggTrades file. Missing auxiliary feeds may produce under-seeded indicators and vacuous comparisons. Replay uses default economics, not an owning generator run's configuration.

**This is evidence, not proof** of absence of leakage. Only selected cutoffs and accepted entry observations are tested; a clean or zero-signal result does not validate a strategy, certify PnL, or grant promotion. Truncation and end-of-run handling may create divergences unrelated to leakage; investigate them. No Cribado result approves a strategy, and final validation still requires a fresh Replay Nautilus.
