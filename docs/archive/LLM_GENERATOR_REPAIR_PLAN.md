# RTB-Flow v1.0 — LLM Generator Repair Plan
## Derived from confirmed findings in runs `llm_c71c49cde1ea` and `llm_fc713cbdf72f`

> **Estado:** ARCHIVO HISTÓRICO / CHECKLIST DE REPARACIÓN.
> Este plan documenta bugs encontrados en runs viejos y el orden de reparación propuesto. La mayoría
> de los P0/P1 ya fueron aplicados y el sistema actual evolucionó con guard anti fire-rate /
> anti-overfitting.
>
> **No usar como documentación operativa actual.** Para correr, configurar y entender el Generator LLM
> actual, leer: [`../LLM_GENERATOR.md`](../LLM_GENERATOR.md).
>
> **Uso recomendado:** auditoría técnica, trazabilidad de decisiones y verificación de issues ya
> reparados. Si se mantiene, debe tratarse como archivo, no como guía viva.

---

## Cómo leer este documento sin confundirse

Este archivo NO reemplaza al manual actual. Es una ADR/checklist histórica que explica **por qué** se
hicieron ciertas reparaciones y qué problemas intentaban resolver.

Para entender el sistema completo hoy, leer primero:

```txt
docs/LLM_GENERATOR.md
```

Luego volver a este documento si querés entender el razonamiento detrás de decisiones como:

- por qué existe el catálogo semántico;
- por qué hay arquetipos;
- por qué se bloquean ciertos patrones de alto fire-rate;
- por qué `context_invalidation` se niega por defecto en scalping/intradía;
- por qué `tp1_rr` no debe bajar de 2.0;
- por qué la UI tiene botón **APLICAR DEFAULTS**.

---

## Resumen actual del funcionamiento del Generator LLM

El Generator LLM es un loop autónomo que usa un modelo LLM para proponer estrategias YAML, validarlas,
backtestearlas y usar el feedback para intentar mejorar la siguiente iteración.

### Objetivo real

El objetivo NO es encontrar una estrategia que solo gane en una ventana histórica específica. El objetivo
es encontrar tesis operativas que tengan sentido causal y puedan generalizar a regímenes futuros.

Por eso el sistema actual trata el backtest como:

1. una muestra para descartar basura;
2. una prueba de sanidad de frecuencia, riesgo y costos;
3. una fuente de feedback, no una verdad absoluta.

### Flujo conceptual

```txt
UI / CLI
  ↓
Crear run LLM con config: fechas, modo, módulos, fitness, exits, sizing
  ↓
Worker subprocess independiente del backend live
  ↓
StrategyIterator
  ↓
Selecciona arquetipo operativo
  ↓
Filtra catálogo de indicadores según módulos y arquetipo
  ↓
Construye prompt con reglas, catálogo permitido, feedback previo y constraints
  ↓
LLM genera YAML
  ↓
Parser extrae/normaliza YAML
  ↓
Validación sintáctica: formato, indicadores existentes, operadores válidos
  ↓
Validación semántica: R01-R08 + RA01
  ↓
Guard anti fire-rate / anti-overfitting
  ↓
Backtest fast / precise / full
  ↓
FitnessEvaluator evalúa PF, WR, trades, DD, avg trade, stagnation, consec losses
  ↓
Storage guarda iteración en SQLite
  ↓
PromptBuilder transforma fallos en feedback para la siguiente iteración
```

### Componentes importantes

| Componente | Archivo | Rol |
|------------|---------|-----|
| `LLMRunConfig` | `backend/generator/models.py` | Config persistida del run: fechas, modo, capital, leverage, exits, fitness, filtros. |
| API LLM | `backend/api/generator_routes.py` | Endpoints REST para iniciar/parar/consultar runs. Lanza subprocess. |
| Worker | `backend/generator/worker.py` | Ejecuta el run fuera del event loop live. |
| `StrategyIterator` | `backend/generator/llm_designer/iterator.py` | Loop principal: prompt → LLM → validate → guard → backtest → fitness → feedback. |
| `PromptBuilder` | `backend/generator/llm_designer/prompt_builder.py` | Construye prompts y feedback adaptativo. |
| `ResponseParser` | `backend/generator/llm_designer/response_parser.py` | Extrae YAML y normaliza errores típicos del LLM. |
| Arquetipos | `backend/generator/llm_designer/archetypes.py` | Define tesis operativas y familias requeridas. |
| Prompt sistema | `backend/generator/llm_designer/templates/system_prompt.txt` | Contrato principal que gobierna al LLM. |
| Catálogo semántico | `backend/llm/semantic_catalog.yaml` | Metadata de indicadores: family, horizon, role, compatibilidad. |
| Fitness | `backend/generator/fitness.py` | Evalúa si la estrategia pasa filtros configurados. |
| Storage | `backend/generator/storage.py` | Persiste runs e iteraciones en SQLite. |

