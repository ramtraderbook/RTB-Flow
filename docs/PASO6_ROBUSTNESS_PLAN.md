# Paso 6 — Análisis de Sensibilidad, Robustez y Walk-Forward

En Campaign, el p-value Monte Carlo de Familia A permanece diagnóstico. El gate opt-in posterior a sensibilidad es el Monte Carlo de Campaign con política explícita y evidencia dual de Replay; ninguno demuestra edge ni habilita órdenes. Ver [pipeline](CAMPAIGN_PIPELINE.md).

> **Estado (backend):** IMPLEMENTADO y MERGEADO a master. Familia A (post-procesadores puros),
> Familia B (WFO + Optuna) y Fase C (escenarios de estrés) están completas en
> `backend_nautilus/analysis/`.
>
> **Estado (frontend) — HONESTO:** la UI de robustez (Familia A + WFO + escenarios) está
> **implementada y mergeada** en `frontend/src/components/robustness/`: `RobustnessPanel`,
> `VerdictBadge`, `MonteCarloFanChart`, `OverfitStatsCard`, `WfoFoldsTable.tsx`,
> `SensitivityHeatmap.tsx` y `ScenarioStressTable.tsx` (todos con su `.test.jsx`).
>
> **Gate 6C — IMPLEMENTADO (launch-enforced, rama `feat/robustness-promotion-gate-6c`):**
> el `promotion_gate` de Fase C ahora es un hard-gate fail-closed al arrancar `scripts/
> run_live_nautilus.py` (paper + `--testnet-exec`, mainnet intacto) — ver
> `_check_robustness_receipt` y `docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md`. Política:
> ROBUST pasa; REJECT/INCONCLUSIVE bloquean; CAUTION bloquea por defecto (opt-in vía
> `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`); sin grandfathering de recibos sin bloque `meta`;
> escape hatch `--allow-robustness-unvalidated` (diagnóstico). `scripts/run_scenarios_nautilus.py`
> estampa el `meta{strategy, strategy_yaml_sha256, generated_at}` en `scenarios.json` (capa CLI,
> `contracts.py`/`report.py` intactos). Lo que **sigue sin cablear** es el enforcement dentro de
> `generator_routes.py` (`_classify_result`/`save_strategy_to_production`/`record_fresh_promotion`)
> — ese surface pertenece a un workstream paralelo (LLM Generator); el gate 6C de arriba cubre el
> choke point real del ladder (live launcher), no la capa de rutas del Generator.
>
> Este documento se conserva como el plan/handoff original y fuente de verdad del diseño; las
> secciones que abajo hablan en futuro ("se construye", "pendiente", "NO está instalado") describen
> el estado ANTES del merge — el backend ya las resolvió (la UI WFO/escenarios + gate 6C YA
> implementado en el live launcher).
>
> **Regla madre del proyecto:** FIDELITY backtest ↔ live/paper/real es INVIOLABLE
> (ver `CLAUDE.md` § Fidelity). Todo lo de este documento la respeta o marca explícitamente
> dónde hay tensión.

---

## Monte Carlo stress paths & DSR provenance (RTB-MT5 port)

Diagnóstico sobre trades de fresh Replay, no un gate salvo umbrales declarados por la campaña. La permutación existente se conserva; un stream independiente aplica costo fijo y slippage uniforme por trade, bootstrap IID y dropout, en ese orden. `--mc-sims` (1000), `--mc-cost-per-trade` (0), `--mc-slippage-max` (0), `--mc-dropout-p` (0.10) y `--mc-ruin-floor` (0.5) configuran los paths; los costos son moneda cotizada y la ruina es equity estrictamente inferior al piso fraccional. Se publican percentiles de drawdown, profit y expectancy por trade ejecutado (los trades descartados por dropout cuentan como pasos cero en la curva de equity pero no en la expectancy), probabilidad de ruina y comparación del drawdown observado con p90. Con menos de 2 trades todos esos valores se publican como no computables (`null`), nunca como favorables. El driver de campaña declara `--trial-definition` automáticamente. El bootstrap IID no preserva dependencia serial. DSR expone N, skew, kurtosis cruda, Sharpe por observación, benchmark esperado, PSR contra cero y definición de trials (`--trial-definition`, default `caller-supplied`); la campaña debe declarar `campaign search-cost ledger` al aportar su ledger.

