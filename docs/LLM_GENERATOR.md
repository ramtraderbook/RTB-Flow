# LLM Generator — RTB-Flow v1.0

Sistema de generación autónoma de estrategias de trading usando LLMs. El LLM Designer es el tercer
modo del `GeneratorEngine`, junto a `auto` (combinatorio) y `manual` (YAML directo).

> **Estado:** Implementado y activo (v2 — pipeline semántico con arquetipos).
> Doc de diseño original: [`LLM_GENERATOR_V2_SEMANTIC.md`](LLM_GENERATOR_V2_SEMANTIC.md)

---

## Arquitectura General

```
┌─────────────────────────────────────────────────────────────────────┐
│  FRONTEND (GeneratorPage — tab "LLM")                               │
│    ConfigPanel [tab llm] → useGenerator.js → fetch REST + WS        │
│    LLMResultsPanel → LLMSummaryBar + LLMIterationsTable + LLMTopPanel│
└─────────────────────────────────────────────────────────────────────┘
                          │ REST + WebSocket
┌─────────────────────────────────────────────────────────────────────┐
│  BACKEND — /api/generator/llm/runs/...                              │
│    generator_routes.py → subprocess.Popen(backend.generator.worker) │
│                                │                                    │
│    backend.generator.worker (subprocess)                            │
│    └── GeneratorEngine.run_llm()                                    │
│        └── StrategyIterator (loop autónomo, ~743 indicadores)       │
│            ├── PromptBuilder v2 (arquetipo + catálogo filtrado)     │
│            ├── LLMProvider (Anthropic / OpenCode Zen)               │
│            ├── ResponseParser (extrae YAML + reasoning)             │
│            ├── ContextManager (historial multi-turno)               │
│            ├── Validator chain (sintáctico → semántico → RA01)      │
│            ├── BacktestReplay (modo fast / precise / full)          │
│            ├── FitnessEvaluator (filtros configurables)             │
│            └── GeneratorStorage (persiste cada iteración en SQLite) │
└─────────────────────────────────────────────────────────────────────┘
```

### Modo de ejecución: subprocess

`POST /api/generator/llm/runs` lanza el worker en un **proceso separado** via `subprocess.Popen`.
El proceso padre (FastAPI) solo corre un watcher asyncio liviano que espera a que el subprocess
termine y limpia el estado global. Esto aísla el loop de generación del event loop del servidor.

La comunicación entre subprocess y frontend ocurre a través de **SQLite** (`GeneratorStorage`):
el worker escribe iteraciones; el endpoint `/llm/runs/{id}/status` lee desde DB; el frontend hace
polling cada 4s. Los eventos `llm_activity` llegan por WebSocket para actualizaciones en tiempo real.

---

## Pipeline v2 — Semántico con Arquetipos

La diferencia principal respecto a v1 es que el LLM ya no recibe el catálogo completo (~743 indicadores)
para elegir libremente. En cambio:

1. **Se selecciona un arquetipo** (round-robin o fijo por config): define la tesis operativa.
2. **El catálogo se filtra** al subset de indicadores compatibles con ese arquetipo.
3. **El LLM genera dentro de ese espacio reducido**, con reglas explícitas de compatibilidad.
4. **El validador semántico rechaza** lo que queda fuera: mezclas de horizonte, redundancias,
   triggers usados como filtros, etc.

### Arquetipos implementados (`backend/generator/llm_designer/archetypes.py`)

| Arquetipo | Tesis operativa | Familias requeridas |
|-----------|----------------|---------------------|
| `momentum_continuation` | Seguir el flujo direccional en scalping/intradía | `orderflow_momentum` + `volume_regime` |
| `mean_reversion_rejection` | Rechazo en nivel de referencia | `orderflow_reversal` + `vwap_position` |
| `breakout_confirmation` | Rotura confirmada de máximo/mínimo de período | `price_level` + `orderflow_event` |
| `positioning_squeeze_continuation` | Squeeze de posiciones (trapped + OI) | `positioning` + `orderflow_reversal` |

