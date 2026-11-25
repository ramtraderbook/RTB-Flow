# RTB-Flow — Especificación técnica de hardening y optimización del Cache Builder

**Versión:** 1.0 · **Fecha:** 2026-11-22 · **Destinatario:** Codex / PI / agente de implementación  
**Repositorio de aplicación:** `ramtraderbook/RTB-Flow-v1.0` (privado)  
**Base inspeccionada:** `master` en commit `a94df45d7fa4fc91f9323354e9c14e9ebcc395e4` (consultado el 2026-11-22).  
**Catálogo de comparación:** `MASTER_REPOSITORIOS_TRADING_v4(1).md`, 216 fichas, contiene íntegramente v3.  
**Anexo:** `AUDITORIA_CATALOGO_V4_CACHE_BUILDER_216.md`.

> **Estado de este documento:** especificación y análisis; **NO** representa código implementado, benchmarks nuevos ni certificación de un build reciente. Las estimaciones de ahorro no son SLA. Ningún proceso de captura, trading, caché de producción o archivo original ha sido modificado por esta investigación.

## 0. Orden ejecutiva para Codex/PI

Actúa como **ingeniero principal de datos de mercado, NautilusTrader y sistemas reproducibles**. Tu misión es **reducir el tiempo y el costo total de construcción/reconstrucción del caché de indicadores de Cribado**, elevar la integridad y trazabilidad de los datos, y preservar la semántica de evento, el orden, las salidas y los límites de confianza de RTB-Flow. **No sustituyas NautilusTrader ni simplifiques el modelo de indicadores para aparentar velocidad**.

Lee primero las especificaciones y el código *actual* del repositorio. Esta auditoría se hizo sobre el commit anotado; si el checkout cambió, trata sus hallazgos como hipótesis hasta contrastar las nuevas líneas. Divide la implementación en PRs pequeños, con pruebas y benchmarking independientes, y no mezcles cambios del data plane, lógica económica de fills, frontend, live o modelos L2 en un mismo PR de cacheo.

**Restricción principal:** cualquier mejora que cambie un dato de mercado, el orden de eventos o las decisiones de trading debe descartarse hasta que una prueba de equivalencia y una revisión humana del cambio de contrato la autoricen. Implementa primero mejoras de **observabilidad, procedencia e I/O**; después experimentos de optimización detrás de flags de laboratorio.

---

## 1. Resultado de la investigación y cobertura real

- Se analizaron todas las **216 fichas `R001`–`R216` del catálogo v4**, se extrajo una URL GitHub por ficha y se verificó que el conjunto no contiene URLs textualmente duplicadas. El texto **v3** está íntegramente incorporado en **v4**; no tiene sentido volver a contabilizarlo como 156 proyectos distintos.
- Se clasificaron **13 tier A**, **72 tier B** y **131 tier C** según relevancia para *cache building de datos/indicadores*, no por calidad del repositorio ni por utilidad para todo RTB-Flow. **17 candidatos** tuvieron fuente primaria o README/documentación consultada en esta investigación enfocada; otros contaron con verificación de metadatos GitHub. **No se auditó a nivel código cada uno de los 216 proyectos.** Ver el anexo para registro individual y grado de evidencia.
- Se inspeccionaron los módulos actuales de RTB-Flow de caché, builder, evaluador, snapshots, checkpoints, fuente de datos, documentación y pruebas, además de la estructura y HEAD del repositorio privado.
- La ampliación v4 (`R157`–`R216`) aporta principalmente UI, robustez, Monte Carlo, diarios, seguimiento de resultados, tablas y observabilidad. **No apareció en esas 60 fichas un sustituto claramente mejor del motor de replay de Nautilus** para el requerimiento de fidelidad.

### Hallazgos nuevos que se suman a la revisión anterior

1. **R008 Qlib** distingue `MemCache`, caché de expresiones y caché de datasets. Enseña a aislar resultado derivado, dependencia y rango; inspira una capa de *artefactos derivados direccionados por contenido*, sin subdividir de entrada los 27 actores del núcleo.
2. **R011 Point72/CSP** separa origen temporal simulado y tiempo real dentro de un grafo de eventos C++/Python. Es referencia de ejecución compartida, **no** justificación para reescribir RTB.
3. **R021 Freqtrade** advierte en su documentación que el caché de resultados puede reutilizar datos históricos que posteriormente cambiaron o ignorar dependencias importadas. Es una prueba externa de por qué no basta hashear código de primer nivel y fecha: el *source lineage* es un requisito serio.
4. **R031 cryptofeed** diferencia el timestamp del exchange del timestamp de recepción, expone secuencias/checksums del libro cuando existen y puede grabar mensajes crudos en PCAP para replay. Ayuda a mejorar verificabilidad de ingesta y L2.
5. **R032 cryptostore** transmite full snapshot + deltas, protege orden por símbolo, detecta clientes atrasados y los desconecta en lugar de ocultarles un hueco; incluye métricas de lag/reconexiones. Es inspiración para RTB-Flow Data, sin sustituir la captura existente.
6. **R030 limit-order-book (Mansoor)** documenta reconstrucción snapshot + secuencia estricta de diffs y controles checksum. Aplicar técnicas de calidad de datos **L2**; no incorporar su matcher a los 27 actores.
7. **R007 NautilusTrader** documenta streaming por chunks y catálogos Parquet. Precaución: en el API de alto nivel la agrupación de deltas L2 por evento puede alterar el matching y callbacks respecto a enviar cada delta por separado. **No** migrar por defecto con la suposición de que streaming == paridad económica.
8. **R012 ArcticDB** aporta versiones y snapshots consultables de series temporales. Es referencia futura de almacenamiento inmutable, pero un catálogo local de Parquet con manifiestos puede cubrir la necesidad inmediata con menos complejidad.
9. **R189 Aim**, **R213 Grafana** y **R165 Trading_platform** aportan ideas de experiment tracking, métricas de procesos y estados persistentes de trabajos del laboratorio. Son mejoras operativas del build, no aceleradores del replay en sí.

**Fuentes primarias y puntos de entrada:**

