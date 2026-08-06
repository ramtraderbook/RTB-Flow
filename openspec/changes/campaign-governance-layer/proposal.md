# Proposal: Campaign Governance Layer

Fase SDD: `sdd-propose`. Fecha: 2026-08-05 (rev. 2 — corrección de scope del owner:
el authoring entra al pipeline). Rama: `feat/campaign-governance-layer`.
Basado en `exploration.md` (mismo directorio; espejo Engram obs #3721).

## Intent

El ladder de promoción existe solo como prosa en `docs/STRATEGY_PROMOTION_WORKFLOW.md`
(~889 líneas). Nada estructural impide hoy gastar el out-of-sample dos veces, saltarse
un gate, o promover sobre un PnL de Cribado que las propias reglas del proyecto
prohíben confiar. No existe ninguna persistencia de ciclo de vida por candidato en
todo el repo (exploration.md § "Estado actual", verificado por grep repo-wide).
Además, el authoring de estrategias es hoy ad hoc: el owner entrega un brief
normalizado + lógica en lenguaje natural y no hay pipeline que lo convierta en un
YAML validado, verificado y congelado antes de evaluar. Vínculo honesto con la
prioridad #1 (bots rentables): esta capa NO encuentra edge — hace que un edge
encontrado sea **demostrable**: cada estado queda respaldado por un artefacto real,
content-bindeado y no re-gastable, desde la idea hasta la aprobación.

## Scope

### In Scope

- Nueva capa ADITIVA `backend_nautilus/campaign/`: front-end de authoring, máquina
  de estados fail-closed, gates de solo-lectura, driver de orquestación, reporting.
- **Front-end de authoring (assistant-driven, NO Generator-driven):** el owner
  entrega un `StrategyBrief` normalizado (8 secciones: mercado, direcciones,
  capital de referencia, sizing, ejecución, ventana de backtest in-sample +
  out-of-sample RESERVADO, parámetros opcionalmente vacíos, lógica en lenguaje
  natural). El asistente (Claude) autorea el YAML directamente (sin un tipo
  `StrategyDesign` intermedio — no existe ese tipo en el código, ver
  Corrección abajo) con ejemplos de aceptación. El LLM Generator queda como
  herramienta separada y no relacionada.
- `StrategyBrief.symbol` VALIDA fail-closed contra el set de símbolos soportados.
  RTB-Flow es hoy **BTCUSDT-only** (CLAUDE.md § "Limitaciones Conocidas": cache
  Cribado solo BTCUSDT, multi-symbol no implementado). Un brief `EURUSD/H1`
  (formato heredado de RTB-MT5) se RECHAZA, nunca se acepta en silencio.
- Tablas nuevas en `rtbflow.db` (convención `CREATE TABLE IF NOT EXISTS` +
  `_reconcile_columns()`, exploration.md § C), accesibles desde `backend/`
  (aiosqlite) y `backend_nautilus/` (sqlite3 síncrono, precedente
  `nautilus_batch_worker.py`).
- Lógica de veredicto por umbrales para `robustness.json` (hoy sin campo de
  veredicto): lógica de veredicto sobre estadística YA computada, no cómputo nuevo.
- Ventanas in-sample y out-of-sample declaradas POR EL OWNER en el brief (§6) y
  CONGELADAS al crear la campaña; el OOS nace reservado y se gasta exactamente una
  vez en el gate `OOS_PASSED` ("cerrado" DERIVADO de existencia de fila).
- Corrección documental en `CLAUDE.md` (fila Paso 6: el wiring del gate 6C en
  `generator_routes.py` NO está diferido — shippeado, `generator_routes.py`
  ~:1673-1713 y `STRATEGY_PROMOTION_WORKFLOW.md:295-322`).

### Out of Scope

- Integración con el LLM Generator (herramienta separada; este authoring es
  assistant-driven).
- Cualquier cambio a fill models, indicadores, `backend_nautilus/backtest/`,
  `backend_nautilus/indicators/` o el motor de señales. Cero cómputo nuevo.
- **Multi-symbol** — non-goal explícito. El campo `symbol` existe y valida, pero
  solo BTCUSDT pasa hoy.
- **Modo de sizing `fixed_cash_risk`** (riesgo cash por operación + regla "si el
  riesgo no se puede respetar, NO operar, sin fallback a lote mínimo") — NO es
  expresable hoy y tocarlo requeriría modificar el motor de señales (prohibido en
  este cambio). Ver Risks; queda como cambio aditivo separado.
- Panel frontend (fase posterior). MLflow / tooling de portfolio.
- Bypass o duplicación de los gates live existentes (`_check_latency_receipt`,
  `_check_robustness_receipt`) — se consumen, no se reimplementan.

## Capabilities

### New Capabilities

- `campaign-authoring`: contrato de input `StrategyBrief` (8 secciones, symbol
  fail-closed, ventanas congeladas al crear campaña), pipeline brief → YAML +
  ejemplos de aceptación (sin tipo `StrategyDesign` intermedio — no existe ese
  tipo en el código), inferencia de parámetros (rango + step) cuando §7 viene
  vacío, checkpoint de aprobación del owner antes de `MINTED`, y minting
  content-addressed (sha256).
- `campaign-lifecycle`: máquina de estados por candidato — `transition()` fail-closed
  con guards ordenados, CAS UPDATE (`WHERE id=? AND state=? AND campaign_id=?` con
  error de stale-state, nunca overwrite silencioso), `transition_log` append-only en
  la MISMA transacción, write-once locks por gate, límites/presupuesto por campaña.
  Sin reloj ni fuente aleatoria: timestamps siempre provistos por el caller.
- `campaign-gates`: contrato uniforme de gate de solo-lectura que mapea artefactos
  existentes a veredictos; incluye la lógica de umbrales para `robustness.json` y el
  gate OOS de una sola mirada sobre la ventana congelada.
- `campaign-driver`: orquestación de los CLIs existentes reusando
  `JobManager`/`resolve_nautilus_python()` (`_subprocess_job.py`, exploration.md § D),
  persistiendo resultados en las tablas de campaña (el job store en memoria no
  persiste).
- `campaign-reporting`: read path que SE REHÚSA a renderizar cuando los agregados
  persistidos no coinciden con el veredicto registrado; incluye el reporte de run
  de authoring (ver "Outputs de un run").

### Modified Capabilities

- Ninguna. Los specs existentes (`robustness-analysis`, `stress-scenarios`,
  `reporting-honesty`, `mainnet-execution-safety`, etc.) no cambian de requisitos:
  esta capa solo LEE sus artefactos.

## Tabla de estados (FINAL — rev. 2 del owner)

`CANDIDATE_REJECTED` es terminal y alcanzable desde todo estado no terminal
(respaldo: fila de `transition_log` con razón). `OPTIMIZED` está deliberadamente
AUSENTE (Optuna corre dentro de los purged folds del WFO; no hay artefacto
separado). `LATENCY_PASSED` está porque `run_live_nautilus.py` hard-gatea receipts
de latencia (Step 2b, :4653) independientemente de scenarios (Step 2c).

**Mapeo auditable del brief del owner sobre la realidad RTB-Flow:** el brief nombra
un paso de "compilación" que NO tiene análogo en RTB-Flow — las estrategias YAML no
compilan. Ese slot lo ocupa la validación estática (`STATIC_VALIDATED`).

| Estado | Artefacto y respaldo |
|---|---|
| `IDEA` | Fila de campaña con el `StrategyBrief` persistido (8 secciones) + ambas ventanas congeladas. Estado inicial. |
| `GENERATED` | El YAML existe, autoreado por el asistente desde el brief, con ejemplos de aceptación. Respaldo: archivo + sha256. |
| `STATIC_VALIDATED` | El validador existente R01-R08 + RA01 pasa (`backend/signals/semantic_validator.py:11-23`; reglas descritas en `docs/LLM_GENERATOR.md`). Ocupa el slot "compilación" del brief — las YAML no compilan. |
| `SMOKE_PASSED` | Backtest corto (`run_backtest_nautilus.py`, ventana mínima) probando que la estrategia carga, resuelve toda key de indicador referenciada y emite al menos una evaluación. NO es claim de performance. |
| `SEMANTIC_VERIFIED` | Los ejemplos de aceptación autoreados REPRODUCEN contra el motor. Mecánica nueva (no existe artefacto previo de acceptance-examples en el repo — ver Risks). |
| `MINTED` | Freeze: YAML content-addressed (sha256), inmutable desde acá; todo lo downstream bindea a ese hash. REUSA el mecanismo existente `meta.strategy_yaml_sha256` de `scenarios.json` / `robustness_gate.py`, no lo reinventa. Requiere el checkpoint de aprobación de parámetros del owner (ver abajo) — NO es totalmente automático. |
| `CRIBADO_PASSED` | `metrics.json` de run con cache (`result_class=SCREENING`, `_classify_result` :487) + señales generadas. Solo "¿genera señales?" — el PnL/WR de Cribado NUNCA participa del veredicto (regla crítica del proyecto). |
| `REPLAY_PASSED` | `metrics.json` de fresh Replay Nautilus sobre la ventana IN-SAMPLE, `result_class=VALIDATED`. El exit code NO sirve (:3389, siempre 0) — el gate parsea el JSON. |
| `WFO_PASSED` | `wfo.json` (`WfoReport`, schema `familia_b_wfo/4`), `verdict=PASS` (`wfo/contracts.py:194`); `WARNING` solo con opt-in explícito, espejo del mecanismo CAUTION. |
| `SENSITIVITY_PASSED` | `robustness.json` — **HOY SIN campo de veredicto** (exploration.md tabla A). Este cambio DEFINE la lógica de umbral (Phase 7, calibración del seam — CERRADO: DSR es el ÚNICO criterio de gating, alineado con `DSR_MIN=0.6` de `robustnessVerdict.ts`; bootstrap CI, MC p-value y PBO se degradaron a diagnósticos-solo-lectura, nunca gatean) → veredicto. Lógica nueva de veredicto, no cómputo nuevo. |
| `SCENARIOS_PASSED` | `scenarios.json`, `promotion_gate=ROBUST` (`CAUTION` con opt-in explícito) — misma semántica que `robustness_gate.py::check_robustness_receipt`. |
| `LATENCY_PASSED` | Receipt de `latency_stress_sweep.py` (exit codes con semántica: 0/1/3, :189-196), espejo de `_check_latency_receipt` Step 2b. |
| `OOS_PASSED` | Fresh replay `result_class=VALIDATED` sobre la ventana OOS congelada al crear la campaña. Se gasta EXACTAMENTE una vez; "cerrado" derivado de existencia de fila, nunca almacenado como estado. |
| `APPROVED_FOR_PAPER` | Agregado consistente con lo que `run_live_nautilus.py` YA enforcea (latency + robustness receipts) — invoca los mismos checks, nunca los duplica ni bypassea. |
| `PAPER_PASSED` | Gate de paridad paper/replay (ladder Step 3) + evidencia de sesiones paper. Contrato exacto a confirmar en fase spec (ver Risks). |
| `TESTNET_PASSED` | Sesiones en `logs/mainnet_evidence.json` derivadas por `scripts/derive_mainnet_evidence.py` (recency-gated, `MAINNET_MIN_TESTNET_SESSIONS`). Contrato a confirmar en fase spec (ver Risks). |
| `APPROVED_FOR_REAL` | Veredicto registrado; el ARMING real sigue siendo manual del operador (cadena de 5 gates fail-closed del Paso 8 — la campaña nunca arma mainnet). |

## Ventanas in-sample / out-of-sample — congeladas al nacer

Las declara EL OWNER en el brief (§6) y se congelan en la creación de la campaña.
El OOS no se "reserva después": nace reservado y bloqueado, y se gasta una sola
vez, al final, en `OOS_PASSED`. La llamada de creación DEBE ecoar ambas ventanas
al owner como confirmación ("decime qué ventanas quedaron de cada lado"). Esto
reemplaza la open question diferida de la rev. 1 — ya no hay decisión pendiente.

## Checkpoint del owner antes de MINTED

Si el brief §7 (parámetros) viene vacío, el asistente los INFIERE de la lógica y
los propone con rango y step. La aprobación del espacio de parámetros es un
CHECKPOINT DEL OWNER previo a `MINTED`: la máquina modela esa espera (aprobación
registrada con timestamp provisto por el caller); `MINTED` no es automático.

## Outputs de un run (authoring → backtest in-sample)

Un run único reporta al owner:

- `campaign_id` + la ventana in-sample. El estado (nunca las fechas) de la
  ventana out-of-sample reservada — ver corrección judgment day round de fix
  Finding A en `design.md` D-7: solo el echo de CREACIÓN de campaña
  (`create_campaign` → `CampaignEcho`, que confirma al owner las fechas que
  él mismo declaró) ecoa ambas ventanas; este reporte de run es una
  superficie de lectura general distinta, y NUNCA sirve `oos_from`/`oos_to`.
- Métricas del backtest in-sample.
- Conteo de entradas salteadas por la regla de riesgo insatisfacible — **hoy se
  reporta como `not_modeled`** (la regla no existe en el motor; ver Risks). Nunca
  se fabrica un `0`.
- Los parámetros inferidos con rango y step, presentados PARA APROBACIÓN del owner.
- El `candidate_id` minteado (tras el checkpoint).

## Approach — contrato de gate

Forma uniforme que todo gate de evaluación implementa (solo lectura, cero cómputo):

- Input: `campaign_id`, `candidate_id`, path(s) de artefacto esperado.
- Output: `GateResult { gate_id, artifact_path, artifact_sha256, verdict, details }`
  con `verdict ∈ { PASS, FAIL, INCONCLUSIVE, ENGINE_ERROR }`.
- Regla "motor falló" vs "candidato falló" (dos de cinco CLIs sin exit code de
  veredicto — exploration.md § B):
  - Artefacto presente y parseable con campo de veredicto ⇒ veredicto del candidato
    (los CLIs escriben el reporte incluso en FAIL/REJECT/CAUTION).
  - Artefacto ausente/corrupto, o exit code de abort/args (2, 5) ⇒ `ENGINE_ERROR`:
    NO transiciona, NO rechaza, NO consume presupuesto de campaña.
- Cada estado gate-owned solo puede ser escrito por su función de gate sancionada
  (write-once lock). Transición + log en la misma transacción, vía CAS.
- Todo gate downstream de `MINTED` verifica el sha256 del YAML contra el hash
  minteado antes de aceptar el artefacto (mismo content-binding que
  `robustness_gate.py`).

## Phasing (presupuesto de review: ≤400 líneas cambiadas por slice)

| Slice | Contenido | Mergeable/útil por sí solo |
|---|---|---|
| P1 | Estados + máquina + storage (tablas, CAS, transition_log, write-once, ventanas congeladas) + tests | Sí — ciclo de vida operable a mano registrando veredictos |
| P2 | Front-end de authoring: `StrategyBrief` (validación symbol fail-closed) → YAML (sin tipo `StrategyDesign` intermedio) + validación estática + smoke + semantic verify + checkpoint + mint | Sí — produce candidatos MINTED aunque los gates de evaluación aún no existan |
| P3 | Gates de evaluación de solo-lectura (incl. veredicto robustness + gate OOS) + tests | Sí — gates invocables desde CLI/tests sin driver |
| P4 | Driver (JobManager + persistencia de resultados) | Sí — campaña end-to-end hasta `APPROVED_FOR_PAPER` |
| P5 | Superficie API/reporting (read path fail-closed, reporte de run) + fix doc CLAUDE.md | Sí — lectura para el operador |

Tests en `backend_nautilus/tests/` (NO `backend/tests/`), espejo de
`test_scenarios_cli_exit_codes.py` / `test_robustness_receipt_gate.py`
(exploration.md § G). TDD estricto por `openspec/config.yaml`.

## Affected Areas

| Área | Impacto | Motor |
|---|---|---|
| `backend_nautilus/campaign/` | Nuevo | CANÓNICO |
| `backend/storage/database.py` | Modificado (aditivo: tablas nuevas) | LEGACY (toque aditivo justificado: único home de `rtbflow.db`) |
| `backend_nautilus/tests/` | Nuevo (tests) | CANÓNICO |
| `CLAUDE.md` | Corrección documental (fila Paso 6) | Docs |

**Declaración (regla proposal de `openspec/config.yaml`):** el cambio afecta
CANÓNICO (`backend_nautilus/`) más un toque aditivo a `backend/storage/database.py`
y una corrección en `CLAUDE.md`.

**Impacto en fidelity:** ninguno. Cero cambios en pipeline de indicadores, replay o
fills. La máquina de estados no lee reloj ni fuente aleatoria (timestamps del
caller) — estrictamente más conservadora que el patrón `_now_ms()` (exploration.md § F).

## Risks

| Riesgo | Prob. | Mitigación |
|---|---|---|
| **Regla de sizing del brief NO expresable hoy.** `position_size` es porcentaje de capital por convergencia (`base_pct`/`per_extra_optional`/`max_pct` — `manual/MANUAL_YAML.md:96-100`, `:383-384`); no existe modo `fixed_cash_risk` (riesgo cash → lote desde distancia de SL), ni la regla "sin riesgo respetable NO operar, sin fallback", ni contador de skips. El SL `2×ATR(14)` SÍ es expresable (`stop_loss.type: atr_multiple`, `MANUAL_YAML.md:902-903`). Implementarlo tocaría el motor de señales — prohibido acá. | Alta (certeza) | Declarado non-goal de este cambio (candidato a cambio aditivo separado). El brief persiste el campo; el reporte de run muestra el contador como `not_modeled`, nunca un `0` fabricado. |
| `SEMANTIC_VERIFIED` es mecánica genuinamente nueva: no existe en el repo ningún artefacto de "acceptance examples que reproducen contra el motor" | Media | Definir el contrato del artefacto en fase spec/design; el motor de replay que lo ejecuta ya existe (smoke + replay corto) |
| `PAPER_PASSED`/`TESTNET_PASSED`: contratos de artefacto menos nítidos que backtest/WFO/scenarios (paridad paper + `mainnet_evidence.json` existen, pero su forma exacta de consumo no fue auditada) | Media | Confirmar en fase spec; P1–P4 no dependen de ello. Decirlo acá, no taparlo. |
| CAS bajo dos entornos Python (aiosqlite vs sqlite3 síncrono) sobre la misma DB | Media | WAL + `busy_timeout=10000` ya son baseline (precedente `nautilus_batch_worker.py`); tests de CAS bajo ambos paths en P1 |
| Umbrales de veredicto para `robustness.json` mal calibrados | Media | Definirlos en fase spec con el owner; el gate es dato-driven y ajustable sin tocar la máquina |
| Brief con símbolo no soportado (ej. `EURUSD` heredado de MT5) aceptado en silencio | Baja | Validación fail-closed de `StrategyBrief.symbol` contra el set soportado (hoy solo BTCUSDT) — rechazo ruidoso en `IDEA` |
| Drift futuro entre `APPROVED_FOR_PAPER` y los gates de `run_live_nautilus.py` | Baja | El gate de campaña invoca los MISMOS checks (`check_robustness_receipt`), nunca una copia |

## Rollback Plan

Trivial por diseño aditivo: (1) revertir los commits de `backend_nautilus/campaign/`
y tests — ningún módulo existente los importa; (2) las tablas nuevas en `rtbflow.db`
quedan huérfanas e inertes (la convención del repo no tiene down-migrations; una
tabla sin lectores no afecta nada) — opcionalmente `DROP TABLE` manual; (3) revertir
el toque aditivo de `database.py` (solo `CREATE TABLE IF NOT EXISTS` nuevos);
(4) los YAML autoreados quedan como archivos normales en `backend/signals/strategies/`
(borrables a mano si se desea); (5) la corrección de CLAUDE.md se mantiene aunque se
revierta el código (es verdadera con o sin esta capa).

## Dependencies

- Artefactos y CLIs existentes (tabla A/B de exploration.md) — sin cambios requeridos.
- Validador R01-R08+RA01 existente (`backend/signals/semantic_validator.py`).
- `.venv-nautilus` para tests de `backend_nautilus/tests/`.

## Open questions para el owner

- Ninguna bloqueante. La antigua open question de la ventana OOS quedó RESUELTA:
  las ventanas se declaran en el brief (§6) y se congelan al crear la campaña
  (ver "Ventanas in-sample / out-of-sample"). El checkpoint de parámetros antes de
  `MINTED` es interacción esperada por diseño, no una decisión pendiente.

## Success Criteria

- [ ] Imposible por construcción: saltar un gate, escribir un estado gate-owned desde otra función, transicionar sobre estado stale (CAS falla ruidosamente), o mutar un YAML después de `MINTED` sin invalidar el binding sha256.
- [ ] Un brief con símbolo no soportado se rechaza fail-closed en `IDEA`.
- [ ] La creación de campaña congela ambas ventanas y las ecoa al owner; el OOS solo puede gastarse una vez (existencia de fila, no estado).
- [ ] `MINTED` requiere la aprobación registrada del owner sobre el espacio de parámetros.
- [ ] `transition_log` reconstruye la historia completa de cada candidato.
- [ ] `ENGINE_ERROR` nunca rechaza un candidato ni consume presupuesto.
- [ ] `APPROVED_FOR_PAPER` concuerda con lo que `run_live_nautilus.py` exige (mismos checks, misma semántica CAUTION/opt-in).
- [ ] El PnL/WR de Cribado no participa de ningún veredicto en ningún gate.
- [ ] El contador de skips por riesgo insatisfacible se reporta `not_modeled` (nunca `0` fabricado) mientras el motor no implemente la regla.
- [ ] Suite `backend_nautilus/tests/` verde bajo `.venv-nautilus`; `pytest` (legacy) verde tras el toque a `database.py`.
- [ ] Cada slice P1–P5 ≤400 líneas cambiadas (o decisión explícita de excepción).