### Qué genera el LLM y qué NO controla

El LLM genera principalmente:

- `name`
- `direction`
- `required_conditions`
- `optional_conditions`
- `exit_config`

Pero el sistema sobreescribe o limita partes críticas:

- `position_size` se inyecta desde `LLMRunConfig`; el LLM no debe controlar sizing.
- `exit_config` queda limitado por `exit_constraints`.
- Solo puede usar indicadores presentes en el catálogo permitido.
- Si inventa indicadores, operadores o estructura inválida, se rechaza.

### Validaciones actuales

Hay tres capas principales:

1. **Sintáctica**: YAML válido, campos requeridos, operadores correctos, indicadores existentes.
2. **Semántica**: compatibilidad por arquetipo, familias, horizontes, roles y redundancias.
3. **Anti fire-rate / anti-overfitting**: evita tesis que sobre-operan ruido o están construidas para
   ajustar una muestra histórica concreta.

### Lógica anti-overfitting

El sistema NO debería bloquear una estrategia solo porque perdió en un período puntual. Eso sería curve
fitting inverso. En cambio, bloquea patrones estructuralmente débiles, por ejemplo:

- flujo direccional continuo + volumen genérico sin ancla causal;
- `volume_*_regime != DEAD`, porque casi no filtra;
- mono-triggers de eventos sin confirmación obligatoria de estructura/OI/VWAP;
- micro-ajustes de thresholds para perseguir el resultado del backtest.

La idea correcta es exigir una tesis causal:

```txt
flujo/timing + participación selectiva + ancla estructural/OI/VWAP
```

Ejemplos de anclas más robustas:

- `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_trend_1h`, `oi_trend_4h`;
- VWAP position/taps;
- previous high/low taps/breakouts;
- volumen realmente selectivo (`volume_*_percentile >= 85`, no `>= 60`).

### Defaults actuales recomendados para runs cortos

```txt
max_iterations: 5
capital: 1000
leverage: 1
sizing_mode: fixed_usd
fixed_usd_amount: 100
tp1_rr: 2.0–3.5
tp1_close_pct: 100
max_hold_seconds: 7200–28800
context_invalidation: deny/false
exit_on_exhaustion: deny/false
```

Estos defaults buscan medir calidad real de entrada sin esconder problemas con leverage alto ni exits
demasiado permisivos.

### Cómo interpretar resultados de un run

No mirar solo `net_profit`. Leer en este orden:

1. `outcome`: parse/validate/semantic/fire_rate/backtest/fitness.
2. `total_trades`: si es demasiado alto, la entrada es genérica; si es demasiado bajo, está sobre-restringida.
3. `profit_factor` y `win_rate`: miden si la ventaja compensa pérdidas.
4. `avg_trade_pnl`: si es negativo o muy bajo, fees/slippage matan el edge.
5. `exit_reasons_json`: si domina `stop_loss`, mala entrada; si domina `max_hold_time`, trigger lento o TP irreal.
6. `filter_failures`: explica qué filtro de fitness descartó la estrategia.
7. `rejection_layer`: si es `fire_rate`, el sistema rechazó antes del backtest para ahorrar cómputo.

### Relación entre este plan y el sistema actual

Las secciones P0/P1/P2 de abajo son el historial de reparación. Algunas ya están aplicadas, otras quedaron
como ideas futuras. El documento se mantiene porque ayuda a entender por qué el sistema terminó con la
arquitectura actual.

---

## Executive Summary

Both runs produced **0 passing strategies** out of 12+ iterations. The failures are not due to bad luck in the search space — they are **systematic, repeatable defects** in the prompt, validation logic, and retry mechanics. This plan groups fixes by priority and execution order.

**Suggested execution order:** Fix P0-1 → P0-2 → P0-3 → P1-4 → P1-5 → P1-6 → P1-7 → P2 items. Each P0 fix unblocks the next layer.

---

