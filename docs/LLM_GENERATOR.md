# LLM Generator — RTB-Flow v1.0

Sistema de generación autónoma de estrategias de trading usando LLMs (Large Language Models).
El LLM Designer es el tercer modo del `GeneratorEngine`, junto a `auto` (combinatorio) y `manual` (YAML directo).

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
│    generator_routes.py → GeneratorEngine.run_llm()                  │
│                                │                                    │
│    StrategyIterator (loop autónomo)                                  │
│    ├── LLMProvider (Anthropic / OpenCode Zen)                        │
│    ├── PromptBuilder (system + user templates)                       │
│    ├── ResponseParser (extrae YAML + reasoning)                      │
│    ├── ContextManager (historial multi-turno)                        │
│    ├── BacktestReplay (modo fast / precise / full)                   │
│    ├── FitnessEvaluator (filtros configurables)                      │
│    └── GeneratorStorage (persiste cada iteración en SQLite)         │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Estructura de Archivos

```
backend/
├── generator/
│   ├── models.py               # LLMRunConfig dataclass
│   ├── engine.py               # run_llm(), _emit_llm_progress(), _current_iterator
│   └── llm_designer/
│       ├── __init__.py
│       ├── models.py           # DesignerConfig, IterationOutcome, StopReason, IterationResult, LoopSummary
│       ├── iterator.py         # StrategyIterator — loop principal autónomo
│       ├── prompt_builder.py   # PromptBuilder — construye LLMRequest por iteración
│       ├── response_parser.py  # ResponseParser — extrae YAML y reasoning
│       ├── context_manager.py  # ContextManager — gestiona historial multi-turno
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
│   ├── exceptions.py           # LLMConfigError, LLMRateLimitError, etc.
│   └── retry.py                # Lógica de retry con backoff
│
├── api/
│   └── generator_routes.py    # 7 endpoints LLM + modelos Pydantic
│
└── signals/
    └── strategy_validator.py  # validate_strategy_dict() — validación sin registry

frontend/src/
├── hooks/
│   └── useGenerator.js        # store Zustand — estado LLM + acciones
│
└── components/generator/
    ├── ConfigPanel.jsx         # tab 'llm' + LLMConfigSection
    ├── LLMResultsPanel.jsx     # orquestador con polling cada 4s
    ├── LLMSummaryBar.jsx       # chips de stats del run (passed, failed, best_fitness, cost)
    ├── LLMIterationsTable.jsx  # tabla de iteraciones con expansión inline
    ├── LLMTopPanel.jsx         # top-N cards de estrategias aprobadas
    ├── LLMOutcomeBadge.jsx     # badge de outcome con color semántico
    └── LLMReasoningPanel.jsx   # tabs: Reasoning / YAML / Metricas / Fallos

scripts/
└── llm_generator.py           # CLI stateless para runs LLM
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
    status: str = "in_progress"         # "in_progress" | "completed" | "failed" | "stopped"
    best_fitness: float = 0.0
    passed_count: int = 0
    failed_count: int = 0
```

### `DesignerConfig` (`backend/generator/llm_designer/models.py`)

Parámetros del loop autónomo. **Independiente** de `LLMRunConfig` (que tiene los parámetros de backtest/fitness).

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

## Loop Autónomo — `StrategyIterator`

El `StrategyIterator` orquesta el loop completo. Por cada iteración:

```
1. ContextManager.get_history_for_request()   → historial trimado
2. PromptBuilder.build_request(iter, history)  → LLMRequest
3. LLMProvider.generate(request)               → LLMResponse
4. ResponseParser.parse(content)               → YAML + reasoning
5. validate_strategy_dict(yaml_dict)           → errores de validación
6. _apply_position_size_override(yaml_dict)    → inyecta sizing desde run_config
7. BacktestReplay.run(bt_config)               → metrics, equity_curve, trades
8. FitnessEvaluator.evaluate(...)              → fitness_score, passed, failures
9. GeneratorStorage.save_llm_iteration(...)    → persiste en SQLite
```

### Criterios de parada (verificados ANTES de cada iteración)

```python
# Orden de evaluación:
1. passed_count >= target_passed     → StopReason.TARGET_REACHED
2. total_cost_usd >= max_budget_usd  → StopReason.BUDGET_EXCEEDED
3. consecutive_failures >= max_failures → StopReason.MAX_FAILURES
4. no_improvement_count >= patience  → StopReason.PATIENCE_REACHED
5. stop_flag.is_set()                → StopReason.STOPPED
6. loop for exhausted                → StopReason.MAX_ITERATIONS
```

### Context Management

El `ContextManager` mantiene el historial de conversación multi-turno:
- Cada llamada añade el mensaje USER y la respuesta ASSISTANT al historial
- Antes de cada request, trima el historial respetando `context_window_budget` y `max_context_turns`
- El trimado elimina turnos más antiguos primero (FIFO), preservando siempre el system prompt

---

## Endpoints REST

Prefijo: `/api/generator/llm/runs`

| Método | Ruta | Descripción |
|--------|------|-------------|
| `POST` | `/llm/runs` | Inicia un nuevo run LLM |
| `POST` | `/llm/runs/{id}/stop` | Detiene el run en curso |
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
    }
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

Mientras el run está en curso, el backend emite mensajes WS con `type: "llm_progress"`:

```json
{
  "type": "llm_progress",
  "run_id": "llm_abc123",
  "iteration": 5,
  "total": 25,
  "outcome": "fail_fitness",
  "fitness_score": 0.61,
  "passed_count": 1,
  "failed_count": 4,
  "best_fitness": 0.73,
  "cost_usd": 0.0842,
  "strategy_name": "absorb_fade_v2",
  "status": "in_progress"
}
```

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

### `LLMRequest`

```python
@dataclass
class LLMRequest:
    messages: list[LLMMessage]          # historial de mensajes
    system_prompt: str = ""             # atajo para el system message
    model: str | None = None            # None → usa default_model
    temperature: float = 0.7
    max_tokens: int = 4096
    response_format: ResponseFormat = ResponseFormat.TEXT  # TEXT | JSON | YAML_STRATEGY
    stop_sequences: list[str] = []
    timeout_seconds: float | None = None
    metadata: dict = {}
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
    --modules orderflow general \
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

Nuevas acciones para el modo LLM:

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
│   └── LLMOutcomeBadge  → badge de outcome (pass/fail/skipped) con color semántico
└── LLMTopPanel      → cards de top-N estrategias aprobadas con métricas clave
```

### `LLMReasoningPanel`

4 tabs por iteración:

| Tab | Contenido |
|-----|-----------|
| **Reasoning** | Razonamiento del LLM (texto libre, del bloque `<thinking>` si existe) |
| **YAML** | YAML generado formateado con syntax highlighting |
| **Metricas** | Tabla de métricas del backtest (PF, DD, WR, trades, Sharpe, etc.) |
| **Fallos** | Lista de filtros de fitness que fallaron |

### `RunHistory` — diferenciación LLM

- Tabs: "Todos" | "LLM"
- Badges de tipo por fila: `AUTO`, `MANUAL`, `LLM`
- Clicks en runs `llm_*` llaman `selectLLMRun()` en lugar de `loadRun()`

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

## Validación de Estrategias

`validate_strategy_dict(yaml_dict: dict) -> list[str]` — en `backend/signals/strategy_validator.py`.

Validación estática (sin registry) que verifica:
- Campos obligatorios presentes (`name`, `direction`, `required_conditions`, `exit_config`)
- Tipos correctos
- Estructura de `required_conditions` y `optional_conditions`
- Estructura de `exit_config`

**Diferencia con `validate_strategy`:** la función original requiere un registry activo (para verificar que los indicadores existan). `validate_strategy_dict` solo verifica estructura del YAML, sin registry. Esto permite validar durante el backtest sin depender del estado del sistema de trading en vivo.

---

## Position Sizing — Inyección desde `LLMRunConfig`

El `StrategyIterator` SIEMPRE sobreescribe el `position_size` del YAML generado por el LLM con los valores de `run_config.sizing_params`. El LLM no puede controlar el sizing — solo diseña las condiciones de entrada/salida.

| `sizing_mode` | Resultado en YAML |
|---------------|-------------------|
| `fixed_usd` | `sizing_mode: fixed_usd` + `fixed_usd_amount: N` |
| `pct_capital` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: 0` + `max_pct: N` |
| `convergence` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: N` + `max_pct: N` |

---

## Integración con el Sistema Existente

### Lo que NO cambia

- `GeneratorEngine` para runs `auto` y `manual` funciona exactamente igual
- Todos los endpoints existentes (`/run`, `/run-manual`, `/stop`, `/pause`, `/resume`, `/status`, `/runs`, etc.) no se modificaron
- `_current_run_id` y `_current_task` en `generator_routes.py` se reutilizan

### Lo que se extiende

- `GeneratorEngine` tiene `run_llm()`, `_emit_llm_progress()`, y `_current_iterator`
- `GeneratorStorage` tiene métodos LLM: `save_llm_run`, `save_llm_iteration`, `get_run_iterations`, `get_llm_runs`, etc.
- El mismo router FastAPI con el mismo prefix `/api/generator` — los nuevos endpoints tienen sub-prefix `/llm/runs/...`

---

## Consideraciones de Diseño

### El LLM no es un oráculo — es un explorador

El loop no espera que el LLM genere estrategias perfectas desde la primera iteración. El diseño asume:
1. Las primeras iteraciones frecuentemente fallan por YAML inválido o fitness bajo
2. El feedback de backtest + filtros fallados guía las iteraciones siguientes
3. La `patience` y `max_failures` controlan cuándo el loop reconoce que no puede mejorar

### Temperatura y Diversidad

- `temperature=0.7` es el default — suficiente creatividad para explorar el espacio sin volverse incoherente
- Para exploración amplia: subir a `0.9–1.0`
- Para explotar una dirección conocida (muchos FAIL_FITNESS del mismo tipo): bajar a `0.3–0.5`

### Presupuesto

Con `claude-haiku-3-5` (el modelo más barato), el costo por iteración con prompts completos (catálogo + historial) ronda los `$0.005–$0.015`. Un run de 25 iteraciones cuesta aproximadamente `$0.12–$0.38`.

Con `claude-sonnet-4-5`, el costo sube 10x: `$0.05–$0.15` por iteración. Reservar para estrategias difíciles donde haiku no converge.

### dry_run

`dry_run=True` ejecuta el loop completo (llama al LLM, parsea, valida) pero NO corre backtest ni evalúa fitness. Útil para:
- Testear que el LLM genera YAMLs válidos antes de gastar en backtests
- Depurar el system prompt sin incurrir en costo de compute
- Generar un lote de YAMLs candidatos para revisión manual
