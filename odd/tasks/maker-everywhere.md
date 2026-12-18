# Maker everywhere: limit orders across the whole program

Extend the optional YAML `execution` block (ADR-0016, `odd/tasks/maker-execution.md`) from Replay-only to every lane: Lab backtest UI, Cribado (signals only), the legacy bar-exits lane, Campaign, the LLM Generator (per-run option) and live paper/testnet/mainnet behind the existing gates. Strategies without an `execution` block must stay byte-identical everywhere.

## Specs

- S1. Owner request (verbatim): "soluciona!! todo el programa enterio debeo poder utilizar ordenes limit!!!". Owner decisions (verbatim choices): Live: "También mainnet, detrás de los 5 gates actuales". Cribado: "Cribar solo señales, ignorando la ejecución (recomendado)". Campaign: "Implementar maker en salidas por vela (recomendado)". Generator: "Opción por corrida en la UI (recomendado)". Standing rule from earlier: "recuerda aplicar dia del juicio cuando corresponda!!".
- S2. Legacy bar-exits lane (`--legacy-bar-exits`) supports maker execution: maker runs feed the same paired size-bearing synthetic quotes as the native lane so LIMIT fills follow the cross/touch rule; for a LIMIT that first fills mid-bar, exit evaluation for that bar (SL/TP checks, extremes, trailing) uses only prices after the fill; `tp_order: limit_post_only` rests a reduce-only post-only LIMIT TP (one plain LIMIT fallback on post-only rejection) while SL and other exits keep the legacy bar-close behavior. Remove the current refusals of maker without native brackets only once this works and is tested.
- S3. Cribado screens maker strategies for signals only, as if the entry were MARKET, and labels the result as approximate with execution ignored; it never produces maker PnL. Generator screening follows the same rule. Final PnL always comes from a fresh Replay with maker execution.
- S4. Campaign accepts maker strategies, runs both exit lanes (native and legacy bar exits) as required, propagates `--limit-fill-rule` (default `cross`) to every Replay stage, and reports maker metrics.
- S5. Lab backtest UI/API: a fill-rule selector (cross/touch) sent to the CLI, relevant when the strategy has an `execution` block; results show `limit_entry` and `limit_execution` metrics (fills, partials, timeouts, rejections, maker/taker fills and fees by leg).
- S6. LLM Generator: a per-run UI option to choose MARKET or maker with parameters (entry_offset_bps, entry_timeout_seconds, tp_order); the run applies the same `execution` block to every candidate; screening per S3; Replay validation uses maker with `cross`. The LLM structured contract is unchanged.
- S7. Live paper/testnet/mainnet: maker entry as a post-only LIMIT (Binance GTX) with sim/venue-time timeout cancel and no chasing; partial fills protected by confirmed quantity; post-only TP where native brackets are active (paper/testnet opt-in). Mainnet keeps the 5 existing fail-closed gates, dry-run default and no new arming path; where mainnet rejects native brackets, `tp_order: limit_post_only` is refused fail-closed with a clear message while LIMIT entry is allowed.
- S8. Fidelity: MARKET-only behavior byte-identical in backtest and live; determinism; no edits to the Cribado hash surface without explicit owner authorization (stop and ask).
- S9. Docs: CLAUDE.md, manual/MANUAL_YAML.md, docs/NAUTILUS_BACKTESTER_USAGE.md, docs/ADR/ADR-0016-maker-limit-execution.md (addendum), docs/LLM_GENERATOR.md, docs/CAMPAIGN_PIPELINE.md, docs/STRATEGY_PROMOTION_WORKFLOW.md describe the new lanes and limits.

## Tasks

- T1. S2, S8: legacy bar-exits lane maker support. Route: gentle-ai-worker. Risk: item 6. Commit: pending.
- T2. S5: Lab backtest UI/API fill-rule selector and maker metrics. Route: gentle-ai-worker (parallel with T1). Commit: pending.
- T3. S3: Cribado and generator screening of maker strategies by signals only. Route: gentle-ai-worker after T1. Commit: pending.
- T4. S4: Campaign accepts maker. Route: gentle-ai-worker after T1. Commit: pending.
- T5. S6: Generator per-run maker option. Route: gentle-ai-worker after T3. Commit: pending.
- T6. S7: live paper/testnet/mainnet maker. Route: gentle-ai-worker after T1. Risk: items 1 and 2 (real-money orders), own commit. Commit: pending.
- T7. S9: docs. Route: each writer updates docs for its unit; final pass. Commit: pending.
- T8. Judgment Day on the full branch; fix rounds. Route: judgment-day skill.

## Log

- L1. Owner request and decisions quoted in S1 (2026-12-18). Base: master 9c2a7e8b (PR #394 maker execution in Replay, PR #395 T7 results). Worktree .worktrees/maker-all, branch feat/maker-everywhere.
- L2. T1 (S2, backtest portion of S8): fresh Replay with `--legacy-bar-exits` now uses the native maker quote/trade feed, clips the first LIMIT entry bar to observations from the confirmed fill, and keeps SL/trailing/other exits at bar close while post-only TP uses venue orders. Synthetic regressions cover equality vs cross, stale-side remainder, LONG/SHORT pre-fill extrema, trailing activation, confirmed sizing, fallback, delayed drain, timeout and unscored EOF. Focused RED: 13 admission failures; GREEN: 13 passed. Runtime negative controls reproduced both underlying defects: the unclipped bar took a pre-fill LONG SL / SHORT TP, and trade-only matching filled 0.010 BTC from a 0.003 BTC crossing observation. Final focused maker/schema/determinism/native-bracket suite: 214 passed (exit 0). Against `9c2a7e8b`, four 20-tick synthetic MARKET CLI replays (LONG/SHORT × native/legacy) had matching exit codes (0/0), byte-identical stdout/stderr and all 20 output files; aggregate artifact SHA-256 `0c98b367ea5e61bfb4e7c8b35112b11ea8574c7e5d3c9ea51cb8dfdb47f70062`. No live or real-data replay, Cribado hash-surface edits, build, commit or delivery.