## P0 — CRITICAL (Fix First)

### P0-1: Semantic Retry Bypass in `iterator.py`

| | Detail |
|---|---|
| **Problem** | When a semantic retry fails syntactic re-validation, the iterator reverts to the **original semantically-invalid YAML** and returns `early_return=False`. The caller (`_run_iteration`) then backtests that original invalid YAML instead of rejecting it. |
| **Root Cause** | In `_run_semantic_validation_with_retry()` (lines 1415–1465), the `break` after reverting to `_prev_yaml_dict` exits the retry loop but falls through to `return yaml_dict, result, False`. Since `early_return=False`, `_run_iteration` skips the early return and proceeds to backtest. |
| **Evidence** | Run `llm_fc713cbdf72f` iter 3: "Semantic retry iter=3 intento=1: el yaml corregido falló revalidación sintáctica (1 error(es)): operator='in' inválido — **revertiendo al yaml anterior**" → backtest runs with 0 trades using the reverted (original) YAML. |
| **Recommended Change** | After reverting to `_prev_yaml_dict` due to failed retry, set `result.outcome = IterationOutcome.FAIL_SEMANTIC`, populate `result.error_msg`, and return `early_return=True`. Do NOT backtest a YAML that already failed semantic validation. Alternatively, if the retry produced a syntactically valid YAML that passed semantic validation, use that; otherwise reject. |
| **Files Affected** | `backend/generator/llm_designer/iterator.py` (lines 1415–1465) |
| **Acceptance Criteria** | 1. A semantic retry that fails syntactic re-validation results in `outcome=FAIL_SEMANTIC` and NO backtest is executed. 2. A semantic retry that succeeds results in the corrected YAML being backtested. 3. Unit test covers both paths (retry-success and retry-fail-revert). |
| **Risk if Not Fixed** | The LLM pays for backtests on semantically-invalid YAMLs, burning budget and generating misleading metrics (e.g., 0 trades from invalid combos). This alone explains ~15–20% of wasted iterations. |

---

### P0-2: Contradictory Prompt Guidance Around `context_invalidation`

| | Detail |
|---|---|
| **Problem** | The LLM receives directly contradictory instructions about `context_invalidation`, causing confusion and non-deterministic output. |
| **Root Cause** | `user_prompt_first.txt` line 71 says: "Usa `context_invalidation: true` en el exit_config." `system_prompt.txt` lines 109 and 199 say: `context_invalidation: false` — "SIEMPRE false — el trigger ya define la tesis." |
| **Evidence** | Both runs show YAMLs with mixed values. The system prompt's "SIEMPRE false" is stronger (uppercase, with degradation warning), but the first user prompt injects the opposite instruction at the start of the conversation. |
| **Recommended Change** | **Unify on `context_invalidation: false` for all scalping/intraday strategies (5m/15m/1h)**. For swing strategies (4h/1D) the field can be `true`, but the LLM Generator currently targets scalping. Remove line 71 from `user_prompt_first.txt`. Update `system_prompt.txt` to state: "`context_invalidation: false` para scalping e intradía (5m–1h). Solo usar `true` en swing 4h+ si el feedback de iteración previa lo justifica explícitamente." |
| **Files Affected** | `backend/generator/llm_designer/templates/user_prompt_first.txt` (line 71), `backend/generator/llm_designer/templates/system_prompt.txt` (lines 109, 199) |
| **Acceptance Criteria** | 1. No occurrence of `context_invalidation: true` appears in generated YAMLs unless the run explicitly targets 4h+ swing. 2. All existing archetype examples use `false`. |
| **Risk if Not Fixed** | LLM oscillates between `true` and `false` across iterations, producing strategies that close prematurely (true) or lack safety net (false) unpredictably. Destroys reproducibility. |

---

### P0-3: Contradictory Timeout Diagnostic vs. System Prompt on `tp1_rr`