## OAT sensitivity plateau (RTB-MT5 port)

`scripts/run_oat_sensitivity.py plan --yaml Y --params JSON --out DIR` genera un plan y YAMLs por hash; los parámetros son rutas reales separadas por puntos, por ejemplo `cooldown_seconds`, `exit_config.trailing_pct` o `required_conditions.0.value`. Cada especificación incluye `step`, `n_steps` y opcionalmente `min`/`max`: la ruta debe resolver a un escalar numérico existente, los enteros requieren paso entero y cualquier punto fuera de límites rechaza el plan. El operador ejecuta cada fresh Replay Nautilus por separado. `evaluate --plan plan.json --results JSON --out report.json` consume el mapa point_id → directorio y exige VALIDATED, `nautilus_trade_fill`, el hash YAML correspondiente y fechas, capital inicial, leverage, fees maker/taker y slippage iguales al baseline. La rentabilidad y retención usan `total_pnl_haircut`; la ausencia de campos requeridos invalida el punto. No ejecuta replays ni acepta Cribado. Los vecinos inválidos cuentan como no robustos: `robust_fraction = n_robust / n_neighbours`, con `n_invalid` explícito; si el baseline es inválido, no rentable o tiene menos de 10 trades, o no hay vecinos, la fracción es `null`. La API `build_oat_plan` retorna `(plan, mapping de point_id a bytes YAML)`. La referencia RTB-MT5 es `robust_fraction ≥ 0.70`, retención 0.5 y al menos 10 trades. Es diagnóstico hasta que una campaña declare el umbral, no un gate automático.

Cada vecino debe diferir del baseline tras el parseo del loader de estrategias; rutas ignoradas, valores limitados y pasos bajo resolución se rechazan.

## Fold profit concentration (RTB-MT5 port)

El WFO informa la mayor participación de un fold rentable en el beneficio de folds rentables; la campaña puede declarar `--wfo-max-fold-profit-share` como umbral opcional. La referencia RTB-MT5 es 0.65; sin umbral declarado es diagnóstico, no aprobación automática.

## 1. Objetivo

Construir una **capa de análisis desacoplada sobre el motor Nautilus** (NO otro motor de
backtest) que permita evaluar la robustez y sensibilidad de las estrategias YAML finalistas
antes de promoverlas a paper. Incluye **backend** (Python) y **frontend** (React panel UI para
lanzar, correr e interpretar los análisis).

Encaja en el ladder de promoción (`docs/STRATEGY_PROMOTION_WORKFLOW.md`) **entre Step 1
(VALIDATED por fresh Replay Nautilus) y paper**. Un SCREENING/Cribado NUNCA entra a Paso 6 sin
fresh replay previo.

---

## 2. Decisión de arquitectura (confirmada)

**Capa de análisis desacoplada sobre Nautilus, inspirada en SQX pero con fidelidad aggTrades +
estadística académica (DSR/PBO).** Los repos bar-based (vectorbt, Jesse, backtesting.py) sirven
para patrones de UX y análisis, **NUNCA para validación final** (romperían aggTrades).

**El seam artifact-first YA EXISTE a medias.** `scripts/run_backtest_nautilus.py` (función
`_persist`, ~línea 563) ya escribe a un `out_dir`:

- `trades.json` — lista de trades (entry/exit price, ts, side, pnl, exit_reason, market_mode…)
- `metrics.json` — total_trades, win_rate, total_pnl, total_pnl_pct, total_fees,
  by_exit_reason, by_market_mode, execution_mode, strategy, capital, leverage, date_from/to…
- `equity.json` — curva de equity
- `report.txt` — reporte humano

Output default: `results/nautilus_<timestamp>_<strategy>/`. La capa de análisis **CONSUME esos
JSON**. El contrato artifact-first estilo kiploks no es algo "a portar" — es la forma que ya
tenemos.

