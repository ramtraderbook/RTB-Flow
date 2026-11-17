# RTB-FLOW — PLAN MAESTRO DE MEJORA DEL GENERADOR DE ESTRATEGIAS CON LLM

**Archivo canónico consolidado:** `RTB_FLOW_LLM_GENERATOR_PLAN_MAESTRO_CONSOLIDADO_V3.md`  
**Tipo:** Especificación técnica de implementación para harness / Codex / agentes de desarrollo  
**Versión:** 1.1 / revisión catálogo v3 (156 referencias) — especificación para ejecución por unidades verificables, **no implementación**  
**Fecha de elaboración:** 2026-11-16; revisión de fuentes catálogo v3 incorporada. Zona America/Guayaquil.  
**Repositorio:** [`ramtraderbook/RTB-Flow-v1.0`](https://github.com/ramtraderbook/RTB-Flow-v1.0) (privado)  
**Baseline consultado:** rama `master`, referencia observada `b30275d58f49541dcc5772d58a13de67220e2e19`. **El agente debe confirmar su propio HEAD antes de implementar.**  
**Autorización del propietario en esta conversación:** preparar este documento; **no autoriza editar el repositorio, ejecutar jobs productivos, instalar paquetes, migrar la base de datos ni invalidar el caché**. La entrega al harness habilita planificación, no salta las aprobaciones explícitas de su proceso.

---

## 0. Orden ejecutiva para el harness — LEER PRIMERO

> **MANDATO PRINCIPAL:** Mejorar **únicamente el Generador LLM** de RTB-Flow para producir más y mejores *hipótesis de trading explicables*, convertirlas en estrategias YAML válidas, evaluarlas con el Cribado existente, y presentar al usuario candidatos de calidad cuya aprobación económica dependa de **Replay Nautilus fresco con filtros del operador**. **No integrar Monte Carlo, walk-forward, OOS, sensibilidad, escenarios, paper, testnet ni ejecución real dentro del generador.** Estas responsabilidades están cubiertas o gobernadas por los módulos de Robustez y Campaigns, y permanecen separados.

> **GATE DE CACHÉ ABSOLUTO:** El caché de Cribado Nautilus ya construido representa **aproximadamente 4–5 días de trabajo del propietario**. **No cambiar su `code_hash`, su `CACHE_SCHEMA_VERSION`, su `BacktestConfig`, el conjunto/planner de actores, las entradas del cache, ni el formato del cache**, salvo autorización explícita posterior y específica del propietario, luego de informar los archivos exactos afectados, `code_hash` antes/después (si puede verificarse en entorno aislado), días cubiertos, peso almacenado, tiempo estimado de reconstrucción y plan de recuperación. **No reconstruir, limpiar, borrar, renombrar ni escribir sobre `data/indicator_cache` o la cache Nautilus por iniciativa propia.** Si una tarea propuesta necesita cualquiera de estas acciones, **DETENER ESE WORKSTREAM y reportar el bloqueo**. Continuar solo con tareas independientes y seguras, si están autorizadas.

> **GATE DE ALCANCE:** Se autoriza diseñar cambios bajo `backend/generator/`, `backend/llm/` **solo cuando el cambio sea exclusivo del generador y se pruebe que no afecta al AI Analysis Engine**, `frontend/src/components/generator/`, `frontend/src/hooks/useGenerator.ts`, adaptadores API específicos del Generator y CLI de Generator, además de documentación/tests asociados. **No modificar código de Nautilus, Robustez, Campaigns, motor de señales, indicadores, motor AI, supervisor, data recorder ni sistemas de ejecución**, aunque se detecten mejoras potenciales. Documentarlas en una lista de trabajo futuro. No reconfigurar el proceso vivo ni desplegar por defecto.

> **GATE DE FIDELIDAD:** No sustituir el backtester actual. El recorrido conserva `Cribado Nautilus → Replay Nautilus fresco (nautilus_trade_fill)`; `SCREENING` nunca es `VALIDATED`, y `VALIDATED` de fidelidad por sí solo tampoco equivale a satisfacer filtros de rendimiento. Los filtros del operador son la única fuente autorizada para la aceptación económica dentro del Generador. No usar PnL/WR/PF aproximados de Cribado como ranking, aprendizaje de edge validado o autorización de Campaigns.

### 0.1 Qué debe hacer el primer agente que abra este archivo

1. Leer el `CLAUDE.md` vigente y el estado de Git (`HEAD`, rama, worktree, cambios no commiteados). Si el `HEAD` cambió, regenerar mapa de diferencias: **la documentación puede contener líneas históricas obsoletas**.
2. Leer de forma preferente los **archivos de código actuales** listados en §3; no ejecutar comandos propuestos en textos históricos sin verificar su existencia.
3. Tomar una **fotografía de solo lectura** de `code_hash` de Cribado y cobertura de caché (si el entorno y la ejecución son seguros) y fijarla en el reporte de baseline. Si no hay intérprete disponible, registrar `UNKNOWN`, no inventar un valor.
4. Construir un *impact matrix* `archivo a editar → dueños y consumidores → tests → cache hash risk` para cada unidad antes de cualquier cambio.
5. Ejecutar pruebas exclusivamente en entorno aislado, sin usar datos/cache productivos salvo autorización explícita y, en lo posible, con fixtures sintéticas. Respetar instrucciones locales de proyecto, incluyendo tests, convenciones y restricciones de build.
6. Implementar en unidades pequeñas, cada una con pruebas RED/GREEN, revisión independiente, comparativa de comportamiento y rollback posible.
7. No saltar decisiones del propietario. Cuando una alternativa requiera cambios de autoridad, caché o componentes externos, dejarla como **`NECESITA AUTORIZACIÓN`**, no implementarla tácitamente.

### 0.2 Definición precisa de éxito

La nueva versión del generador debe: (a) generar YAML con menos errores; (b) explorar hipótesis causales no redundantes; (c) explicar y registrar por qué las propone; (d) aprovechar feedback sin premiar métricas aproximadas; (e) permitir evaluar calidad de distintos LLMs y prompts; (f) entregar YAML idéntico/verificable a los contratos actuales para Replay y posteriormente Campaigns; y (g) **no cambiar resultados, identidades ni disponibilidad del caché existente**.

**No es criterio de éxito:** aumentar artificialmente el número de `PASS`, crear otro simulador, optimizar contra OOS reservado, ejecutar operaciones, o declarar rentabilidad sin evidencia.

---

## 1. Decisiones de arquitectura cerradas

| Decisión | Estado | Alcance/razón |
|---|---|---|
| Generador y Campaigns independientes | **OBLIGATORIA** | Generador descubre, construye y filtra; el propietario selecciona; Campaigns gobierna pruebas avanzadas |
| YAML RTB-Flow como artefacto central | **OBLIGATORIA** | No introducir otro lenguaje de estrategia ni Python dinámico como formato productivo |
| Nautilus como backtester canónico | **OBLIGATORIA** | No reactivar `backend/backtest/` Legacy |
| Cribado existente y caché existente | **PROTECCIÓN ABSOLUTA** | No cambiar hashes/esquema/actores/semántica ni regenerar datos sin autorización específica |
| Replay fresco para confirmación económica | **OBLIGATORIA** | Conservar trazabilidad de ventana, economics, YAML y filtros |
| Criterios IS de selección por el usuario | **OBLIGATORIA** | El generador presenta candidatos; no toma decisiones del Campaign pipeline |
| Memoria controlada por evidencia | **NUEVA** | Separar sugerencias exploratorias de hipótesis con respaldo financiero |
| Nuevas dependencias LLM | **OPCIONALES** | Primero adaptadores y pruebas aisladas; no asumir que instalar una librería mejora rendimiento |
| Cambios en otros módulos | **FUERA DE ALCANCE** | Se permite auditarlos de solo lectura para verificar compatibilidad y crear backlog independiente |
| Auto-deploy, live, mainnet o trabajos productivos | **PROHIBIDOS EN ESTE PLAN** | No son necesarios para mejorar la lógica del generador |

### 1.1 Recorrido funcional que se debe preservar

```text
USUARIO: brief natural + selección de módulos/arquetipos + ventana IS + filtros/economics
                 |
                 v
FRONTEND /generator o CLI Generator
                 |
                 v
GeneratorEngine → StrategyIterator
                 |
     [mejoras exclusivas del Generator: planificador, contrato tipado,
      memoria segura, critic, métricas de exploración, evaluaciones LLM]
                 |
                 v
Estrategia RTB-Flow YAML canónica + identidad/hashes
                 |
                 v
Validadores actuales → Nautilus Cribado (cache EXISTENTE, SCREENING)
                 |
                 v
Candidatas elegibles → Replay Nautilus fresco con filtros de usuario
                 |
                 v
PRESENTACIÓN AL PROPIETARIO → revisión/selección humana
                 |
                 v
EXPORTACIÓN IDENTIFICADA DE YAML PARA CAMPAIGNS (NO EJECUTAR CAMPAIGNS AQUÍ)
                 |
                 v
MÓDULO CAMPAIGNS, SEPARADO: sus propios gates de Monte Carlo/sensibilidad/WFO/OOS/estrés
                 |
                 v
Paper / Testnet / Real: gobernanza externa, fuera de esta especificación
```

Los cambios son **aditivos** y, preferentemente, activados mediante `feature flags` en Generator (inicialmente apagados). Si el Generador conserva un flujo *milestone* distinto del LLM clásico, no mezclar sus identidades ni autorizaciones; aplicar solo los cambios que sus contratos admitan después de pruebas separadas.

---

## 2. Verificación transversal del sistema: qué existe y no se debe duplicar

Esta sección se basa en archivos consultados en el repositorio privado, sin ejecutar el sistema del propietario. Un `✅` significa **implementación/documentación localizada**, NO salud de procesos, rentabilidad, cobertura histórica ni una prueba de integración productiva.

| Subsistema | Evidencia localizada | Responsabilidad actual | Compatibilidad exigida |
|---|---|---|---|
| Frontend Generator | `frontend/src/pages/GeneratorPage.tsx`, `ConfigPanel.tsx`, `LLMResultsPanel.tsx`, `useGenerator.ts` | Brief/configuración, estado/historial, candidatos y detalles | Mantener API/estados y navegación, preservar AUTO y LLM |
| Orquestador LLM | `backend/generator/engine.py`, `worker.py`, `llm_designer/iterator.py` | Worker subprocess, loop, budget, pausa/stop, feedback | No romper recuperación ni semántica de los runs existentes |
| Catalogación | `backend/llm/semantic_catalog.yaml`, `IndicatorRegistry`, `archetypes.py` | Disponibilidad de indicadores, familias/horizon/roles, selección de arquetipos | No alterar nombres/producción de indicadores ni actors |
| Validador de estrategias | `backend/signals/strategy_validator.py`, `semantic_validator.py`; `backend_nautilus/signals/strategy_validator.py` | Valida YAML, operadores, reglas R01–R08/RA01 y operabilidad | Reutilizar interfaces; **NO editar** core para esta mejora |
| Cribado Nautilus | `backend_nautilus/generator/nautilus_batch_worker.py` y cache `backend_nautilus/backtest/cache.py` | Evaluación rápida desde snapshots | Solo consumo; no tocar código/hash/artefactos |
| Replay Nautilus | `scripts/run_backtest_nautilus.py`, `backend_nautilus/api/backtest_routes.py` | Fills nativos y métricas para validación de finalistas | Reutilizar API/gates de fidelidad sin modificarlos |
| Fitness/approval en Generator | `backend/generator/fitness.py`, `replay_approval.py`, rutas Generator | Filtros del usuario; promoción condicionada a Replay | No confundir el `PASS` de screening con aprobación financiera |
| Memoria del generador | `backend/generator/memory/writer.py`, `reader.py`, `analyzer.py` | Ganadoras y near misses, prompts condicionados | Diferenciar evidencia SCREENING/VALIDATED sin recalcular PnL |
| Auditoría lookahead | `scripts/audit_strategy_lookahead.py`, `docs/LOOKAHEAD_AUDIT.md` | Auditoría aislada por cortes temporales | Reutilizar como **auditoría externa opt-in**, no replicar dentro del loop |
| Experimentos y riesgo de búsqueda | `backend/generator/search_risk.py`, `storage.py`, `docs/LLM_GENERATOR.md` | Registro/compare runs, deduplicación, evidencia parcial | Extender datos de Generator sin recrear un registry paralelo |
| Módulo Robustez (separado) | `backend_nautilus/analysis/`, `backend_nautilus/api/robustness_routes.py`, `scripts/run_robustness.py` | Bootstrap/Monte Carlo/DSR/PBO/What-if/WFO/estrés | **Solo lectura para compatibilidad**, no modificar ni invocar automáticamente |
| Módulo Campaigns (separado) | `backend_nautilus/campaign/`, `scripts/run_campaign.py`, `/campaigns` | Biblioteca YAML, bindings, driver, autorizaciones y pruebas de promoción | No añadir tests Campaign a Generator ni avanzar campañas |
| AI Analysis Engine | `backend/ai_analysis/` | Análisis complementario, no ejecución | Mantener proveedor/comportamiento aislado |

### 2.1 Contrato de YAML que se preserva

La salida ejecutable del Generador sigue siendo el **YAML del sistema de convergencia** (`required_conditions`, `optional_conditions`, `exit_config`, sizing controlado por el operador, dirección LONG/SHORT y campos de identidad). **No cambiar el parser de Nautilus ni el motor de señales**. El nuevo LLM podrá generar un objeto estructurado intermedio, pero **una función determinística produce exactamente el esquema que ya cargan los validadores existentes**.

No inventar operadores: contrastar la intersección real de `backend/signals/strategy_validator.py`, `backend_nautilus/signals/strategy_validator.py`, `strategy_loader.py` y el catálogo del run. El validador Nautilus consultado admite `>`, `<`, `>=`, `<=`, `==`, `!=`. Se encontró **documentación de prompt antigua que menciona `between` y muestra módulos `depth`**; eso NO autoriza a usarlos si el modo efectivo/validador de Cribado los rechaza. Tomar el **runtime** como autoridad de nombres y operaciones; actualizar ejemplos del Generador solo después de demostrar su forma real, sin tocar los validadores de motor.

Ejemplo conceptual; NO copiar como YAML validado sin consultar un indicador real del catálogo:

```yaml
name: hypothesis_001_long
version: '2.0'
description: 'Hipótesis causal resumida, no promesa de rentabilidad'
direction: LONG
enabled: false
primary_timeframe: '5m'
required_conditions:
  - module: general
    indicator: price_above_vwap_session
    operator: '=='
    value: true
    description: 'Precio por encima de VWAP'
optional_conditions:
  min_required: 0
  conditions: []
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
  tp1_rr: 2.0
  max_hold_seconds: 3600
# El backend aplica position_size desde el run; los detalles de schema y gates
# se verifican contra validador vigente; ESTE EJEMPLO NO es un artefacto productivo.
```

### 2.2 Distinción de identificadores: NO confundir

- `raw_yaml_sha256 = sha256(bytes UTF-8 exactos)` → identidad de artefacto inmutable, usada por el intake de Campaigns.
- `canonical_yaml_sha256` → identidad semántico-canónica de equivalencia de configuración; puede diferir del hash raw.
- `run_id`, `strategy_id`, `candidate_id`, `attempt_id`, recibos, ventana IS, economics → se preservan y se vinculan por la ruta existente.
- Ningún cambio de prompt, metadato o descripción del LLM puede alterar silenciosamente el YAML ya aprobado o el hash en manos de otro módulo.

`backend/generator/storage.py::get_validated_candidate_export()` ya contempla una **exportación de candidato validado con verificación de raw/canonical hashes y recibos** para el camino milestone; no sustituirla con una serialización ad hoc. Para el flujo LLM clásico, comprobar primero si existe un contrato equivalente antes de proponer ampliar **solo la capa Generator**. No ejecutar `import-yaml` ni `create` de Campaigns automáticamente.

### 2.3 Riesgos concretos ya identificados (tratar como hipótesis a reproducir)

1. En `backend_nautilus/generator/nautilus_batch_worker.py::_apply_screening_authority()` la puntuación de screening se fuerza a `0.0` (correctamente), mientras que `StrategyIterator.run()` emplea `fitness_score` para `best_fitness`/`patience`/temperatura. **El agente debe escribir un test que demuestre el efecto real antes de modificar `iterator.py`.** Nunca corregirlo volviendo a usar PnL aproximado como objetivo.
2. `MemoryWriter` puede guardar winners del `SCREENING` y `MemoryReader` los ordena por PF. Aunque el prompt advierte su autoridad limitada, **su selección económica puede sesgar la generación**. Separar pistas exploratorias de experiencias `VALIDATED` sin reescribir retrospectivamente evidencia histórica.
3. `search_risk.py` reporta `wfo_oos`, `dsr`, `pbo` como `missing` cuando no hay binding. Eso es correcto si no existe evidencia directa. **No fabricar un status ni ejecutar Robustez/Campaigns desde Generator**; el nuevo historial puede mostrar links existentes de solo lectura.
4. La web actual declara `provider=openai`, modelo por defecto en el momento de la auditoría, pero el CLI `auto-run` tiene un default de provider distinto. La compatibilidad de proveedores debe ser explicitada y testeada, sin cambiar globalmente el AI Analysis Engine.
5. La documentación histórica del Generador aún habla de `submit` CLI como operativo; el código lo rechaza de manera deliberada por retiro de Legacy. No reactivar `submit` contra Legacy.
6. `CAMPAIGN_EXECUTION.md` y el propio driver restringen el alcance post-mint a su ladder de evaluación y no prueban por sí solos productividad end-to-end. **No prometer integración automática** por el simple hecho de que existe una función de importación de YAML.

---

## 3. Índice de código obligatorio para el harness

> Estos paths se localizaron en GitHub a la fecha del documento; si un archivo se movió, no inventar reemplazo. Buscar clase/función equivalente y registrar el cambio.

### 3.1 Archivos a inspeccionar antes de editar (Generator)

| Path | Qué buscar | Puede requerir cambios bajo este plan |
|---|---|---|
| `backend/generator/llm_designer/iterator.py` | `StrategyIterator.run`, `_run_iteration`, `_fitness_row_to_iteration_result`, memoria, retry, stops | Sí, con tests de regresión |
| `backend/generator/llm_designer/prompt_builder.py` | `build_request`, arquetipos, brief, feedback, memoria | Sí |
| `backend/generator/llm_designer/response_parser.py` | JSON v2, YAML fallback, audit blob | Sí, opt-in sin romper formato anterior |
| `backend/generator/llm_designer/models.py` | `DesignerConfig`, `IterationResult`, `LoopSummary` | Sí, campos aditivos versionados |
| `backend/generator/llm_designer/archetypes.py` | 4 arquetipos, `RA01`, filtrado catálogo | Evitar cambios de reglas; adaptadores no invasivos |
| `backend/generator/llm_designer/context_manager.py` | budget/trimming feedback | Sí, si tests lo justifican |
| `backend/generator/llm_designer/templates/*.txt` | instrucciones efectivas y ejemplos | Sí, con matriz de compatibilidad YAML |
| `backend/generator/memory/{writer,reader,analyzer}.py` | `result_class`, ranking, selección de ejemplos | Sí |
| `backend/generator/fitness.py` | significado económico de fitness | Preferir **no cambiar**; solo leer |
| `backend/generator/storage.py` | SQLite, iteraciones, runs, deduplicación, exportación | Sí, migraciones estrictamente aditivas y seguras |
| `backend/generator/engine.py` | `GeneratorEngine.run_llm` y callbacks | Sí, adaptadores mínimos |
| `backend/generator/worker.py` | subprocess + leases/DB watcher | Evitar cambios salvo necesidad demostrada |
| `backend/generator/strategy_intent.py` | intención sellada/procedencia | Solo lectura; reaprovechar sin alterar el contrato |
| `backend/generator/request_assembler.py` | admisión request-aware | Solo lectura por defecto |
| `backend/api/generator_routes.py` | rutas REST/milestone/preflight | Nuevas rutas **solo de Generator**, si estrictamente necesarias |
| `frontend/src/hooks/useGenerator.ts` | DEFAULT_CONFIG, `buildLLMRunBody`, API/rehydration | Sí, backwards compatible |
| `frontend/src/components/generator/{ConfigPanel,LLMResultsPanel,LLMReasoningPanel,CandidateDetailPanel}.tsx` | UI, métricas, flujo | Sí, manteniendo AUTO y LLM |
| `frontend/src/components/generator/ReplayApprovalPanel.tsx` | aprobación con Replay | Solo lectura salvo mostrar datos sin alterar su autoridad |
| `scripts/llm_generator.py` | `start-run`, `auto-run`, `status`, `results`, `submit` retirado | Sí, CLI de Generator exclusivamente |
| `scripts/run_llm_auto.py` | ejemplo/autotest directo | Actualizar documentación/test, sin convertirlo en producción |

### 3.2 Solo inspección de compatibilidad — **NO EDITAR**

`backend_nautilus/generator/nautilus_batch_worker.py`; `backend_nautilus/backtest/*`; `backend_nautilus/indicators/*`; `backend_nautilus/registry/*`; `backend_nautilus/signals/*`; `backend_nautilus/api/backtest_routes.py`; `backend_nautilus/analysis/*`; `backend_nautilus/api/robustness_routes.py`; `backend_nautilus/campaign/*`; `backend/ai_analysis/*`; `backend/signals/strategy_loader.py`; `backend/signals/semantic_validator.py`; `backend/signals/strategy_validator.py`; `scripts/run_backtest_nautilus.py`; `scripts/run_robustness.py`; `scripts/run_campaign.py`; supervisores; recorders; datasets.

**Excepción a nivel propuesta:** Si durante el diseño se demuestra una incompatibilidad que *solo* puede resolverse editando alguna superficie protegida, describir con precisión **solución externa**, pruebas y pérdida probable de cache, y **esperar una autorización nueva**. No incluir ese cambio en los entregables de las ocho mejoras.

---

## 4. Matriz de compatibilidad y protecciones pre-implementación

| Frontera | Invariante | Prueba mínima |
|---|---|---|
| Generator → YAML | Mismos campos/semántica admitidos por ambos validadores | Fixture actual y nuevo pasan validación con bytes/canonical hash rastreable |
| Generator → Cribado | Misma API/worker y mismo dataset cacheado | Exact same YAML/economics/window → misma elegibilidad/entradas con nuevo generador OFF |
| Generator → Replay | `cache_mode=none`, `nautilus_trade_fill`, economics del run, fidelidad válida | Un test de ruta con runner inyectado exige estos argumentos |
| Generator → Campaigns | Solo exportación/handoff, sin import/crear/ejecutar automáticamente | Tests prueban **cero llamadas** a Campaigns y conservación de SHA-256 raw |
| Generator → Robustez | No se importa ni llama al motor de robustez | Inspección estructural + test mock que falla si se invoca |
| Generator → AI Analysis | Ningún cambio de modelos por defecto ni contratos compartidos sin test de no-regresión | Provider factory y consumidores actuales se mantienen |
| Generator → cache Cribado | `code_hash`, esquema, actor plan, datos y cobertura inalterados | Hash/coverage antes/después iguales; si UNKNOWN, no dar por validado |
| UI → API / CLI → API | Reglas de negocio comunes, no dos engines paralelos | Contract tests sobre mismo request y mismo outcome técnico |
| Runs históricos → almacenamiento | No perder datos ni reetiquetar autoridad de evidencia | Migración reversible/additiva, lectura de filas antiguas sin error |
| Prompt → control de operador | Brief no confiable, no puede forzar autorización/budget/exits | Pruebas de inyección/restricciones y límites |

---
## 5. Plan de trabajo: ocho mejoras **exclusivas del Generador LLM**

Las fases mantienen la numeración acordada. **Cada mejora es una unidad de trabajo, no licencia para reformar todo el sistema.** En cada una se especifican: estado previo, objetivo, implementación, integraciones, pruebas y criterio de aceptación. Los paths marcados `PROPUESTO` todavía **no existen** y deben crearse únicamente tras confirmar que no hay una clase equivalente en el código vigente.

### MEJORA 1 — P0: separar progreso exploratorio y evidencia financiera; sanear memoria

**Origen de la recomendación:** auditoría del código propio de RTB Flow. **Prioridad más alta, realizar primero.**

**Problema A: `fitness_score`/`patience`.** El worker de Cribado asigna `fitness_score=0.0`, pero el loop LLM consulta ese campo para mejor resultado y contador de paciencia. Un cambio de candidato exploratoriamente relevante puede no mover esa métrica. La solución **NO** es calcular un score de PnL/WR/PF en Cribado; es introducir métricas de progreso de naturaleza distinta, preservando las etiquetas/valores económicos legados para compatibilidad.

**Problema B: memoria de winners.** `MemoryWriter`, `MemoryReader` y `MemoryAnalyzer` contienen material SCREENING y pueden ordenarlo/extraer lecciones a partir de PF aproximado. Debe quedar claro qué es una pista de búsqueda y qué es una observación económicamente validada. No modificar artefactos originales ni promover filas antiguas por inferencia.

#### 5.1.1 Diseño propuesto

Crear **`ExplorationProgress`** (`backend/generator/llm_designer/exploration_progress.py`, PROPUESTO) sin importar Nautilus ni calcular métricas de mercado:

```python
@dataclass(frozen=True)
class ExplorationProgress:
    schema_version: int
    outcome: str
    valid_yaml: bool
    semantic_valid: bool
    screening_eligible: bool
    coverage_known: bool
    coverage_ppm: int | None
    entry_signal_count: int | None
    thesis_fingerprint: str | None
    novel_thesis: bool | None
    # Prohibido: pnl, PF, WR, equity, sharpe y otros proxies económicos.

    def progress_event(self) -> str:
        # «exploration_progress», «same_hypothesis», «rejected» o «unknown»
        # No inventar valores cuando falta evidencia.
        ...
```

**Contrato:** `progress_event` es **clasificación exploratoria, no orden de rentabilidad**. Una iteración puede constituir progreso si supera una etapa nueva de validez, produce señales con cobertura verificable o propone tesis genuinamente diferente. Una estrategia de cero señales o con evidencia inconsistente no equivale a progreso. Ningún avance en exploración cambia los gates financieros. Evitar un escalar arbitrario como nuevo `fitness` que vuelva a confundirse con rentabilidad.

`StrategyIterator.run` debe mantener al menos los dos contadores **separados**: `iterations_without_exploration_progress` (usado por paciencia/anti-stall, política explícita de usuario, valor `unknown` nunca mejora) y `validated_replay_count`/`replay_approval` (solo si hay recibo de Replay asociado). Mantener `best_fitness` heredado como campo de compatibilidad y rotularlo como **diagnóstico no decisorio**, no presentar `0.0` como prueba de calidad baja o alta. Si la UI actual muestra «Aprobadas» a partir de `passed_count` SCREENING, **renombrar la etiqueta visible** a «Candidatas de Cribado» sin cambiar la semántica de la API existente de manera silenciosa.

**Criterios `patience`:** aplicar política *fail-safe*: si una iteración tiene fallo técnico de provider/runner no la considerar «fracaso de investigación»; si hay un candidato distinto pero no evaluado, registrar la causa y no proclamar avance validado; ante ausencia de evidencia usar `unknown`. No producir loops infinitos: presupuesto, `max_iterations`, stop y límites por falla permanecen vigentes.

#### 5.1.2 Memoria por autoridad, sin inventar resultados

Separar tres *views lógicas* sobre resultados ya existentes, sin migrar primero los YAML de memoria:

| Tier | Datos permitidos | Efecto sobre siguiente prompt |
|---|---|---|
| `EXPLORATION` | Tesis, arquetipo, validez sintáctica/semántica, cobertura, señales, causas de fallo, `SCREENING` | Sirve para diversidad y evitación de errores; **sin rankings económicos** |
| `REPLAY_CONFIRMED` | Evidencia `VALIDATED` vinculada a YAML/window/economics, filtros de usuario `APPROVED` donde corresponda | Puede aparecer como ejemplo **de candidato de Replay**, no como estrategia robusta |
| `CAMPAIGN_EVIDENCE` | Solo metadatos **externos** leídos explícitamente por el usuario del módulo Campaigns | No debe ingresar automáticamente a memoria/prompts. Implementación de integración diferida |

Adaptar `memory/reader.py` a `evidence_tier` o `authority_filter`, manteniendo API actual como compatibilidad. Adaptar `memory/analyzer.py` para separar lecciones puramente semánticas de afirmaciones de edge; no usar el promedio de PF de SCREENING como evidencia positiva. Refactorizar `writer.py` para escribir `result_class`, origen, fecha y contexto conocidos, no para cambiar la clase de resultados preexistentes. Las filas antiguas sin `result_class` deben seguir `UNKNOWN`; las filas `SCREENING` siguen `SCREENING`.

**Compatibilidad:** `memory_mode = off/winners/lessons/both` sigue aceptado. El nuevo modo de «winners» no debe incluir automáticamente `SCREENING` como ganadora financiera. Para no romper experiencias de usuarios, agregar etiqueta de advertencia y una opción de **pistas exploratorias** separada; decidir la migración de UX por feature flag (`generator_memory_tiers_v1`, OFF). No editar ni sobrescribir las memorias ignoradas por Git del usuario durante pruebas.

#### 5.1.3 Tareas para aplicador

- [ ] **M1.1** Escribir test que reproduce `fitness_score=0` en el worker y demuestra la relación con `patience`, usando fixture sintético / no cache real.
- [ ] **M1.2** Inventariar los usos de `passed`, `passed_count`, `best_fitness`, `fitness_score` y `result_class` en Generator/UI; documentar su autoridad real, incluidos *milestones*.
- [ ] **M1.3** Implementar `ExplorationProgress` y política de transición sin leer financieros; tests sobre `None`, NaN, 0 signals, baja cobertura, repetición exacta y nueva tesis.
- [ ] **M1.4** Integrar contadores a `StrategyIterator`, mantener campos históricos y probar stops/reanudar/pausar, costos y errores de proveedor.
- [ ] **M1.5** Introducir proyecciones de memoria estratificadas sin borrar/mutar archivos originales; anotar clases `SCREENING`, `VALIDATED`, `UNKNOWN`.
- [ ] **M1.6** Ajustar mensajes visibles de UI/prompt para no etiquetar un SCREENING como «rentable», «validado» o «aprobado financieramente».
- [ ] **M1.7** Verificar que `rank_screening_candidates` continúa funcionando como está **sin modificar su implementación**, y que el Cribado no pasa a ser un ranking financiero.

**Aceptación M1:** reproducción inicial confirma el fallo real o lo descarta con evidencia; si se confirma, la corrección distingue progresos exploratorios sin leer PnL aproximado. Un run con falla técnica no reduce injustificadamente paciencia; una memoria SCREENING no se clasifica como edge validado; recuperación y budgets no cambian. **Cache hash y cobertura idénticos.**

---

### MEJORA 2 — P1: `Hypothesis Planner` previo a la generación de YAML

**Inspiración:** RD-Agent (separación hypothesis/experiment/feedback) y AlphaAgent-Quant (idea/factor/evaluation). **Adaptar el patrón, no clonar el framework.**

**Objetivo:** Que la IA *plantee primero el mecanismo hipotético del mercado*, su condición de invalidación y la familia de indicadores necesaria, y solo después genere YAML RTB-Flow. Reducir combinaciones oportunistas y propuestas repetitivas.

#### 5.2.1 Nuevo contrato — `HypothesisCard`

Crear `backend/generator/llm_designer/hypothesis.py` (PROPUESTO), validado con Pydantic **si ya está disponible en el entorno**, o dataclasses estrictas sin dependencia nueva. **No asumir nombres de campos del YAML iguales a los de esta ficha**.

```python
class HypothesisCard(BaseModel):
    schema_version: Literal[1] = 1
    thesis_id: str
    title: str
    mechanism: str                     # mecanismo causal propuesto; no verdad de mercado
    market_condition: str              # cuándo debería observarse
    expected_behavior: str             # resultado falsable en términos de señal/precio
    falsification_condition: str       # qué refutaría la tesis
    direction: Literal['LONG', 'SHORT']
    horizon: Literal['scalping', 'intraday']
    archetype: str                     # de pool realmente habilitado
    indicator_requirements: list[str]  # claves EXACTAS o family slots verificables
    novelty_rationale: str             # diferencia versus tesis previas
    risks: list[str]
    provenance: dict[str, str]         # brief/run/config/model/prompt IDs, sin secretos
```

En el modo BOTH, la ficha debe elegir LONG o SHORT por candidato, respetando la configuración del run. `indicator_requirements` no autoriza cualquier indicador: **construir intersección exacta del catálogo filtrado y los slots del arquetipo**, rechazar desconocidos, familias inexistentes o claves no soportadas en Cribado. Ficha no válida → corrección limitada del LLM con presupuesto y causa registrada, nunca ejecución de YAML.

#### 5.2.2 Diseño de orquestación

Proponer `backend/generator/llm_designer/hypothesis_planner.py` (PROPUESTO) con:

- `plan_brief(run_config, strategy_intent, filtered_catalog, prior_explorations) -> HypothesisCard`
- `validate_card(card, run_snapshot) -> list[Issue]`
- `serialize_card_for_strategy_prompt(card) -> str`
- `fingerprint_card(card) -> str` — normaliza dirección, arquetipo, roles/familias, mecanismo sin incluir números exactos de thresholds.

Al principio, **un solo LLM puede hacer ambas etapas** (plan + YAML en una respuesta tipada) y una opción de *planner* explícito utiliza dos llamadas; medir costo real. No crear un sistema distribuido de agentes. El planificador solo dispone del `strategy_brief`, el catálogo habilitado, reglas del Generador y feedback exploratorio (nunca OOS reservado ni resultados de Campaigns). La ficha se almacena con `thesis_id`, versión de plantilla y hash; si falla, conserva el texto original del brief para auditoría.

`PromptBuilder` recibe la ficha como contexto subordinado al `StrategyIntent` y a los validators. El `StrategyIntent` sellado y el brief escapado permanecen inmutables; la ficha no puede cambiar costes, ventanas, límites, sizing, arquetipos habilitados ni la clase de evidencia. Usar protección existente `format_untrusted_strategy_brief` y evitar interpolación sin escape de texto libre en instrucciones de sistema.

**Importante:** el planificador no crea nuevos indicadores, no altera `IndicatorRegistry`, ni crea código Python o MQL. Si la hipótesis necesita señales que Cribado no soporta (p. ej., Depth), se marca como **no operable en este flujo** y se informa; no «habilitar Depth» tocando Nautilus.

#### 5.2.3 Tareas concretas

- [ ] **M2.1** Crear contrato tipado `HypothesisCard`, `Issue`, hashing/versionado y tests de entradas maliciosas/no confiables.
- [ ] **M2.2** Crear `HypothesisPlanner` inyectable: LLM fake en tests, proveedor de producción ya existente; contar tokens y facturación de todas las llamadas.
- [ ] **M2.3** Aplicar filtros de catalog/arquetipo y validación *fail-closed* antes de diseño YAML.
- [ ] **M2.4** Asociar `HypothesisCard` con la iteración persistida como JSON/version/hash **aditivos** en Generator storage; migración safe y relectura histórica como `unknown`.
- [ ] **M2.5** Añadir visualización «Hipótesis» al detalle de iteración, sin modificar la pantalla de Campaigns.
- [ ] **M2.6** Añadir configuración `planner_mode: off | embedded | separate` en Generator, **default off** hasta benchmark.
- [ ] **M2.7** Tests: 4 arquetipos, BOTH, catálogo filtrado, falsificación vacía, duplicado semántico, fallo proveedor, budgets y run retry.

**Aceptación M2:** toda ficha generada es válida/ligada a run y la estrategia producida no supera contratos del usuario; no hay nuevas llamadas a Nautilus/Campaigns; modo OFF produce el comportamiento anterior; las decisiones del planner se explican por candidato.

---

### MEJORA 3 — P2: contrato LLM tipado y compilación determinista a YAML canónico

**Inspiración:** patrones de Instructor / Pydantic para respuesta estructurada; `ResponseParser` actual y proveedores ya existentes son la base. **No reemplazar el motor de estrategias**.

**Situación:** Hoy el modelo puede emitir YAML directo, JSON v2 con `audit` + `strategy_yaml`, o formas legacy que `ResponseParser` intenta recuperar. Ese fallback es útil, pero permite desperdiciar llamadas en errores de formato y puede mezclar razonamiento, YAML y auditoría en una sola respuesta.

#### 5.3.1 Propuesta de dos fases de serialización

1. **LLM genera `StrategyDraftV1`:** objeto con condiciones, operadores permitidos, valores y salida; cada indicador se valida contra snapshot del run.
2. **Backend valida el objeto con reglas determinísticas:** sintaxis, roles, semántica R01–R08/RA01, política de exits y requisitos del usuario.
3. **Backend compila `StrategyDraftV1` a dict YAML existente:** función pura, no generativa, sin auto-correcciones ambiguas. Aplicar override de `position_size` según run config **exactamente una vez en el punto autorizado**.
4. **Backend hace round-trip:** `safe_dump` → `safe_load` → validador vigente; verifica que los campos ejecutables no cambiaron.
5. **Se persiste raw response + draft + YAML final + hashes + diagnóstico**, con redacción de secretos y límites de tamaño.

Modelo `backend/generator/llm_designer/structured_contract.py` (PROPUESTO):

```python
class ConditionDraft(BaseModel):
    module: str
    indicator: str                 # nombre exacto permitido para este run
    operator: Literal['>', '<', '>=', '<=', '==', '!=']
    value: bool | int | float | str # tipado real depende del indicador
    description: str

class StrategyDraftV1(BaseModel):
    schema_version: Literal[1] = 1
    name: str
    direction: Literal['LONG', 'SHORT']
    primary_timeframe: str
    required_conditions: list[ConditionDraft]
    optional_min_required: int
    optional_conditions: list[ConditionDraft]
    exit_config: dict              # REFINAR con actual schema, no aceptar JSON arbitrario
    stop_loss: dict | None = None   # solo si contrato existente lo exige
    take_profit: dict | None = None
    hypothesis_id: str | None = None
    audit: dict[str, str]
```

Este pseudomodelo **no es una especificación final del YAML**; antes de implementarlo el harness debe mapear `manual/MANUAL_YAML.md` contra el **loader y validator efectivo**, incluidos `exit_config`, SL/TP1/TP2, trailing, operadores según tipo y condiciones de salida. Utilizar un `TaggedUnion`/schemas por `exit` cuando sea necesario. No aceptar `NaN`, `Inf`, booleanos como números, listas para operadores de ordenación o campos desconocidos que alteren semántica.

#### 5.3.2 Proveedor y compatibilidad

- No tocar globalmente `backend/llm/base.py`, `factory.py`, `openai_provider.py` o `anthropic_provider.py` sin demostrar compatibilidad del AI Analysis Engine y pedir autorización de ampliación del alcance. **La implementación preferida es un `GeneratorStructuredAdapter` en `backend/generator/llm_designer/`** que construya instrucciones de objeto JSON a partir de los contratos del run y use el provider existente.
- Opcionalmente, si el provider ofrece salida JSON Schema estricta, introducir una capacidad **solo en adapter de Generator** mediante interfaz inyectable, no una dependencia obligatoria para todos los modelos.
- `response_format=json` no equivale necesariamente a JSON Schema estricto. Verificar soporte real por provider/model y contar respuestas truncadas/`refusal`/errores 429/5xx.
- Mantener `ResponseParser` actual como fallback para runs legados o `structured_output_enabled=false`. **No hacer normalización que cambie semántica de operadores o valores.**
- No persistir razonamiento privado del proveedor que no sea entregado explícitamente por la API; los campos de auditoría pertenecen al contrato visible de la respuesta.

#### 5.3.3 Entregables M3

- [ ] **M3.1** Tabla de equivalencias `YAML existente ↔ StrategyDraftV1`, elaborada desde tests/loader canónico.
- [ ] **M3.2** `StrategyDraftV1` + compilador puro `draft_to_existing_yaml_dict` + pruebas de round-trip, determinismo de bytes y `safe_load`.
- [ ] **M3.3** Adapter de salida estructurada; modos `off` y `json_typed`; provider fake para testear error/truncamiento/retry/budget.
- [ ] **M3.4** Integración al iterator después de generación y antes de `semantics`; no duplicar validación en el motor.
- [ ] **M3.5** Métricas `parse_success`, `schema_success`, `semantic_success`, `repair_attempts`, tokens/costo por intento; no etiquetarlas como resultados financieros.
- [ ] **M3.6** Tests de equivalencia con YAML de producción **deshabilitados/sintéticos** y fixture de cada variante de salida; sin modificar archivos `.yaml` de estrategias existentes.

**Aceptación M3:** YAML final pasa el mismo validador que antes; al desactivar la función el pipeline es equivalente; nunca se ejecuta código devuelto por el modelo; las salidas inválidas se rechazan antes de Cribado; no cambia el `code_hash` ni contratos Campaigns.

---

### MEJORA 4 — P3: conocimiento y evidencias del generador vinculados a candidatos, sin ejecutar Robustez/Campaigns

**Inspiración:** Microsoft Qlib Recorder, trazabilidad de RD-Agent y los propios endpoints de registro de experimentos de RTB Flow. **No instalar MLflow de entrada, ni duplicar el GeneratorStorage existente.**

**Objetivo:** Poder explicar, reconstruir y comparar por qué el Generador propuso una hipótesis, qué YAML generó, si superó Cribado y si más tarde su Replay completo satisfizo los filtros. No conectar un pipeline extra de WFO/Monte Carlo/OOS al loop.

#### 5.4.1 `CandidateResearchRecord` (proyección desde datos existentes)

Crear `backend/generator/research_record.py` (PROPUESTO). Antes de agregar una tabla, preferir una proyección a partir de `generator_runs`, `llm_iterations`, `generator_strategies`, receipts y experiment registry. Agregar columnas/tabla solo si no existe soporte para `hypothesis_id`/`prompt_version`/`evidence_version` y se justifica la migración.

```json
{
  "schema_version": 1,
  "origin": "generator_llm",
  "generator_run_id": "...",
  "iteration": 1,
  "hypothesis_id": "...",
  "strategy_id": null,
  "yaml": {"raw_sha256": "...", "canonical_sha256": "..."},
  "research": {"archetype": "...", "thesis_fingerprint": "...", "prompt_version": "..."},
  "screening": {"result_class": "SCREENING", "eligibility": "candidate|rejected|unknown"},
  "fresh_replay": {"result_class": "VALIDATED|UNKNOWN", "approval": "APPROVED|REJECTED|MISSING"},
  "campaigns": {"state": "NOT_LAUNCHED_BY_GENERATOR"}
}
```

**Regla de fidelidad de evidencia:** la proyección toma solo hechos persistidos: no transforma `passed_count` de SCREENING en un `APPROVED`; `VALIDATED` sin filtros aprobados sigue sin aprobación económica; datos ausentes = `UNKNOWN`/`MISSING` sin defaults inventados. El `Campaigns` campo es solo informativo, **no importar** el `CampaignStore`, no ejecutar el driver, no consultar ventanas OOS reservadas. Los certificados de etapa son de su dueño.

#### 5.4.2 Transferencia explícita a Campaigns (solo información/exportación)

- Mantener la acción de usuario **«Exportar YAML validado»**, cuando exista recibo y filtros; hacer una *previsualización* de hash/ventana/economics, no una promoción automática.
- Conservar *exact raw bytes* del YAML y presentar `raw_yaml_sha256`/`canonical_yaml_sha256` por separado. No volver a serializar el dict después de obtener un recibo de validación.
- Si se quiere un ZIP con YAML + manifest para entrega manual, implementarlo **bajo Generator** y rotularlo **artefacto de transferencia, no aprobación de Campaigns**. No adjuntar fechas OOS ni parámetros secretos.
- Para milestone reutilizar `get_validated_candidate_export()` si el contrato existe y verifica hash. Para clásico LLM, **investigar primero** cómo vincula `prepare-replay`, `promote`, `save` y `fresh` con `strategy_id`, antes de reutilizar un export similar.
- El usuario decide si importa la estrategia mediante la operación que Campaigns ya expone (`run_campaign.py import-yaml ...`), **fuera del alcance de esta implementación**.

#### 5.4.3 Tasks M4

- [ ] **M4.1** Documentar modelo de evidencias ya persistido y campos que no existen; no reescribir SQLite.
- [ ] **M4.2** Proyectar `CandidateResearchRecord` versionado en servicio Generator read-only y endpoint `GET /api/generator/strategies/{id}/research` (PROPUESTO) *solo si no existe uno equivalente*.
- [ ] **M4.3** Presentar ficha de hipótesis + YAML/hashes + Cribado + Replay en `CandidateDetailPanel.tsx`.
- [ ] **M4.4** Manifest de exportación opcional; verificar SHA-256 de bytes exactos y fallback `UNKNOWN`.
- [ ] **M4.5** Tests contra races, replay terminado tras reinicio, run cambiado, métricas faltantes y hash mismatch; no usar Campaigns de verdad.

**Aceptación M4:** la ficha y la exportación son reproducibles; links/evidencias no elevan autoridad; se puede mover manualmente un YAML verificado sin cambiar sus bytes; **cero** procesos de robustez o Campaigns lanzados por Generator.

---

### MEJORA 5 — P4: benchmark científico de modelos/prompts, DSPy **opcional y offline**

**Inspiración:** DSPy / GEPA y Evidently, sobre datasets controlados. No instalar DSPy en el servidor productivo solo por conveniencia; primero ejecutar el benchmark con herramientas actuales y LLMs simulados.

**Objetivo:** Evaluar, sobre un conjunto estable de briefs y restricciones, qué versión del prompt y qué modelo produce YAML válido, hipótesis no redundantes y un menor gasto. **No optimizar prompts contra PF/OOS reservado.**

#### 5.5.1 Conjunto de pruebas — `GeneratorEvalCase`

Crear tests/fixtures bajo `tests/generator_evals/` o `backend/tests/generator/fixtures/` (PROPUESTO) sin datos de mercado. Cada caso contiene: `case_id`, brief, dirección, ventana ficticia/IS sintética, snapshot de indicadores permitidos, arquetipo, restricciones de salidas, resultado esperado de **validez estructural**, reglas que deben dispararse, y clasificación de duplicación. Construir casos de:

1. Momentum con ancla causal real.
2. Mean-reversion con contextualización VWAP.
3. Breakout con familia requerida.
4. Squeeze con OI y reversión de order flow.
5. Indicador inexistente.
6. Módulo no permitido (Depth en Cribado).
7. Operadores incompatibles con tipo/valor.
8. SL/TP fuera de rangos del usuario.
9. LLM truncado/refusal/respuesta vacía.
10. Intento de prompt injection dentro del brief.
11. Estrategia duplicada salvo nombre.
12. Modificación de nombres/umbrales con misma tesis.
13. Economía insuficiente para el mínimo nocional (preflight).
14. Faltante de datos OI/liquidaciones: estado `unknown`.
15. Run BOTH y múltiples arquetipos.

Separar **development/eval/holdout**, versionar el manifiesto y guardar hashes de casos. **Nunca** usar conjuntos OOS reservados de Campaigns para optimizar prompts o modelos.

#### 5.5.2 Métricas del benchmark

- `valid_yaml_rate`, `strict_schema_rate`, `semantic_pass_rate`, `causal_hypothesis_completeness_rate`.
- `novel_thesis_rate` basado en fingerprints y evaluadores de redundancia versionados.
- `repair_rate`, `avg_repair_calls`, `prompt_tokens`, `completion_tokens`, `cost_usd`, `latency_ms`.
- `screening_eligible_rate` **solo** en pruebas con fixture/test worker inyectado, nunca como señal de rentabilidad.
- `full_replay_approved_rate` **solo** como dato observacional de recibos ya existentes, con denominadores y ventanas declarados; no ejecutar Replay productivo durante el benchmark.
- `model_success_per_dollar` basado en YAML válido/novel, **no PF de Cribado**.
- Cualquier métrica sensible al modelo/juez LLM requiere versión del juez y comparación con reglas determinísticas; no convertir auto-calificación en certificación de trading.

#### 5.5.3 DSPy: cómo evaluar su adopción

- **Fase sin dependencia:** `scripts/evaluate_llm_generator.py` (PROPUESTO) que ejecuta prompts dados contra provider fake, guarda JSONL por caso y reporte de métricas; modo opt-in real API solo con presupuesto, consentimiento y token válido.
- **Spike aparte:** estudiar `stanfordnlp/dspy` `dspy/teleprompt/gepa/gepa.py` y docs GEPA. Implementar wrapper de `HypothesisPlanner`/`StrategyDesigner` que exponga `input=brief+catalog`, `output=HypothesisCard+StrategyDraftV1`, `feedback=errores sintácticos/semánticos`, sin acceso a motor de trading.
- Establecer score **no financiero** (ej., criterios de validez, cumplimiento de user config, novedad) y separar población de entrenamiento/validación/holdout. Rechazar optimizaciones que degradan el conjunto holdout.
- **No** instalar RD-Agent/Qlib/MLflow para esta tarea. Si DSPy aporta menos que la solución propia o eleva costos sin mejora, **descartarlo con reporte**.

#### 5.5.4 Tasks M5

- [ ] **M5.1** Preparar dataset de casos sintéticos versionado, manifiesto con hashes, splits.
- [ ] **M5.2** Métricas y runner de pruebas offline sin Internet ni mercado; snapshots fijos y provider fake.
- [ ] **M5.3** Reporte comparativo A/B contra el Generador actual y modos ON/OFF de M2/M3.
- [ ] **M5.4** Spike DSPy en venv temporal/aislado, con autorización de instalación, sin cambio al `requirements.txt` productivo.
- [ ] **M5.5** Solo si A/B aporta mejora en holdout, proponer integración opcional de prompts en Generator, con fallback.

**Aceptación M5:** benchmark reproducible sin usar caché/DB productiva ni OOS; matrices de confusión por errores técnicos y costos; decisión objetiva **usar / no usar DSPy**. Ninguna métrica de benchmark otorga promoción financiera.

---

### MEJORA 6 — P5: crítico causal y comprobaciones previas baratas de hipótesis

**Inspiración:** roles de crítica de TradingAgents, auditores de Freqtrade y análisis de redundancia de AlphaAgent. No montar una mesa de agentes ni duplicar auditorías de backtest.

**Objetivo:** Distinguir YAML *bien formado* de una tesis razonable y falsable. Detectar contradicciones internas, dependencia de datos futuros **a nivel declarativo conocido**, combinación redundante de condiciones y criterios de salida inconsistentes, antes de gastar un Cribado.

#### 5.6.1 `HypothesisCritic` sin añadir un motor de mercado

Crear `backend/generator/llm_designer/hypothesis_critic.py` (PROPUESTO), **determinístico como default**:

```python
@dataclass(frozen=True)
class CriticIssue:
    code: str
    severity: Literal['error', 'warning', 'info']
    evidence: str          # campo y regla concreta, sin adjudicar edge
    suggestion: str

class HypothesisCritic:
    def inspect(self, hypothesis: HypothesisCard, strategy: StrategyDraftV1,
                available_catalog: Mapping[str, Any]) -> list[CriticIssue]: ...
```

Reutilizar, no duplicar, R01–R08/RA01 y `fire_rate_guard` actual; el crítico cubre aspectos **no cubiertos**:

- La condición de invalidación contradice la señal de entrada o un exit existente.
- El mecanismo solo repite descripciones de indicadores sin causalidad identificable.
- Falta un contexto estructural al proponer un evento extremadamente raro; advertir, **sin convertir frecuencia hipotética en hecho**.
- Dos condiciones son lógicamente incompatibles en el mismo instante cuando existe evidencia formal de equivalencia de keys/valores; si no hay certeza, emitir WARNING, no error.
- Se propone una variable de régimen/cálculo cuya disponibilidad para ventana no está confirmada: `UNKNOWN`, no «apta».
- Se intenta encubrir uso de futuro/lookahead en la descripción; detectar patrones evidentes y sugerir comprobación; no proclamar ausencia de leakage.

**Feedback de segundo LLM (opcional, `critic_mode=llm`)**: una crítica textual compacta sobre hipótesis + YAML, sin datos históricos ni OOS; no puede tocar flags de motor, cambiar automáticamente sizing o validar rendimiento. Registrar modelo, tokens, coste y versión. Preferir primero crítico de reglas.

#### 5.6.2 Relación con auditoría lookahead existente

Ya existe `scripts/audit_strategy_lookahead.py`, que puede ejecutar replays aislados con cortes temporales. **No llamar a ese script automáticamente dentro de cada iteración LLM**: es costoso, no es un validador barato y requiere datos y runner. Mantenerlo como opción manual de investigación para finalistas, fuera del pipeline automático LLM. La auditoría de calentamiento/recursividad inspirada en Freqtrade queda en un **backlog futuro** de la capa de pruebas, no como código nuevo en el motor de señales ni Nautilus.

#### 5.6.3 Tasks M6

- [ ] **M6.1** Mapa de invariantes ya cubiertos por validator / fire-rate / planner; prohibido repetir checks existentes bajo diferente nombre.
- [ ] **M6.2** Crear crítico de reglas puras con códigos estables y severidad auditable.
- [ ] **M6.3** Modo opt-in de crítica LLM únicamente si mejora hallazgos en benchmark M5; limites de coste/retry idénticos al iterator.
- [ ] **M6.4** Registrar `critic_issues` asociado al YAML/hypothesis hash y mostrarlo en detalle frontend.
- [ ] **M6.5** Tests de contradicción, evidencia faltante, advertencias no bloqueantes, errores bloqueantes, determinismo, inyección y budget.

**Aceptación M6:** crítico más útil que un duplicado de validator; jamás afirma rentabilidad ni se salta Replay; no introduce replays extra ni toca `backend_nautilus`.

---

### MEJORA 7 — P6: observabilidad y seguimiento de calidad del Generador, NO un motor forward/OOS

**Inspiración:** métricas de calidad de sistemas LLM de Evidently y metodología de registrar hipótesis/decisiones de Calibrain Harness. **Corrección explícita respecto de la recomendación inicial:** el Generador **NO** va a lanzar forward testing, paper, OOS, sensibilidad o campañas. El seguimiento aquí es exclusivamente de **calidad de generación, errores y trazabilidad de sus propios candidatos**.

#### 5.7.1 Instrumentación propia de Generator

Proyectar eventos **solo propios** del flujo de investigación (sin captura adicional de órdenes):

```json
{
  "schema_version": 1,
  "run_id": "...",
  "iteration": 5,
  "hypothesis_id": "...",
  "stage": "planning|model_request|parse|schema|semantic|critic|cribado|replay_observed",
  "status": "ok|error|warning|unknown",
  "reason_code": "...",
  "duration_ms": 0,
  "prompt_tokens": 0,
  "completion_tokens": 0,
  "cost_usd": 0.0,
  "provenance": "generator",
  "authority": "EXPLORATION|SCREENING|VALIDATED|UNKNOWN"
}
```

Cada evento debe hacer referencia a la configuración del run y no duplicar en exceso registros existentes. **No registrar credenciales, prompts íntegros con secretos, datos personales, ni reasoning privado de modelos**. Trazar causa y latencia de etapas; reconocer faltantes como `unknown`.

#### 5.7.2 Panel de calidad del LLM Generator

Agregar una vista secundaria en `LLMResultsPanel.tsx` o componente específico `LLMQualityPanel.tsx` (PROPUESTO), con:

- Embudo: plan creado → YAML parseado → validador → critic → Cribado elegible → Replay observado.
- Rechazos por capa: provider, parse, schema, semantic, fire-rate, unsupported, cache/preflight, duplicado.
- Promedios/percentiles de costo y duración por candidato **estructuralmente válido**.
- Diversidad de tesis y repetición de fingerprints, diferenciando duplicados exactos y *same thesis*.
- Última evidencia verificable de Replay, cuando exista, sin sumar fases de Campaigns a score del generador.
- Comparación de dos runs con mismo corpus de briefs/snapshot, mostrando diferencias de prompt/modelo.

**Evidently (optativo):** evaluar si su API de tests/monitoreo reduce trabajo de reportes en un proceso offline, sin convertirla en dependencia productiva ni habilitar acceso a datos de mercado. Si solo aporta dashboards genéricos, preferir proyección propia ligera sobre SQLite.

#### 5.7.3 Tasks M7

- [ ] **M7.1** Inventario de eventos ya emitidos `llm_activity`, tablas y rejections; no crear segundo log redundante.
- [ ] **M7.2** Esquema de evento/versionado de solo lectura; persistir únicamente campos faltantes que sean esenciales.
- [ ] **M7.3** Dashboard de calidad y discriminación SCREENING/VALIDATED/UNKNOWN, con estados vacíos claros.
- [ ] **M7.4** Exportar reporte JSON/Markdown de calidad de un run, sin datos de mercado.
- [ ] **M7.5** Tests de polling/react query race, accesibilidad, números formateados, rehydration y datos falsos/ausentes.

**Aceptación M7:** el usuario distingue claramente progreso técnico, éxito de generación y éxito económico confirmado; ninguna API ejecuta Campaigns/Robustez o abre posiciones. Panel funciona con runs históricos cuya evidencia esté incompleta.

---

### MEJORA 8 — P7: contrato único Frontend ↔ API ↔ CLI para el generador LLM

**Objetivo:** Hacer que UI y terminal controlen **el mismo Generador**, con idénticas reglas de validación, rechazo y evidencia. **No crear un motor CLI paralelo ni reactivar Legacy.**

#### 5.8.1 Situación actual

- UI actual: `GeneratorPage.tsx`, `ConfigPanel.tsx`, Zustand `useGenerator.ts`; `buildLLMRunBody` arma request, hace preflight, usa `POST /api/generator/llm/runs` y endpoints de status/history.
- CLI: `scripts/llm_generator.py` ofrece `start-run`, `auto-run`, `status`, `results`; `submit` **retirado y falla controladamente**. Algunos defaults y documentación son anteriores a la evolución de la UI.
- Ejemplo directo: `scripts/run_llm_auto.py`, no asumir que sus hardcodes representan defaults de producción.
- *Milestone* LLM puede usar contratos de admisión y validación distintos del loop clásico; mantener la diferenciación hasta mapearlos.

#### 5.8.2 Diseño de convergencia

Crear un único `GeneratorLaunchConfig`/mapper bajo `backend/generator/` (PROPUESTO), **sin cambiar `StrategyIntent` sellado**, para normalizar run settings y devolver un `preflight` versionado con errores específicos de frontend o CLI. Este módulo no debe importar los motores de backtest; solo genera configuración que **los adaptadores actuales** consumen.

**No cambiar tipos ni `RunBody` de Nautilus.** La UI transmite la configuración existente y nuevos campos `hypothesis_planner`, `structured_output`, `critic`, `quality_reporting` como `feature_flags`, con defaults `OFF` y validación que rechaza flags desconocidos. Los flags son de investigación, no de ejecución; nunca se envían al `BacktestConfig` ni a la clave/hash de caché.

Posibles nuevos comandos bajo el CLI existente (PROPUESTA; implementar solo luego de contract tests):

```text
python scripts/llm_generator.py preflight --config generator_run.json
python scripts/llm_generator.py launch --config generator_run.json
python scripts/llm_generator.py status --run-id <id>
python scripts/llm_generator.py results --run-id <id>
python scripts/llm_generator.py export --run-id <id> --strategy-id <id> --output <ruta-controlada>
```

`preflight/launch/export` son ejemplos de UX; **no asumir que se pueden añadir sin mapear permisos, ownership, DB path y atributos existentes**. Asegurar que el `launch` usa la misma ruta de admisión/worker y la misma secuencia de gates que UI. Si no se puede garantizar sin abrir otro servicio o modificar Campaigns, limitar el primer paso a diagnóstico/configuración y conservar CLI actual sin prometer paridad completa.

`export` **no** llama automáticamente a Campaigns: solo entrega YAML bytes + hash + manifest de origen, si el run y el recibo cumplen los requisitos del Generador.

#### 5.8.3 Tasks M8

- [ ] **M8.1** Tabla de equivalencia campo a campo entre `DEFAULT_CONFIG.llm`, `LLMRunConfig`, `DesignerConfig`, el JSON de admisión y CLI actual; registrar defaults discrepantes.
- [ ] **M8.2** Normalizador de config/preflight compartido (sin modificar `BacktestConfig` de Nautilus).
- [ ] **M8.3** CLI incremental que reutiliza las rutas/servicios actuales, sin nuevo motor; `submit` sigue retirado.
- [ ] **M8.4** Documentar `--help`, API y ejemplos actualizados: no mostrar `submit` como opción de backtest operativa.
- [ ] **M8.5** Tests de identidad/economics/ventana/flags entre web y terminal; restricciones de seguridad sobre `--db` y `--output`.
- [ ] **M8.6** Tests de accesibilidad, run history, recarga, stop/pause y failure recovery para el frontend.

**Aceptación M8:** mismo config produce misma admisión y misma validación de reglas con ambas interfaces; no se crea un motor alterno; un archivo exportado es byte-a-byte compatible con el existente; no se alteran datos/cache/runner ni Campaigns.

---
## 6. Dependencias y orden de ejecución recomendado

**No implementar las ocho mejoras de golpe.** La secuencia evita que el generador cambie simultáneamente contratos de memoria, parsing, API y UI.

| Orden | Unidad | Predecesoras | Tipo | Gate de salida |
|---|---|---|---|---|
| 0 | Baseline técnico, `HEAD`, hash/cobertura de cache, mapa de contratos | Ninguna | Solo lectura | Inventario firmado y caché protegido |
| 1 | M1: progreso exploratorio + memoria segura | 0 | Corrección funcional | Misma salida de Cribado y menos ambigüedad de autoridad |
| 2 | M5a: benchmark sintético sin DSPy | 0 | Test harness | Baseline A/B reproducible antes de cambiar prompts |
| 3 | M2: Hypothesis Planner | 1, 5a | Nuevo módulo Generator | Fichas válidas con feature flag OFF por defecto |
| 4 | M3: typed output → YAML | 2 | Nuevo adaptador Generator | Byte/semantic round-trip y fallbacks |
| 5 | M6: crítico causal | 2–3 | Nuevo módulo Generator | Sin duplicar R01–R08 ni nuevos backtests |
| 6 | M4: proyección de research evidence | 1–3 | API/UI Generator | No elevación de autoridad, exportación segura |
| 7 | M7: calidad y observabilidad | 1–6 | UI/observabilidad | Runs históricos y nuevos sin regresión |
| 8 | M5b: spike DSPy | 2–7 | Experimento aislado | Decisión *adoptar/no adoptar* por benchmark holdout |
| 9 | M8: paridad UI/CLI | 1–7 | Adaptadores/CLI | Mismo preflight y modelo de evidencia |
| 10 | Auditoría final y entrega | Todo | Verificación independiente | Hash/cobertura del caché intactos, tests verdes |

**Puede paralelizarse:** baseline M5a y análisis de memoria M1 si no editan los mismos archivos; tests de integración y documentación independientes. **No paralelizar escrituras** a `iterator.py`, `storage.py`, `generator_routes.py`, `useGenerator.ts`, ni el mismo archivo de test, sin coordinación explícita y resolución de conflictos. El constructor debe verificar el contenido vigente inmediatamente antes de aplicar cada parche.

### 6.1 Control de cambios: por unidad

Cada tarea Mx.y se convierte en una issue/plan de trabajo con:

```yaml
work_unit_id: M2.3
owner: generator-llm
scope:
  allowed:
    - backend/generator/llm_designer/
    - backend/tests/generator/
  read_only:
    - backend_nautilus/
    - backend/signals/
    - backend/ai_analysis/
    - frontend/src/components/robustness/
    - frontend/src/pages/CampaignPage.tsx
cache_hash_impact: none_expected
feature_flag: generator_hypothesis_planner_v1
acceptance_tests:
  - test_hypothesis_catalog_fails_closed
  - test_hypothesis_does_not_override_run_config
  - test_generator_default_path_unchanged
stop_conditions:
  - hashed_cache_file_must_change
  - test_fidelity_regression
  - output_yaml_schema_regression
  - unexplained_writes_outside_allowed_scope
```

La estructura es orientativa para una tarea del harness; utilizar nombres de campos que acepte el orquestador instalado. Toda unidad debe tener un `preflight` de riesgos, evidencias del tests y archivos modificados. **No aceptar como DONE una tarea que solo pasó mocks pero nunca verificó los contratos del parser y del backend efectivos.**

---

## 7. Protocolo CRÍTICO de protección del caché Nautilus Cribado

El coste de perder la data calculada es material: el propietario declara **4–5 días** de construcción. El `CLAUDE.md` consultado documenta como referencia una construcción de 181 días que tardó aproximadamente 39 h y ocupó ~7,06 GB; **no asumir que esos valores coinciden con el caché actual**.

### 7.1 Operaciones prohibidas por defecto

- **NUNCA:** `build_cache_nautilus.py` sobre datos reales, delete/clean de caches, mover el directorio, convertir `.pk`/snapshots, alterar fechas, actualizar cache schema, editar actor plan, re-seed del cache, recalcular sus archivos, ejecutar scripts destructivos o «fix» del hash. No realizar rebuilds «preventivos».
- **NO EDITAR** la superficie de código hasheada según `_HASHED_INDICATOR_DIRS`, `_HASHED_SPECIFIC_FILES` y `BacktestConfig` en `backend_nautilus/backtest/cache.py`. La lista es **dinámica como fuente de verdad**; no confiar únicamente en una lista copiada aquí.
- Prohibido tocar `backend_nautilus/backtest/cache.py::CACHE_SCHEMA_VERSION` o cambiar anotaciones de `BacktestConfig` sin autorización específica.
- No registrar nuevos indicadores/actores a través de `actor_planner.py` para hacer funcionar una hipótesis. La solución de Generator es **rechazar y reportar** incompatibilidad.
- Prohibido ejecutar suites sobre los mismos archivos de caché en plena construcción si la suite local lee o crea artefactos con side effects. Revisar `CLAUDE.md` antes de tests.

### 7.2 Superficie explícitamente sensible de referencia

Los directorios enteros descritos como hasheados en el `CLAUDE.md` consultado:

```text
backend_nautilus/indicators/general/
backend_nautilus/indicators/orderflow/
backend_nautilus/indicators/technical/
```

Y archivos específicos (verificar contra `cache.py` del HEAD actual):

```text
backend_nautilus/backtest/bar_snapshot_actor.py
backend_nautilus/backtest/engine_runner.py
backend_nautilus/backtest/actor_planner.py
backend_nautilus/backtest/cache_build_core.py
backend_nautilus/backtest/data_loader.py
backend_nautilus/registry/adapter.py
backend_nautilus/data/catalog_helpers.py
backend_nautilus/data/klines.py
backend_nautilus/data/klines_1d.py
backend_nautilus/data/oi_lookup.py
backend_nautilus/indicators/base_accumulator_actor.py
backend_nautilus/indicators/errors.py
```

**TRAMPA IMPORTANTE:** `backend_nautilus/backtest/config.py` debe tratarse como superficie sensible porque nuevos campos en `BacktestConfig` entran por defecto en el hash salvo exclusión explícita. El harness debe **prohibir** usar esta config como contenedor de flags nuevos del Generador.

Los cambios recomendados viven en rutas `backend/generator/` y `frontend/`, pero esto **no sustituye** comprobar `_compute_hash_for_backend_nautilus()`: un cambio aparentemente inocente podría introducir imports/superficies indirectas o scripts con efectos secundarios. El snapshot de `code_hash` es una evidencia necesaria, no un permiso para tocar archivos.

### 7.3 Procedimiento de baseline de solo lectura

**Solo si el entorno es aislado o es seguro leer sin interferir con un build productivo:**

```bash
# Desde la raíz del checkout de trabajo (nunca sobre procesos productivos en escritura):
.venv-nautilus/Scripts/python.exe -B -c \
  "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"

# Sintaxis ilustrativa tomada de CLAUDE.md; adaptar a plataforma local y verificar API:
.venv-nautilus/Scripts/python.exe -B -c \
  "from backend_nautilus.backtest.cache import check_nautilus_cache_coverage; r=check_nautilus_cache_coverage('YYYY-MM-DD','YYYY-MM-DD'); print(r.resolved_context.code_hash); print(r.uncovered_dates)"
```

Registrar en `docs` de la unidad (o artefacto del harness fuera de data productiva):

```json
{
  "baseline_commit": "<SHA real>",
  "cache_code_hash": "<hash o UNKNOWN>",
  "cache_schema_version": "<valor o UNKNOWN>",
  "cache_coverage": "<ventana/días o UNKNOWN>",
  "cache_data_path": "<ruta redacted o UNKNOWN>",
  "cache_storage_bytes": "<bytes o UNKNOWN>",
  "build_active": "true|false|unknown",
  "source": "inspección de solo lectura",
  "writes_to_cache": 0
}
```

Si la cobertura no se puede leer con garantías, **no ejecutar scans agresivos** ni inventar datos. Comparar hash del código en otro checkout del mismo commit, y clasificar cobertura como `UNKNOWN`. Nunca usar la falta de medición como motivo para rebuild.

### 7.4 Gate final de cada merge

1. Comprobar que el diff no toca ninguno de los paths hasheados ni el schema/version de caché ni `BacktestConfig`.
2. Verificar `code_hash` pre/post bajo el mismo intérprete y fuente, si es seguro.
3. Comprobar que no hay nuevas escrituras a directorio de caché/datos y que un test de contrato **niega** importaciones desde componentes Generator nuevos hacia `backend_nautilus.backtest.cache_build_core`, builders, o comandos de reconstrucción.
4. Comparar una muestra de fixtures/snapshots de Cribado de **solo lectura o sintéticos** con mismos datos y YAML (modo OFF), donde los resultados deben ser idénticos.
5. Si algo no coincide: **rechazar la unidad, rollback solo de sus archivos de trabajo, investigar**, jamás regenerar caché para «hacer pasar» el test.

### 7.5 Única excepción: proceso formal de autorización del propietario

Si, pese a todo, aparece un beneficio fundamental que exija cambiar Nautilus/cache:

```text
STOP: CAMBIO DE SUPERFICIE HASH PROTEGIDA

- Requisito de negocio:
- ¿Por qué no se puede resolver solo en Generator?:
- Archivo(s) exactos a editar:
- Impacto en codigo/actors/schema:
- Hash actual:
- Hash previsto / necesidad de medir:
- Días de caché potencialmente inválidos:
- Tamaño actual (GB) o UNKNOWN:
- Estimación conservadora de rebuild (incluye referencia de 4–5 días usuario):
- Estrategia reversible / backup de datos:
- Alternativa que preserva caché:
- Pruebas de equivalencia que fallan/pasan:
- Solicitud explícita al propietario: AUTORIZAR o RECHAZAR.
```

**Esperar la decisión.** Ni un «OK» general al plan ni la instrucción «implementa mejoras» equivale a autorización para perder el cache de 4–5 días. La aprobación debe referirse a ese impacto concreto.

---

## 8. Pruebas y criterios de aceptación transversales

### 8.1 Tests por capa (en repositorio de trabajo aislado)

| Capa | Casos obligatorios | Lo que NO debe ocurrir |
|---|---|---|
| Hypothesis | 4 arquetipos, brief no confiable, impedimentos de catálogo, falsificación, same-thesis | Introducir indicadores inexistentes o romper intención sellada |
| Typed output | JSON incorrecto, operador invalido, type mismatch, NaN/Inf/bool numérico, round trip, salida legacy | Ejecutar YAML semánticamente distinto del aprobado |
| Iterator | fail_provider, fail_parse, fail_validate, duplicate, stop/pause, paciencia, budget, restart | Contar errores técnicos como edge o perder contadores |
| Memory | SCREENING vs VALIDATED vs UNKNOWN, fecha/contexto, datos históricos sin campos | Renombrar SCREENING como VALIDATED o premiarlo por PF aproximado |
| Replay association | Mismatch de YAML/economics/fecha/strategy ID, ausencia de receipt, rejection | Declarar APPROVED con validación incompleta |
| API/UI | recuperación tras F5, historial, selección rápida, concurrencia/race, estados vacíos | Mostrar resultado de run A dentro de run B |
| CLI | preflight equivalente, `submit` retirado, `--help`, rutas seguras, DB explícita | Usar Legacy o lanzar Campaigns |
| Compatibilidad | AUTO existente, LLM clásico, milestone, YAML legacy | Variar arbitrariamente el criterio SCREENING o schema del motor |
| Seguridad | prompt injection, secrets in logs, nombres/rutas traversal, SQL race, large prompts | Escribir fuera de rutas autorizadas |
| Cache | hash y coverage pre/post, ausencia de escritura | Reconstruir/invalidate/stale el cache |

### 8.2 Comandos orientativos de pruebas existentes

Verificar intérprete, `pytest.ini`, checkouts y scripts vigentes **antes de ejecutar**. Estas son instrucciones de referencia, no una orden de correr jobs productivos:

```bash
# Backend Generator: seleccionar tests focalizados primero.
python -m pytest backend/tests/generator -q

# Suites en tests/ raíz que quedan fuera de pytest.ini por defecto.
python -m pytest tests -q

# Frontend: desde frontend/; seleccionar tests focalizados.
npm test -- --run

# Nautilus: SOLO en entorno aislado y cuando las pruebas no alteren cache real.
.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests -q
```

**En RTB Flow:** `pytest.ini` tiene `testpaths=backend/tests`; `pytest` a secas no cubre Nautilus ni `tests/` raíz. La suite Nautilus completa puede leer recursos reales; si no se ha validado el aislamiento, usar únicamente tests focalizados de interfaces con dobles y explicar que la suite completa no se ejecutó. Respetar prohibición de builds del `CLAUDE.md` del checkout. No instalar paquetes sin autorización.

### 8.3 Golden tests que deben crear antes de refactorizar

- **Golden run básico (feature flags OFF):** mima un LLM fijo (fake), YAML idéntico, idéntico filtro/resultado de worker inyectado, misma secuencia de estados y costo registrado.
- **Golden YAML:** una estrategia generada por esquema nuevo compila al mismo significado del loader actual; `raw_sha256` se preserva desde la exportación, sin inferir que diferentes serializaciones sean iguales.
- **Golden Cribado:** para fixture local, ambos caminos llevan exactamente las mismas entradas/config al worker existente.
- **Golden Replay:** `prepare-replay` y promoción siguen exigiendo `VALIDATED`, ventana completa, economics y filtros; ningún nuevo flag puede omitir la validación de frescura.
- **Golden Campaign boundary:** mock/spy sobre API de Campaigns y Robustez que **falla** si alguna acción del Generador las invoca; el único artefacto permitido es exportación.
- **Golden cache:** hash sin cambios bajo el mismo código fuente salvo modificaciones propias de Generator que no afectan hash.

### 8.4 Medición A/B antes de declarar mejora

Diseño experimental de software, no backtest de trading:

- Congelar conjunto de casos, snapshots del catálogo, versiones de prompt, reglas y provider (usar fake para equivalencia; proveedor real solo con permiso/costo declarado).
- Baseline vs variante comparados con mismos casos, mismos límites, mismo validador y reporting; repetir fixtures deterministas.
- Reportar intervalo de incertidumbre cuando el tamaño de muestra sea pequeño; no concluir superioridad de una corrida aislada.
- Ponderar la calidad YAML/semántica, diversidad de tesis y costo; mantener financieros como datos externos **observados** de Replay si existen.
- **Si no mejora o se degrada** el conjunto holdout, no activar por defecto la mejora. Preservar feature flag OFF.

### 8.5 Tratamiento de resultados históricos

Migrar con enfoque **expand-and-contract** sin contrato roto:

1. Añadir campos nuevos `nullable`/JSON versionados; mantener lectores antiguos.
2. No sobrescribir `run_id`, `strategy_id`, `candidate_id`, `yaml_content`, `fitness_json`, recibos o `result_class` existentes.
3. En datos antiguos sin información, devolver `unknown` en vez de calcular valores por defecto que parezcan reales.
4. Probar rollback del código con nueva tabla/columna presente; no borrar columnas en el mismo release.
5. No abrir SQLite productivo en pruebas; usar copia con WAL coherente bajo procedimiento de snapshots que ya existe, o DB temporal generada.
6. Documentar que «volví a cargar la página» no puede desencadenar nuevos replays ni duplicar ejecuciones.

---

## 9. Estrategia de versionado, despliegue y rollback

### 9.1 Feature flags propuestos

```yaml
# Config exclusiva de Generator; NO añadir a BacktestConfig de Nautilus.
generator_features:
  exploration_progress_v1: false
  memory_evidence_tiers_v1: false
  hypothesis_planner_v1: false
  structured_strategy_draft_v1: false
  hypothesis_critic_v1: false
  research_record_v1: false
  quality_dashboard_v1: false
  unified_cli_v1: false
```

**Nota:** Son nombres propuestos, no campos existentes. El harness debe elegir un mecanismo compatible con `LLMRunConfig` y `DesignerConfig` actual, sin duplicar defaults ni romper runs históricos. La ausencia de una flag equivale a OFF. No pasar estos campos a Nautilus ni incorporarlos a cache config.

### 9.2 Rollout progresivo

1. **Solo lectura / baseline**: inspección y registros de contrato, cero cambios.
2. **Flags OFF**: fusionar código con tests y sin alteración del comportamiento productivo. Mantener versión previa del frontend/CLI disponible para rollback.
3. **Ensayo sintético**: activar por unit test/fixture en checkout aislado; comparar contra baseline.
4. **Ensayo controlado con provider real (solo si el propietario lo autoriza)**: presupuesto explícito, ventana de ejemplo y datos aislados; evitar sobreescribir memoria productiva.
5. **Activación selectiva manual**: una función cada vez; volver a OFF si suben errores o baja validez/fiabilidad.
6. **Despliegue productivo**: separado de este plan, exige autorización concreta, ventana de cambio, estado de supervisor/cache y rollback.

### 9.3 Protocolo de rollback

- Feature flag OFF recupera ruta anterior; nuevos campos son ignorables por lectores anteriores.
- Si hay failure en migración SQLite, detener release y restaurar **solo DB de test**; DB productiva solo con procedimiento de backup/restore aprobado.
- Si un test de hash muestra cambio en Cribado, **NO** intentar compatibilizarlo reconstruyendo cache. Revertir el cambio o detenerse y pedir permiso.
- Los artefactos YAML exportados son inmutables y no deben ser reescritos durante rollback.

---

## 10. Seguridad, fiabilidad y límites operativos

- **Brief no confiable:** el usuario puede escribir ideas y preferencias, pero no sobreescribe presupuesto, schemas, gates, indicadores, tooling ni permisos. Conservar `format_untrusted_strategy_brief()` y `StrategyIntent` sellado.
- **Aislamiento de providers:** cualquier cambio LLM se hace en adapter de Generator; no cambia los defaults/contratos del AI Analysis Engine.
- **Tokens y gasto:** presupuestar llamadas del planner, designer, repair y critic de manera global por run, con costo incluso de respuestas inválidas. No ocultar gastos de reintento; el techo económico puede ser aproximado por facturación tardía: declarar límites entre requests.
- **No código dinámico:** no hacer `eval`, `exec` ni ejecución de código provisto por modelos. Solo YAML validado según contrato existente.
- **Filesystem:** nunca usar `name` o `strategy_id` en rutas sin sanitización y contención. Hashes y nombres de salida portables; prohibir symlink/traversal.
- **Logs:** eliminar API keys/secretos, contraseñas, credenciales y headers; restringir tamaño de `raw_response_excerpt` y retención. No exponer razonamiento interno del modelo que el proveedor no haya transmitido.
- **Concurrencia:** reutilizar los mecanismos existentes de worker/subprocess, locks, storage y recuperación; no crear una cola independiente. El generador ha tenido carreras de rehidratación y workers interrumpidos: todas las unidades deben probar esos casos.
- **No-data:** si falta histórico/catálogo/frescura/evidencia, estado `UNKNOWN` o rechazo por contrato según gate, nunca `PASS` por omisión.
- **No OOS leakage:** el Generador no consulta fechas reservadas de Campaigns, no recupera resultados OOS para adaptar prompts y no ejecuta un lookahead en ese período.
- **No live trading:** cero conexión de IA al motor de señales en tiempo real, cero autorización de mainnet/paper/testnet y cero intervención en supervisor.

---

## 11. Repositorios externos: qué adaptar, qué NO copiar, y evidencia consultada

**Regla de licencias y mantenimiento:** Todo código de terceros requiere revisión de licencia de su versión/commit, copyright, restricciones de distribución, dependencias, seguridad y tests antes de copiar. **Preferir patrones arquitectónicos e implementaciones propias pequeñas** en lugar de copiar bloques. Las rutas concretas aquí fueron consultadas cuando se indica; si una ruta cambia, buscarla de nuevo antes de implementar. No incluir `git clone` automático en el pipeline. La licencia de un repositorio **no** se infiere por el nombre ni por tener README público.

| Repo | Código/documento de referencia | Qué se reutiliza conceptualmente | No implementar/copiar |
|---|---|---|---|
| [RD-Agent](https://github.com/microsoft/RD-Agent) | [`rdagent/core/proposal.py`](https://github.com/microsoft/RD-Agent/blob/main/rdagent/core/proposal.py): clase `Hypothesis`; [`rdagent/app/qlib_rd_loop/factor.py`](https://github.com/microsoft/RD-Agent/blob/main/rdagent/app/qlib_rd_loop/factor.py) | Descomponer hipótesis, propuesta, experimento y feedback (M2) | No portar el loop RD-Agent entero ni su entorno Qlib |
| [DSPy](https://github.com/stanfordnlp/dspy) | [`dspy/teleprompt/gepa/gepa.py`](https://github.com/stanfordnlp/dspy/blob/main/dspy/teleprompt/gepa/gepa.py) y documentación GEPA | Optimización empírica de prompts con feedback no financiero (M5) | No usar PnL IS/Cribado como reward; no depender de DSPy en producción sin benchmark |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | [`tradingagents/memory/__init__.py`](https://github.com/TauricResearch/TradingAgents/blob/main/tradingagents/memory/__init__.py) y sus `log/settlement/reflection` cuando existan | Razonamiento crítico y distinción decisión vs resultado posterior (M6) | No añadir un comité multiagente ni decisiones de trading en vivo |
| [Qlib](https://github.com/microsoft/qlib) | [`qlib/workflow/recorder.py`](https://github.com/microsoft/qlib/blob/main/qlib/workflow/recorder.py): `Recorder` | Identidad, métricas, artefactos/experimentos comparables (M4) | No montar MLflow/Qlib para sustituir SQLite actual |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | [`docs/recursive-analysis.md`](https://github.com/freqtrade/freqtrade/blob/develop/docs/recursive-analysis.md) y sus docs lookahead | Idea de pruebas de calentamiento y de leakage; revisar auditoría propia (M6) | No reemplazar Nautilus ni meter OOS/robustez en Generator |
| [Evidently](https://github.com/evidentlyai/evidently) | [`README.md`](https://github.com/evidentlyai/evidently/blob/main/README.md) / API de evaluaciones | Métricas de calidad LLM y cambios de distribución de outputs (M7) | No instalar plataforma de monitorización completa por defecto |
| [AlphaAgent-Quant](https://github.com/YtyNolan/AlphaAgent-Quant) | Repo/README y su enfoque Idea/Factor/Eval; ruta específica no verificada en este análisis | Separar idea, composición y evaluación (M2) | No dar rutas de código inventadas ni portar factores no representables por YAML |
| [Calibrain Harness](https://github.com/zadescoxp/calibrain-harness) | Repositorio catalogado; arquitectura de evidencia a contrastar antes de copiar | Registrar incluso hipótesis descartadas (M7) | No portar Bybit/testnet ni reemplazar ejecución Nautilus |
| [Instructor](https://github.com/instructor-ai/instructor) | Documentación del proyecto; API/rutas exactas por verificar en spike | Ideas de respuesta estructurada con validación y retries (M3) | No depender de esta librería salvo prueba comparativa; no reemplazar providers comunes |

### 11.1 Clasificación del catálogo original de 28 repositorios para ESTA tarea

**No confundir «potencial para RTB Flow» con «prioridad para Generator LLM».** Los 28 están en `MASTER_REPOSITORIOS_TRADING.md`; esta es la decisión del alcance actual:

| ID | Repositorio | Acción en proyecto de mejora del Generator |
|---|---|---|
| R01 | TensorTrade | No incorporar; RL es otra línea de investigación |
| R02 | Vibe-Trading | Referencia futura de UX/herramientas, no prioridad de core |
| R03 | TradingView Indicator for AI Agents | No; no reemplazar el catálogo/fuente de datos del Generator |
| R04 | Order Flow Screener | Solo comparación de conceptos, no copiar indicadores nuevos |
| R05 | Calibrain Harness | Inspiración de trazabilidad exploratoria M7 |
| R06 | Temporal Fusion Transformer | No; predicción de precios fuera de scope |
| R07 | NautilusTrader | Se conserva motor canónico existente; NO editar |
| R08 | Qlib | Idea de registro experimental M4 |
| R09 | RD-Agent | Inspiración principal M2 |
| R10 | GS Quant | No requerido |
| R11 | CSP Point72 | No requerido: no refactor de streams/event engine |
| R12 | ArcticDB | No: no sustituir persistencia |
| R13 | CCXT | No: no crear nuevas conexiones de mercado |
| R14 | Kronos | No: modelo predictivo distinto |
| R15 | TradingAgents | Inspiración de crítico/reflexión M6 |
| R16 | AI Hedge Fund | No: decisiones de portafolio ajenas al Generador |
| R17 | Daily Stock Analysis | No: análisis diario ajeno al Generador |
| R18 | Fincept Terminal | No: terminal UX externo |
| R19 | AI Berkshire | No: valoración fundamental ajena al Generador BTC scalping |
| R20 | OpenBB | No: proveedores de datos fuera de alcance |
| R21 | Freqtrade | Referencia conceptual de auditorías; no portar backtester |
| R22 | Hummingbot | No: ejecución de bots fuera de alcance |
| R23 | QuantStats | Sin necesidad en Generator; motor de robustez ya separado |
| R24 | Evidently | Métricas LLM M7, opcional |
| R25 | PyTorch Forecasting | No: entrenamiento de modelos fuera de alcance |
| R26 | DSPy | Benchmark/control de prompts M5, opcional |
| R27 | Mem0 | No ahora: primero corregir autoridad de memoria existente |
| R28 | py-spy | Solo diagnóstico externo si el profiling del Generador lo justifica |

### 11.2 Política de extracción de código de terceros

Para cada fragmento externo propuesto, el agente debe producir ficha:

```text
Repository + URL + commit + path + licencia verificada
Función original: qué contrato realmente implementa
Componente RTB Flow receptor: qué contrato tiene hoy
Diferencias: datos, salida, state, dependencia, concurrencia
Estrategia: inspiración / wrapper / traducción limpia / copia con atribución si permitida
Tests de compatibilidad / rollback / performance / seguridad
Riesgo: cambio en hash cache? No debería
Resultado de spike: ADOPTAR / NO ADOPTAR / SEGUIMIENTO
```

**No agregar un repositorio externo completo por apariencia de sofisticación.** La mejora debe demostrar beneficio medible en las evaluaciones del Generador.

---
## 12. Mapa de riesgos por mejora (prohibir scope creep)

| Mejora | Riesgo de regresión | Riesgo de caché si se respeta el alcance | Mitigación |
|---|---|---|---|
| M1 | Alto: cambia interpretación de progreso y memoria | **Ninguno previsto** | Contract tests `SCREENING` vs `VALIDATED`, flags, rollback |
| M2 | Medio: añade llamadas y estado al loop | **Ninguno previsto** | Planner opt-in, solo `backend/generator/`, fake LLM |
| M3 | Alto: transformaciones YAML pueden cambiar semántica | **Ninguno previsto** | Round-trip, schema parity, raw hash, fallback legacy |
| M4 | Medio: SQLite/recibos/exports | **Ninguno previsto** | Proyecciones read-only y migración aditiva, no Campaign writes |
| M5 | Bajo si offline; medio si se integra provider | **Ninguno previsto** | Benchmark aislado, sin installs productivas |
| M6 | Medio: rechazo excesivo de hipótesis válidas | **Ninguno previsto** | WARNING por defecto, error solo reglas demostrables |
| M7 | Bajo–medio: UI/historial/concurrencia | **Ninguno previsto** | Read-only, tests race, no nuevos jobs |
| M8 | Alto: contrato de admisión/UI/CLI | **Ninguno previsto** | Normalizador, tests de paridad, no `BacktestConfig` |

**«Ninguno previsto» no es garantía absoluta:** si el diff resultante toca una superficie hasheada o cambia un resultado cacheado, el workstream se detiene; no se rebaja el gate por estar clasificado como bajo riesgo.

### 12.1 Errores de planificación que el harness debe rechazar

**Rechazar como NO CONFORME** una propuesta que:

- Agregue Monte Carlo/Optuna/WFO/OOS/DSR/PBO al loop de Generator.
- Haga que el Generator llame al driver de Campaigns o avance automáticamente stages.
- Reemplace el YAML por un DSL diferente o exija codificación Python personalizada del LLM para cada estrategia.
- Añada indicadores nuevos en `backend_nautilus/indicators/` para satisfacer el planner.
- Modifique `BacktestConfig`, `actor_planner`, registries o cache-builder como parte de las ocho mejoras.
- Cambie `fitness_score=0` de screening por un pseudo-PnL ordenable.
- Recalifique `SCREENING` como `VALIDATED` por un prompt, una etiqueta de UI o un export.
- Reetiquete filas históricas sin recibo como aprobadas.
- Importe memorias de Campaigns sin dueño/ventana/economics/authority vinculados.
- Trate un `GET` de Campaigns o una asociación por hash como orden de ejecutar su pipeline.
- Ejecute backtest/Cribado/Replay real en pruebas sin confirmar datos, worker/caché y autorización.
- Instale frameworks externos completos sin licencias/dependencias/coste/benchmark.
- Exija un rebuild o borrado de caché sin medir impacto y obtener **autorización específica nueva**.

---

## 13. Plan de verificación de integración con los otros módulos: **solo lectura**

Aunque el alcance de implementación es solo Generator, el harness debe **entender** las fronteras para preservar acoplamiento. No cambiar un servicio externo para que pase el test: si falla la integración, registrar un issue futuro y considerar adaptador exclusivamente en Generator.

### 13.1 Backtester Nautilus

- Confirmar que la ruta de Cribado actual sigue `backend_nautilus/generator/nautilus_batch_worker.py` / cache existente; sin import directo en el nuevo Planner.
- `result_class=SCREENING` siempre declarado en iteración; PnL aproximado no es prueba de rentabilidad.
- Un candidato final puede someterse al **Replay Nautilus fresco existente** por acción del usuario, con fuente de verdad de ventana/economics/filtros del run dueño.
- `result_class=VALIDATED` describe la clase de fidelidad, **no sustituye** verdict `replay_approval=APPROVED`.
- Verificar el YAML contra los *loaders* efectivos sin editar `backend_nautilus/signals/*`.
- No añadir flags de investigación LLM al CLI `run_backtest_nautilus.py` ni a su config.

### 13.2 Módulo independiente Robustez

- Verificar que la suite de análisis vive en `backend_nautilus/analysis/` y sus endpoints en `backend_nautilus/api/robustness_routes.py`.
- El Generator puede mostrar un enlace informativo a evidencia **si existe un binding verificable desde el lado Generator**. No crear ese vínculo inventando un `passed` de WFO/PBO o suplantando recibos.
- No lanzar jobs, no importar su router, no agregar `robustness.py` al worker LLM, no mover sus métricas al `fitness` de Cribado.

### 13.3 Campaigns

- Verificar contrato de **importación**: `scripts/run_campaign.py import-yaml` exige bytes YAML exactos, `expected-sha256`, `strategy-id`, `brief` y DB explícitos; **no ejecuta la campaña**.
- Verificar separación de identidad: versión YAML y configuración/brief son distintas; las evaluaciones no se heredan por misma estrategia cuando cambian economics/ventanas.
- Campaigns tiene autorizaciones/candidate states, control de parámetros, OOS reservado y su propio driver. No introducirlos en el workflow del Generator.
- Un manifiesto Generator puede incluir `strategy_id`, hash exacto y referencia al recibo del Generador, pero **no sustituye** un `StrategyBrief` Campaigns ni autorización del propietario.
- El usuario conserva la acción de seleccionar qué estrategia se exporta y cuándo va a Campaigns. No proponer «botón ejecutar campaña» en esta fase.

### 13.4 AI Analysis Engine y supervisor

- Los cambios de prompts/LLM y defaults deben limitarse a Generator; no tocar `backend/ai_analysis/` ni sus proveedores compartidos sin análisis de consumidores y permiso adicional.
- No parar/reiniciar supervisor, recorder, web UI productiva ni workers en ejecución; pruebas de estado con fakes o checkout aislado.

---

## 14. Contratos de datos y ejemplos de uso esperados (NO productivos)

### 14.1 Entrada del usuario (representación de investigación)

```json
{
  "strategy_brief": "Evaluar compra tras absorción vendedora y recuperación de VWAP",
  "run_config": {
    "direction": "LONG",
    "trigger_timeframes": ["5m", "15m"],
    "context_timeframes": ["1h", "4h"],
    "indicator_filters": {"modules": ["general", "orderflow"], "families": null},
    "date_from": "<IS_START>",
    "date_to": "<IS_END>",
    "fitness_targets": {"min_pf": 1.1, "min_trades": 20},
    "sizing_mode": "fixed_usd",
    "sizing_params": {"fixed_usd_amount": 250}
  },
  "designer": {"provider": "<EXISTING_PROVIDER>", "model": "<VALID_MODEL>",
               "max_budget_usd": 2.0, "target_passed": 1}
}
```

**Es un boceto de input, no un request listo para enviar.** El harness debe validar y completar todos los campos **obligatorios** contra `buildLLMRunBody`, `LLMRunConfigBody` y `DesignerConfig`; no inventar defaults ni dates. Los placeholders deben permanecer placeholders.

### 14.2 Salida interna propuesta (hipótesis)

```json
{
  "schema_version": 1,
  "thesis_id": "H-001",
  "title": "Absorción de venta y recuperación de VWAP",
  "mechanism": "Presión agresiva vendedora no consigue desplazar el precio y se recupera una referencia",
  "market_condition": "Contexto de negociación con VWAP relevante",
  "expected_behavior": "Señal LONG solo cuando condiciones permitidas convergen",
  "falsification_condition": "Persistencia de venta/agresión y rechazo del nivel recuperado",
  "direction": "LONG",
  "horizon": "scalping",
  "archetype": "mean_reversion_rejection",
  "indicator_requirements": ["<EXACT_ALLOWED_KEY_A>", "<EXACT_ALLOWED_KEY_B>"],
  "novelty_rationale": "La ficha se compara con fingerprints de otras tesis",
  "risks": ["Señal infrecuente", "Datos no verificados"],
  "provenance": {"run_id": "<RUN_ID>"}
}
```

Los nombres `EXACT_ALLOWED_KEY_*` **nunca se envían al worker**. Se sustituyen únicamente por claves que existan y sean operables en el snapshot del catálogo actual; el validador falla cerrado si no.

### 14.3 Salida al propietario (reporte de candidatura)

```json
{
  "candidate_id": "<GENERATOR_ID>",
  "hypothesis": {"title": "...", "falsification_condition": "..."},
  "yaml": {"raw_sha256": "<HASH_EXACTO>", "available_to_export": true},
  "generation_quality": {"schema_valid": true, "semantic_valid": true},
  "screening": {"class": "SCREENING", "candidate": true},
  "replay": {"class": "VALIDATED", "operator_filters": "APPROVED"},
  "campaigns": {"status": "NOT_STARTED_BY_GENERATOR"},
  "notes": ["No hay Monte Carlo/OOS en Generator", "El usuario decide envío a Campaigns"]
}
```

**Los estados son ilustrativos**. En realidad el backend rellena únicamente campos respaldados por recibos y puede devolver `UNKNOWN`. El LLM nunca puede producir él mismo `VALIDATED` o `APPROVED` como autoridad.

---

## 15. Matriz detallada de entregables para el constructor

| Paquete | Artefactos esperados | Test obligatorio | Permiso de despliegue |
|---|---|---|---|
| WU-00 Baseline | `ARCHITECTURE_AND_CACHE_BASELINE.md`, matriz de contracts/hashes | Lectura sin side effects | No |
| WU-01 M1 | `exploration_progress.py`, cambios acotados iterator/memory/UI, reporte de autoridad | Repro del `fitness_score`, memoria tiers, stop/patience | No |
| WU-02 M5a | Suite eval synthetic, manifests, baseline A/B | Reproducibilidad y sin conexión a mercado | No |
| WU-03 M2 | `hypothesis.py`, `hypothesis_planner.py`, fixtures y UI opt-in | Catálogo/brief/hypothesis provenance | No |
| WU-04 M3 | `structured_contract.py`, compilador a YAML + adapter provider | Equivalencia loader/validator, fallback | No |
| WU-05 M6 | `hypothesis_critic.py`, reglas y display | Falsos positivos, WARNING, budgets | No |
| WU-06 M4 | ResearchRecord read-only, API/manifest export | Hashes, receipts, datos ausentes, no Campaign calls | No |
| WU-07 M7 | Quality panel, report JSON/MD, tests UI | Races, unknown, coste, diversidad | No |
| WU-08 M5b | Informe spike DSPy/Evidently, decisión ADR | Holdout vs baseline, costo, no cache | No |
| WU-09 M8 | Config shared mapping, CLI updates, docs/tests | Web/CLI parity, `submit` retirado | No |
| WU-10 Final | Informe independiente de revisión, diff y hashes pre/post | Todos los gates correspondientes | **Requiere aprobación futura** |

### 15.1 Plantilla del reporte de cada work unit

```markdown
# WU-XX — Verificación

- Baseline commit / current commit:
- Paths modificados:
- Paths fuera de alcance tocados: ninguno (o STOP)
- `code_hash` pre/post / razón si UNKNOWN:
- Caché bytes/días alterados: 0
- Tests RED antes de implementar (log):
- Tests GREEN posteriores (log):
- Tests de contrato YAML/Nautilus:
- Tests de UI/CLI:
- Dependencias/ licencias nuevas: ninguna (o inventario verificado)
- Comparación funcional con feature flag OFF:
- Métricas A/B del feature flag ON:
- Riesgos residuales, con evidencia:
- Revisor independiente:
- Resultado: PASS / BLOCKED / NEEDS_OWNER_APPROVAL
- Próximo work unit seguro:
```

### 15.2 Política de terminación de cada unidad

La unidad solo se considera `DONE` si: su prueba de aceptación está verde, ningún test previo relevante retrocedió, feature OFF conserva contrato, evidencia se publica y `code_hash`/datos cacheados permanecen intactos. Si no se pueden ejecutar pruebas por falta de datos/venv, el resultado es `BLOCKED/PARTIALLY_VERIFIED`, **no `DONE`**.

---

## 16. Instrucción lista para entregar a Codex / harness (copiar este bloque)

> Actúa como arquitecto y aplicador de cambios de RTB-Flow. Debes ejecutar el documento `RTB_FLOW_LLM_GENERATOR_IMPROVEMENT_MASTER_PLAN.md` con el **único objetivo de mejorar el Generador LLM**. Antes de escribir código, inspecciona `CLAUDE.md` y los contratos **del HEAD actual**, y produce un plan WU-00 con estado del código y caché. No implementes mejoras de Backtester, Robustez, Campaigns, AI Analysis Engine, indicadores, motor de señales, supervisor ni trading real. Esos módulos son **dependencias de solo lectura** para verificar que tu refactor no los afecte.
>
> **El caché del Cribado representa 4–5 días de construcción y es intocable por defecto.** No edites código hasheado, `BacktestConfig`, `CACHE_SCHEMA_VERSION` ni artefactos cacheados. Si necesitas hacerlo, DETENTE y pide permiso explícito con el impacto calculado; nunca reconstruyas/borras automáticamente. No tomes la aprobación global del plan como aprobación de invalidación del caché.
>
> Trabaja por pequeñas unidades (WU-00, WU-01, etc.) y con feature flags OFF por defecto. Implementa tests que reproduzcan problemas antes de corregirlos. Mantén el YAML canónico, la validación existente, `SCREENING` como criba de señales, Replay Nautilus fresco con filtros del propietario y selección humana antes de Campaigns. No introduzcas Monte Carlo, OOS, WFO ni pruebas de robustez en el loop del Generador; no ejecutes Campaigns. Reutiliza primero clases/rutas propias. Si una idea de RD-Agent, DSPy, TradingAgents, Qlib, Freqtrade, Evidently, AlphaAgent o Instructor resulta útil, adapta **el patrón o un componente mínimo**, después de verificar licencia, versión, dependencias y tests. No clones frameworks enteros por defecto.
>
> Entrega para cada work unit: diff, tests, pruebas de integración y ausencia de cambios de caché; bloquea la tarea si no puedes demostrar compatibilidad. Solo después de pasar el benchmark y la revisión independiente sugiere activar alguna mejora. No despliegues, reinicies servicios ni ejecutes live/tests productivos sin una autorización separada.
>
> Comienza por WU-00 y presenta su reporte de riesgos y pruebas; avanza a las unidades autorizadas sin modificar los módulos fuera de alcance.

---

## 17. Criterios de decisión del propietario

| Pregunta | Respuesta por defecto |
|---|---|
| ¿Dónde se generan hipótesis y YAML? | Generador LLM |
| ¿Dónde se hace Cribado? | Nautilus Cribado ya existente, sin regenerar caché |
| ¿Dónde se aplican filtros de rendimiento para presentar finalistas? | Replay Nautilus fresco y veredicto del Generador según filtros del usuario |
| ¿Dónde se hacen Monte Carlo, WFO, OOS, sensibilidad y stress? | Módulo Robustez / Campaigns (separados) |
| ¿Quién decide enviar un YAML a Campaigns? | Propietario |
| ¿Cambiar `code_hash`? | **NO; detenerse y pedir autorización explícita e informada** |
| ¿Modificar otros módulos para facilitar la nueva generación? | NO en este proyecto; documentar necesidad futura |
| ¿Cambiar AI Analysis Engine o proveedores globalmente? | NO; adapters exclusivos de Generator |
| ¿Activar funciones nuevas inmediatamente? | NO; flags OFF hasta benchmark y permiso |
| ¿Instalar frameworks completos de GitHub? | NO; spike aislado y licencia/beneficio primero |
| ¿En qué orden? | M1 → M5a → M2 → M3 → M6 → M4 → M7 → M5b → M8 |

---

## 18. Fuente de verdad y documentación que debe conservarse alineada

### 18.1 RTB Flow actual

- [`CLAUDE.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/CLAUDE.md) — **reglas operativas, caché, arquitectura y límites**. Prioridad máxima al leerlo desde HEAD actual.
- [`docs/LLM_GENERATOR.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/LLM_GENERATOR.md) — loop, arquetipos, APIs, memoria, providers, prompt y UI.
- [`docs/SCREENING_SELECTION_AUDIT.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/SCREENING_SELECTION_AUDIT.md) — semántica del ranking de Cribado (no financiero).
- [`docs/NAUTILUS_STATUS.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/NAUTILUS_STATUS.md) — contrato del motor canónico, límites Depth/L2, fidelity gates.
- [`docs/NAUTILUS_BACKTESTER_USAGE.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/NAUTILUS_BACKTESTER_USAGE.md) — modos Cribado/Replay, resultados y fidelity.
- [`docs/STRATEGY_PROMOTION_WORKFLOW.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/STRATEGY_PROMOTION_WORKFLOW.md) — autoridad de promoción (no alterar).
- [`docs/PASO6_ROBUSTNESS_PLAN.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/PASO6_ROBUSTNESS_PLAN.md) — módulo separado de robustez, solo compatibilidad.
- [`docs/CAMPAIGN_PIPELINE.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/CAMPAIGN_PIPELINE.md), [`docs/CAMPAIGN_EXECUTION.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/CAMPAIGN_EXECUTION.md), [`docs/CAMPAIGN_PARAMETER_APPROVAL.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/CAMPAIGN_PARAMETER_APPROVAL.md) — contratos Campaigns, solo lectura.
- [`docs/GENERATOR_REPLAY_RECOVERY.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/GENERATOR_REPLAY_RECOVERY.md) — recibos, recuperación tras reinicio, asociación.
- [`docs/LOOKAHEAD_AUDIT.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/LOOKAHEAD_AUDIT.md) — auditoría independiente existente.
- [`docs/GENERATOR_COMPARISON.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/docs/GENERATOR_COMPARISON.md) — comparación previa; **algunas recomendaciones allí ya se implementaron**, comprobar en código.
- [`manual/MANUAL_YAML.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0/blob/master/manual/MANUAL_YAML.md) — formato conceptual; resolver divergencias contra loader/validator canónico.
- [`MASTER_REPOSITORIOS_TRADING.md`](https://github.com/ramtraderbook/RTB-Flow-v1.0) — catálogo del proyecto ChatGPT, no asumir que existe dentro de este repo privado.

### 18.2 Alcance de la investigación y evidencia

Este documento procede de una **inspección estática y lectura directa de archivos del repositorio privado** más el catálogo maestro del proyecto. No se ha ejecutado un loop LLM real, un Cribado histórico, Replay real, una Campaña, ni un job de Monte Carlo; no se accedió al PC/VPS ni a datos runtime ignorados por Git. Por tanto:

- `implementado` = código/contrato localizado, no prueba de disponibilidad productiva.
- `confirmado` = código/archivo observado, no necesariamente un bug reproducido.
- `riesgo` = hipótesis técnica a confirmar con pruebas antes de editar.
- `PROPUESTO` = nombre nuevo sugerido; verificar que no duplica clases reales.
- `caché intacto` debe demostrarse **en el checkout de implementación**, no inferirse de este documento.

### 18.3 Cambios futuros intencionalmente excluidos

- Mejoras profundas de Campaigns (orquestación, UI, driver, OOS policy, revisiones de gates).
- Mejoras del motor de robustez, Monte Carlo y validadores de rendimiento.
- Nuevos indicadores/actores Nautilus, L2 book/queue/fill y reimplementación de backtest.
- Aprendizaje por refuerzo, TFT/Kronos, nuevos exchanges y datos externos.
- Traspaso totalmente automatizado a Campaigns.
- Paper/testnet/real y mainnet arming.

Todas son posibles iniciativas futuras, **pero no se incluyen en el trabajo del Generador LLM**.

---

## 19. Checklist final «NO ROMPER RTB FLOW»

- [ ] Alcance de implementación limitado a Generator LLM (y sus tests/docs/UI/CLI directos).
- [ ] Módulos Backtester, Robustez, Campaigns, AI Analysis, señales y live **no modificados**.
- [ ] El Cribado reutiliza exactamente el caché existente; sin rebuild/limpieza/escrituras.
- [ ] `code_hash`, `CACHE_SCHEMA_VERSION`, actor plan y `BacktestConfig` intactos.
- [ ] YAML mantiene contrato vigente; compilador nuevo validado contra ambos loaders/validators.
- [ ] Mismas económicas/ventana/sizing/filtros del usuario.
- [ ] `SCREENING` no se etiqueta `VALIDATED`, ni `VALIDATED` como `APPROVED` sin filtros.
- [ ] Replays completos siguen desde ruta Nautilus existente y NO se autoejecutan por la evaluación LLM de cada hipótesis.
- [ ] Budget y uso LLM incluyen planner, repairs, critic y proveedor; no gasto oculto.
- [ ] La memoria no presenta PF de SCREENING como evidencia de edge.
- [ ] Runs históricos y acciones de UI/CLI se conservan sin sobrescribir datos.
- [ ] Exportaciones manuales conservan bytes/hashes y no lanzan Campaigns.
- [ ] Tests de no-regresión en torno a **todas** las fronteras relevantes pasan.
- [ ] Feature flags OFF reproducen el comportamiento original.
- [ ] Revisor independiente verifica diff, cache/hash, test logs y aceptación.
- [ ] Se entrega reporte de seguridad/limitaciones sin prometer rentabilidad.

**Estado final deseado:** RTB Flow mantiene íntegramente sus motores y el caché de Cribado. El Generador LLM gana calidad de hipótesis, fiabilidad de formato, memoria por evidencia, experimentación comparativa y operación uniforme; el usuario sigue seleccionando las estrategias que merecen pasar a Campaigns.

**FIN DE ESPECIFICACIÓN.**

---

# ANEXO V3 — Revisión de 156 repositorios y decisiones consolidadas para el harness

**Fuente canónica de catálogo:** `MASTER_REPOSITORIOS_TRADING_v3(1).md` (156 referencias: R001–R156). Es el archivo completo e incluye los historiales V2 y V1. **Archivos de control para la ampliación V3:** `CATALOGO_FRONTEND_ORDERFLOW_LLM_v3(1).csv`, `CATALOGO_FRONTEND_ORDERFLOW_LLM_v3(1)(2).json` y `NUEVOS_REPOS_FRONTEND_ORDERFLOW_LLM_v3(1).md`. Las versiones V1/V2 son históricas: no son fuentes preferentes de implementaciones nuevas.

**Verificación de consistencia:** las fichas R105–R156 son 52 IDs/52 URLs nuevos sin duplicados en las fichas; las 52 filas del CSV y 52 objetos JSON coinciden en ID y URL. La distribución declarada y confirmada es 12 frontend, 18 order flow, 7 bots y 15 LLM. El total 156 proviene del inventario histórico v2 de 104 más las 52 nuevas. Esta revisión **NO constituye una auditoría profunda de código, licencias, pruebas ni rentabilidad de cada uno de los 156**; se hizo cribado documental completo de las fichas, y comprobación adicional en README/código de los candidatos relevantes mediante GitHub. Ningún paquete externo se instaló y no se ejecutaron benchmarks de producto.

## A. Decisión ejecutiva inalterable

**No hay novena mejora. No hay nuevo motor. No hay autorización para modificar RTB Flow por el solo hecho de recibir este plan.** Se conserva el alcance exclusivo del Generador LLM y sus interfaces específicas. **Nautilus Backtester, Robustez, Campaigns, data capture, signals/indicators, Supervisor y live se inspeccionan únicamente por compatibilidad, NO se modifican**. Ninguna mejora del V3 justifica tocar la superficie `code_hash` de Cribado ni reconstruir los 4–5 días de caché del propietario.

En el texto general del catálogo V3 aparecen referencias a compilar MQL5, agentes que operan brokers y OOS como parte de otras plataformas: **NO trasladar esas funciones a RTB Flow Generator**. El artefacto de producción es exclusivamente su **YAML canónico**; la ejecución de reglas y fills pertenece a Nautilus y los análisis robustos pertenecen a Campaigns, con selección humana entre ambos módulos.

## B. Aportes nuevos aprobados SOLO como diseño y pruebas dentro de las 8 mejoras

### B1. R152 QuantCode-Bench — matriz de calidad de generación (M5a), prioridad 1

- **Código/documentación inspeccionados:** [README](https://github.com/LimexAILab/QuantCode-Bench), `quantcode_bench/reward.py`, `quantcode_bench/generator.py`, `quantcode_bench/judge.py`. El proyecto evalúa cuatro fases: compilación, backtest ejecutable, generación de operaciones y alineación semántica estimada con un juez LLM; compara generación en una vuelta con reparación multi-turno. **El benchmark original es de Backtrader y tareas de diversos mercados; no es una validación del schema RTB ni se debe copiar directamente su dataset/ejecutor a producción.**
- **Implementación exacta para RTB:** extender el harness offline M5a actual, y usar cuatro comprobaciones equivalentes sin llamarlas compile/backtest de Python: `(1) parseable YAML + schema canónico`, `(2) validadores RTB estrictos / reglas semánticas y disponibilidad Cribado`, `(3) señales de entrada observables en fixture/screening sintético, con fuente declarada`, `(4) alineación con el brief mediante checklist determinista; juez LLM opcional, señal advisory solamente`. Las fases 1/2 deben poder ejecutarse sin datos productivos y las 3/4 no pueden conceder promoción.
- **Métricas nuevas diferenciadas:** `first_pass_valid_yaml_rate`, `first_pass_semantic_rate`, `valid_after_one_repair_rate`, `cost_per_valid_yaml`, `cost_per_semantically_valid_yaml`, `unique_thesis_ratio`, `screening_signal_eligible_rate`, `brief_alignment_deterministic_rate`, y `unknown` cuando la fase no se ejecutó. **No usar score PnL de Cribado para elegir ganadores.**
- **A/B obligatorio:** mismo conjunto cerrado de briefs autorizados para BTCUSDT, iguales snapshots de catálogo, configuración, economía y presupuesto, semilla si la API lo admite; comparar `baseline` vs `M2/M3/M6` por exacta procedencia. Separar errores técnicos de calidad: `provider_error`, `parse_error`, `semantic_rejection`, `unsupported_indicator`, `no_signal`, `duplicate`, `candidate`; cada muestra conserva `prompt_version`, modelo y hashes. No importar el conjunto de 400 briefs de acciones/Backtrader como objetivo de optimización directo.
- **Pruebas de aceptación:** (a) mismo YAML inválido se cuenta como parse/schema fail y nunca llega a un worker; (b) estrategia válida sin señales pasa validador pero falla `signals_observed` sin atribuir PnL; (c) dos respuestas diferentes con mismo YAML canónico representan dos llamadas LLM pero un diseño distinto; (d) la reparación cuenta separadamente de first pass; (e) el benchmark funciona completamente con proveedor mock y fixtures fuera de `data/` productivo; (f) no se cambia `code_hash` ni el engine.
- **Archivos para estudiar/alterar:** archivos de M5a ya previstos en el plan; `backend/generator/llm_designer/response_parser.py`, `backend/signals/strategy_validator.py` y `backend_nautilus/signals/strategy_validator.py` son **referencias de contrato**; el `backend_nautilus` canónico es *read-only* en esta tarea. Reutilizar endpoints de Generator de solo lectura cuando existan; si se añade CLI de benchmark, usar `scripts/` bajo namespace Generator y ejecución offline opt-in.

### B2. R153 Strategy Foundry — límite formal entre reparación y rechazo (M3/M6), prioridad 2

- **Fuente inspeccionada:** [README](https://github.com/SolomonBell/strategy-foundry), que describe `ResearchCandidateRepairService`, `ResearchCandidateValidator` y un adaptador a `StrategySpec`/LEAN. No se ha afirmado aquí que tales servicios sean compatibles con RTB YAML ni auditado el motor LEAN del proyecto.
- **RTB ya implementa recuperación de YAML y cambios deterministas**, entre ellos `ResponseParser._normalize_bare_operators`, auto-corrección de módulo contra catálogo y políticas de salida tri-state del run. **No construir otro reparador paralelo.** Se propone una **taxonomía y recibo de transformaciones**, no un nuevo generador de estrategia.
- **Transformaciones permitidas:** normalizar bloques de código/espacios, corregir comillas de operadores y módulo cuando existe una única asignación inequívoca en el catálogo; imponer una política del operador previamente sellada (incluidas las coerciones tri-state que el proyecto ya autoriza), dejando constancia exacta. Estas acciones son sólo de formato/contrato o de un parámetro previamente elegido por el usuario.
- **Rechazar sin auto-corregir semántica de trading:** indicadores inventados, valores/thresholds, dirección, lados, required/optional/min_required, estructura de condiciones, tamaños de posición fuera de autoridad del run, stop loss/take profit no definidos por política, condiciones que alteran la frecuencia de señales, incompatibilidades R01–R08/RA01. Si el problema admite solución, solicitar una nueva propuesta LLM **con costo y cambio registrados**, sin transformación opaca. La corrección de `position_size` por política run-config que ya existe no se considera decisión libre del LLM.
- **Recibo mínimo** (reutilizando `llm_iterations` / `audit_blob` / registro existente antes de crear columnas): `strategy_yaml_input_sha256`, `strategy_yaml_canonical_sha256`, `repair_action`, `repair_reason`, `operator_policy_reference`, `repair_permitted`, `parser_version`, `cost_added_usd` y un before/after redactado y acotado. Si no es posible vincular claramente hashes sin alterar el contrato existente, guardar sólo proyección derivada y marcar ausencia, no inventar.
- **Aceptación:** fixtures con `operator: >` reparable y con `threshold=invalid` / `direction` contradictoria NO reparables; revalidar con validadores actuales y comparar YAML final byte a byte/hashes; `M3` con flag apagado no cambia el YAML histórico; ninguna reparación dispara backtest nuevo no autorizado ni modifica `backend_nautilus/`.

### B3. R144 QuantaAlpha — historial/linaje mínimo de hipótesis (M2/M4), prioridad 3 condicional

- **Código inspectado:** `quantaalpha/pipeline/evolution/trajectory.py` de [QuantaAlpha](https://github.com/QuantaAlpha/QuantaAlpha), con entidades para hipótesis, evolución, feedback y `parent_ids`. El framework original optimiza factores alpha y evoluciona expresiones; **NO trasplantar RL, algoritmos genéticos, mutación automática, evaluaciones IC/RankIC ni entrenamiento/modelos QuantaAlpha a RTB**. La licencia de R144 no estaba confirmada en el catálogo, por lo que **no copiar código**.
- **Propuesta mínima:** mejorar la trazabilidad de variantes de hipótesis ya generadas, enlazando `hypothesis_id`, `run_id`, `iteration`, `parent_hypothesis_id` (solo si hay vínculo explícito), `revision_kind: new|repair|variation|unknown`, `why_changed`, `archetype`, `canonical_yaml_hash` y `source_result_class`. Usar primero `llm_audit_json`, `why_changed`, `strategy_brief` y las filas de SQLite ya existentes. Si alcanza, generar la vista de lineage sin ninguna migración.
- **Crucial:** el cambio de arquetipo por round-robin **no implica** que una hipótesis sea hija de la iteración anterior. Sin prueba se registra `unknown`; no inventar causalidad. Las variantes NO pueden usar OOS reservado para refinar thresholds. Nada aquí implica evaluar factores con datasets adicionales.
- **Aceptación:** variante auténtica enlazada, nueva hipótesis sin padre, mismo YAML con nombre diferente sin genealogía falsa, filas legacy `unknown`, recuperación tras reinicio de worker, y ninguna alteración del orden actual del Cribado o `code_hash`.
- **Condición de adopción:** si M2/M4 ya responden de manera reproducible «qué idea originó esta versión y por qué cambió», **NO añadir campos ni endpoint**. Priorizar B1 y B2.

### B4. Otras referencias útiles sin unidad de trabajo obligatoria

| Repo | Aporte observado | Política |
|---|---|---|
| [R147 AgenticTrading](https://github.com/Open-Finance-Lab/AgenticTrading) | Trazas de experimentos y decisiones; API de eventos y panel de timeline | En M7, añadir únicamente vista sobre `llm_iterations` si los paneles existentes carecen de razón/resultado. No clonar dashboard ni monitoreo live. |
| [R149 QuantConnect MCP](https://github.com/taylorwilsdon/quantconnect-mcp) | Contratos explícitos para crear/validar/backtest/consultar estado y marcas `read-only/mutating/destructive` | Referencia conceptual de M8; NO añadir MCP externo, herramientas para broker ni funciones live. CLI/API de Generator debe seguir siendo dueño de permisos. |
| [R155 multi-agent-llm-trading-system](https://github.com/Parthchauh/multi-agent-llm-trading-system) | README diferencia hipótesis LLM y compilador determinista; flujo incluye OOS | Reafirma M2/M3 pero no agrega entregables; OOS pertenece a Campaigns. |
| [R135 NoFx](https://github.com/NoFxAiOS/nofx) | Separación de instrucciones del operador, restricciones duras y formato del LLM | Ya existe en los guards del Generator. AGPL-3.0: no copiar fuentes. |
| [R106 React Flow](https://github.com/xyflow/xyflow) | Editor de nodos visuales | Fuera del objetivo actual; el usuario quiere generación desde brief + YAML y sistema liviano. No instalar paquete ni editor visual ahora. |

## C. Reconciliación de catálogo V2: tres ideas previamente aceptadas, SIN plugins nuevos

La ampliación V2 (76 referencias, total 104) se evaluó previamente; se conservan estas **ideas de diseño, no dependencias**:

1. **R078 FinRobot → M2/M3/M6:** todo cálculo, semántica, métricas de backtest y reglas de aceptación deben derivar de algoritmos deterministas. El LLM propone hipótesis y explicaciones, jamás fabrica resultados numéricos ni concede aprobación.
2. **R102 MLflow → M4/M5/M7:** registrar `run_id`, prompt/model version, ventana, YAML, economía, costes y hashes por experimento usando el SQLite y los endpoints ya existentes (`experiment_registry.py`, `/experiments/compare`). **NO instalar MLflow ni un servidor de experimentos.**
3. **R053 quantowl → M1/M4/M7:** contar intentos de búsqueda y duplicados descriptivamente, sin trasladar sus controles de PBO/DSR/Monte Carlo al Generator. Reutilizar `search_risk.py` y los contadores persistidos; no crear otra base.

**El CSV/JSON V3 añade exactamente 52 repos y no sustituye esta selección V2.** Los tres elementos V3 nuevos de B1–B3 se añaden **dentro de tareas existentes**; no alteran presupuestos o criterios de aprobación sin decisión del operador.

## D. Restricciones de complejidad, licencias y autoridad — no se negocian

- **Máximo una llamada LLM por iteración por defecto** para planner+strategy si M2 se habilita; segundo llamado solo bajo lógica de reparación ya permitida y presupuesto/beneficio evaluados. Sin roles «Lead/Reviewer/Miner» ni swarms/Colony.
- **Cero dependencias nuevas de producción** como prerrequisito de B1–B3. DSPy continúa siendo spike offline opcional de M5b; QuantCode-Bench se usa como referencia metodológica, no como paquete; Strategy Foundry tampoco se instala.
- **Cero nuevo motor de ejecución/backtesting.** `YAML` RTB → validadores → Cribado existente → Replay Nautilus existente. Ningún score de Cribado implica rentabilidad validada.
- **Cero modificación del `code_hash` del caché** o acto de regeneración/limpieza del caché. Cualquier necesidad excepcional exige detener trabajo y obtener **autorización específica del propietario** (archivos afectados, días/bytes/tiempo perdido, baseline pre/post). Aunque el usuario estaría dispuesto a valorar el coste, esa disposición no es autorización anticipada.
- **Cero implementación en Robustez o Campaigns.** Solo inspección de compatibilidad y exportación de YAML ya soportada; no auto-import, auto-mint, owner approval automático, paper/testnet/real, OOS o WFO dentro de Generator.
- **Zero dynamic Python generated by LLM:** no ejecutar `exec`, `eval`, código Python/MQL5 externo generado por el modelo; las estrategias RTB son YAML DSL validado, sin control de herramientas operativas por el LLM.
- **Licencias:** el catálogo marca R144 como licencia no confirmada; R135 AGPL-3.0; R122 propietaria comercial y R141 GPL-3.0. La lectura de ideas no concede permiso para copiar código. Verificar licencia exacta/compatibilidad si se quiere copiar más adelante; por este plan, **NO copiar código de terceros**.

## E. Matriz de pruebas de regresión en nuevas tareas V3

| Gate | Prueba obligatoria | Resultado correcto |
|---|---|---|
| YAML → Loader actual | Fixtures YAML válidos y falsos; mismas condiciones/valores antes/después | Mismo contrato semántico, sin coerción silenciosa de señales |
| B1: benchmark multi-turno | Mismo brief, modelo, presupuesto; 1ª vuelta vs reparaciones | Estadísticas reproducibles; costo y fallos por vuelta; ningún LLM judge promueve |
| B2: safe repair | Operador YAML, módulo mal etiquetado, thresholds/dirección inválidos | Reparables exactos auditable; trading-semantic changes rechazados |
| B3: lineage | `new`, `repair`, `variation`, `unknown`, legacy, cross-run | Solo parentescos demostrados; cero falsos enlaces |
| Evidencia | `SCREENING`, `VALIDATED`, aprobación Replay, ausencia de recibos | Nunca elevar autoridad por nombre/score/metadata |
| Frontend/CLI | `start`, `status`, lista, detalle, costos, recarga/stop, reportes | Paridad con adaptadores existentes, sin crear otro worker |
| Caché Cribado | `code_hash` pre/post, lectura de cobertura y compares de bytes (solo en entorno autorizado) | Mismo hash y disponibilidad; **ninguna escritura ni build** |
| Campaigns/Robustez | Tests de contrato read-only sobre YAML/economics/identidad | Ninguna mutación de sus módulos, jobs o bases productivas |
| AI Analysis Engine | Tests provider `backend/llm/` si se toca capa compartida | Sin cambios inesperados en modelos/prompt/costos del módulo AI |

## F. Entregables concretos de la revisión v3, sin cambios productivos

| Unidad previa | Ajuste V3 | Crear/editar solo si los tests demuestran ausencia |
|---|---|---|
| M5a (prioridad especial) | Benchmark por etapas, first-pass vs multi-turn, error-class metrics | `scripts/` de evaluación Generator, tests de benchmarking y fixtures sintéticos |
| M3 | Clasificación de reparación estructural vs semántica, recibos de transformación | Adaptador local a `response_parser.py` y tests; preferir reutilizar auditoría ya persistida |
| M2/M4 | Genealogía ligera de hipótesis con `unknown` honesto | Proyección SQLite/endpoint Generator existente, sin hacer migrations salvo imprescindible |
| M7/M8 | Trazas de iteración y herramientas acotadas CLI, solo si hacen falta | Reusar GUI, rutas y contratos actuales; no agregar stacks ni MCP |

**Secuencia obligatoria:** primero WU-00 baseline/caché; después **M5a** para medir la referencia; luego mejoras M1/M2/M3/M6/M4/M7/M8 según §6 del plan principal. No cambiar el orden de autoridades. B3 solo después de comprobar que la información de linaje ya existe y es insuficiente. Para B1 y B2 se exige una prueba explícita de no regresión del generador original con `feature_flag=OFF`.

## G. Fuente canónica y revisión de TODO el conjunto nuevo R105–R156

El siguiente registro no asigna «prioridad global para RTB» sino **decisión estricta para el Generador LLM**. `NO AHORA` significa que ese repo puede ser valioso para otro módulo, pero queda **fuera de este plan**. Las decisiones se basan en las fichas v3 y en comprobación directa de repos más pertinentes; **no afirmar auditoría de código de los 52**.

### Visualización y frontend

| ID | Repo | Decisión Generador LLM | Motivo específico |
|---|---|---|---|
| R105 | [apache/echarts](https://github.com/apache/echarts) | **NO AHORA** | Charts genéricos; no afecta generación LLM |
| R106 | [xyflow/xyflow](https://github.com/xyflow/xyflow) | **FUTURO, NO APROBAR** | React Flow útil solo si luego se solicita editor visual |
| R107 | [react-grid-layout/react-grid-layout](https://github.com/react-grid-layout/react-grid-layout) | **NO AHORA** | Layouts terminal trading; fuera de Generator LLM |
| R108 | [plotly/plotly.js](https://github.com/plotly/plotly.js) | **NO AHORA** | Charts analíticos; UI actual es suficiente |
| R109 | [tradingview/lightweight-charts](https://github.com/tradingview/lightweight-charts) | **NO AHORA** | Gráficos de mercado, no inferencia LLM |
| R110 | [klinecharts/KLineChart](https://github.com/klinecharts/KLineChart) | **NO AHORA** | K-line charts: fuera de Generator |
| R111 | [rrag/react-stockcharts](https://github.com/rrag/react-stockcharts) | **NO AHORA** | Charts legados; sin beneficio directo |
| R112 | [louisnw01/lightweight-charts-python](https://github.com/louisnw01/lightweight-charts-python) | **NO AHORA** | Wrapper Python de charts; React frontend existente |
| R113 | [tradingview/charting-library-examples](https://github.com/tradingview/charting-library-examples) | **NO AHORA** | Ejemplos TradingView, licencia del motor separada |
| R114 | [react-financial/react-financial-charts](https://github.com/react-financial/react-financial-charts) | **NO AHORA** | Charts financieros, no generador |
| R115 | [d3fc/d3fc](https://github.com/d3fc/d3fc) | **NO AHORA** | D3/visualización, fuera de alcance |
| R116 | [Pendia/OpenAlgo-Charts](https://github.com/Pendia/OpenAlgo-Charts) | **NO AHORA** | Proyecto de charts experimental |

### Order flow y mapas

| ID | Repo | Decisión Generador LLM | Motivo específico |
|---|---|---|---|
| R117 | [Elenchev/order-book-heatmap](https://github.com/Elenchev/order-book-heatmap) | **NO AHORA** | Heatmap order book, afecta otros módulos |
| R118 | [murtazayusuf/OrderflowChart](https://github.com/murtazayusuf/OrderflowChart) | **NO AHORA** | Footprint/orderflow visual, afecta otros módulos |
| R119 | [liquiditymapperfast/liquiditymapperfast.github.io](https://github.com/liquiditymapperfast/liquiditymapperfast.github.io) | **NO AHORA** | Mapa de liquidez, no lógica LLM |
| R120 | [Azhagesan-dev/OrderFlowMap](https://github.com/Azhagesan-dev/OrderFlowMap) | **NO AHORA** | Order Flow Map, afecta indicadores/render |
| R121 | [tiagosiebler/orderflow](https://github.com/tiagosiebler/orderflow) | **NO AHORA** | Order flow/feed, no generación YAML |
| R122 | [tapedelta/kline-orderbook-chart](https://github.com/tapedelta/kline-orderbook-chart) | **NO USAR CÓDIGO** | Licencia propietaria comercial; referencia solo |
| R123 | [traderkane/orderflow-terminal](https://github.com/traderkane/orderflow-terminal) | **NO AHORA** | Terminal/orderflow experimental, no LLM |
| R124 | [nazmiefearmutcu/FlowMap-Trade-Terminal](https://github.com/nazmiefearmutcu/FlowMap-Trade-Terminal) | **NO AHORA** | Terminal FlowMap, fuera de alcance |
| R125 | [bendizziesmith/liqmap](https://github.com/bendizziesmith/liqmap) | **NO AHORA** | Liquidation map, datos/render |
| R126 | [ianfigueroa/TapeFlow](https://github.com/ianfigueroa/TapeFlow) | **NO AHORA** | Tape/orderflow, otras fases |
| R127 | [ChloePike/depth](https://github.com/ChloePike/depth) | **NO AHORA** | Depth GPL-3.0, otras fases y licencia |
| R128 | [justyaboyking/orderflow](https://github.com/justyaboyking/orderflow) | **NO AHORA** | Orderflow prototipo, otras fases |
| R129 | [ordercraft-hq/terminal](https://github.com/ordercraft-hq/terminal) | **NO AHORA** | Terminal, otras fases |
| R130 | [dylanpersonguy/OpenCharts](https://github.com/dylanpersonguy/OpenCharts) | **NO AHORA** | OpenCharts, visualización |
| R131 | [jose-donato/crypto-orderbook](https://github.com/jose-donato/crypto-orderbook) | **NO AHORA** | Libro de órdenes, otras fases |
| R132 | [Co-Messi/HyperData-Terminal](https://github.com/Co-Messi/HyperData-Terminal) | **NO AHORA** | Terminal datos, otras fases |
| R133 | [nssanta/quant-order-book](https://github.com/nssanta/quant-order-book) | **NO AHORA** | Order book cuantitativo, otras fases y licencia incierta |
| R134 | [siamak/orderflow](https://github.com/siamak/orderflow) | **NO AHORA** | Orderflow experimental, otras fases |

### Bots y plataformas completas

| ID | Repo | Decisión Generador LLM | Motivo específico |
|---|---|---|---|
| R135 | [NoFxAiOS/nofx](https://github.com/NoFxAiOS/nofx) | **REFERENCIA** | Separar restricciones del operador del texto LLM; ya cubierto |
| R136 | [Superalgos/Superalgos](https://github.com/Superalgos/Superalgos) | **NO AHORA** | Su diseñador y motor competirían con el YAML RTB existente |
| R137 | [chrisleekr/binance-trading-bot](https://github.com/chrisleekr/binance-trading-bot) | **NO AHORA** | Bot de ejecución Binance, fuera de alcance |
| R138 | [marketcalls/openalgo](https://github.com/marketcalls/openalgo) | **NO AHORA** | AGPL y foco broker/UI; no ampliar superficie |
| R139 | [freqtrade/frequi](https://github.com/freqtrade/frequi) | **NO AHORA** | UI de bots, fuera de alcance |
| R140 | [hummingbot/dashboard](https://github.com/hummingbot/dashboard) | **NO AHORA** | Dashboard de bots, fuera de alcance |
| R141 | [freqtrade/freqtrade-strategies](https://github.com/freqtrade/freqtrade-strategies) | **NO USAR CÓDIGO** | Corpus de estrategias bajo GPL: no copiar, contenido no validado |

### LLM y generadores de estrategias

| ID | Repo | Decisión Generador LLM | Motivo específico |
|---|---|---|---|
| R142 | [HKUDS/AI-Trader](https://github.com/HKUDS/AI-Trader) | **NO AHORA** | Operación autónoma de agentes: incompatible con el alcance |
| R143 | [charliedream1/ai_quant_trade](https://github.com/charliedream1/ai_quant_trade) | **NO AHORA** | Plataforma amplia; no portar infraestructura |
| R144 | [QuantaAlpha/QuantaAlpha](https://github.com/QuantaAlpha/QuantaAlpha) | **MEDIA, CONDICIONAL** | M2/M4: linaje compacto de hipótesis, sin evolución automática |
| R145 | [ICT-FinD-Lab/alphagen](https://github.com/ICT-FinD-Lab/alphagen) | **NO AHORA** | Descubrimiento de factores/RL no necesario para reglas YAML |
| R146 | [alpacahq/alpaca-mcp-server](https://github.com/alpacahq/alpaca-mcp-server) | **NO AHORA** | Herramientas para operar brokers; fuera de alcance |
| R147 | [Open-Finance-Lab/AgenticTrading](https://github.com/Open-Finance-Lab/AgenticTrading) | **BAJA, SOLO SI FALTA** | M7: trazas por iteración en panel ya existente, sin nuevo observability stack |
| R148 | [jason8745/llm-agent-trader](https://github.com/jason8745/llm-agent-trader) | **NO AHORA** | Log/backtest existentes; sin capacidad diferenciadora |
| R149 | [taylorwilsdon/quantconnect-mcp](https://github.com/taylorwilsdon/quantconnect-mcp) | **BAJA, SOLO PATRÓN** | M8: acciones CLI limitadas y permisos explícitos, sin MCP externo ni live |
| R150 | [VibeTradingLabs/vibetrading](https://github.com/VibeTradingLabs/vibetrading) | **NO AHORA** | Generación de Python ejecutable, prohibida en runtime LLM RTB |
| R151 | [chain-ml/alphaswarm](https://github.com/chain-ml/alphaswarm) | **NO AHORA** | Agentes con ejecución autónoma, no YAML controlado |
| R152 | [LimexAILab/QuantCode-Bench](https://github.com/LimexAILab/QuantCode-Bench) | **ALTA, APLICAR** | M5a: bench por etapas y por vuelta, sin copiar dataset Backtrader |
| R153 | [SolomonBell/strategy-foundry](https://github.com/SolomonBell/strategy-foundry) | **ALTA, APLICAR** | M3/M6: reparaciones deterministas auditables vs rechazo semántico |
| R154 | [crazycompanyinc/trading-strategy-ai-platform](https://github.com/crazycompanyinc/trading-strategy-ai-platform) | **NO AHORA** | Prototipo MQL5/JSON externo, no objetivo RTB Flow |
| R155 | [Parthchauh/multi-agent-llm-trading-system](https://github.com/Parthchauh/multi-agent-llm-trading-system) | **REFERENCIA** | M3: tipo/esquema y autoridad determinista ya contemplados |
| R156 | [astoreyai/algo-visualizer](https://github.com/astoreyai/algo-visualizer) | **NO AHORA** | Editor visual + backtester externo, duplica funciones |


## H. Verificación y criterios de parada del constructor

1. Comprobar `master` real, HEAD, árbol de cambios y documentación actual antes de reutilizar símbolos o rutas. El plan original se basó en `b30275d...` de Nov 2026; **no asumir que sigue siendo HEAD**.
2. Verificar con pruebas que se conserva identidad exacta `input_brief → YAML → Cribado → Replay`. Evitar ampliación del catálogo de indicadores, actor plan y code hash; el planner trabaja solo con indicadores que el registry ya tiene.
3. Reconocer que `llm_audit_json` existente contiene `hypothesis/why_changed`, que ya hay deduplicación cross-run, `search_risk.py`, `experiment_registry.py` y `ResponseParser`. Prohibido duplicar esas capas porque un nuevo repositorio haga algo parecido.
4. Para cada B1–B3 verificar primero si el requisito ya está cubierto (`present/not present/partial + tests`). Si cubierto, **NO escribir código nuevo**; solo ampliar tests o documentación cuando aporte valor.
5. Todos los prototipos deben ser feature-flagged, permitir rollback sin migraciones obligatorias y mantener versión anterior de prompts/modelos para comparaciones A/B. Nuevas dependencias de producción requieren justificación y decisión posterior del propietario.
6. **No aplicar este documento automáticamente:** el propietario encargó esta investigación y este artefacto, no autoriza editar repositorio, bases, configurar brokers, iniciar jobs reales ni invalidar caché. El harness debe respetar su propio protocolo de aprobación y scopes.

### Fuentes de referencia para esta adenda

- Maestro V3: `MASTER_REPOSITORIOS_TRADING_v3(1).md`, 1814 líneas; ampliación `NUEVOS_REPOS_FRONTEND_ORDERFLOW_LLM_v3(1).md`, 532 líneas; CSV/JSON de 52 filas/objetos.
- Plan original: `RTB_FLOW_LLM_GENERATOR_IMPROVEMENT_MASTER_PLAN.md`; adenda previa: `RTB_FLOW_LLM_GENERATOR_ADENDA_CATALOGO_V2.md`.
- Repo privado (lectura): `CLAUDE.md`, `docs/LLM_GENERATOR.md`, `backend/generator/llm_designer/{iterator,response_parser,prompt_builder}.py`, `backend/generator/{storage,search_risk,experiment_registry}.py`, `backend_nautilus/generator/nautilus_batch_worker.py`, `backend_nautilus/campaign/driver.py`.
- Referencias externas inspeccionadas: https://github.com/LimexAILab/QuantCode-Bench; https://github.com/SolomonBell/strategy-foundry; https://github.com/QuantaAlpha/QuantaAlpha; https://github.com/Open-Finance-Lab/AgenticTrading; https://github.com/taylorwilsdon/quantconnect-mcp; https://github.com/Parthchauh/multi-agent-llm-trading-system; https://github.com/xyflow/xyflow.

**Consolidación V3:** este archivo es ahora el **ÚNICO plan canónico para entregar al harness**. No requiere pasarle por separado las adendas V2/V3; las decisiones relevantes quedaron integradas arriba. El catálogo V3 se consulta como inventario de referencia, nunca como instrucción ejecutable ni permiso para copiar código o modificar motores.