---

## Loop Autónomo — `StrategyIterator`

Por cada iteración:

```
1.  Seleccionar arquetipo (round-robin o fijo)
2.  Filtrar catálogo semántico al subset del arquetipo
3.  ContextManager.get_history_for_request()   → historial trimado
4.  PromptBuilder.build_request(iter, history, archetype, catalog)  → LLMRequest
5.  LLMProvider.generate(request)               → LLMResponse
6.  ResponseParser.parse(content)               → YAML + reasoning
7a. validate_strategy_dict_strict(yaml_dict, registry)    → errores sintácticos
    validate_strategy_dict_with_catalog(yaml_dict, catalog) → fallback sin registry
    validate_strategy_dict(yaml_dict)                      → solo estructura (último fallback)
7b. _run_semantic_validation_with_retry(yaml_dict, archetype) → R01-R08 + RA01 (máx 2 reintentos)
    └── Si reintento exitoso: re-valida sintácticamente antes de aceptar
8.  _apply_position_size_override(yaml_dict)    → inyecta sizing desde run_config
9.  BacktestReplay.run(bt_config)               → metrics, equity_curve, trades
10. FitnessEvaluator.evaluate(...)              → fitness_score, passed, failures
11. GeneratorStorage.save_llm_iteration(...)    → persiste en SQLite
12. _emit_activity(step, ...)                   → eventos WS por paso
```

### Criterios de parada (verificados ANTES de cada iteración)

```python
# Orden de evaluación:
1. passed_count >= target_passed        → StopReason.TARGET_REACHED
2. total_cost_usd >= max_budget_usd     → StopReason.BUDGET_EXCEEDED
3. consecutive_failures >= max_failures → StopReason.MAX_FAILURES
4. no_improvement_count >= patience     → StopReason.PATIENCE_REACHED
5. stop_flag.is_set()                   → StopReason.STOPPED
6. loop for exhausted                   → StopReason.MAX_ITERATIONS
```

### Validación semántica — Reglas R01-R08

`backend/signals/semantic_validator.py` — standalone, sin dependencias de runtime:

| Regla | Descripción |
|-------|-------------|
| R01 | Sin mezcla de horizontes entre required + optional del mismo rol |
| R02 | Sin redundancia semántica (dos indicadores de la misma familia + TF en required) |
| R03 | Triggers no usados como condiciones permanentes (required) |
| R04 | Coherencia de timeframes: contexto ≥ trigger |
| R05 | Mínimo de indicadores por rol (al menos 1 trigger real) |
| R06 | Sin indicadores marcados como `deprecated` o `internal` |
| R07 | Compatibilidad de dirección (indicadores LONG-only no en SHORT) |
| R08 | Coherencia exit_config (SL/TP dentro de rangos razonables) |

**RA01** (en `archetypes.py`): el YAML debe satisfacer las `required_families` del arquetipo seleccionado.
RA01 vive en `archetypes.py` — no en `semantic_validator.py` — porque requiere conocer la spec del
arquetipo, y colocarlo ahí evita importaciones circulares.

### Dos catálogos

| Catálogo | Archivo | Tamaño | Uso |
|----------|---------|--------|-----|
| **Runtime** | `IndicatorRegistry` (memoria) | ~743 indicadores usables | Validación sintáctica: verifica que el indicador exista y esté disponible en el modo de backtest |
| **Semántico** | `backend/llm/semantic_catalog.yaml` | ~1.238 entradas | Metadata (family, horizon, role_hint, etc.) para filtrado por arquetipo y validación semántica R01-R08 |

Ambos son necesarios. El runtime dice **qué puede correr**; el semántico dice **qué tiene sentido combinar**.

---

## Estructura de Archivos