CLI baseline de referencia (motor canónico):
```
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
  --strategy <name> --from <YYYY-MM-DD> --to <YYYY-MM-DD> \
  --capital 1000 --leverage 5 --fees-pct 0.055 --slippage-pct 0.01 \
  --execution-mode nautilus_trade_fill --output results/<dir>/
```

---

## 3. La distinción clave: dos familias con costo/riesgo OPUESTOS

Todo el diseño gira sobre esta separación. Define por dónde se arranca.

### Familia A — post-procesadores puros (CERO replay nuevo)
Leen `trades.json` / `equity.json` de un backtest ya corrido. **Riesgo de fidelidad: cero**
(no tocan el motor, procesan trades ya fieles). **Dependencias ya instaladas:** `scipy 1.17.1`,
`numpy 2.4.3`. Mejor ROI/riesgo del proyecto → **arrancar por acá.**

| Técnica | Fuente de referencia |
|---|---|
| Monte Carlo — trades manipulation (shuffle orden, skip trades, resample con reemplazo) | DaruFinance `bootstrap.py`, kiploks |
| Monte Carlo — equity resampling / stationary bootstrap (Politis-Romano) | DaruFinance `bootstrap.py` |
| What-if trade-level (ex-outlier, top-3 exclusion, +1 candle delay, high-fee, missed signals) | kiploks `whatIfScenarios` |
| DSR (Deflated Sharpe Ratio) | DaruFinance `dsr.py` (Bailey & López de Prado 2014) |
| PBO / CSCV (Prob. of Backtest Overfitting) | DaruFinance `pbo.py` |
| PSR (Probabilistic Sharpe Ratio), MinTRL | DaruFinance |

### Familia B — exige replays Nautilus frescos (ÚNICO riesgo real: costo)
No se puede usar Cribado (PnL prohibido). Cada fold / trial / escenario = un Replay Nautilus
tick-by-tick fiel. **El costo explota:** WFO 6 folds × 30 trials Optuna = 180 replays fieles por
estrategia. **[IMPLEMENTADO]** Optuna ya está instalado en `.venv-nautilus` y la Familia B (WFO +
optimizer TPE) está mergeada a master.

| Técnica | Fuente |
|---|---|
| Walk-Forward Optimization (rolling/anchored, purge+embargo) | DanRedelien `PurgedFoldGenerator`, `WFVReport` |
| Optimization profile / sensibilidad de params (heatmap estabilidad) | DanRedelien Optuna, vectorbt UX |
| System / parameter permutation (randomizar params, re-correr) | DanRedelien `ScenarioSpec` |
| Stress reruns (fee shock, slippage 5×, entry drift, vol spike) | DanRedelien scenario_runner |

### Acoplamiento importante (corrección al research original)
**DSR/PBO necesitan el N de trials** (deflactan el Sharpe por cuántas configuraciones se
probaron). Por lo tanto la estadística de overfitting está **ACOPLADA al optimizador**: no hay
DSR honesto de una estrategia de param fijo sin declarar cuántas variantes se tantearon. →
Familia A da valor sola con MC/bootstrap/what-if, pero **DSR/PBO completos cierran recién cuando
existe la Familia B** — que ya está implementada y mergeada, así que el N de trials del optimizador
alimenta el DSR/PBO honesto.

---

## 4. Mapeo completo SQX → Paso 6 (para responder "¿está cubierto X?")

| Técnica SQX | Cubierta | Familia | Costo/riesgo |
|---|---|---|---|
| Monte Carlo — trades manipulation | ✅ | A | Barato, seguro |
| Monte Carlo — retest / equity resampling | ✅ | A | Barato, seguro |
| What-if | ✅ | A | Barato, seguro |
| Walk-Forward Optimization / Matrix (purged) | ✅ | B | Caro, delicado |
| Optimization profile / sensibilidad params | ✅ | B | Caro |
| DSR / PBO / PSR | ✅ | A + N de B | Barato pero acoplado |
| System / parameter permutation | ✅ | B | Caro |
| **Monte Carlo Permutation Test sobre la DATA** | ⚠️ **con asterisco** | B especial | Ver § 5 |