- R007 Nautilus: <https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/backtesting/apis-and-runs.md>; <https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/how_to/run_rust_backtest.md>.
- R008 Qlib: <https://github.com/microsoft/qlib/blob/main/docs/component/data.rst> (`Cache`, `ExpressionCache`, `DatasetCache`).
- R011 CSP: <https://github.com/Point72/csp/blob/main/README.md>.
- R012 ArcticDB: <https://github.com/man-group/ArcticDB/blob/master/README.md>.
- R021 Freqtrade: <https://github.com/freqtrade/freqtrade/blob/develop/docs/backtesting.md> (sección `Backtest result caching`).
- R028 py-spy: <https://github.com/benfred/py-spy/blob/master/README.md> (`--subprocesses`, perfil por muestreo).
- R029 hftbacktest: <https://github.com/nkaz001/hftbacktest>.
- R030 LOB: <https://github.com/mansoor-mamnoon/limit-order-book>.
- R031 cryptofeed: <https://github.com/bmoscon/cryptofeed/blob/master/README.md>.
- R032 cryptostore: <https://github.com/bmoscon/cryptostore/blob/master/README.md>.
- R033 Binance: <https://github.com/binance/binance-public-data/blob/master/README.md> (`CHECKSUM`, actualizaciones). Nota: separar la documentación de **Spot** de la de **USD-M Futures**; no asumir unidad temporal común sin confirmar feed.
- R102 MLflow: <https://github.com/mlflow/mlflow/blob/master/README.md>.
- R165 plataforma con jobs Celery: <https://github.com/Quant-Backtester/Trading_platform/blob/main/README.md>.
- R189 Aim: <https://github.com/aimhubio/aim/blob/main/README.md>.
- R213 Grafana: <https://github.com/grafana/grafana/blob/main/README.md>.

### Lo que **NO** se recomienda adoptar ahora

- Migrar del kernel NautilusTrader a hftbacktest/LEAN/CSP/LOB por supuesto rendimiento; confunde modelos y rompe la ruta compartida backtest/paper/live.
- Reemplazar Parquet por ArcticDB de forma integral sin una medición de I/O y necesidad real de versionado multiusuario.
- Añadir Ray para los chunks existentes sin demostrar que `multiprocessing` sea un cuello de botella; el overhead y la coordinación adicional pueden empeorar la operación.
- Acelerar eliminando ticks, omitiendo indicadores, bajando precisión, cambiando el horario de cierre o usando velas en lugar de `aggTrades` para un productor que necesita ticks.
- Tratar una captación de L2 como prueba de queue/FIFO real ni promover los indicadores depth a paper/live.

---

## 2. Arquitectura RTB-Flow que hay que preservar

```text
Binance / datos externos
  │
  ▼
RTB-Flow Data (único escritor de datos brutos)
  ├── BTCUSDT USD-M aggTrades, klines, OI, funding, net positions,
  │   liquidaciones, libro/L2 cuando están disponibles
  ├── recorders, timestamps, secuencias y procedencia
  └── captura independiente de reinicios de Lab
                │ datos sellados/read-only
                ▼
RTB-Flow Lab / Cache Builder
  ├── build_cache_nautilus.py → chunk_with_warmup()
  ├── Parquet → orden estable → TradeTick y barras 5m/15m/1h/4h/1D
  ├── BacktestEngine Nautilus + 27 actores FULL_CANONICAL
  ├── BarSnapshotActor: snapshots 5m + overlays post-cierre HTF
  ├── checkpoint de estado por día + salida atómica pkl.gz
  └── CacheStorage/cache_verify y manifiesto/procedencia propuestos
                │
                ▼
Cribado (SCREENING ONLY) → candidatos
                │
                ▼
Fresh Replay Nautilus → VALIDATED solo con fidelity gates aprobados
                │
                ▼
Paper / Testnet / Real bajo sus gates separados
```

**El caché actual no contiene la cinta tick/L2 completa:** conserva snapshots del registry al cierre de barras de 5 minutos. Es adecuado para el Cribado diseñado en RTB-Flow; **no** demuestra equivalencia con señales o fills intrabar que dependan de cada actualización del libro. Nunca expandir su *trust tier* por optimización de almacenamiento.

El split Data/Lab fue desplegado en el repo en noviembre de 2026. **Data sigue capturando mientras Lab se desarrolla**. No tocar `backend/main.py`, recorders, supervisores, procesos trading, rutas de live ni su red durante un cambio de caché sin necesidad explícita y revisión separada.

### Archivos clave para inspección inicial

| Pieza | Archivos/rutas | Semántica protegida |
|---|---|---|
| CLI de builder | `scripts/build_cache_nautilus.py` | warmup, chunks, workers, checkpoint, informes, canary |
| Controlador por rango | `scripts/build_cache_range_driver.py` | rangos alineados, markers, progreso, validación opcional |
| Núcleo compartido | `backend_nautilus/backtest/cache_build_core.py` | enumeración, chunking, `replay_one_day`, `clear_data` y `end` |
| Claves / storage / cobertura | `backend_nautilus/backtest/cache.py` | hashes, strict key, pkl.gz, escritura atómica, aliveness |
| Checkpoint | `backend_nautilus/backtest/state_checkpoint.py` | estado y digest, contrato de reanudación |
| Actor planner | `backend_nautilus/backtest/actor_planner.py` | orden FULL_CANONICAL y dependencias |
| Captura de snapshots | `backend_nautilus/backtest/bar_snapshot_actor.py` | PRE/POST HTF, cierres 5m y actualización de OHLCV |
| Fuente y transformación | `backend_nautilus/backtest/data_loader.py`, `backend_nautilus/data/catalog_helpers.py` | orden, trade IDs, timestamp y barras |
| Creación de actores | `backend_nautilus/backtest/engine_runner.py` | actor lifecycle y registro de fuentes auxiliares |
| Cribado | `backend_nautilus/backtest/nautilus_cache_evaluator.py`, `nautilus_cache_parallel.py` | evaluación de estrategias, estado cross-day, equivalencia serial/paralelo |
| Verificación | `backend_nautilus/backtest/cache_verify.py` | spot checks, entrada/dirección/precio, gating |
| Operación | `docs/ADR/ADR-0015-rtb-flow-data-lab-split.md`, `docs/OPERATIONS_RUNBOOK.md` | separación Data/Lab |
| Referencias técnicas | `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_STATUS.md`, `docs/ADR/ADR-0012-highTF-cache-convergence-mask.md` | limitaciones y resultados históricos |

---

## 3. Hallazgos del código, impacto y acción

### H01 — Falta identidad criptográfica del dataset en la clave del caché (**P0: integridad**)