```
backend/
├── generator/
│   ├── models.py               # LLMRunConfig dataclass
│   ├── engine.py               # run_llm(), _emit_llm_progress(), _current_iterator
│   ├── worker.py               # Entrypoint del subprocess (backend.generator.worker)
│   └── llm_designer/
│       ├── __init__.py
│       ├── models.py           # DesignerConfig, IterationOutcome, StopReason, IterationResult, LoopSummary
│       ├── iterator.py         # StrategyIterator — loop principal autónomo
│       ├── prompt_builder.py   # PromptBuilder v2 — arquetipo + catálogo filtrado
│       ├── response_parser.py  # ResponseParser — extrae YAML y reasoning
│       ├── context_manager.py  # ContextManager — gestiona historial multi-turno
│       ├── archetypes.py       # 4 arquetipos + validate_strategy_for_archetype (RA01)
│       └── templates/
│           ├── system_prompt.txt
│           ├── user_prompt_first.txt
│           └── user_prompt_iterate.txt
│
├── llm/
│   ├── base.py                 # LLMProvider ABC, LLMRequest, LLMResponse, LLMUsage, LLMMessage
│   ├── factory.py              # get_provider(name) — factory de proveedores
│   ├── anthropic_provider.py   # Proveedor Anthropic (claude-*)
│   ├── opencode_zen_provider.py # Proveedor OpenCode Zen
│   ├── cost_tracker.py         # CostTracker — acumulador de costos USD
│   ├── catalog.py              # Tabla de precios por modelo
│   ├── catalog.yaml            # Modelos y precios (fuente de verdad)
│   ├── semantic_catalog.yaml   # Catálogo semántico (~1.238 entradas con metadata)
│   ├── exceptions.py           # LLMConfigError, LLMRateLimitError, etc.
│   └── retry.py                # Lógica de retry con backoff
│
├── signals/
│   ├── strategy_validator.py   # validate_strategy_dict / validate_strategy_dict_strict
│   └── semantic_validator.py   # validate_strategy_semantics — R01-R08 standalone
│
└── api/
    └── generator_routes.py     # Endpoints LLM + modelos Pydantic

frontend/src/
├── hooks/
│   └── useGenerator.js         # store Zustand — estado LLM + acciones
│
└── components/generator/
    ├── ConfigPanel.jsx          # tab 'llm' + LLMConfigSection
    ├── LLMResultsPanel.jsx      # orquestador con polling cada 4s
    ├── LLMSummaryBar.jsx        # chips de stats del run (passed, failed, best_fitness, cost)
    ├── LLMIterationsTable.jsx   # tabla de iteraciones con expansión inline
    ├── LLMTopPanel.jsx          # top-N cards de estrategias aprobadas
    ├── LLMOutcomeBadge.jsx      # badge de outcome con color semántico
    └── LLMReasoningPanel.jsx    # tabs: Reasoning / YAML / Metricas / Fallos

scripts/
└── llm_generator.py            # CLI stateless para runs LLM
```

---

## Modelos de Datos

### `LLMRunConfig` (`backend/generator/models.py`)

Configuración persistida de un run LLM. Compatible con CLI y web UI.

```python
@dataclass
class LLMRunConfig:
    run_id: str                         # "llm_{uuid4}"
    run_type: str = "llm"
    source: str = "cli"                 # "cli" | "web"
    direction: str = "BOTH"             # "LONG" | "SHORT" | "BOTH"
    trigger_timeframes: list[str]       # ["5m", "15m", "1h"]
    context_timeframes: list[str]       # ["4h", "1D"]
    backtest_mode: str = "fast"         # "fast" | "precise" | "full"
    date_from: str                      # "YYYY-MM-DD"
    date_to: str                        # "YYYY-MM-DD"
    max_iterations: int = 25
    initial_capital: float = 10000.0
    leverage: int = 10
    sizing_mode: str = "fixed_usd"      # "fixed_usd" | "pct_capital" | "convergence"
    sizing_params: dict                 # parámetros del sizing según mode
    exit_constraints: dict              # restricciones de salida (sl_range, tp1_range, etc.)
    fitness_targets: dict               # filtros de fitness (min_pf, max_dd, etc.)
    indicator_filters: dict             # módulos, families, excludes
    catalog_snapshot: dict              # snapshot de indicadores disponibles al crear el run
    archetype: str | None = None        # None → round-robin; nombre fijo → siempre ese arquetipo
    status: str = "in_progress"         # "in_progress" | "completed" | "failed" | "stopped"
    best_fitness: float = 0.0
    passed_count: int = 0
    failed_count: int = 0
```

