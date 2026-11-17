# M3 YAML equivalence — provisional

This mapping is incomplete and is **not** an approval to enable structured drafts. The strict draft currently supports a subset, not every accepted executable YAML shape. UNKNOWN denotes a mapping not yet established.

## Production YAML coverage

The 31 tracked `backend/signals/strategies/*.yaml` files are represented by the current draft and compare equal after the Nautilus parser and load-time validator, excluding top-level `name`, `description`, `version`, `tags` and run-owned `position_size`. Unsupported production YAMLs: **none**. This is not a complete proof for other YAML inputs or a general validation of the draft contract.

| Existing YAML / behavior | Draft mapping | Evidence |
|---|---|---|
| name, version, description, direction, enabled, primary_timeframe | same names | `backend/signals/strategy_loader.py:160`, `backend_nautilus/signals/strategy_loader.py:362` |
| required_conditions; legacy entry_conditions fallback | required_conditions only | `backend/signals/strategy_loader.py:66`, `backend/signals/strategy_validator.py:183` |
| optional_conditions.min_required and conditions | optional_min_required and optional_conditions | `backend/signals/strategy_loader.py:77`, `backend_nautilus/signals/strategy_validator.py:358` |
| condition module, indicator, operator, value, description, timeframe | same names | `backend/signals/strategy_loader.py:44`, `backend_nautilus/signals/strategy_validator.py:86` |
| Operators `> < >= <= == !=`; ordering values numeric; equality permits bool, number, string, null subject to catalog | same; list unsupported | `backend/signals/strategy_validator.py:16`, `backend/signals/strategy_validator.py:572`, `backend_nautilus/signals/strategy_validator.py:37` |
| Indicator name and timeframe | same; exact name, then suffixed lookup; runtime double suffix requires care | `backend/signals/strategy_validator.py:644`, `backend_nautilus/signals/strategy_validator.py:516` |
| exit_conditions | exit_conditions | `backend/signals/strategy_loader.py:88` |
| exit_config.stop_loss type fixed_pct, pct_from_entry, pct, percentage, below_indicator, atr_multiple, none | exit_config.stop_loss; tagged-union refinement pending | `backend/signals/strategy_loader.py:101`, `backend_nautilus/signals/strategy_validator.py:51` |
| top-level stop_loss and take_profit/take_profit_2 | mapped for equivalence; top-level stop_loss rejected by strict generator validator | `backend/signals/strategy_loader.py:100`, `backend/signals/strategy_validator.py:336` |
| exit_config.tp1_rr, tp2_rr | same | `backend/signals/strategy_loader.py:113` |
| exit_config.trailing nested and flat; activation, pct, structure | same fields; accepted type values UNKNOWN | `backend/signals/strategy_loader.py:194` |
| exit_config.max_hold_seconds, tp1_close_pct, context_invalidation, exit_on_exhaustion | same; policy enforcement remains at existing iterator point | `backend/signals/strategy_loader.py:215`, `backend/generator/llm_designer/exit_policy.py:181` |
| allow/deny require true/false, optional preserves omission; absent context_invalidation defaults true | run policy, not draft tri-state | `backend/generator/llm_designer/exit_policy.py:29`, `backend/generator/llm_designer/exit_policy.py:181` |
| position_size fixed_usd or convergence | not accepted from draft; run injects sizing | `backend/signals/strategy_loader.py:133`, `backend/signals/strategy_validator.py:239` |
| allowed_market_modes, cooldown_seconds, max_daily_trades, tags, macro_entry_gate_enabled | same names | `backend_nautilus/signals/strategy_loader.py:378` |
| Other validator-accepted flat SL and take_profit variants | UNKNOWN: loader execution equivalence not established | `backend/signals/strategy_validator.py:346` |