---

## 5. El asterisco: Monte Carlo Permutation Test (MCPT) sobre la data

"System permutation" tiene DOS significados y solo uno es barato:

1. **Permutar los TRADES ya generados** → Monte Carlo trades manipulation, Familia A, trivial. ✅
2. **MCPT clásico (Masters/Aronson):** permutar la **serie de precios subyacente**, re-correr la
   estrategia sobre cada permutación, obtener un **p-value** "¿edge o suerte?". Esto NO es
   post-proceso: exige **sintetizar un stream de aggTrades falso** y meterlo por Nautilus.
   Choca de frente con la regla inviolable: **¿un aggTrades permutado sigue siendo fiel?**
   Permutar returns bar-a-bar y reconstruir ticks **rompe la microestructura** (delta, absorción,
   imbalance — exactamente lo que leen los indicadores 3.1).

**Decisión de diseño pendiente (resolver en el design de Familia B, NO ahora):** probablemente
permutación a nivel de trades/señales (defendible) en vez de a nivel de tick (dudoso). NO es un
checkbox más — es una decisión explícita con tensión de fidelidad.

---

## 6. Estructura backend propuesta

```
backend_nautilus/analysis/            ← módulo NUEVO, NO toca el motor
├── __init__.py
├── contracts.py       # dataclasses → JSON. Real (verificado): analysis/contracts.py
│                      #   define RobustnessReport (Familia A) + MonteCarloBlock
│                      #   (NO "MonteCarloResult") + BootstrapBlock + OverfitStats +
│                      #   WhatIfBlock. FoldResult vive en wfo/contracts.py y
│                      #   ScenarioResult en scenarios/contracts.py (módulos separados).
├── stats/             # FAMILIA A — post-procesadores puros (scipy/numpy)
│   ├── __init__.py
│   ├── dsr.py         # Deflated Sharpe Ratio
│   ├── pbo.py         # PBO / CSCV combinatorial
│   ├── bootstrap.py   # stationary bootstrap (Politis-Romano), CIs
│   ├── montecarlo.py  # trades shuffle / skip / resample → distribución de métricas
│   └── whatif.py      # escenarios trade-level sin re-backtest
├── wfo/               # FAMILIA B — orquesta replays frescos
│   ├── __init__.py
│   ├── purged_folds.py   # PurgedFoldGenerator: purge + embargo (López de Prado)
│   ├── optimizer.py      # Optuna TPE; search space DESDE el YAML (thresholds/exit/min_required)
│   └── report.py         # WFVReport → veredicto PASS/WARNING/FAIL
├── scenarios/         # FAMILIA B — stress reruns (fee/slip/vol/entry-drift multipliers)
│   ├── __init__.py
│   └── runner.py         # rerun Nautilus con multipliers desde baseline artifact
└── runner.py          # orquestador: consume out_dir de run_backtest_nautilus,
                       #   emite report.json (contrato § 8)

scripts/run_wfo_nautilus.py           # CLI para finalistas del Generator
backend_nautilus/tests/test_analysis_*.py   # tests (§ 9)
```

**Params tunables por el optimizador (Familia B):** thresholds de condiciones YAML (`value`,
`min`, `max`), `min_required` de optional conditions, `exit_config` (SL/TP %, trailing).
**NUNCA indicadores del registry** — son fijos por diseño causal; optimizarlos rompería la tesis
anti-overfitting del LLM Generator.

**Métricas objetivo (fitness):** Sharpe trade-level (default, pocos trades), Calmar/Recovery
(swing), Profit Factor + min_trades gate (filtro duro). Gates: DSR > 0.6, PBO < 0.5, WFE ≥ 1.06.

---

## 7. Estructura frontend propuesta

Stack: React 18 + Vite + TailwindCSS (tema dark) + Zustand. Tests: Vitest colocados
(`*.test.jsx`). Formato numérico europeo (punto miles, coma decimal). Colores por timeframe
obligatorios (`docs/FRONTEND_STYLE_GUIDE.md`).