### `DesignerConfig` (`backend/generator/llm_designer/models.py`)

Parámetros del loop autónomo. **Independiente** de `LLMRunConfig`.

```python
@dataclass
class DesignerConfig:
    # Proveedor LLM
    provider: str = "anthropic"         # "anthropic" | "opencode_zen"
    model: str | None = None            # None → usa default_model del proveedor
    temperature: float = 0.7
    max_tokens: int = 4096
    response_format: str = "yaml_strategy"

    # Criterios de parada
    target_passed: int = 1              # N estrategias aprobadas → para el loop
    max_budget_usd: float = 1.0         # Presupuesto máximo
    max_failures: int = 5               # Fallos CONSECUTIVOS antes de parar
    patience: int = 10                  # Iteraciones sin mejorar best_fitness

    # Comportamiento
    dry_run: bool = False               # Si True, genera YAMLs pero NO corre backtest
    context_window_budget: float = 0.85 # Fracción del context window usable
    max_context_turns: int = 20         # Máximo de turnos en historial trimado
```

### `IterationOutcome` (enum)

| Valor | Descripción |
|-------|-------------|
| `pass` | Fitness aprobado |
| `fail_fitness` | Backtest OK pero no pasó filtros |
| `fail_backtest` | Backtest falló (datos, replay error) |
| `fail_parse` | YAML inválido o LLM error |
| `fail_validate` | YAML parseable pero estructura inválida |
| `fail_semantic` | YAML estructuralmente válido pero rechazado por validador semántico (R01-R08 / RA01) |
| `skipped` | dry_run=True, no se ejecutó backtest |

### `StopReason` (enum)

| Valor | Descripción |
|-------|-------------|
| `target_reached` | Se alcanzaron N estrategias aprobadas |
| `max_iterations` | Se agotaron todas las iteraciones |
| `budget_exceeded` | Se superó el presupuesto USD |
| `max_failures` | Demasiados fallos consecutivos |
| `patience_reached` | N iteraciones sin mejorar best_fitness |
| `stopped` | `stop()` llamado externamente |
| `error` | Error fatal no recuperable |

---

## Endpoints REST

Prefijo: `/api/generator`

| Método | Ruta | Descripción |
|--------|------|-------------|
| `POST` | `/llm/runs` | Inicia un nuevo run LLM (lanza subprocess) |
| `POST` | `/llm/runs/{id}/stop` | Detiene el run en curso (señal vía DB) |
| `GET` | `/llm/runs/active` | Run LLM actualmente en ejecución (rehydration frontend) |
| `GET` | `/llm/runs/{id}/status` | Estado + estadísticas del run |
| `GET` | `/llm/runs/{id}/iterations` | Lista todas las iteraciones |
| `GET` | `/llm/runs/{id}/top` | Top-N estrategias aprobadas |
| `GET` | `/llm/runs` | Lista runs LLM (historial) |
| `DELETE` | `/llm/runs/{id}` | Elimina un run |

### `POST /api/generator/llm/runs` — Body

```json
{
  "run": {
    "direction": "BOTH",
    "trigger_timeframes": ["5m", "15m"],
    "context_timeframes": ["4h", "1D"],
    "backtest_mode": "fast",
    "date_from": "2026-01-01",
    "date_to": "2026-03-10",
    "max_iterations": 25,
    "initial_capital": 10000.0,
    "leverage": 10,
    "sizing_mode": "fixed_usd",
    "sizing_params": {"fixed_usd": 100},
    "exit_constraints": {
      "sl_range": [0.3, 0.8],
      "tp1_range": [1.0, 2.0],
      "trailing_types": ["structure", "breakeven"]
    },
    "fitness_targets": {
      "min_pf": 1.2,
      "max_dd": 15.0,
      "min_trades": 20,
      "min_win_rate": 42.0
    },
    "indicator_filters": {
      "modules": ["orderflow", "general"]
    },
    "archetype": null
  },
  "designer": {
    "provider": "anthropic",
    "model": null,
    "temperature": 0.7,
    "max_tokens": 4096,
    "target_passed": 3,
    "max_budget_usd": 2.0,
    "max_failures": 5,
    "patience": 10,
    "dry_run": false
  }
}
```

