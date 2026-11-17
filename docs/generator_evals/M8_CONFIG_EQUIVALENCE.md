# M8.1 — Configuración LLM: equivalencia actual

Inventario de defaults, no promesa de paridad ni cambio de comportamiento. Referencias: UI `frontend/src/hooks/useGenerator.ts:106-203` (U), admisión y mapper `backend/api/generator_routes.py:388-495,607-671` (A), run `backend/generator/models.py:226-315` (R), designer `backend/generator/llm_designer/models.py:52-148` (D), CLI `scripts/llm_generator.py:591-698,702-767,1496-1564` (C). `—` significa no expuesto/no aplicable, no necesariamente ausencia del valor efectivo. El builder U usa fechas y screening gates del config general, no de `llm`.

| Campo | UI → JSON | API default → modelo | CLI actual |
|---|---|---|---|
| strategy_brief | vacío → root | requerido, strip → R | `--strategy-brief` requerido |
| direction | LONG | BOTH → R BOTH | `--direction` BOTH |
| trigger_timeframes | 5m,15m,1h | igual → R igual | `--timeframes` igual |
| context_timeframes | 4h,1D | igual → R igual | `--context-timeframes` igual |
| backtest_mode | precise, builder fuerza precise | precise, fast normalizado a precise → R default fast | `--backtest-mode` fast (también ofrece full) |
| date_from/date_to | config general → run_config | 2026-01-01 / 2026-03-10 → R vacíos | `--date-from`/`--date-to` requeridos |
| max_iterations | 25 | 25 → R 25 | `--max-iterations` 25 |
| initial_capital | 1000 | 1000 → R 1000 | `--initial-capital` 10000 |
| leverage | 1 | 1 → R 1 | `--leverage` 10 |
| sizing_mode | fixed_usd | fixed_usd → R fixed_usd | `--sizing-mode` fixed_usd |
| sizing_params | fixed_usd_amount=250 | {} → R {}; validación usa fallback 250 (`backend/generator/models.py:19-21,367-372`) | `--fixed-usd` None → fixed_usd=250; `--position-pct`, `--base-pct`, `--per-extra`, `--max-pct` None → defaults según modo (`scripts/llm_generator.py:658-670,711-729`) |
| exit_constraints.sl_range | [0.3,1.5] | igual → R igual | `--sl-range` igual |
| exit_constraints.tp1_range | [2,3.5] | igual → R igual | `--tp1-range` igual |
| exit_constraints.tp2_range | [3,5] | igual → R igual | `--tp2-range` igual |
| exit_constraints.trailing_types | [breakeven] | igual → R igual | `--trailing-types` breakeven |
| exit_constraints.max_hold_range | [7200,28800] | igual → R igual | `--max-hold-range` igual |
| exit_constraints.tp1_close_range | [100,100] | igual → R igual | `--tp1-close-range` igual |
| exit_constraints.exit_on_exhaustion | deny | igual → R igual | `--exit-on-exhaustion` deny |
| exit_constraints.context_invalidation | deny | igual → R igual | `--context-invalidation` deny |
| exit_constraints.sl_types / tp_types | ausentes | ausentes → R ausentes | `--sl-types` fixed_pct / `--tp-types` rr_ratio |
| fitness_targets.min_pf | 1 | {} → R {} | `--min-pf` 1 |
| fitness_targets.max_dd | 25 | {} → R {} | `--max-dd` 20 |
| fitness_targets.min_trades | 10 | {} → R {} | `--min-trades` 100 |
| fitness_targets.min_win_rate | 0 | {} → R {} | `--min-win-rate` 0 |
| fitness_targets.max_consec_loss | 15 | {} → R {} | `--max-consec-loss` 20 |
| fitness_targets.min_avg_pnl | 0 | {} → R {} | `--min-avg-pnl` 0 |
| fitness_targets.min_avg_pnl_enabled | false | {} → R {} | — |
| fitness_targets.max_stagnation | 100 | {} → R {} | `--max-stagnation` 40 |
| fitness_targets.min_payout | 0 | {} → R {} | — |
| screening_gates | config general → run_config | floor 5, min/day .15, max/day 30, active .30; mapper `exclude_unset` → R {} si omitido (`backend/api/generator_routes.py:285-291,629`) | — |
| indicator_filters.modules | [orderflow] | {} → R {}; validación rechaza vacío | `--modules` general,orderflow |
| indicator_filters.families | null | {} → R {} | `--families` None |
| indicator_filters.exclude | [] | {} → R {} | `--exclude` vacío |
| slippage_pct / taker_fee / maker_fee | omitidos | .01 / .00055 / .00020 → R igual | — |
| imbalance_warmup_days | omitido | 0 → R 0 | — |
| label | vacío se omite | vacío → R vacío | `--label` vacío |
| source | omitido | web → R default cli | start-run cli |
| use_memory / memory_top_n / memory_mode | false / 5 / off | igual → R igual | — |
| enabled_archetypes | null (array vacío → null) | null → R null | — |
| provider | openai | openai → D openai | auto-run `--provider` anthropic |
| model | gpt-6.1-sol (vacío → null) | null → D null (default del proveedor) | auto-run `--model` None |
| temperature / temperature_override | .7 / false | igual → D igual | `--temperature` .7; override — |
| max_tokens / response_format | 4096 / yaml_strategy | igual → D igual | `--max-tokens` 4096 / `--response-format` yaml_strategy |
| target_passed | 3 | 1 → D 1 | `--target-passed` 1 |
| max_budget_usd | 5 | 1 → D 1 | `--max-budget` 1 |
| max_consecutive_failures → max_failures | 12 | 12 → D 12 | `--max-failures` 5 |
| no_improvement_patience → patience | 15 | 10 → D 10 | `--patience` 10 |
| dry_run | false; builder fuerza false | false → D false | `--dry-run` false |
| context_window_budget / max_context_turns | omitidos | .85 / 6 → D igual | — |
| compact_history / compact_keep_last_turns / compact_assistant_max_chars / semantic_repair_attempts | omitidos | no expuestos → D true / 2 / 200 / 1 | — |
| planner_mode | omitido | off → D off; separate requiere flag | — |
| generator_features | omitido | null → D `GeneratorFeatures` todos false; keys desconocidas rechazadas | — |
| use_nautilus | omitido | true; no se mapea a R/D | — |
| strategy_request | omitido | null; brief puede derivarse de request | — |
| enforce_diversity | true pero builder lo omite | prohibido por body estricto; no existe en D | — |
| run_id / run_type | omitidos | mapper asigna ID y llm → R | start-run genera ID; auto-run exige `--run-id` |
| catalog_snapshot / status / best_fitness / passed_count / failed_count / created_at / updated_at / stop_reason / archetype | no enviados | no son campos de admisión; R defaults {}, in_progress, 0, 0, 0, vacío, vacío, null, null | snapshot y estado derivados al crear run |

`submit` permanece retirado: no es un camino operativo de backtest. `start-run`/`auto-run` no son equivalentes al lanzamiento web; no se declara paridad de ejecución.

## Límite de preflight de configuración

`normalize_launch_payload` versión 1 usa por defecto `MilestoneRunBody` y el mapper de milestone (la web usa `/llm/milestones`); con `mode=classic` reutiliza `LLMRunBody` y el mapper classic (`/llm/runs`). Las flags M1–M7 y `planner_mode=separate` son solo classic. Ambos modos usan `LLMRunConfig.validate`; errores Pydantic conservan su mensaje y ubicación, errores de configuración se agrupan en `run_config`. Su `body` conserva los campos explícitos (incluyendo los normalizados), para no cambiar semánticas dependientes de presencia. No evalúa cobertura, proveedor, credenciales, engine, coordinator ni run en curso; no es evidencia de readiness. La preflight HTTP existente sigue siendo autoridad para esas comprobaciones y debe ser llamada por la CLI futura. Este módulo no importa backend_nautilus ni altera cache; las flags no llegan a BacktestConfig. Decisión explícita del owner para M8 slice 1: paridad de configuración solamente; readiness completa queda para el endpoint HTTP (slice 2).