```
frontend/src/components/robustness/     ← carpeta NUEVA
├── RobustnessPanel.jsx        # contenedor: lanzar análisis + tabs de resultados
├── VerdictBadge.jsx           # ROBUST / CAUTION / REJECT
├── WfoFoldsTable.jsx          # tabla de folds IS/OOS + decay + DSR por fold
├── MonteCarloFanChart.jsx     # fan chart de equity (reusar patrón EquityCurveChart.jsx)
├── SensitivityHeatmap.jsx     # heatmap 1D/2D de estabilidad de params
├── ScenarioStressTable.jsx    # tabla escenarios fee/slip/vol → pass/fail
└── OverfitStatsCard.jsx       # DSR / PBO / PSR con interpretación
frontend/src/pages/RobustnessPage.jsx   # (o tab dentro de GeneratorPage/NautilusPage)
```

**Reutilizar:** `frontend/src/components/generator/EquityCurveChart.jsx` como base del fan chart;
patrón de `CachePanel.jsx` (+ su `.test.jsx`) para inputs de configuración y tests.

**Endpoints backend** (implementados en `backend_nautilus/api/robustness_routes.py`, registrados
en `backend/main.py`): `POST /api/robustness/run` (lanza el análisis), `GET
/api/robustness/status/{job_id}` (poll de progreso) y `GET /api/robustness/result/{job_id}` (lee
`robustness.json`). Sigue el patrón de subprocess worker de `backend_nautilus/api/backtest_routes.py`.

---

### Historial: carga, error y lista vacía (implementado)

Las tres pestañas comparten `useRobustnessJob.ts` y `JobLifecyclePanel.tsx`.
Antes de la primera respuesta muestran `Cargando historial…`. Un error HTTP o
de red muestra `No se pudo cargar el historial:` con su causa; no se interpreta
como ausencia de ejecuciones. Si ya había filas, se conservan con la indicación
`Mostrando el último historial disponible.`. Una consulta exitosa limpia el error;
solo una lista vacía recibida correctamente muestra
`Todavía no hay ejecuciones registradas.`.

El historial sigue siendo informativo y best-effort: este error no modifica
el lanzamiento, seguimiento, cancelación ni resultado del análisis activo.

## 8. Contrato del report JSON (artifact-first, estilo kiploks)

> **Corrección (implementación real):** NO existe un único `report.json` unificado como el de
> abajo. `RobustnessReport` (`analysis/contracts.py`, `schema_version: "familia_a/9"` as of
> the maxDD/DSR honesty fixes, fix R2) es **solo Familia A** — contiene `bootstrap` + `montecarlo` + `overfit_stats`
> + `whatif`, sin bloques `wfo` ni `scenarios`. El WFO y los escenarios de estrés emiten **reports
> separados** (contratos en `wfo/contracts.py` y `scenarios/contracts.py`). El JSON de abajo es el
> diseño aspiracional original, no el artefacto emitido hoy.
>
> **Haircut-aware returns (fill-fidelity R4, `familia_a/7`):** Familia A (bootstrap CIs, Monte
> Carlo ruin probability, DSR/PBO) now computes per-trade returns net of the WU1 execution-haircut
> cost — `RunIdentity.returns_basis: "pnl_net_minus_haircut"` — instead of raw `pnl_net`. Backward
> compatible: older/legacy artifacts (and Cribado/compat trade rows, which never populate the
> haircut cost) carry `Trade.haircut_cost_usdt = 0.0`, so their returns basis is byte-identical to
> the pre-R4 raw math. See `docs/NAUTILUS_BACKTESTER_USAGE.md` "Haircut-adjusted ranking metrics"
> for the full picture (this is the SAME haircut that now also drives the LLM Generator's fitness
> ranking).