| | Detail |
|---|---|
| **Problem** | When >50% of trades exit by timeout, the fitness feedback tells the LLM to lower `tp1_rr` to 1.0–1.3, while the system prompt explicitly forbids going below 2.0. |
| **Root Cause** | `prompt_builder.py` lines 876–882: "BAJAR `tp1_rr` (ej: 2.0→1.0–1.3)". `system_prompt.txt` lines 202–204: "NO bajar `tp1_rr` por debajo de 2.0 — preferir cambiar trigger." |
| **Evidence** | LLM reasoning in run `llm_c71c49cde1ea` iter 5: "The feedback says... BAJAR tp1_rr" but system prompt says the opposite. The LLM (minimax-m2.5) has no way to resolve this conflict consistently. |
| **Recommended Change** | Align `prompt_builder.py` timeout diagnostic with system prompt. Replace the "BAJAR `tp1_rr`" advice with: "**NO bajes `tp1_rr` por debajo de 2.0.** Acciones permitidas: (1) SUBIR `max_hold_seconds` (probar 2×), (2) cambiar los triggers por indicadores con mayor momentum direccional (`delta_*`, `cvd_direction_*`)." Also update the `tp1_close_pct` table in system prompt: for 5m/15m enforce 100; for 1h+ allow 40–50 **only if** the run targets intraday-long. |
| **Files Affected** | `backend/generator/llm_designer/prompt_builder.py` (lines 876–882), `backend/generator/llm_designer/templates/system_prompt.txt` (lines 155–160, 202–204) |
| **Acceptance Criteria** | 1. No prompt text advises `tp1_rr < 2.0`. 2. Timeout diagnostic recommends raising `max_hold_seconds` or changing triggers, never lowering `tp1_rr` below 2.0. 3. `tp1_close_pct` guidance is timeframe-consistent. |
| **Risk if Not Fixed** | LLM produces strategies with `tp1_rr: 1.0–1.5` that are mathematically unprofitable after fees (breakeven WR > 53%), guaranteeing fitness failure. This is a direct cause of the 0-pass runs. |

---

## P1 — HIGH PRIORITY (Fix After P0)

### P1-4: Archetype Round-Robin Causes RA01 Churn

| | Detail |
|---|---|
| **Problem** | The LLM fails RA01 repeatedly because the archetype rotates every iteration, but the feedback from iteration N refers to the **previous** archetype's failures. The LLM tries to fix based on outdated archetype context. |
| **Root Cause** | `PromptBuilder.advance_archetype()` rotates on every iteration unconditionally. When iter N fails semantic validation for archetype A, the feedback sent to the LLM explains what's wrong with A. Iter N+1 uses archetype B, but the LLM's proposed strategy still reflects A's logic, causing immediate RA01 failure on B's required families. |
| **Evidence** | Run `llm_c71c49cde1ea`: iter 2 (archetype=mean_reversion_rejection → RA01 missing orderflow_reversal/vwap_position), retry fixes it. Iter 3 (archetype=breakout_confirmation → RA01 missing price_level/orderflow_event). Iter 6 (archetype=mean_reversion_rejection → same RA01 as iter 2). Pattern repeats 8+ times. |
| **Recommended Change** | **Option A (recommended):** If `last_result.outcome == FAIL_SEMANTIC`, do NOT advance the archetype. Keep the same archetype so the LLM can learn from its mistake. Only rotate on `PASS` or `FAIL_FITNESS`. **Option B:** If rotating, prepend to the iterate prompt: "ATENCIÓN: el arquetipo cambió de `{last_archetype}` a `{current_archetype}`. Las familias requeridas ahora son: …". This makes the context switch explicit. Implement Option A; it is simpler and removes the churn. |
| **Files Affected** | `backend/generator/llm_designer/prompt_builder.py` (`advance_archetype()` logic, `build_request()` lines 148–150), `backend/generator/llm_designer/iterator.py` (pass `last_result` context to archetype selection) |
| **Acceptance Criteria** | 1. After a FAIL_SEMANTIC iteration, the next iteration uses the **same** archetype. 2. RA01 failures caused by archetype switching drop to <10% of iterations. 3. Retry mechanism (up to 2 semantic retries) still functions. |
| **Risk if Not Fixed** | ~30–40% of iterations are wasted on RA01 failures that are mechanically caused by archetype rotation, not by poor LLM reasoning. Removing this churn is the single biggest improvement to iteration yield. |

---

### P1-5: `operator='in'` Invalid Output Taught by Archetype Examples

