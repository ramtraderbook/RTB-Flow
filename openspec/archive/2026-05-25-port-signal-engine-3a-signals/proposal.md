# Proposal — Fase 3a: Signal Parity (RegistryBridge + YAMLSignalStrategy skeleton)

**Change:** `port-signal-engine-3a-signals`
**Worktree:** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Master (read-only reference):** `C:\Users\ramir\Desktop\RTB-Flow-v1.0`
**Artifact store:** hybrid · **Type:** decision/architecture

---

## 1. Intent — what problem, why now, what success looks like

Fase 1 + Fase 2 portaron los 19 indicadores tick-based a Nautilus Actors que escriben a un
`RegistryAdapter` plano compartido. Lo que falta para cerrar el lazo de backtest es el
**Motor de Señales**: el componente que lee ese registry, clasifica el modo de mercado,
evalúa estrategias YAML y emite señales LONG/SHORT/HOLD.

El motor viejo (`backend/signals/engine.py`, ~1020 LOC) es asíncrono, orientado a un
`IndicatorRegistry` con interfaz de **dos argumentos** (`registry.get(module, key)` +
`get_module(name)`), y maneja contexto, exits, sizing y persistencia en un solo objeto
monolítico de ~4648 LOC en todo el paquete `signals/`.

Reescribirlo entero de una sola pasada es riesgoso: mezcla tres responsabilidades
(señales, trades, matching real) y rompería la regla CORE de fidelity si se hace sin un test
de paridad incremental. La exploración (#1071) decidió dividir Fase 3 en **3a (señales) →
3b (trades) → 3c (matching engine real)**.

**Por qué ahora:** Fase 2 cerró TODOS los indicadores parity-testeables (#1070). El registry
plano ya está poblado por los 19 Actors. Es el momento exacto para conectar el intérprete de
estrategias sin tocar todavía la mecánica de ejecución.

**Éxito 3a:** una `YAMLSignalStrategy` (Nautilus `Strategy`) corriendo sobre los mismos
aggTrades que el motor viejo produce la **misma lista de señales** — match por
`(strategy, direction, timestamp ±5s)` — para al menos una estrategia YAML real, sin
ejecutar trades, sin wall-clock leaks, y con `git diff master -- backend/` vacío.

---

## 2. Visión global de Fase 3 (contexto del que 3a es la primera rebanada)

Fase 3 reescribe el Motor de Señales como Nautilus `Strategy` en tres sub-lotes con un test
de paridad por nivel:

| Sub-lote | Objetivo | Test de paridad | Estado |
|----------|----------|-----------------|--------|
| **3a (ESTE change)** | Paridad de SEÑALES. Bridge + sync + copy loader/models/context/trigger/market_mode + `YAMLSignalStrategy` skeleton que produce `signals[]` sin ejecutar trades. | señales viejo vs Strategy = match por `(strategy, direction, timestamp ±5s)`. | propuesto |
| **3b (siguiente)** | Paridad de TRADES. `exit_manager` + `OpenPosition` + simulator slim replicando `TradeSimulator` viejo. | trade count + entry/exit/reason match. | pendiente |
| **3c (después)** | Matching engine REAL de Nautilus (`submit_order` + SL/TP). PnL paridad NO es el objetivo — es la mejora. | benchmark de divergencia documentado. | pendiente |

Orden no negociable: 3a → 3b → 3c. Saltar a 3c enmascara bugs del intérprete bajo las
diferencias del matching engine.

---

## 3. Scope 3a — IN

1. **RegistryBridge** (`backend_nautilus/registry/bridge.py`, ~30 LOC) — **ESCRIBIR PRIMERO.**
   Shim que traduce la interfaz de dos argumentos del motor viejo al `RegistryAdapter` plano:
   - `get(module, key)` → `self._adapter.get(key)` (el prefijo de módulo se ignora; el store es plano).
   - `get_module(name)` → devuelve un stub no-None cuando el módulo está activo, **None** para
     `"depth"` en modo no-`full`. Esto replica exactamente `IndicatorRegistry.get_module()` de
     master (`backend/indicators/base.py:192-194`, devuelve `self._modules.get(name)` → None si ausente).

2. **Copy verbatim** (cero cambios de lógica):
   - `models.py` — dataclasses puras, cero deps externas.
   - `context_state.py` — dataclass pura con métodos (`is_valid`, `is_stale`, `allows_direction`, `compute_permissions`).
   - `strategy_loader.py` — parsing YAML puro, sin dependencia del registry.

3. **Copy + make sync** (el `async` es vestigial — cero I/O confirmado leyendo source):
   - `market_mode.py` — `classify()` async→sync (~10 líneas; el cuerpo solo hace `registry.get` + comparaciones).
   - `context_evaluator.py` — `evaluate()` + `_calculate_context()` async→sync (~10 líneas; solo llama a `classify` + caching por boundary 4H).

4. **Copy + adapt registry API**:
   - `trigger_evaluator.py` — las llamadas `registry.get(module, key)` y `registry.get_module(module)`
     ya hablan la interfaz de dos argumentos que el bridge expone, así que el adapt es mínimo:
     apuntar el `registry` al bridge + `freshness_tracker=None`. **No** se reescribe lógica de evaluación.

5. **YAMLSignalStrategy skeleton** (`backend_nautilus/strategies/yaml_signal_strategy.py`, ~200 LOC):
   Nautilus `Strategy` que:
   - En `on_trade_tick`: throttle 5s sim-time; `now_ms = tick.ts_event // 1_000_000` **SIEMPRE**
     (fix del wall-clock leak — nunca `time.time()`). Corre las 3 capas y acumula en `signals[]`.
   - En `on_bar(4h)`: refresca `ContextEvaluator` (invalida cache al cruzar boundary 4H) **antes**
     del próximo evaluate.
   - **NO ejecuta trades** (eso es 3b). Solo colecta objetos `Signal`.
   - `reset_daily` en el primer tick tras cruzar medianoche UTC (replica `engine.reset_daily()`).

6. **Signal parity test** (`backend_nautilus/tests/test_signal_paridad.py`):
   una estrategia YAML real corrida en motor viejo (`BacktestReplay` con hook de captura de señales)
   vs `YAMLSignalStrategy` → señales match por `(strategy, direction, timestamp ±5s)`.

---

## 4. Scope 3a — OUT (explícito)

- `exit_manager.py`, `OpenPosition`, trades, PnL, sizing aplicado → **3b**.
- Matching engine real (`submit_order`, SL/TP orders) → **3c**.
- `freshness.py` → **SKIP** (backtest siempre `_freshness_tracker=None`).
- `signal_logger.py` → **SKIP** inicial (porteable después; opcional para el test de paridad).
- `strategy_validator.py` / `semantic_validator.py` → fuera de 3a (diagnóstico, no bloquean paridad).
- `PositionManager`, crash-recovery DB (`_persist_position`/`restore_position_from_db`) → live-only, no se portan.
- liquidations / Funding / NetPositions → siguen forward-only (sin overlap para paridad), no bloquean.

---

## 5. Approach + rationale por componente (copy vs rewrite)

| Componente | Decisión | Rationale |
|------------|----------|-----------|
| `bridge.py` | **NEW ~30 LOC** | No existe en master; traduce 2-arg → flat. Hace o rompe todo lo demás. |
| `models.py` | **COPY verbatim** | Dataclasses puras (`Signal`, `Strategy`, `EvaluationResult`, `BacktestInvalidStrategyError`). Cero deps. |
| `context_state.py` | **COPY verbatim** | Dataclass pura. |
| `strategy_loader.py` | **COPY verbatim** | YAML parsing, sin registry. |
| `market_mode.py` | **COPY + sync** | `classify` async sin I/O → quitar `async`/`await`. Mantener disciplina `mode_since = now_ms`. |
| `context_evaluator.py` | **COPY + sync** | `evaluate`/`_calculate_context` async sin I/O → sync. Cache por boundary 4H intacto. |
| `trigger_evaluator.py` | **COPY + adapt** | Apuntar al bridge + `freshness=None`. Lógica de convergencia byte-idéntica. |
| `yaml_signal_strategy.py` | **REWRITE thin ~200 LOC** | Reemplaza el `async evaluate()` monolítico por lifecycle `on_trade_tick`/`on_bar` que delega en los mismos sub-componentes. |

**Disciplina de fidelity** (regla CORE del proyecto): una sola fuente de tiempo (sim-time del
tick), un solo code path de indicadores (ya garantizado por los Actors de Fase 2), throttles por
sim-time, cero `time.time()`/`datetime.now()` en el path que afecta la salida.

---

## 6. Decisiones clave (confirmadas leyendo source)

### 6.1 `RegistryBridge.get_module()` — make-or-break

`trigger_evaluator._evaluate_condition` (master líneas 251-265) hace:
```python
if self.registry.get_module(condition.module) is None:
    if self._backtest_mode:
        raise BacktestInvalidStrategyError(...)   # aborta el backtest
    return False
```
Por lo tanto el bridge DEBE devolver **None** para módulos inactivos (depth en `precise`) para
preservar la semántica de "estrategia inválida en este modo". `active_modules` se inyecta según
el modo: `{"general", "orderflow"}` en `precise`, + `"depth"` en `full`.

**Consecuencia crítica para el test:** `momentum_long.yaml` tiene 4 condiciones `module: "depth"`
→ en `precise` **aborta con `BacktestInvalidStrategyError` ANTES de emitir señales**. Por eso
**NO es candidato válido** para el test de paridad 3a (ambos motores deben abortar idéntico,
pero no producen `signals[]`). El test de "estrategia con depth aborta" es un test de paridad de
*error*, no de *señal* — útil como caso secundario, no como el principal.

### 6.2 Cadencia de evaluación
Confirmado en master `engine.evaluate()` invocado cada `indicator_update_interval` (5s sim-time
en precise/full) desde `BacktestReplay`. La Strategy replica con throttle 5s sim-time en
`on_trade_tick`. `now_ms = tick.ts_event // 1_000_000` SIEMPRE (sin fallback wall-clock).

### 6.3 Orden refresh de contexto 4H
`on_bar(4h)` debe refrescar `ContextEvaluator` (que invalida cache al cruzar boundary UTC 4H,
`context_evaluator._current_4h_boundary_ms`) ANTES del próximo `_evaluate`. En single-thread
Nautilus el orden bar-close → trade-tick es determinístico. Documentar el ordering.

### 6.4 async → sync confirmado cero I/O
Leído `market_mode.classify` (solo `registry.get` + comparaciones) y
`context_evaluator.evaluate`/`_calculate_context` (solo caching + `classify`). Ningún `await` de
I/O. La conversión a sync es segura y no cambia comportamiento.

### 6.5 Diseño del test de paridad
**Captura motor viejo:** `BacktestReplay` con un hook `register_signal_callback` (ya existe en
master) que vuelca `(strategy_name, type, timestamp_ms)` a una lista.
**Captura motor nuevo:** `YAMLSignalStrategy` acumula `signals[]` (sin submit).
**Match:** por `(strategy, direction, timestamp ±5s)` (±1 ciclo de eval = 5000ms), dirección exacta.
**YAML elegidos:** `05152026_diagnostic_vwap_tap_fidelity` (PRINCIPAL — 1 sola required condition
`general/vwap_session_tap`, cero optionals, cero depth, diseñado para fidelity) +
`vpoc_4h_breakout_long` (SECUNDARIO — general+orderflow, sin depth, más condiciones para cubrir
required AND + optional N-of-M). **momentum_long se descarta** (depth → abort).

### 6.6 daily_trade_count reset
`engine.reset_daily()` limpia `daily_trade_count`. La Strategy llama `reset_daily` en el primer
tick/bar tras cruzar medianoche UTC.

---

## 7. Acceptance criteria 3a

- [ ] RegistryBridge traduce 2-arg → flat + `get_module` None para depth en no-`full`.
- [ ] market_mode + context_evaluator sync, cero cambio de comportamiento.
- [ ] YAMLSignalStrategy produce `signals[]` para un YAML real (vwap_tap diagnostic / vpoc_4h_breakout).
- [ ] Signal parity: viejo vs nuevo match por `(strategy, direction, timestamp ±5s)` sobre backtest de un día real.
- [ ] Paridad de error: estrategia con depth en `precise` aborta idéntico (`BacktestInvalidStrategyError`) en ambos.
- [ ] NO wall-clock leaks (`now_ms` siempre del tick) — test que falle si se reintroduce `time.time()`.
- [ ] `git diff master -- backend/` vacío.

---

## 8. Carry-forward

- **3b:** `exit_manager` + `OpenPosition` lifecycle + trade paridad.
- **3c:** matching engine real de Nautilus + benchmark de divergencia.
- liquidations / Funding / NetPositions siguen forward-only.

---

## 9. Risks (top 3, con mitigación)

1. **get_module gate mal implementado** (HIGH) — si el bridge devuelve un stub para depth en
   `precise`, las estrategias con depth NO abortan y la paridad de error se rompe silenciosamente.
   *Mitigación:* `active_modules` derivado del modo; test explícito de paridad de error con un YAML depth.
2. **Wall-clock leak reintroducido** (HIGH, regla CORE) — un `time.time()` olvidado en la Strategy
   rompe determinismo y fidelity. *Mitigación:* `now_ms` siempre de `tick.ts_event`; test que
   monkeypatchea `time.time` para detonar si se llama en el path de evaluación.
3. **Ordering bar-close vs trade-tick en refresh 4H** (MEDIUM) — si el context se refresca tarde,
   el primer evaluate tras un boundary 4H usa el modo viejo → divergencia de señal en el límite.
   *Mitigación:* refrescar context en `on_bar(4h)` y, defensivamente, recalcular en `_evaluate`
   si `not context.is_valid(now_ms)` (replica el `if not _ctx_was_valid` de master engine.py:365).

---

## 10. Next recommended

`sdd-spec` + `sdd-design` (pueden correr en paralelo — spec define el contrato de paridad y
acceptance; design fija la firma del bridge, la conversión async→sync y el lifecycle de la Strategy).