`CacheKey` en `backend_nautilus/backtest/cache.py` identifica un día usando fecha, símbolo, `code_hash`, `actor_plan_hash`, modo y `engine_order_hash`. **No incorpora hash de contenido del dataset**. Un archivo histórico corregido podría producir un caché obsoleto sin cambio de clave.

**Acción:** crear un manifiesto inmutable, versionado, por fuente/día/símbolo y un `dataset_fingerprint` (contenido) vinculado a cada build. No basta con `mtime`. Definir dependencia por actor y su ventana histórica; invalidar de manera conservadora desde la fecha afectada hasta el fin del horizonte de dependencia. Un cambio de fuente que altera semilla de indicadores recursivos podría propagar una reconstrucción más allá del día corregido.

**Importante:** no sobreescribir artefactos antiguos bajo el mismo nombre sin versión, ni cambiar la estructura actual del `CacheKey` en el primer PR. Primero implementar *sidecar manifest* verificable, después elegir una migración con esquema nuevo, pruebas de backward compatibility y aceptación explícita.

### H02 — El fingerprint de checkpoint es `ruta:tamaño:mtime_ns` y solo recorre `aggTrades` (**P0: integridad**)

En `scripts/build_cache_nautilus.py::_input_fingerprint`, las entradas anteriores al checkpoint se resumen con tamaño y fecha de modificación de los Parquet de `aggTrades`. Cambios con idéntico tamaño+mtime pueden escapar; tampoco se representan de forma explícita todos los datos de semilla y fuentes auxiliares de los actores (klines, OI, liquidaciones, net positions, etc., según uso efectivo).

**Acción:** fingerprint inmutable de todos los insumos realmente consumidos, derivado de un manifiesto sellado de ingestión; incluir ruta lógica, SHA-256, rango, esquema y versión. Considerar hasta qué punto `BacktestEngine` conserva timers/estado interno no serializado por el checkpoint actual; la prueba de roundtrip existente **solo demuestra su escenario de 4 días sintéticos/actores**, no una equivalencia universal de todos los estados nativos en una sesión de mercado grande.

### H03 — Warmup solapado: trabajo de ticks repetido (**P1: rendimiento alto, riesgo semántico medio**)

El modo 30d chunk + 60d warmup hace que los chunks posteriores relean historia. `docs/NAUTILUS_BACKTESTER_USAGE.md` documenta, para 300 días, **~1,16 mil millones de ticks con 7 chunks de 45 días** frente a **~0,65 mil millones con 2 chunks de 150 días**. Son conteos de fuente y no tiempo real medido; diferencia aproximada del **44% de operaciones tick reproducidas**.

**Acción:** benchmark A/B 30/45/90/150 días y `workers=1/2` (según memoria), primero sin implementar código; comparaciones exactas para configuraciones **idénticas**. Chunks diferentes pueden emitir distintos valores debido a warmup/cold-start y `None` de convergencia: **no venderlos como artefactos bit-idénticos sin probar**. Comparar ambos contra una referencia única de replay continuo con warmup declarado; registrar diferencias, no ocultarlas.

### H04 — Conversión diaria `Parquet → pandas → TradeTicks y cinco groupby` (**P1: rendimiento potencial, sin porcentaje medido**)

`build_cache_nautilus.py::_build_chunk` carga `pd.read_parquet()`, hace `sort_values(..., kind="mergesort")` y `replay_one_day()` llama `trade_ticks_from_df()` (objetos por fila) y `bars_from_df()` (cinco agrupaciones en la función actual); luego `engine.sort_data()` y `engine.run(streaming=True)`.

**Acción:** perfilar etapas con cronómetro monotónico + `py-spy --subprocesses`; si y solo si la transformación domina el tiempo, probar proyección de columnas necesarias, Arrow batch, reutilización de sort ya certificado, o formatos de eventos canónicos. Cada variación en orden temporal, `TradeId`, conversión Decimal/float, agrupación de volumen o asignación de `ts_init` exige paridad exacta. Omitir `engine.sort_data()` es propuesta prohibida salvo prueba explícita que cubra orden de todos los feeds y timestamps coincidentes.

### H05 — Relecturas gzip/pickle de un mismo artefacto en `day_cached_with_matching_warmup` (**P1: bajo riesgo**)

La función en `backend_nautilus/backtest/cache.py` ejecuta `exists`, `_is_corrupt` (lee el gzip), `load_metadata_only` (vuelve a leer gzip) y `load` (otra lectura). En otros módulos ya se colapsaron comprobaciones similares a una lectura; aquí quedó duplicidad/triplicidad en el skip guard canónico.

**Acción:** sustituir por una única lectura estrictamente equivalente sin omitir validaciones de clave, estructura, `warmup_days`, `chunk_start_day` y `is_dead_day`. Medir I/O, CPU y memoria de preflight sobre rangos ya construidos. Mantener reportes idénticos y tests de corrupción existentes. **No** introducir `pickle.load` sobre archivos externos no confiables.

### H06 — Verificación de fidelidad opcional por defecto (**P0 para publicación certificada**)

`--verify-parity` en builder y `--spot-check` en driver están **OFF por defecto**, intencionadamente por costo. La CLI advierte la ausencia, pero un caché técnicamente construido no equivale a un caché **certificado**. Además, un solo día canario no constituye cobertura de todo un año.

**Acción:** definir estados separados `BUILT`, `STRUCTURALLY_VALID`, `SNAPSHOT_SPOTCHECK_PASSED`, `SIGNAL_PARITY_PASSED`, `CERTIFIED_FOR_SCREENING`, `BLOCKED`, con evidencia e identidad de ventana. Construir no implica certificación; un *promotion gate* para Cribado debe rechazar artefactos incompatibles, sin convertir automáticamente en siempre-on cada replay caro. Usar calendario de canarios rotativos y set de estrategias con señales no vacías, incluyendo límites 4h/1D y medianoche.

### H07 — Cribado duplica parte de la orquestación de `YAMLSignalStrategy.on_bar` (**P1: paridad, no hot path del builder**)

`backend_nautilus/backtest/nautilus_cache_evaluator.py::_feed_snapshot` documenta que replica reset/exit/deferred-HTF/evaluate. Hubo fallos previos en estos límites. El método `_evaluate` está compartido, pero el orden no es una sola fuente de verdad.

**Acción:** mantener *golden tests* del orden con canarios; no intentar un refactor de orquestación en el mismo PR de velocidad. Si se quiere consolidar, será un cambio aparte con espectro de pruebas más amplio.