```json
{
  "run_id": "...",
  "strategy_yaml_hash": "...",
  "baseline_backtest_id": "...",
  "input_hash": "...", "config_hash": "...",
  "date_from": "...", "date_to": "...",
  "wfo": {
    "anchored": false,
    "folds": [{ "is_metrics": {}, "oos_metrics": {}, "decay_pct": -0.0, "dsr": 0.0, "params": {} }],
    "verdict": "PASS|WARNING|FAIL",
    "candidate_params": {}
  },
  "robustness": { "scenarios": [{ "name": "fee_shock", "passed": true, "metrics": {} }],
                  "passed": 4, "failed": 1 },
  "montecarlo": { "n": 1000, "pnl_ci": [.., ..], "dd_ci": [.., ..], "ruin_prob": 0.0 },
  "overfit_stats": { "dsr": 0.72, "pbo": 0.31, "psr": 0.85, "n_trials": 30 },
  "sensitivity": { "params": [{ "name": "sl_pct", "stability": 0.82 }] },
  "promotion_gate": "ROBUST|CAUTION|REJECT"
}
```

**Umbrales de veredicto de referencia (ajustar en design):**
- WFVReport (DanRedelien): PASS = ≥3 folds OOS rentables, ≥2 consecutivos, decay mediano > -40%,
  avg DSR > 0.6. WARNING = umbrales más laxos (-60% decay). FAIL = resto.
- WFE (kiploks): ROBUST ≥ 1.15, ACCEPTABLE 1.06–1.15, WEAK 1.00–1.06, FAIL < 1.00.

**Nota operativa (Familia A, `scripts/run_robustness.py` / API):** los dirs `results/nautilus_*/`
generados antes del 2026-07-01 no traen `metrics.json["capital"]` poblado (solo
`initial_capital`) — requieren el override `--capital` (CLI) / `capital` (API body). Los runs
generados con el motor actual sí lo llevan automáticamente.

---

## 9. Plan de implementación por fases (con criterios medibles)

### Fase 6A — Spike Familia A ✅ IMPLEMENTADO (mergeado a master)
Riesgo fidelidad cero, deps ya instaladas, sobre artefactos que ya existen hoy.
1. `contracts.py` (dataclasses del report).
2. `stats/montecarlo.py` + `stats/bootstrap.py` + `stats/whatif.py` sobre `trades.json`/`equity.json`.
3. `stats/dsr.py` + `stats/pbo.py` (portar de DaruFinance; `n_trials` parametrizable).
4. `runner.py` que consuma un `out_dir` existente y emita `report.json` (parcial: sin WFO).
5. UI mínima: `RobustnessPanel` + `MonteCarloFanChart` + `OverfitStatsCard` + `VerdictBadge`.
   **(Estos 4 componentes SÍ existen — es toda la UI de robustez que hay hoy.)**
6. Tests: `test_analysis_stats.py` (determinismo MC con seed fijo, CIs bootstrap, DSR/PBO contra
   valores conocidos).

**Criterio de aceptación 6A:** dado cualquier `results/nautilus_*/` existente, `runner.py` emite
un `report.json` válido con bloques `montecarlo` + `overfit_stats` + `whatif`, y la UI lo renderiza
con veredicto preliminar. Tests verdes. Cero replays nuevos.

### Fase 6B — WFO + Optuna ✅ BACKEND IMPLEMENTADO (mergeado a master; Optuna instalado en `.venv-nautilus`) · ✅ UI MERGEADA (`WfoFoldsTable.tsx` + `SensitivityHeatmap.tsx`)
1. `pip install optuna` en `.venv-nautilus`; documentar en requirements.
2. `wfo/purged_folds.py` (purge + embargo), `wfo/optimizer.py` (Optuna TPE, search space desde
   YAML), `wfo/report.py` (WFVReport).
3. `scripts/run_wfo_nautilus.py` que orqueste replays frescos por fold/trial.
4. Resolver el asterisco del MCPT (§ 5) como decisión de design explícita.
5. UI: `WfoFoldsTable` + `SensitivityHeatmap`. **✅ IMPLEMENTADO Y MERGEADO** (`WfoFoldsTable.tsx`, `SensitivityHeatmap.tsx`).
6. Tests de determinismo de folds (mismo split → mismos boundaries) + fidelidad (WFO usa
   `nautilus_trade_fill`, nunca Cribado para PnL).