### `GET /api/generator/llm/runs/active` — Response

Fuente de verdad para rehydration del frontend tras F5 o cambio de tab:

```json
{ "active": true, "run_id": "llm_abc123", "status": "in_progress" }
```

Retorna `active: false` si no hay subprocess vivo o si el run no es `run_type="llm"`.

### `GET /api/generator/llm/runs/{id}/status` — Response

```json
{
  "run_id": "llm_abc123",
  "status": "in_progress",
  "total_iterations": 7,
  "passed_count": 1,
  "failed_count": 6,
  "best_fitness": 0.73,
  "best_strategy_name": "momentum_long_iter4",
  "total_cost_usd": 0.0842,
  "elapsed_seconds": 145.3,
  "stop_reason": null
}
```

### Progreso vía WebSocket

Mientras el run está en curso, el backend emite mensajes WS con `type: "llm_activity"`:

```json
{
  "type": "llm_activity",
  "run_id": "llm_abc123",
  "iteration": 5,
  "step": "validating",
  "outcome": "fail_semantic",
  "fitness_score": null,
  "passed_count": 1,
  "failed_count": 4,
  "best_fitness": 0.73,
  "cost_usd": 0.0842,
  "strategy_name": "absorb_fade_v2",
  "status": "in_progress"
}
```

Pasos emitidos: `prompting` | `parsing` | `validating` | `semantic_retry` | `backtesting` |
`evaluating_fitness` | `saving`.

---

## Módulo LLM (`backend/llm/`)

Capa domain-agnostic. No sabe nada de trading.

### Contratos base (`base.py`)

```python
class LLMProvider(ABC):
    @property
    def provider_name(self) -> str: ...    # "anthropic" | "opencode_zen"
    @property
    def default_model(self) -> str: ...
    async def generate(self, request: LLMRequest) -> LLMResponse: ...
    def count_tokens(self, text: str, model: str | None = None) -> int: ...
    def estimate_cost(self, prompt_tokens: int, completion_tokens: int, model: str | None = None) -> float: ...
    def validate_model(self, model: str) -> bool: ...
    async def health_check(self) -> dict: ...
    def list_models(self) -> list[str]: ...
```

### Proveedores disponibles

| Provider | `provider_name` | Modelos disponibles |
|----------|-----------------|---------------------|
| `AnthropicProvider` | `"anthropic"` | claude-opus-4-5, claude-sonnet-4-5, claude-haiku-3-5, claude-sonnet-4 |
| `OpenCodeZenProvider` | `"opencode_zen"` | Modelos del servicio OpenCode Zen |

Factory: `from backend.llm.factory import get_provider; provider = get_provider("anthropic")`

### Precios — `catalog.yaml`

Fuente de verdad para estimación de costos. Estructura:

```yaml
models:
  claude-sonnet-4-5:
    input_per_1m: 3.0     # USD por 1M tokens de entrada
    output_per_1m: 15.0   # USD por 1M tokens de salida
  claude-haiku-3-5:
    input_per_1m: 0.8
    output_per_1m: 4.0
```

---

## CLI — `scripts/llm_generator.py`

CLI stateless para correr el LLM Designer sin servidor. Útil para pruebas directas y automatización.

### Subcomandos

