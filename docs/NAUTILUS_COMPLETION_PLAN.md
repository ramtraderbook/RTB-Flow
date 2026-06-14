# Nautilus Completion Plan

Este documento define qué falta para que RTB-Flow use NautilusTrader de verdad como motor canónico de backtest, paper y futura ejecución real.

## Respuesta corta

La migración a Nautilus **sirve**, pero todavía no está completa. Hoy Nautilus ya aporta kernel, clock y dispatch; sin embargo, la ejecución económica sigue pasando por `TradeSimulator` en `YAMLSignalStrategy`. La meta final es que las señales YAML generen órdenes Nautilus y que los trades/PnL salgan de `SimulatedExchange` y de los eventos de fill/posición.

## Estado actual

| Área | Estado | Confianza |
|---|---|---|
| BacktestEngine / streaming | Integrado | Media-alta |
| Indicadores 3.0/3.1 como Actors | Portados, con tests de paridad por familias | Media-alta |
| Módulo 3.3 técnico | Integrado vía `TechnicalIndicatorsActor` | Alta para sanity, falta uso amplio en YAMLs |
| YAMLSignalStrategy | Evalúa señales dentro de Nautilus | Media |
| Fills/PnL — `nautilus_trade_fill` (NATIVE) | Usa `SimulatedExchange` + Nautilus event ledger | Alta — canonical default; experimental metadata removed; parity CI gate active |
| Fills/PnL — `compat_fixed_slippage` | Usa `TradeSimulator` (fallback/baseline) | Alta — determinístico, parity-tested |
| Actor minimal VAH | Optimización específica | Experimental, no default confiable |
| Full actor plan VAH | Canónico por ahora | Más lento y produce resultados distintos al minimal |
| Long backtests | Mejoraron en modo minimal, pero full plan sigue lento | Insuficiente para hunt masivo |
| Fidelity gates | Determinism x3, wall-clock leak detector, env metadata, PR/nightly characterization split | High for B1/B2 gate design; B2 characterization complete (PR/nightly split, VAH second-strategy smoke, partial-close ledger fix for TP1, focused evidence strong; broad nightly limited by pre-existing 540s full-day harness timeout — focused patch+tests sufficient for B2 intent; 3.4 noted residual) |
| Result classification | `VALIDATED` / `SCREENING` / `EXPERIMENTAL` / `BLOCKED` en `metrics.json` | Alta |
| Nautilus-native indicator cache | **DONE para screening manual/acotado** — key/path estrictos, separado del legacy cache; validación final sigue siendo fresh replay | Media-alta para contrato de screening |
| API/UI cache mode clarity | **DONE** — `cache_mode=none|nautilus_native|legacy`; boolean deprecated mapea a legacy bridge | Alta |
| Mass batch / Generator vía Nautilus cache | **DONE** — B3 PR1+PR2+PR3 full (pre-flight + SCREENING dispatch; POST /api/cache/build-nautilus + nautilus-status + CachePanel; Generator ResultsTable "Validate fresh" promotion + promote mark + fitness_json lineage; tests GREEN). See `openspec/changes/nautilus-mass-batch-generator-integration/archive-report.md` + `apply-progress.md`. PR4 (parallel Capa 3) deferred. Cache=SCREENING only; fresh replay for VALIDATED per ladder. See `docs/NAUTILUS_BACKTESTER_USAGE.md`. | Alta |
| Stable benchmark targets | **PENDING** — playbook documenta comandos/metadatos, no objetivos de velocidad | Pendiente |

## Qué NO se acepta como solución final

- Optimizar sacando actores “porque esta YAML no los usa” sin un planner genérico y pruebas de paridad.
- Declarar fidelity completa mientras los fills salen de `TradeSimulator` y no de Nautilus.
- Ajustar indicadores para que cuadre una estrategia concreta.
- Usar resultados de un plan minimal experimental como prueba de edge.

## Arquitectura objetivo

```text
Data histórica/live
  -> Nautilus BacktestEngine / TradingNode
  -> Actors RTB 3.0 + 3.1 + TechnicalIndicatorsActor 3.3
  -> RegistryAdapter / bridge
  -> YAMLSignalStrategy
  -> submit_order / close_position
  -> SimulatedExchange o LiveExecutionClient
  -> order/fill/position events
  -> métricas/reportes/paper state
```

## Plan por etapas

### 1. Seguridad primero

- Documentar estado real.
- Detectar procesos activos antes de pruebas API/frontend.
- Arreglar `--info` del CLI.
- Marcar cualquier actor minimal como experimental.
- Investigar por qué el full actor plan y el minimal VAH divergen antes de promover cualquier optimización.

### 2. Planner genérico de actores

Crear un planner que lea la YAML y determine actores requeridos por:

- condiciones required/optional;
- exit conditions;
- sizing;
- market mode/context;
- indicadores 3.3;
- dependencias implícitas de exits y contexto.

La regla: si el planner acelera, debe producir los mismos trades que el plan completo.

### 3. Ejecución Nautilus-native ✅

Modos implementados:

| Modo | Uso | Estado |
|---|---|---|
| `compat_fixed_slippage` | Comparar contra resultados actuales con `TradeSimulator`. Fallback/baseline. | **DONE** |
| `nautilus_trade_fill` | Órdenes Nautilus + `SimulatedExchange` events. Default mode — canonical. | **DONE (B1 promoted)** |
| `nautilus_l2_fill` | Órdenes Nautilus + L2/depth cuando haya cobertura. | **PENDING** (Phase 5) |

### 4. Fidelity gates ✅

Before trusting a backtest:

- ✅ determinism ×3;
- ✅ no wall-clock leaks;
- ✅ gate summary with environment metadata (wrong-env → `untested`, non-blocking);
- ✅ result classification contract (`VALIDATED` / `SCREENING` / `EXPERIMENTAL` / `BLOCKED`);
- ✅ PR/nightly scope split for fidelity gates;
- ✅ nightly characterization report path (`results/parity_characterization/<run-date>.json`);
- ✅ compat simulator vs current results;
- ✅ Nautilus event sanity;
- ✅ planner parity (full actor plan vs dependency plan) — PROVEN 2026-06-14: full @slow matrix all-green (14 passed, 2 documented skips, 0 failed; 4:59:10). Dependency-plan == full-plan byte-exact for every VALIDATED strategy across 2026-03-10 (normal) and 2026-03-04 (high-activity), via both the in-process replay loop (8/8) and the real BacktestEngine subprocess path (6 passed; trapped_squeeze_long skipped as non-VALIDATED → guard forces full plan, covered in-process). See `backend_nautilus/tests/test_actor_planner_parity.py`;
- ✅ B2 characterization complete (PR/nightly split, VAH second-strategy smoke, partial-close ledger fix for TP1, focused evidence strong; broad nightly limited by pre-existing 540s full-day harness timeout — focused patch+tests sufficient for B2 intent; 3.4 noted residual as per archive-report + tasks residual note);
- ⏳ stable performance benchmark gate.

### B2 status clarification

B2 is a **characterization milestone**, not a PnL-equality milestone.

What B2 means now:
- PR scope stays fast and blocking.
- Nightly scope broadens evidence across multiple days and the accepted second strategy `05142026_test_generator_manual_vah_position_only`.
- Structural parity is hard-blocking.
- PnL and win-rate divergence are diagnostic-only because compat and native use different fill models.

What B2 does **not** mean:
- It does not require compat/native PnL equality.
- It does not mean full nightly grid re-proof succeeded (3.4 noted residual; broad execution blocked by pre-existing 540s harness timeout per archive-report; focused patch+tests + infra sufficient for B2 characterization intent).
- It does not imply B4 testnet automation or B5 real-capital readiness.

### 5. Performance después de fidelity

Primero correctness. Después performance, sin cambiar la regla de fidelity:

- cache Nautilus-native estricto existe para screening manual/acotado (`SCREENING` only);
- legacy indicator bridge queda como compatibility screening deprecated;
- falta integrar mass batch / Generator sobre snapshots Nautilus;
- faltan benchmark targets estables basados en mediciones reproducibles;
- finalistas siempre pasan por fresh Nautilus replay sin flags de cache.

Para comandos actuales de cache Nautilus-native, `cache_mode` API/UI y benchmark de screening, ver `docs/NAUTILUS_BACKTESTER_USAGE.md`.

## Avance ejecutado en la sesión 2026-05-28

Se usó flujo de agentes en modo scout read-only. Los reportes quedaron en `.pi/agent-reports/`:

| Agente | Archivo | Hallazgo principal |
|---|---|---|
| Scout A | `.pi/agent-reports/scout-A-divergence.md` | El minimal VAH no es dependency-closed: usa `OISignalsActor` sin `DeltaActor` y cambia cadence de `VolumeProfileActor`, afectando `vah_1D_position`. |
| Scout B | `.pi/agent-reports/scout-B-actor-planner.md` | El planner debe mapear familias de indicadores a actores, incluir dependencias implícitas de contexto/exits y corregir orden `FootprintActor` → `LevelRejectionActor`, `DeltaActor` → `OISignalsActor`. |
| Scout C | `.pi/agent-reports/scout-C-nautilus-orders.md` | El cutover final debe agregar `execution_mode`, conservar compatibilidad y migrar a `submit_order` + eventos Nautilus; además el fee del instrumento Nautilus difiere del CLI actual. |