### H08 — Identidad de código y ambiente: hash selectivo, pero no huella completa de dependencias (**P1: procedencia**)

`_compute_hash_for_backend_nautilus` hashea rutas específicas de indicadores, plan y serialización (consciente de evitar invalidaciones por código de ejecución solamente). Es una protección madura, pero un `code_hash` no representa por sí solo versión de Python, NautilusTrader, PyArrow/Pandas, flags de precisión, entorno ni las fuentes históricas. Tampoco demuestra transitivamente que toda dependencia futura quede registrada.

**Acción:** guardar `environment_fingerprint` (versiones exactas y build, plataforma, flags relevantes), `producer_manifest` revisado por pruebas de cobertura de dependencias, y `data_fingerprint`, separados. No ampliar hash de código por todo el repositorio indiscriminadamente: invalidaría caches por cambios inocuos. Cuando cambie algo que pueda alterar el snapshot, la invalidación debe ser **fail-closed**.

### H09 — Preflight de lectura del caché y streaming: fidelidad vs velocidad (**P2: optimización opcional**)

`CacheStorage.load_range_strict()` realiza preflight eager de los artefactos y luego consume día a día. Esto ya resolvió el problema de materializar rangos completos (benchmark sintético documentado: **534,8 MB → 30,4 MB**). Sin embargo, el preflight descomprime los gzip y el iterador vuelve a leerlos; una futura sidecar de metadatos podría evitar parte de este trabajo.

**Acción:** no eliminar el preflight fail-closed por ganar velocidad. Evaluar un índice autenticado por hash (o estructura versionada) **si** la lectura es un cuello de botella medido, y no usar jamás metadata no verificada como evidencia de contenido exacto. No reimplementar streaming ya existente.

### H10 — Workers por defecto hasta ocho; memoria backpressure por defecto desactivada (**P1: operación**)

La CLI expone `--workers` (default `min(8, cpu_count)`), paraleliza chunks **independientes**, y `--memory-pause-gib=0` desactiva la pausa salvo opt-in. Ejecutar demasiados workers puede duplicar warmup y elevar RAM/RSS o contención de disco.

**Acción:** auto-planner **read-only** basado en memoria disponible/reservada, RSS histórico por worker, I/O y número de chunks; sugerir 1–2 workers si el host no ha demostrado tolerar más. No asumir que GPU acelera estos actores Python/Rust. Mantener override del operador, logs de configuración efectiva y guard de acceso exclusivo al destino. Workers jamás comparten ni mutan estado de actores.

### H11 — Fuentes auxiliares, seeding y cobertura temporal (**P0 para integridad**)

El build maneja varios feeds con coberturas distintas; los actores seed desde klines/históricos según algoritmo, y algunas aproximaciones están documentadas. El último estado conocido indica que ciertos periodos de OI/net positions no están completos y que algunos indicadores largos quedan `None` por convergencia deliberada.

**Acción:** generar por día una matriz `dataset_coverage` con `required/optional`, `present`, `gaps`, `recency`, `timestamps`, unidades, fuente, `warmup_degraded`, y una decisión `can_build`, `can_screen`, `can_validate`. No rellenar L2, OI ni funding desde cero ni atribuir datos inexistentes. Nunca transformar silenciosamente un feed opcional en entrada de ejecución certificada.

### H12 — Pickle es un formato ejecutable si se deserializa contenido malicioso (**P2: seguridad**)

El caché se escribe como `pkl.gz` y se deserializa con `pickle.load()`. No es seguro deserializar archivos no confiables. Hoy es un formato interno, por lo que no conviene reemplazarlo precipitadamente; sí debe restringirse el *trust boundary*.

**Acción:** proteger carpetas, permisos, procedencia SHA, acceso de servicios y revisión de los inputs; no aceptar cachés importados desde terceros. Si se planifica formato interoperable futuro (Arrow/Parquet/MessagePack+schema), será una migración versionada con dual-read/dual-write experimental y tests de identidad.

---

## 4. Contratos de fidelidad inviolables

**C1. Ingesta sin pérdida:** no agregar, fusionar, muestrear, interpolar, descartar, redondear ni reordenar `aggTrades` o L2 para acelerar el pipeline. Preservar filas originales, campos, tipo de dato, unidades, side, IDs/sucesión y ausencia de datos. Si la fuente fue previamente agregada (`aggTrades`), reconocerlo en metadata; no confundir con `trades` individuales.

**C2. Timestamps y cierre de barra:** preservar ms de Futures y ns de Nautilus (verificar unidad por feed). `TradeTick.ts_event = ts_ms * 1_000_000`, `TradeTick.ts_init` igual para esa fuente. La barra construida tiene `ts_event` en su cierre y `ts_init = ts_event - 1 ns`; el bucket es `[start, end)`. Un trade en el exacto cierre pertenece al siguiente bucket. Mantener estabilidad de filas con el mismo timestamp y el ID fabricado `T{ts_ms}-{i}` del productor actual en el baseline.

**C3. Orden de actores y snapshots:** mantener `FULL_ACTOR_ORDER`, los 27 actores completos en builder y el orden de publicación/registro; snapshots a cierre 5m, corrección de OHLCV y `values_post_htf` de 4h/1D **separado** del snapshot principal PRE-boundary.

**C4. No alterar valores:** preservar valores escalares, `None`, flags de inicialización, diccionarios, listas e historial con aislamiento de contenedores. No usar `float32`, cuantización o agregaciones en otro orden sin prueba exacta. No convertir `None` a cero ni retener el valor previo cuando el feed actual publica `None`.

**C5. Warmup y checkpoints:** `initialized != converged`. Mantener el mask de alta temporalidad de ADR-0012. El estado cross-day no se resetea salvo frontera declarada. El checkpoint debe restituir comportamiento y salidas, incluidos timers y fuentes auxiliares en todos los casos probados; si no se puede demostrar para un actor, bloquear su *state handoff*.

**C6. Clasificación y promoción:** caché -> **SCREENING ONLY**, `compat_fixed_slippage` -> solo baseline/compat; validación económica -> fresh `nautilus_trade_fill` con gates; L2 con autoridad -> `EXPERIMENTAL`, no promover. No inferir queue/FIFO o microestructura real de `aggTrades`, un zero-spread QuoteTick sintético, o buckets de $100.