```bash
# 1. Crear un run y recibir el prompt rico con catálogo + schema
python scripts/llm_generator.py start-run \
    --date-from 2026-01-01 --date-to 2026-03-10 \
    --backtest-mode precise \
    --modules orderflow,general \
    --direction LONG \
    --min-pf 1.2 --min-trades 20 --min-win-rate 42 \
    --max-dd 15

# Solo el run_id (para scripts):
RUN_ID=$(python scripts/llm_generator.py start-run ... --quiet)

# 2. Enviar una estrategia YAML generada por el LLM
python scripts/llm_generator.py submit \
    --run-id $RUN_ID --yaml my_strategy.yaml

# O desde stdin:
echo "..." | python scripts/llm_generator.py submit --run-id $RUN_ID

# 3. Consultar estado del run
python scripts/llm_generator.py status --run-id $RUN_ID

# 4. Ver resultados (estrategias aprobadas)
python scripts/llm_generator.py results --run-id $RUN_ID
```

### Exit codes

| Código | Significado |
|--------|-------------|
| `0` | OK (en submit: estrategia pasó fitness) |
| `1` | Error (argumento inválido, DB fallida, YAML malformado) |
| `2` | Fitness FAIL (backtest completado pero no pasó los filtros) |

---

## Frontend — Componentes

### `useGenerator.js` (store Zustand)

Acciones para el modo LLM:

| Acción | Descripción |
|--------|-------------|
| `setLLMConfig(partial)` | Actualiza configuración LLM local |
| `loadLLMProviders()` | GET /api/generator/llm/providers |
| `loadLLMModels(provider)` | GET /api/generator/llm/models?provider=... |
| `startLLMRun()` | POST /api/generator/llm/runs |
| `stopLLMRun(runId)` | POST /api/generator/llm/runs/{id}/stop |
| `loadLLMHistory()` | GET /api/generator/llm/runs |
| `loadLLMIterations(runId)` | GET /api/generator/llm/runs/{id}/iterations |
| `loadLLMTop(runId)` | GET /api/generator/llm/runs/{id}/top |
| `selectLLMRun(run)` | Carga un run LLM del historial |

**`runType` detection** — determinado por prefijo del `run_id`:
- `llm_*` → `'llm'`
- `gen_manual_*` → `'manual'`
- `gen_*` → `'auto'`

### `LLMResultsPanel`

Orquestador con polling activo. Cada 4 segundos (solo cuando `status === 'generating'` o `'backtesting'`):

```
LLMResultsPanel
├── LLMSummaryBar    → chips: Iteraciones, Aprobadas, Rechazadas, Mejor Fitness, Costo USD
├── LLMIterationsTable → filas expandibles con LLMReasoningPanel inline
│   └── LLMOutcomeBadge  → badge de outcome (pass/fail_*/skipped) con color semántico
└── LLMTopPanel      → cards de top-N estrategias aprobadas con métricas clave
```

### `LLMReasoningPanel`

4 tabs por iteración:

| Tab | Contenido |
|-----|-----------|
| **Reasoning** | Razonamiento del LLM (texto libre, del bloque `<thinking>` si existe) |
| **YAML** | YAML generado formateado con syntax highlighting |
| **Metricas** | Tabla de métricas del backtest (PF, DD, WR, trades, Sharpe, etc.) |
| **Fallos** | Lista de filtros de fitness o reglas semánticas que fallaron |

---

## Fitness Targets — Referencia de claves

Los `fitness_targets` en `LLMRunConfig.fitness_targets` se mapean a `FitnessFilters`:

| Clave en dict | Campo `FitnessFilters` | Default |
|---------------|------------------------|---------|
| `min_pf` | `min_profit_factor` | 1.0 |
| `max_dd` | `max_drawdown_pct` | 15.0 |
| `min_trades` | `min_trades` | 10 |
| `min_win_rate` | `min_win_rate` | 40.0 |
| `max_consec_loss` | `max_consecutive_losses` | 15 |
| `min_avg_pnl` | `min_avg_trade_pnl` | 0.0 |
| `max_stagnation` | `max_stagnation_pct` | 30.0 |

---

## Position Sizing — Inyección desde `LLMRunConfig`

El `StrategyIterator` SIEMPRE sobreescribe el `position_size` del YAML generado por el LLM con los
valores de `run_config.sizing_params`. El LLM no puede controlar el sizing — solo diseña las
condiciones de entrada/salida.