Cambios ya aplicados:

- `scripts/run_backtest_nautilus.py --info` funciona sin `--strategy/--from/--to`.
- El plan minimal VAH quedó detrás de `RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN=1` y emite warning.
- Se creó `backend_nautilus/backtest/actor_planner.py` con manifest inicial de dependencias.
- Se agregaron tests de planner y guardrails.
- `RegistryBridge` ahora activa el módulo `technical` para que Módulo 3.3 pueda evaluarse desde YAML.

Tests verdes relevantes:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner.py backend_nautilus/tests/test_registry_bridge.py -q
# 12 passed
```

## Hallazgo nuevo: full plan vs minimal plan

Después de poner el plan minimal detrás de `RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN=1`, una prueba de 1 día mostró divergencia:

| Run | Tiempo aprox. | Trades | PnL |
|---|---:|---:|---:|
| Full actor plan default | ~109s | 2 | +0.99 |
| Minimal VAH experimental | ~16.9s | 2 | +4.35 |

Esto confirma que el plan minimal **no es parity-equivalente**. Se puede usar para profiling local, pero no para validar edge ni para tomar decisiones de estrategia.

## Proceso activo detectado

En esta sesión se detectaron procesos activos permanentes del proyecto:

- `scripts/supervisor.py start`
- `uvicorn backend.main:app`
- `npm run dev` / Vite frontend

No se deben matar sin aprobación explícita.

También se lanzaron 3 scouts `pi -p` para investigación. Tras escribir sus reportes quedaron colgados sin modificar archivos; por aprobación del usuario se mataron sus procesos (`41792`, `11588`, `22608` y shells asociados `16664`, `44920`, `43356`).

## B1 Promotion Complete (2026-06-11)

`nautilus_trade_fill` is now the canonical default execution mode. Key changes:
- `BacktestConfig.execution_mode` default → `nautilus_trade_fill`
- `--allow-native-experimental` flag removed from CLI
- `allow_native_experimental` field removed from API `RunBody`
- `native_experimental`, `native_warning`, `native_parity_status` fields removed from metrics
- `compat_fixed_slippage` remains as explicit fallback/baseline
- Experimental headers (`X-Native-Experimental`, `X-Native-Parity-...`) removed from API
- NautilusPanel defaults to `nautilus_trade_fill` with green OK badge
- Automated parity CI gate test created: `test_parity_ci_gate.py`

## Next Actions (B2-B4)

- **B2: `nautilus-automated-parity-gates`** — B2 characterization complete (PR/nightly split, VAH second-strategy smoke, partial-close ledger fix for TP1, focused evidence strong; broad nightly limited by pre-existing 540s full-day harness timeout — focused patch+tests sufficient for B2 intent; 3.4 noted residual). See `openspec/changes/nautilus-automated-parity-gates/archive-report.md`, tasks.md residual note, and verify-report.md (PASS_WITH_NOTES).
- **B3: `nautilus-mass-batch-generator-integration`** — **full PR1+PR2+PR3 DONE** (closed per `openspec/changes/nautilus-mass-batch-generator-integration/archive-report.md`; verify PASS). See change folder (tasks.md final state, apply-progress.md with PR1/PR2/PR3 appends + sdd-archive note). PR1: pre-flight + SCREENING metadata + doc fix. PR2: build-nautilus endpoint + /nautilus-status + CachePanel. PR3: ResultsTable "Validate fresh" + promote mark + lineage. Enforces ladder (cache=SCREENING only; fresh no-cache replay = VALIDATED path). Remaining deferred:
  - **PR4** (defer): Parallel batch evaluation (Capa 3 for Nautilus cache) — high complexity, low near-term value.
- **B4: `nautilus-testnet-automation`** — Automated testnet smoke checklist + CI gate (sdd/nautilus-testnet-automation) — DONE (see tasks + apply-progress + verify; automated gate is now the executable checklist per R03)
- **B5: Real capital** — Blocked until testnet sustained PnL evidence

## Criterio de “migration complete”

La migración se considera completa solo cuando:

- la estrategia genera órdenes Nautilus;
- los fills/PnL salen de Nautilus `SimulatedExchange` en backtest;
- paper/live usan el mismo path de Strategy;
- los indicadores 3.0/3.1/3.3 están seleccionados por planner o full plan con paridad probada;
- performance permite validar rangos útiles sin romper fidelity.

## Artefactos SDD

Ver:

- `openspec/changes/2026-05-28-complete-nautilus-execution-cutover/proposal.md`
- `openspec/changes/2026-05-28-complete-nautilus-execution-cutover/design.md`
- `openspec/changes/2026-05-28-complete-nautilus-execution-cutover/tasks.md`
