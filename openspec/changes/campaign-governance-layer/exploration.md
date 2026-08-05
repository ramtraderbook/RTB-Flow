# Exploración — campaign-governance-layer

Fase SDD: `sdd-explore`. Fecha: 2026-08-05. Rama: `feat/campaign-governance-layer`.
Artefacto espejo en Engram: `sdd/campaign-governance-layer/explore` (obs #3721).

## Objetivo de la exploración

Determinar si es viable una capa ADITIVA `backend_nautilus/campaign/` que persista
el ciclo de vida por candidato-estrategia y orqueste los motores existentes
(Cribado, Replay Nautilus, WFO, robustez Familia A, scenarios Fase C), portando la
MECÁNICA de gobernanza del proyecto hermano RTB-MT5 sin tocar backtest, indicadores
ni motor de señales.

## Estado actual

RTB-Flow ya produce todos los artefactos que la capa necesita LEER, pero como
archivos JSON independientes escritos por scripts CLI sueltos. **No existe hoy
ninguna persistencia de ciclo de vida por candidato en todo el repo** (verificado
por grep repo-wide).

### A. Contratos de artefacto por etapa

| Etapa | Script / módulo | Artefacto | Campo de veredicto |
|---|---|---|---|
| Backtest / Replay | `scripts/run_backtest_nautilus.py::_save_outputs` (:944) | `results/nautilus_<ts>_<strategy>/{trades,metrics,equity}.json` + `report.txt` | `metrics.json["result_class"]` — `VALIDATED\|SCREENING\|EXPERIMENTAL\|COMPAT\|BLOCKED` (`_classify_result` :487) |
| WFO (Familia B) | `scripts/run_wfo_nautilus.py`, `backend_nautilus/analysis/wfo/` | `wfo.json` (`WfoReport`, schema `familia_b_wfo/4`) | `verdict` — `PASS\|WARNING\|FAIL` (`wfo/contracts.py:194`) |
| Scenarios (Fase C) | `scripts/run_scenarios_nautilus.py`, `analysis/scenarios/` | `scenarios.json` (`ScenarioReport`, schema `scenarios/2`) | `promotion_gate` — `ROBUST\|CAUTION\|REJECT\|INCONCLUSIVE` (`scenarios/report.py:214-218`) |
| Robustez (Familia A) | `scripts/run_robustness.py` | `robustness.json` (bootstrap CI, MC p-value, DSR, PBO, what-if) | **NINGUNO** — estadística pura, sin veredicto |

Hallazgo crítico: `run_backtest_nautilus.py::main()` (:3389) **nunca hace un
`sys.exit()` basado en veredicto** — el exit code es 0 sin importar el
`result_class`. Un gate DEBE parsear `metrics.json`, nunca confiar en el exit code.

`scenarios.json` trae además un envelope `meta` estampado por el CLI
(`strategy`, `strategy_yaml_sha256`, `generated_at`) que ya se usa para
content-binding — el mismo mecanismo que necesita la capa de campaña.

### B. Contratos de exit code

| CLI | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| `run_scenarios_nautilus.py` (:348-357) | ROBUST | REJECT | error de args | INCONCLUSIVE | CAUTION | Abort |
| `run_wfo_nautilus.py` (:392-405) | PASS | FAIL | error de args | — | WARNING | Abort |
| `latency_stress_sweep.py` (:189-196) | PASS | FAIL | error de args | INCONCLUSIVE | — | — |
| `run_backtest_nautilus.py` | solo 0, o 1/2 en errores de pre-flight — **sin mapeo de veredicto** | | | | | |
| `run_robustness.py` | 0 = corrió | 1 = cualquier error — **sin semántica de veredicto** | | | | |

Consecuencia de diseño: los gates deben distinguir "el motor falló" de "el
candidato falló", y para dos de los cinco CLIs el exit code no alcanza.

### C. Persistencia

- `backend/storage/database.py` — una sola `rtbflow.db`, acceso `aiosqlite`.
- Convención de migración: `CREATE TABLE IF NOT EXISTS` + `_reconcile_columns()`
  (:290), aditiva únicamente (`ALTER TABLE ADD COLUMN`), sin down-migrations y sin
  tabla de versión.
- No existe una base separada del lado `backend_nautilus/` (verificado).
- **Precedente existente**: `backend_nautilus/generator/nautilus_batch_worker.py`
  corre bajo `.venv-nautilus` (donde `aiosqlite` NO está instalado) y escribe a la
  MISMA `rtbflow.db` con `sqlite3` síncrono (WAL, `busy_timeout=10000`). La capa de
  campaña debe seguir ese precedente: tablas nuevas en la misma DB, acceso síncrono
  desde los scripts del lado Nautilus.
- **No existe hoy ningún patrón CAS UPDATE en el repo** — `_mark_run_in_progress` /
  `_mark_run_failed` son UPDATEs incondicionales. El `WHERE id=? AND state=? AND
  campaign_id=?` es mecánica genuinamente nueva.

### D. Patrón de jobs / subprocess

`backend_nautilus/api/_subprocess_job.py::JobManager` — estados
`running -> done|error|cancelled`, watcher `asyncio.Task` con strong-ref set,
single-flight guard (HTTP 409), `prune_jobs()`. Un exit code distinto de cero con
archivo de salida presente igual queda `done` (los CLIs con veredicto escriben el
reporte incluso en FAIL/REJECT/CAUTION).

**El job store es explícitamente en memoria y no persistente** ("un reinicio del
backend pierde estos jobs"). El driver de campaña debe reusar `JobManager` y
`resolve_nautilus_python()` para spawnear, pero persistir los resultados en sus
propias tablas.

### E. Gates live que ya existen

`scripts/run_live_nautilus.py` enforcea, en orden, antes de paper/testnet-exec:

1. `_check_latency_receipt` (:4653, Step 2b)
2. `_check_robustness_receipt` / Gate 6C (:4662, Step 2c)

`_check_robustness_receipt` envuelve
`backend_nautilus/live/robustness_gate.py::check_robustness_receipt`, que es
**enteramente basado en glob de filesystem**: globea
`results/scenarios_{strategy}_*/scenarios.json`, matchea por `meta.strategy`,
content-bindea por sha256, exige frescura de 30 días y un `promotion_gate` en
`ROBUST` o `CAUTION` con opt-in explícito.

La misma función está cableada en
`backend/api/generator_routes.py::save_strategy_to_production` (~:1673-1713).

### F. Determinismo

`_now_ms()` (`backend/indicators/base.py:61`) y la sección "Fidelity" de CLAUDE.md
son el patrón canónico (sim-time en backtest, wall-clock en live, una sola fuente
de tiempo). Una máquina de estados que **nunca** lee un reloj —timestamps siempre
provistos por el caller— es estrictamente más conservadora que esa regla. No hay
tensión con las convenciones existentes.

### G. Convenciones de testing

- `pytest.ini` scopea `testpaths = backend/tests` únicamente.
- `backend_nautilus/tests/` es una suite separada, invocada explícitamente con
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/...`
  (ver `docs/NAUTILUS_BACKTESTER_USAGE.md:645-657`).
- Modelos a espejar: `test_scenarios_cli_exit_codes.py` (carga el módulo CLI por
  `importlib.util`, sin subprocess), `test_scenarios_report_verdict.py`
  (unidades de matemática de veredicto), `test_robustness_receipt_gate.py`
  (unidades de lógica de gate).

## Áreas afectadas

- `backend_nautilus/campaign/` — nuevo, aditivo.
- `backend/storage/database.py` — tablas nuevas en `rtbflow.db`, siguiendo
  `CREATE TABLE IF NOT EXISTS` + `_reconcile_columns`.
- `backend_nautilus/api/_subprocess_job.py` — reusar, no forkear un segundo job store.
- `backend_nautilus/live/robustness_gate.py`, `scripts/run_live_nautilus.py` —
  los gates de receipt existentes con los que `APPROVED_FOR_PAPER` debe ser
  consistente, nunca bypassear.
- `backend_nautilus/analysis/{wfo,scenarios}/contracts.py` — esquemas a parsear.
- `backend_nautilus/tests/` — hogar de los tests nuevos (NO `backend/tests/`).

## Riesgos y conflictos detectados

1. **`OPTIMIZED` / `OOS_PASSED` / `WFO_PASSED` no tienen mapeo 1:1 con artefactos.**
   `run_wfo_nautilus.py` produce exactamente un `wfo.json` con un `verdict`; la
   optimización Optuna corre **dentro** de cada purged fold, no como etapa separada.
   No existe ningún artefacto de out-of-sample de una sola mirada en RTB-Flow — es
   mecánica genuinamente nueva, no algo que se pueda asumir presente.
2. **Falta `LATENCY_PASSED` en la tabla propuesta**, pero `run_live_nautilus.py`
   hard-gatea receipts de latencia (Step 2b) de forma independiente y adicional a
   los de scenarios (Step 2c). Un `APPROVED_FOR_PAPER` que solo chequee scenarios
   estaría en desacuerdo silencioso con lo que el launcher live realmente exige.
3. **Drift de documentación**: CLAUDE.md (fila Paso 6) declara que el wiring del
   gate 6C en `generator_routes.py` está diferido. Está shippeado — lo confirman el
   código (~:1673-1713) y `docs/STRATEGY_PROMOTION_WORKFLOW.md:295-322`.
4. `rtbflow.db` es compartida entre dos entornos Python (`backend/` vía `aiosqlite`,
   `backend_nautilus/` vía `sqlite3` síncrono bajo `.venv-nautilus`). La mecánica
   CAS nueva debe validarse bajo ambos paths de acceso, aunque WAL + `busy_timeout`
   ya dan una baseline de concurrencia compatible.
5. Ningún artefacto ni tabla existente duplica estado de ciclo de vida de campaña —
   la restricción de "capa aditiva" es alcanzable, condicionada a resolver 1 y 2.

## Resoluciones del owner sobre los conflictos 1 y 2

Tomadas el 2026-08-05, dentro de la delegación explícita de decisiones de diseño:

- **Conflicto 1** → se elimina `OPTIMIZED` como estado propio. Optuna vive dentro
  del WFO; `WFO_PASSED` lo absorbe. El out-of-sample de una sola mirada se
  construye como mecánica nueva y se ubica como ÚLTIMO gate antes de la
  aprobación, de modo que todo el trabajo previo sea in-sample.
- **Conflicto 2** → se agrega `LATENCY_PASSED` a la tabla, entre `SCENARIOS_PASSED`
  y `OOS_PASSED`, espejando el orden que `run_live_nautilus.py` ya enforcea.
- **Conflicto 3** → se corrige la fila Paso 6 de CLAUDE.md como parte de este cambio.

## Listo para propuesta

Sí. Los dos bloqueantes estructurales quedaron resueltos arriba.
</content>
</invoke>