| `sizing_mode` | Resultado en YAML |
|---------------|-------------------|
| `fixed_usd` | `sizing_mode: fixed_usd` + `fixed_usd_amount: N` |
| `pct_capital` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: 0` + `max_pct: N` |
| `convergence` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: N` + `max_pct: N` |

---

## Consideraciones de Diseño

### El LLM no es un oráculo — es un explorador guiado

El loop no espera que el LLM genere estrategias perfectas desde la primera iteración. El pipeline v2
reduce el espacio de búsqueda con arquetipos y catálogo filtrado, pero la convergencia sigue siendo
probabilística. El feedback de backtest + validación semántica guía las iteraciones siguientes.

### Temperatura Adaptativa

Por defecto el iterator IGNORA `DesignerConfig.temperature` y usa `_compute_adaptive_temperature`
que escala con el estado del run (proporcional a `max_iterations`):

- **Fase de exploración** (primeras `20%` de iteraciones, mínimo 2): `0.7` — diversidad alta
- **Fase de estancamiento** (`iterations_without_improvement >= 15%` del run, mínimo 3): `0.8` — perturba
- **Post-pass** (ya hay un winner): `0.5` — explota cerca del óptimo
- **Default** (avanzado, no estancado, sin pass): `0.3` — explota arquetipo

Para respetar literalmente el valor de `temperature`, activar `temperature_override=True` (checkbox
"OVERRIDE TEMPERATURA MANUAL" en el frontend, OFF por defecto).

### Memoria Nivel 1 — Resultados validados entre runs

El generador puede inyectar referencias a estrategias ya validadas en el system prompt para que el LLM
las use como ejemplos concretos del fenotipo de un winner.

- **Toggle frontend:** "USAR MEMORIA DE RUNS ANTERIORES" (OFF por defecto). Cuando está OFF, el run
  arranca cold (no lee memoria). Cuando está ON, lee `backend/generator/memory/winners.yaml`.
- **Escritura:** SIEMPRE que una iteración resulte `passed=True`, se persiste en memoria
  (independiente del toggle). Append-only, escritura atómica (tmp + rename).
- **Lectura:** Filtra por `direction` del run, ordena por PF descendente, cap en `memory_top_n`
  (default 5; campo "REFERENCIAS MÁX" en el frontend). El cap mitiga *lost-in-the-middle*: los LLMs
  ignoran ejemplos después del #5–7.
- **Esquema:** ver `backend/generator/memory/writer.py::MemoryEntry`. Campos clave: `pattern`,
  `primary_trigger`, `geometry`, `validation` (PF, WR, total_trades, periodo, modo).

### Presupuesto

Con `claude-haiku-3-5`, el costo por iteración ronda `$0.005–$0.015` con catálogo filtrado.
Un run de 25 iteraciones cuesta aproximadamente `$0.12–$0.38`.

Con `claude-sonnet-4-5`, el costo sube ~10x: `$0.05–$0.15` por iteración. Reservar para
estrategias difíciles donde haiku no converge.

### dry_run

`dry_run=True` ejecuta el loop completo (llama al LLM, parsea, valida sintáctica y semánticamente)
pero NO corre backtest ni evalúa fitness. Útil para:
- Testear que el LLM genera YAMLs semánticamente válidos antes de gastar en backtests
- Depurar el system prompt sin incurrir en costo de compute
- Generar un lote de YAMLs candidatos para revisión manual

### Fallback sin `IndicatorRegistry`

En el worker subprocess, el `IndicatorRegistry` no siempre está disponible en el momento de la
validación sintáctica (depende del orden de inicialización). El fallback es:
1. `validate_strategy_dict_strict` con registry (preferido)
2. `validate_strategy_dict_with_catalog` contra el catálogo semántico (fallback, sin registry)
3. `validate_strategy_dict` solo estructura (último recurso)

La validación semántica (R01-R08 + RA01) usa únicamente el catálogo semántico — no necesita el registry.