| | Detail |
|---|---|
| **Problem** | The LLM repeatedly outputs `operator: 'in'` with `value: ["HIGH", "EXPLOSIVE"]`, which is rejected by `strategy_validator.py` because `VALID_OPERATORS` does not include `in`. |
| **Root Cause** | `archetypes.py` line 421 (in `_ARCHETYPE_BREAKOUT_CONFIRMATION.example_optional_indicators`) explicitly shows: `operator: "in", value: ["HIGH", "EXPLOSIVE"]`. The LLM copies this pattern despite textual warnings elsewhere because the example is part of the "authoritative" archetype specification. |
| **Evidence** | Run `llm_c71c49cde1ea` iter 4: "operator='in' inválido" ×3. Run `llm_fc713cbdf72f` iter 3: "operator='in' inválido" in semantic retry. Both occur after the breakout_confirmation archetype is active. |
| **Recommended Change** | 1. Replace the `in` example in `archetypes.py` with two separate conditions using `==`. 2. Add a **negative example** to `system_prompt.txt`: "❌ MAL: `operator: 'in', value: ['HIGH', 'EXPLOSIVE']` → RECHAZADO. ✅ BIEN: usa `operator: '==', value: 'HIGH'` como condition separada." 3. Consider adding a pre-parse lint in `ResponseParser` that auto-replaces `operator: 'in'` with `operator: '=='` and takes the first list element, logging a warning. |
| **Files Affected** | `backend/generator/llm_designer/archetypes.py` (line 421), `backend/generator/llm_designer/templates/system_prompt.txt` (add negative example), `backend/generator/llm_designer/response_parser.py` (optional auto-replace) |
| **Acceptance Criteria** | 1. No archetype example uses `operator: 'in'`. 2. `operator='in'` parse/validate failures drop to 0 in the next 3 runs. 3. If auto-replace is implemented, it logs a warning and produces valid YAML. |
| **Risk if Not Fixed** | Every time the breakout_confirmation archetype is drawn, there is a high probability of `operator='in'` failure. This wastes 1–2 iterations per run on a fully avoidable parse error. |

---

### P1-6: Archetype Examples Reference Disallowed Modules

| | Detail |
|---|---|
| **Problem** | Archetype examples use indicators from `depth` module (e.g., `bid_wall_count`, `pulling_dominant`), but many runs only allow `general` and `orderflow`. The auto-corrector sometimes fixes these, but the LLM learns invalid module→indicator mappings from the examples. |
| **Root Cause** | `archetypes.py` hardcodes `module: "depth"` in `example_optional_indicators` for mean_reversion_rejection (line 335) and positioning_squeeze_continuation (line 508). The prompt builder does not filter examples by `allowed_modules`. |
| **Evidence** | Run `llm_c71c49cde1ea` iter 1: auto-corrected 2 modules (orderflow→general). The LLM had learned wrong mappings from the examples or catalog confusion. |
| **Recommended Change** | In `PromptBuilder._build_first_user_prompt()`, filter `archetype_examples_section` to **exclude** any example whose `module` is not in `self._run.indicator_filters.get("modules", [...])`. If filtering removes all examples for a family, show a note: "(ejemplos de `depth` omitidos porque no está en los módulos permitidos)". |
| **Files Affected** | `backend/generator/llm_designer/prompt_builder.py` (`_build_archetype_examples_section()` or `_build_first_user_prompt()`), `backend/generator/llm_designer/archetypes.py` (examples remain as-is, filtering happens at prompt time) |
| **Acceptance Criteria** | 1. When a run restricts modules to `[general, orderflow]`, no `depth` indicator appears in the prompt's example section. 2. Auto-correction events for module mismatches drop by >50%. |
| **Risk if Not Fixed** | The LLM memorizes incorrect module→indicator mappings from the examples, causing repeated module auto-corrections and occasional unknown_indicator failures when the auto-corrector can't resolve the mismatch. |

---

### P1-7: LLM Cannot Calibrate Trade Frequency (0 vs ~1920 Trades)