**C7. Aislamiento operativo:** Data único escritor de bruto; Lab solo escribe nuevas salidas propias. Las optimizaciones no alteran ni reinician Data, no tocan posiciones paper/live/testnet/real, no exponen tokens, no usan red pública para fills ni eliminan datos.

**C8. Comparaciones honestas:** igualdad de bit/hash solo entre builds con **mismo dataset, código, versión, política de warmup, partición y contract schema**. Si cambian los límites de chunk, ejecutar un experimento de convergencia frente a replay continuo, no afirmar que el pasado y el nuevo caché son idénticos.

---

## 5. Arquitectura propuesta de fuentes inmutables y provenance

### 5.1 Manifiesto de fuente (propuesto, no existe hoy como contrato)

```json
{
  "manifest_schema": "rtb-source-manifest/v1",
  "symbol": "BTCUSDT",
  "venue": "BINANCE_USDM",
  "feed": "aggTrades",
  "utc_day": "2026-09-28",
  "source_path": "btcusdt/aggTrades/2026-09-28.parquet",
  "source_file_sha256": "<sha256-real-del-parquet>",
  "source_archive_sha256": "<sha256-publicado-si-existe>",
  "row_count": "<entero>",
  "min_event_ts_ms": "<entero>",
  "max_event_ts_ms": "<entero>",
  "timestamp_unit": "ms",
  "schema_fingerprint": "<sha256-esquema-y-dtypes>",
  "id_first": "<id-si-existe>",
  "id_last": "<id-si-existe>",
  "quality_flags": [],
  "completeness": "closed_utc_day_verified",
  "ingestion_producer_revision": "<commit-o-version>",
  "source_revision": "<identificador-inmutable>"
}
```

Los placeholders del ejemplo son intencionales: el builder debe derivarlos de bytes realmente verificados; jamás generar hashes, intervalos o contadores ficticios. Para fuentes que no tienen ID o checksum externo, guardar **`null` y la limitación**, no fabricar campos.

**Cada feed tiene un manifiesto propio.** Un `dataset_manifest` agrupa días/símbolos/fuentes con `source_manifest_hash[]` y una raíz SHA-256 canónica; registra además el closure de dependencias de todos los actores usados. `source_file_sha256` liga bytes físicos; opcionalmente un `logical_rows_hash` liga semántica normalizada cuando cambian los metadatos/compresión Parquet sin cambiar filas. El formato lógico debe versionarse y nunca ocultar reordenamientos ni diferencias de precisión.

### 5.2 Identidad de caché propuesta

```text
cache_artifact_id = H(
  schema_version,
  symbol, day,
  canonical_actor_plan_hash,
  engine_order_hash,
  indicator_code_hash,
  source_dependency_closure_hash,
  environment_fingerprint,
  warmup_policy_id,
  chunk_start_day,
  producer_version
)
```

**No introducir esta fórmula en los filenames existentes sin migración.** Primero emitir una *sidecar* junto a los `.pkl.gz` actuales y exigirla únicamente en un modo nuevo de laboratorio; luego `cache_schema_version=2` o nuevo namespace e integración gradual. La compatibilidad debe ser explícita: cachés viejos pueden continuar como `LEGACY_UNCERTIFIED` o ser rechazados por un perfil estricto sin borrar su archivo; jamás reetiquetarlos silenciosamente como verificados.

### 5.3 Política de cambios de fuente e invalidación

1. **Fuente original inmutable**: si se corrige una descarga, publicar una nueva versión en staging, no sobrescribir el archivo de Data sin autorización.
2. **Propagación conservadora**: derivar `affected_days` por feed y los actores que lo consumen. Los cambios históricos pueden afectar warmup y estado posterior; tratar el alcance como **todos los días futuros dependientes** cuando el estado no tenga horizonte exacto demostrable.
3. **Convergencia demostrada**: reducir ese horizonte solo cuando exista prueba por actor del número de eventos/tiempo necesarios para igualdad exacta, no por “se ve parecido”.
4. **Promoción atómica**: nuevos artefactos se generan en namespace distinto; verificar fuente, estructura, paridad y hashes antes de actualizar puntero lógico (`current_verified`).
5. **Conservación**: archivo viejo disponible para auditoría/rollback. Limpieza/retención solo bajo autorización del owner.
6. **Días incompletos**: distinguir `missing`, `not-recoverable`, `partial`, `expected-empty`, `structurally-valid`, `fully-verified`; las limitaciones de fuentes opcionales se trasladan hasta los outputs que dependen de ellas.

---

## 6. Plan por PRs y orden de ejecución

### PR0 — Auditoría local y benchmark baseline (**solo lectura**)

**Objetivo:** no tocar lógica hasta medir. Entregables: `results/cache_builder_perf/<run_id>/baseline.json`, listado de versiones y hashes, informe de cobertura de fuentes, CPU, RSS, I/O, perfiles por etapas.

Actividades:

1. `git status --short`, `git rev-parse HEAD`; registrar rama/commit local, Python, NautilusTrader, pandas, pyarrow y variables relevantes.
2. Leer documentación, código, pruebas y configuración activa antes de diseñar el parche.
3. Ejecutar `--dry-run` del builder sobre **fechas y rutas validadas**, no producción real. Ejecutar pruebas fixture-safe aprobadas.
4. Cronometrar por etapa (`perf_counter_ns`/monotonic), sin *logging* por tick ni alterar orden; perfiles de CPU sin inferir resultado de medición instrumentada como velocidad normal.
5. Seleccionar fixtures deterministas de 1, 3 y 7 días, y una ventana real chica solamente si está disponible y el owner autorizó el coste de replay. Los datos de mercado deben quedar read-only.
6. Identificar tiempos acumulativos/exclusivos y repetir al menos tres muestras por celda; comparar cold disk vs warm OS page cache, import overhead, CPU y número de workers.

**No se acepta:** reportar 100 estrategias × 2 días (Cribado) como rendimiento del builder; tampoco el 44% de menos ticks como 44% de minutos ahorrados.

### PR1 — Source manifests, cobertura e invalidación observacional (**P0**)

**Objetivo:** `data_fingerprint` y `dependency_fingerprint` verificables, sin alterar artefactos ni la semántica del producer.