**Criterio de aceptación 6B:** `run_wfo_nautilus.py --strategy X` produce un report con
bloque `wfo` completo (folds + veredicto + candidate_params) usando replays fieles. **Backend OK;
la UI también (`WfoFoldsTable.tsx` + `SensitivityHeatmap.tsx` mergeados).**
Presupuesto de cómputo documentado (folds × trials × tiempo/replay).

### Fase 6C — Scenarios / stress + integración ladder (✅ UI mergeada · ✅ gate CABLEADO)
1. `scenarios/runner.py` (rerun con multipliers fee/slip/vol/entry-drift). ✅ backend.
2. Integrar `promotion_gate` en el ladder entre Step 1 y paper. **✅ HECHO** — `_check_robustness_receipt` en `scripts/run_live_nautilus.py`: hard-gate fail-closed que rehúsa arrancar paper/testnet-exec (NO mainnet) sin receipt de robustez válido (content-bound al sha del YAML, con expiry). Política: ROBUST pasa; REJECT/INCONCLUSIVE bloquean; CAUTION bloquea salvo `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`; escape hatch `--allow-robustness-unvalidated`. Wiring en `generator_routes.py` DIFERIDO (zona LLM Generator). Ver `docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md`.
3. UI: `ScenarioStressTable`. **✅ IMPLEMENTADO Y MERGEADO** (`ScenarioStressTable.tsx`).

---

## 10. Qué NO hacer

- ❌ vectorbt / Jesse / backtesting.py como motor de validación final (rompe fidelity aggTrades).
- ❌ Cribado cache para WFO/robustez/PnL (aproximado, solo señales).
- ❌ kiploks what-if como sustituto de rerun Nautilus en gates de promoción reales.
- ❌ Parsing de texto (anti-patrón markko17). Siempre JSON estructurado desde `metrics.json`.
- ❌ Optimizar indicadores del registry (rompe tesis causal).
- ❌ Permutar aggTrades a nivel tick sin resolver antes la tensión de fidelidad (§ 5).

---

## 11. Repos de referencia (para portar código concreto)

- **DanRedelien/backtesting-engine** — mismo motor Nautilus. `PurgedFoldGenerator`, `WFVReport`,
  Optuna TPE, scenario_runner. Tier 1 para Familia B.
- **DaruFinance/quant-research-framework** — `dsr.py`, `pbo.py`, `bootstrap.py` (post-procesadores
  puros, port directo). Tier 1 para Familia A.
- **kiploks/engine** (TypeScript) — schema `TestResultData` JSON + hashes (inputHash/configHash),
  WFE v2, what-if trade-level. Referencia del contrato artifact-first.
- vectorbt / freqtrade / quantstrat — UX de heatmaps, patrón Optuna+joblib, semántica WFO. Solo
  patrones, no motor.

---

## 12. Referencias del repo (leer antes de tocar)

- `CLAUDE.md` § Fidelity, § Terminología canónica de backtesting.
- `docs/NAUTILUS_BACKTESTER_USAGE.md` — operar el backtester (CLI, modos, output).
- `docs/NAUTILUS_STATUS.md` — estado de la migración.
- `docs/STRATEGY_PROMOTION_WORKFLOW.md` — ladder de promoción (dónde encaja Paso 6).
- `scripts/run_backtest_nautilus.py` — `_persist` (~L563), argparse (~L99–242), `out_dir` (~L540).
- `manual/MANUAL_YAML.md` — params tunables de las estrategias YAML v2.0.
- `frontend/src/components/generator/EquityCurveChart.jsx`, `CachePanel.jsx` — patrones UI a reusar.

---

## 13. Decisión abierta (bloquea el arranque)

El usuario debe elegir el **punto de partida**:
- **Spike Familia A** (recomendado) — valor rápido, riesgo cero, sobre artefactos existentes.
- **SDD formal completo A+B** — mapa entero antes de tocar código.
- **Spike WFO 3 folds** — directo a Familia B, enfrenta el costo de replays de una.

Recomendación registrada: 6A primero, luego SDD formal para 6B.