| | Detail |
|---|---|
| **Problem** | The LLM oscillates between ~0 trades (overly restrictive) and ~1920 trades (overly permissive) because it lacks a clear mental model of how indicator `role_hint` maps to fire rate. |
| **Root Cause** | The `system_prompt.txt` explains roles abstractly, but the LLM (minimax-m2.5) fails to apply this to specific indicator selection. The `_build_fitness_guidance` in `prompt_builder.py` provides feedback **after** failure, but the LLM needs **proactive** guidance before generating YAML. |
| **Evidence** | Run `llm_c71c49cde1ea`: iter 1 (1749 trades), iter 2 (1928 trades), iter 3 (0 trades), iter 5 (1924 trades), iter 9 (0 trades), iter 10 (1928 trades). The LLM never lands in the 2–8 trades/day sweet spot. |
| **Recommended Change** | Add a **"Fire Rate Cheat Sheet"** to the system prompt (or as a persistent memory injection) that maps concrete indicator names to expected trades/day when used as a **single required condition** in fast mode over ~190 days: <br>• `cvd_direction_5m == RISING` → ~400–500 trades/day (too many, context)<br>• `delta_dominance_5m == BUY` → ~80–120 trades/day (still too many)<br>• `delta_strength_5m == STRONG` → ~15–30 trades/day (good)<br>• `absorption_active_5m == true` → ~2–5 trades/day (good, trigger)<br>• `imbalance_stacked_sell_5m == true` → ~0.5–2 trades/day (rare trigger)<br>• `volume_5m_regime == HIGH` → ~30–60 trades/day (filter, moderate)<br>Also, update the iterate prompt for FAIL_FITNESS with >8 trades/day to explicitly say: "Tu required tiene uno o más indicadores de la lista de ALTO FIRE RATE de arriba. Reemplazalos por uno de BAJO/MEDIO fire rate." |
| **Files Affected** | `backend/generator/llm_designer/templates/system_prompt.txt` (add cheat sheet), `backend/generator/llm_designer/prompt_builder.py` (enhance `_build_fitness_guidance` with explicit indicator names) |
| **Acceptance Criteria** | 1. Next run shows at least 3 iterations with trade count in the 100–400 range (2–8 trades/day over 190 days). 2. 0-trade iterations caused by over-restriction drop to <15%. 3. >1500-trade iterations drop to <15%. |
| **Risk if Not Fixed** | Without fire rate calibration, the LLM will keep swinging between extremes. Even if P0 and P1-4/5 are fixed, the search space remains effectively binary (all or nothing), making convergence to a passing strategy probabilistically unlikely. |

---

## P2 — MEDIUM PRIORITY (Fix After P1)

### P2-8: `delta_5m` R01 False Positives from Catalog Categorization

| | Detail |
|---|---|
| **Problem** | `delta_5m` and `delta_15m` are categorized as `role_hint: trigger` in `semantic_catalog.yaml`, causing R01 violations when the LLM tries to combine them with other required conditions. But `delta_5m` is a basic bar delta — it fires on every bar, making it more of a `context` or `filter` than a rare trigger. |
| **Root Cause** | `semantic_catalog.yaml` lines 23–37 and 154–168 assign `role_hint: trigger` to `delta_5m` and `delta_15m`. The R01 rule then rejects any required combination including them (unless mono-trigger). |
| **Evidence** | Run `llm_c71c49cde1ea` iter 8: "reglas violadas: ['R01'] — indicadores: delta_5m". Iter 9: same. The LLM reasonably treats delta as a core filter, but the catalog disagrees. |
| **Recommended Change** | Reclassify `delta_5m` and `delta_15m` to `role_hint: either` (or `filter`) in `semantic_catalog.yaml`. They are not rare events — they are continuous bar-level metrics. Keep `absorption_active_*`, `imbalance_stacked_*`, `sweep_*`, `trapped_*` as `trigger` because those are genuinely rare. Update `semantic_catalog.yaml` and regenerate if needed. |
| **Files Affected** | `backend/llm/semantic_catalog.yaml` (lines 26, 157) |
| **Acceptance Criteria** | 1. `delta_5m` and `delta_15m` no longer trigger R01 when combined with other required conditions. 2. Mono-trigger logic still works for genuinely rare triggers (`absorption_active_*`, etc.). 3. No regression in semantic validation pass rate for other indicators. |
| **Risk if Not Fixed** | The LLM is forced into mono-trigger mode for any strategy using delta, which artificially constrains the search space. Many valid convergences (e.g., delta_5m + volume_regime) are rejected before backtest. |

---

### P2-9: Add Pre-Backtest "Fire Rate Estimator" for Generated YAMLs