- Implementar utilidades **nuevas y aisladas** para sellar entradas, con archivos `.json` versionados en carpeta controlada de Lab; no volver a calcular SHA de cientos de GB en cada skip: sellar al ingreso y validar bajo política de confianza.
- Agregar índice de *fuentes realmente utilizadas por cada actor*, incluyendo seeding y lookup. No asumir que el builder solo utiliza `aggTrades` porque ese sea el único stream de ticks en `replay_one_day`.
- Construir `inspect-data`/`verify-manifest` read-only y reportes de diferencias con fuente sin reemplazar ninguna.
- Incluir pruebas de negativo: bytes distintos con mismo tamaño+mtime; corrección de un archivo de OI/klines con aggTrades sin cambios; dependencia no declarada; día faltante; unidad temporal errónea; corrupción parcial.
- Emitir estados de `CERTIFIED_SOURCE`/`SOURCE_CHANGED`/`SOURCE_INCOMPLETE` en sidecar o report nuevo, **sin** cambiar gating de producción hasta completar la migración.

**Gate:** un cambio de bytes o fuente auxiliar consumida debe detectarse; un manifiesto no confiable no habilita caché, y los hash existentes permanecen iguales en el PR de instrumentación.

### PR2 — Acelerar skip guards y evitar I/O redundante (**P1, riesgo bajo**)

- Benchmark y refactor *atómico* de `day_cached_with_matching_warmup`, preservando exactamente skip/rebuild/exception semantics y aliveness.
- Evitar `load_metadata_only` si no proporciona realmente lectura metadata sin descomprimir; usar una lectura segura, o experimentar con sidecar verificado en modo opcional.
- Tests unitarios con contadores de llamadas a `_read_raw` + fixtures reales/sintéticas: archivo válido, stale key, warmup divergente, corrupción gzip, mal formado pero legible, dead-day, cero snapshots legítimos.
- **No tocar** el código de actores, lógica del evaluador, `trade_ticks_from_df` ni el formato de `pkl.gz`.

**Gate:** igualdad exacta del dict/resultado para cada ruta de error y de éxito, `code_hash` estable, mejora reproducible del preflight bajo carga de muchos días ya cacheados; si no mejora materialmente, no fusionar por velocidad.

### PR3 — Scheduler/planificador de chunks y memoria (**P1**)

- **Experimento de configuración primero**: `chunk_days` 30/45/90/150; `workers` 1/2 si el equipo lo permite; warmup 60 y prefijo inicial comparable; checkpoint ON; input sellado; cache de salida aislado por configuración.
- Calcular la fracción `total_ticks_replayed/unique_source_ticks` y `warmup_replayed_ticks`, no solo número de días.
- Auto-planner sólo emite recomendación y prueba de recursos; no cambia defaults al principio. Registrar `processes`, RSS high watermark, RAM libre, CPU% por worker, I/O, tamaño checkpoints, pausas/restarts.
- Si se aprueba automatización, adoptar un `max_parallel_workers` conservador gobernado por RAM, I/O y cost/p95; conservar override manual.
- Si un chunk cambia, registrar la identidad y *warmup policy* asociadas. No reutilizar caché de otra configuración como si fuera idéntico.

**Gate:** ningún crash/OOM; ningún daño a archivos originales; delta de snapshots explicado y aceptado con el baseline continuo; recuperación idempotente tras parada controlada.

### PR4 — Optimización de transformación de fuentes (**P2 experimental, solo con perfil favorable**)

- Elegir **una** optimización por PR detrás de `RTB_CACHE_EXPERIMENT_*` o equivalente aislado:
  - proyección columnas Parquet; **o**
  - lector Arrow `iter_batches`/columnar; **o**
  - producción optimizada de `TradeTick`; **o**
  - creación de barras con un único paso.
- No introducir dependencias mayores innecesarias. Considerar que `trade_ticks_from_df` crea IDs por índice de fila y que `bars_from_df` aplica reglas precisas de open/last/float-sum; cualquier vectorización puede cambiar resultados.
- Usar golden master con barrido de todos los snapshots y `values_post_htf`, más paridad de señales y warmup/HTF boundaries.
- Medir throughput y costo por etapa; descartar si no hay mejora real o si falla **una** equivalencia relevante.

**Gate:** exactitud bit-a-bit con misma configuración y fuente; `None`, NaN y contenedores comparados con canonicalizer explícito; ninguna pérdida de evento; mejoras de rendimiento reportadas con y sin instrumentación.

### PR5 — Estado durable entre chunks y recuperación O(1) (solo diseño + PoC; **NO adoptarlo aún**)

La recuperación diaria actual persiste un checkpoint temporal dentro del chunk y lo borra al completarlo. Una oportunidad posterior sería conservar **checkpoints certificados en límites elegidos** para evitar recalcular el mismo warmup al crear chunks futuros. Si funciona, el costo aproximado de replay se acerca al de una sola pasada histórica, en vez de `N + chunks × warmup`.

**Riesgo:** el archivo actual serializa estado Python de actores, registry y snapshot actor, pero no prueba que todo el estado relevante **interno de Nautilus** sea recuperable en cualquier frontera (timers, eventos pendientes, feed auxiliar, orden de mensajes). Las pruebas actuales de roundtrip son muy valiosas pero acotadas.

PoC exigida:

- Dataset real sellado + fixture adversarial; checkpoint en medianoche y cierres simultáneos 4h/1D, con liquidaciones/OI si corresponden.
- Ruta A: un engine continuo. Ruta B: fresh engine con restore certificado. Comparar después de múltiples fronteras el **estado observado**, todos los snapshots, operaciones simuladas de canario y señales.
- Si difiere algún indicador o timer, **no implementar producción**; registrar evidencia de por qué.
- Si pasa, diseñar `state_checkpoint/v2` con dependencias de fuente selladas y validez de ambiente; archivo inmutable, versionado, con controles de integridad antes del unpickle, cleanup autorizado.
- No cambiar el contrato de los cachés existentes. Implementar namespace/flag separado y promoción explícita.

### PR6 — Operación, observabilidad y panel de certificación (**P2**)

Aplicar ideas de Aim/Grafana/Trading_platform **sin añadir servicios pesados por defecto**. Primero logs JSON + endpoint/archivo de métricas; después UI. Cada job debe mostrar:

- `job_id`, `git_sha`, `source_dataset_fingerprint`, `code_hash`, `actor_plan_hash`, `warmup_policy_id`, `cache_schema`, `engine_version`, dispositivo/CPU/OS;
- rango solicitado/real, progreso, segundos de cada etapa, ticks únicos/procesados, coste warmup, throughput, RSS peak y disco disponible;
- per-feed coverage, discontinuidades, errores, checkpoints creados/reanudados/rechazados, causa exacta de bloqueo;
- estado de verificación estructural y de paridad; IDs de canarios no vacíos y reportes descargables;
- comparación A/B entre commits/configuraciones y alertas por corrupción/regresión, sin asumir `filename_estimate` = cobertura validada.

La UI no puede promover SCREENING a VALIDATED ni modificar una etiqueta en función de que el build terminó con código 0.

---

## 7. Matriz de pruebas obligatorias

| ID | Prueba | Salida exigida |
|---|---|---|
| T01 | Dos builds de la misma ventana, código, datos y warmup | Idénticos snapshots, timestamps, overlays HTF, metadata no volátil y hashes canónicos |
| T02 | `workers=1` vs `2`, mismas particiones y config | Paridad exacta de artefactos y orden cronológico de evaluación |
| T03 | Interrupt/restart dentro de warmup y día solicitado | Igualdad contra corrida sin interrupción, counters y líneas de procedencia coherentes |
| T04 | Archivo Parquet modificado con **mismo** tamaño y `mtime_ns` en fixture | Rechazo de checkpoint/caché ligado a hash anterior |
| T05 | Modificación en kline/OI/net/liquidación consumida, aggTrades sin cambio | Invalidación o bloqueo explícito según árbol real de dependencias |
| T06 | Día ausente, repetido, incompleto o timestamp fuera de unidad | Fallo de ingestión/identidad o metadata explícita de degradación, nunca éxito silencioso |
| T07 | Trades con timestamps duplicados y orden original distinto | Stable order y `TradeId` idéntico al baseline; sin fusionar trades |
| T08 | Trade exactamente en cierre 5m y a medianoche UTC | Mismo bucket, ts_event/ts_init, reset y snapshot pre/post frontera |
| T09 | Cierre 5m+4h o 5m+1D simultáneo | `values` PRE intacto y `values_post_htf` correcto, sin lookahead |
| T10 | Indicador recursivo no convergido o transición de valor a `None` | Mismo mask y limpieza de registry, sin congelar valor previo |
| T11 | Día cacheado stale o corrupto pero legible | Skip-guard devuelve reconstruir; marcadores no autorizan cobertura falsa |
| T12 | Día completamente inactivo/dead vs día realmente sin eventos | Distinción semántica original mantenida y coherente con políticas de datos |
| T13 | Cribado vs fresh compat para canarios con operaciones reales | Misma secuencia de entradas/direcciones/precios según contrato de paridad existente |
| T14 | Fresh native y paper gate en cambios potencialmente sensibles | Clasificación conservada; divergencia económica se documenta, no se oculta |
| T15 | Benchmark de preflight con 30+ días ya existentes | Número de lecturas/descompresiones reducido y estructura equivalente |
| T16 | Benchmark de builder real o fixture de alta carga | Mediana, dispersión, RSS, throughput y E/S por etapa, no estimación subjetiva |
| T17 | Checkpoint modificado, truncado, contexto o fuente distinta | Rechazo fail-closed, cuarentena y cero borrados de originales |
| T18 | Build de Lab en paralelo con Data capturando | Sin caída del recorder, ninguna escritura en Data desde Lab |
| T19 | L2 con huecos de secuencia, duplicados y reconnect | Fuente marcada incompleta/no promotable; sin reconstrucción inventada |
| T20 | Cache versión antigua sin nueva sidecar | Estado legacy explícito; nunca certificado silenciosamente |

### Tests y puertas ya existentes que deben revisarse (no asumir que pasaron aquí)

- `backend_nautilus/tests/test_cache_determinism.py`
- `backend_nautilus/tests/test_cache_parallel_fidelity.py`
- `backend_nautilus/tests/test_cache_range_streaming.py`
- `backend_nautilus/tests/test_cache_chunk_skip.py`
- `backend_nautilus/tests/test_cache_contract.py`
- `backend_nautilus/tests/test_cache_corrupt_detection.py`
- `backend_nautilus/tests/test_state_checkpoint_roundtrip.py`
- `backend_nautilus/tests/test_cache_config_hash_execution_only.py`
- `backend_nautilus/tests/test_cache_r5_m4_orchestration_drift_guard.py`
- `backend_nautilus/tests/test_cache_r5_m5_htf_key_coverage.py`
- `backend_nautilus/tests/test_cache_r5_m3_fail_closed_unclean_eval.py`
- `backend_nautilus/tests/test_cache_signal_parity.py`
- `backend_nautilus/tests/test_cache_r4_compare_entry_times_repeatable_3x.py`
- `backend_nautilus/tests/test_cache_dead_day_gate.py`
- `backend_nautilus/tests/test_cache_tick_accounting.py`
- `backend_nautilus/tests/test_cache_warmup_identity.py`
- `backend_nautilus/tests/test_cache_spot_check_warmup_aware.py`
- `backend_nautilus/tests/test_cache_90_day_pause.py`

Usar el venv correcto de Nautilus y `scripts/run_fidelity_gates.py` con los scopes apropiados. **No** lanzar la suite completa mientras exista un build activo si el guard/runbook lo prohíbe. Distinguir PR gate, nightly y full-suite: verde de PR **no** significa suite total verde.

---

## 8. Benchmark y política de aceptación

### Contrato de benchmark

- Mismo `source_dataset_fingerprint`, `git_sha` de base, hardware, versión de Python/Nautilus, `warmup_days`, chunk boundaries y políticas de validación en cada comparación de performance.
- Reportar wall-time total con y sin import/startup, tiempo de lectura Parquet, sort, conversión, barras, engine/sim time, captura, compresión/escritura, verificación, checkpoint y pausas.
- Reportar `unique_ticks`, `replayed_ticks`, `warmup_replay_ratio`, `tick_processing_rate`, bytes leídos/escritos, CPU, RSS peak, page faults e I/O.
- Mínimo 3 repeticiones por celda cuando costo razonable; dejar p95 **sin establecer** cuando las muestras no bastan. Separar perfil instrumentado de tiempo sin instrumentar.
- No comparar dos particiones diferentes como equivalentes sin prueba de diferencia de warmup. No comparar un run de Cribado masivo con un build de datos.

### Umbrales sugeridos (propuestos, NO SLA existente)