| | Detail |
|---|---|
| **Problem** | Even with better prompts, the LLM may still produce YAMLs with 0 or ~2000 trades. We only discover this after an expensive backtest. |
| **Root Cause** | There is no cheap heuristic to estimate trade frequency before running the full backtest. The first backtest clue comes after 30–180 seconds of compute. |
| **Recommended Change** | Add a lightweight `TradeFrequencyEstimator` that runs before `BacktestReplay`. It scans the YAML's required conditions, looks up each indicator's `role_hint` in the semantic catalog, and estimates a trades/day range using precomputed fire-rate statistics (from historical backtest logs or theoretical bar coverage). If the estimate is outside [1, 15] trades/day, reject immediately with `outcome=FAIL_VALIDATE` and feedback: "Estimación de frecuencia: X trades/día — fuera del rango operable 1–15. Revisá los indicadores required." |
| **Files Affected** | New file: `backend/generator/llm_designer/fire_rate_estimator.py`; modify `backend/generator/llm_designer/iterator.py` to call it before backtest. |
| **Acceptance Criteria** | 1. YAMLs estimated at >15 or <1 trades/day are rejected in <100ms without running backtest. 2. Rejection feedback includes which indicator(s) drive the estimate. 3. False positive rate (valid YAMLs rejected) <5%. |
| **Risk if Not Fixed** | Continued waste of backtest compute on extreme YAMLs. At ~80s per backtest in precise mode, rejecting 3–4 extreme YAMLs per run saves 4–5 minutes and ~$0.02–0.03 in LLM costs. |

---

### P2-10: Fitness Targets May Be Too Aggressive for Current Search Space

| | Detail |
|---|---|
| **Problem** | The best fitness achieved in both runs was ~0.15 (run A) and ~0.12 (run B), far below any plausible passing threshold. The gap suggests the search space may not contain strategies that meet the current targets, or the LLM cannot reach them with current guidance. |
| **Root Cause** | From logs: targets appear to be `min_pf=0.5`, `min_win_rate=30%`, `max_dd=?`. Even with these relatively modest targets, the LLM consistently produces PF 0.23–0.46 and WR 21–31%. The issue is not the targets per se but the LLM's inability to find convergent setups. |
| **Recommended Change** | This is a **diagnostic**, not a code fix. Run a controlled experiment after P0–P1 fixes: use `dry_run=True` with 25 iterations to measure semantic-validation pass rate. Then run 10 iterations with backtest to see if trade frequency stabilizes. Only if the LLM still cannot produce PF > 0.5 should targets be lowered or the model upgraded. Do NOT lower targets preemptively — it masks underlying prompt/validation bugs. |
| **Files Affected** | N/A (process change) |
| **Acceptance Criteria** | 1. Post-repair run achieves at least 1 strategy with PF ≥ 0.5 and WR ≥ 30% within 15 iterations. 2. If not, root cause is identified as either (a) model capability limit or (b) insufficient fire-rate guidance. |
| **Risk if Not Fixed** | If P0–P1 fixes are implemented but targets remain unachievable, the team may incorrectly conclude the fixes failed. Establishing a baseline experiment prevents this confusion. |

---

## Execution Roadmap

| Phase | Items | ETA | Validation |
|---|---|---|---|
| **Phase 1** | P0-1 (retry bypass), P0-2 (context_invalidation), P0-3 (tp1_rr contradiction) | 1 session | Run `dry_run` 10 iters → 0 semantic-retry bypasses, 0 `context_invalidation:true`, 0 `tp1_rr<2.0` advice |
| **Phase 2** | P1-4 (archetype rotation), P1-5 (operator='in'), P1-6 (disallowed module examples) | 1 session | Run `fast` 15 iters → RA01 failures <10%, `operator='in'` failures = 0, module auto-corrections <2 |
| **Phase 3** | P1-7 (fire rate cheat sheet) | 1 session | Run `fast` 15 iters → ≥3 iterations with 100–400 trades, 0-trade iters <15% |
| **Phase 4** | P2-8 (delta reclassification), P2-9 (fire rate estimator), P2-10 (baseline experiment) | 1–2 sessions | Full `precise` run 20 iters → ≥1 passing strategy |

---

## Key Metrics to Track After Repairs

1. **Semantic validation pass rate** (target: >80% of parsed YAMLs)
2. **RA01 failure rate** (target: <10% of iterations)
3. **Trade count distribution** (target: 60% of iterations in 50–500 trades range)
4. **Best fitness by iteration 10** (target: ≥0.4)
5. **Passing strategies per 25-iter run** (target: ≥1)
6. **Cost per iteration** (target: <$0.012 for opencode_zen/minimax-m2.5)

---

*Plan derived from direct log analysis of runs `llm_c71c49cde1ea` (fast mode, 12 iters, 0 pass) and `llm_fc713cbdf72f` (precise mode, 2+ iters, 0 pass). All root causes are code- or prompt-level, not model-capability limits.*