1. **Correctness gate bloqueante:** cualquier divergencia inexplicada en los campos canónicos o clasificación anula el PR, aunque sea 10× más rápido.
2. **PR de I/O:** buscar `>= 10%` de mejora de mediana del paso instrumentado o reducción material de lecturas; si la etapa representa poco del tiempo total, informar ahorro absoluto y no sobreprometer.
3. **PR de replay:** buscar una mejora de wall time representativa (ideal `>= 15%`) sin picos de RAM ni fallos. Son umbrales de selección propuestos, pueden ajustarse con línea base aprobada.
4. **PR de seguridad/procedencia:** puede añadir costo de sellado inicial; su aceptación depende ante todo de detectar datos modificados y de reutilización segura, no de velocidad inmediata.
5. **No degradación de servicios:** Data y bots fuera del radio de impacto, counters honestos, recuperación y abortos fail-closed.

### Matriz de experimentos inicial recomendada

| Celda | Configuración | Qué aísla | Restricción |
|---|---|---|---|
| E0 | baseline: config y código actuales | referencia de integridad y tiempo | dataset sellado, namespace nuevo |
| E1 | skip de 30 días ya cacheados | relectura/validación gzip | no replay, no fuente alterada |
| E2 | 30d/60d, worker 1 | costo warmup vs cálculo | misma ventana/semilla documentadas |
| E3 | 90d/60d, worker 1 | solapamiento, memoria | no asumir bit parity con E2 |
| E4 | 150d/60d, worker 1 | solapamiento y checkpoint | medir duración vs riesgo |
| E5 | 2 workers con chunks independientes | throughput vs RAM/I/O | output a namespaces separados |
| E6 | lector Arrow o column projection (PoC) | conversión y allocations | output contra baseline idéntico |
| E7 | source corrupt/modified (fixtures) | invalidación correcta | jamás modificar originales |

---

## 9. Reportes y entregables que Codex/PI debe producir

El agente deberá emitir, por PR:

1. **`CACHE_BUILDER_BASELINE.md`**: HEAD, hardware, dataset, cobertura, fuente sellada, métricas reales y diagnóstico de los tres mayores costos de pared.
2. **`CACHE_SOURCE_DEPENDENCIES.md`**: mapa de todos los productores/actores y sus fuentes con límites temporales y política de invalidación conservadora.
3. **`CACHE_OPTIMIZATION_DECISIONS.md`**: candidatos aceptados/rechazados, hipótesis, razón de fidelidad, benchmark antes/después, riesgos y rollback.
4. **`CACHE_FIDELITY_MATRIX.json`**: flags de pass/fail/not-run, IDs de fixtures y hashes de evidencia; `not-run` jamás se interpreta como pass.
5. **`cache_builder_perf.json`** versionado por `run_id`, además de perfiles/SVG si se generaron realmente.
6. PRs separados con pruebas y `git diff --stat`, commits y ruta de rollback. No publicar nuevas salidas como `VALIDATED` por simple éxito de construcción.

### Prohibiciones expresas en el trabajo del agente

- **No ejecutar un build completo de meses o años ni iniciar backtesting masivo sin autorización específica del owner sobre ventana, namespace y recursos.**
- **No borrar/mover/sobrescribir** `data/`, cachés existentes, checkpoints, reportes históricos, backups, `.env` ni archivos de recorder.
- **No ejecutar órdenes ni conectar ejecución mainnet**; mantener los mecanismos de gating existentes.
- **No `--force`**, `rm -rf`, `git clean`, `git reset --hard`, force push, ni reetiquetado de outputs `SCREENING` como `VALIDATED`.
- **No cambiar hashes, versión de cache schema o rutas productivas** como “arreglo rápido” para reutilizar datos de otra versión.
- No asumir que una dependencia externa está libre de licencias; comprobar en el commit elegido antes de incorporar código.
- Si el build pasa pero no hay evidencia de igualdad en canario con entradas reales, informar **`UNCERTIFIED`**, no éxito sin matices.

---

## 10. Prompt inicial recomendado para abrir en Codex/PI

> Lee íntegramente `RTB_FLOW_CACHE_BUILDER_HARDENING_SPEC.md` y, como referencia, `AUDITORIA_CATALOGO_V4_CACHE_BUILDER_216.md`. Trabaja en `ramtraderbook/RTB-Flow-v1.0`, siguiendo las instrucciones y runbooks ACTUALES del checkout (no asumas que el HEAD coincide con el de la auditoría). Primero haz un inventario read-only del motor de cacheo, su dependencia de fuentes, los `fidelity gates` y el plan de medición. No cambies código ni datos ni hagas un build real en esta primera etapa. Devuélveme: (1) hallazgos comprobados y diferencias frente al documento, (2) los tres cuellos de botella que requieren benchmark, (3) el plan mínimo PR0→PR2 con rutas y tests, (4) riesgos que exigirán autorización y (5) la línea base de `code_hash`/`actor_plan_hash`/`engine_order_hash`. Una vez aprobada la etapa, implementa PR1 y PR2 en rama aislada con tests y resultados comparables. Nunca toques Data/live ni invalides o sobrescribas los cachés existentes. En toda duda de fidelidad, detente, informa el motivo y conserva intacto el sistema.

---

## 11. Recomendación técnica final

**Orden real de valor para RTB-Flow:**

1. **Integridad:** huella de datos completa y dependencia de fuentes (H01/H02/H08/H11).
2. **Rendimiento de muy bajo riesgo:** eliminar relecturas repetidas y establecer baseline/perfiles (H05/H09, PR0/PR2).
3. **Ganancia grande sin reescribir motor:** optimizar duración de chunks, recomputación de warmup y uso controlado de memoria/paralelismo (H03/H10).
4. **Optimización de CPU solo demostrada:** acelerar `Parquet → TradeTick/Bar` (H04), con paridad exacta.
5. **Siguiente frontera:** checkpoints persistentes de estado para reanudación incremental entre chunks (PR5) **solo** si la prueba con estado nativo del motor y los 27 actores resulta concluyente.
6. **Operación profesional:** benchmark y certificación accesibles desde Lab y con artefactos auditable (H06, PR6).

No hay justificación actual para reemplazar NautilusTrader, recortar indicadores, convertir el caché en fuente final de edge, o adoptar una base de datos nueva antes del perfilado. **La mejor mejora no es “más rápido a cualquier precio”, sino menos trabajo repetido con data idéntica, procedencia demostrable y resultado verificable.**
