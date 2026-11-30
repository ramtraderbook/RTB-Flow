# Velocidad del Replay: latencia individual y rendimiento por lote

Mediciones offline sobre `74e1365c` y la rama `perf/replay-speed-program`. No son resultados de búsqueda de edge. El Replay de confirmación sigue siendo fresco, con `nautilus_trade_fill` y sin indicadores de caché. No se cambió la operativa paper/live ni se invalidó el Cribado.

## Línea base y objetivo propuesto

- **Un Replay**: BTCUSDT del 1 al 7 de agosto de 2026, mismos 48 insumos verificados, YAML `4eae3ec0…`, parámetros y comisiones del control archivado. Se usó sólo como referencia de determinismo, no como candidata nueva. Tiempo total **886,121 s**; arranque hasta el primer día **1,232 s**; días **84,461–151,916 s**; pico de memoria comprometida del árbol **1,51 GiB**. El proceso consumió **885,58 s de CPU**. 8 trades y 10 puntos de equity iguales al control: el SHA sobre bytes crudos **no** coincidió; al convertir únicamente CRLF a LF ambos archivos resultaron byte-idénticos. En métricas sólo difieren `gate_metadata` y `companion_sha256`. Este caso corto no mide 300 días.
- **Dos Replays independientes**: `enginetest_c_rsi_long`, día 1 de agosto, 399.219 aggTrades; orden serie/paralelo/serie. Pared de los dos seriados **83,291 + 90,189 = 173,480 s**; los dos juntos **90,725 s** (**1,91×** por lote). Pico de memoria comprometida **1,01 → 1,99 GiB**. Cuatro ejecuciones con 12 trades cada una: mismos archivos de trades y equity, y mismas métricas salvo metadatos de recibos. La latencia de un Replay no bajó. Había 33,0–33,3 GiB libres antes de lanzar los procesos; el host es compartido, no una máquina de laboratorio ociosa.
- **Perfil separado**: mismo fixture RSI y tape, 399.219 callbacks por actor; el Replay instrumentado conservó exactamente trades y equity. `cProfile` registró 198,40 s en total: callbacks de ticks de Volume Profile **133,75 s**, BarStats **23,20 s**, OHLCV **12,58 s**, VWAP **7,81 s**. Son tiempos inclusivos bajo instrumentación; no son segundos que se puedan restar del Replay sin instrumentar. El informe de marzo (otra estrategia y tape) dio VP 47 % y BarStats 21 %; la distribución no es universal.
- **Objetivo de ingeniería propuesto, no medido ni prometido:** de ~40 a **≤24 h** por Replay no-depth sobre un tape fijo de 300 días y **≥1,5×** de rendimiento para lotes independientes con dos procesos. El segundo umbral no sustituye al primero. Para adoptar una optimización de un Replay: controles A/B alternados en host sin otro build/replay, entradas idénticas y verificación independiente de trades, equity, señales y métricas; confirmar sobre la ventana larga antes de anunciar el tiempo a 300 días.

### Reproducción

Usar el CLI documentado en `docs/NAUTILUS_BACKTESTER_USAGE.md`, en un worktree sin servicios, con `--execution-mode nautilus_trade_fill --planner-mode strict`, datos verificados, salidas separadas y recibo vigente de los gates. Para los controles de línea base: capital 5.000, leverage 1, taker 0,055 %, maker 0,020 %, slippage 0,01 %. Para el perfil, envolver el mismo comando en `python -m cProfile -o replay.prof`; no usar ese wall time para calcular aceleración. El registro local, los manifiestos y las salidas por corrida están en `results/replay_speed/` (no versionados).

## WFO: mismo trabajo, distinta planificación

`run_wfo_nautilus.py --workers 2` y `run_campaign.py run --wfo-workers 2` son opt-in. Sin la opción sigue siendo secuencial. Cada segmento tiene proceso y directorio propios; no se paraleliza el interior de una simulación. Optuna con más de un worker se rechaza. El límite no participa de la identidad de la estrategia, la campaña o el veredicto.

Prueba real: `enginetest_c_rsi_long`, 1–5 de agosto, 2 folds con `--is-days 2 --oos-days 1 --purge-days 1 --embargo-days 1`, 4 segmentos. Serie **459,47 s**; primer ensayo con 2 workers **282,02 s** (**38,6 %** menos). El código final con las correcciones de cancelación y compatibilidad completó la misma carga en **347,43 s** bajo carga compartida. Este último tiempo verifica la versión final; no es otra medición limpia del factor de aceleración.

- **41 trades**: trades y equity byte-idénticos en cada uno de los cuatro segmentos; métricas económicas iguales. Igual orden de folds, identidad, veredicto `WARNING` y exit 4. `WARNING` es el resultado de la estrategia de diagnóstico, no un permiso para operar.
- El primer chequeo de igualdad del informe **completo** falló: sólo difiere `generated_at`. En la corrida final se contrastó ese campo UTC con la fecha de escritura de cada informe y se comparó todo el resto, sin excluir ningún campo financiero.
- Precios contra una fuente independiente: primer trade de cada segmento, entrada y salida (8 precios). Los 8 aparecen en el tape de aggTrades del día a **4–224 ms** del timestamp simulado. Es un control de plausibilidad del precio, no prueba de fill en la misma transacción, prioridad de cola ni paridad con un venue real.
- Verificación del código: revisión independiente estática con cuatro hallazgos corregidos (compatibilidad posicional, carrera entre stop y lanzamiento, workers ignorados con evidencia preexistente y stderr legacy). El preparador del verificador no soportó el worktree enlazado: **no ejecutó tests independientes**. El padre sí ejecutó 365 tests aprobados/1 omitido, 14 diferenciales de CLI contra la base y gates PR 189 aprobados/1 omitido/18 deselectados. La suite Nautilus completa sobre `308ac43e` dio **8.198 aprobados, 0 fallidos, 57 omitidos** (omisiones por datos históricos o credenciales testnet ausentes en el worktree aislado). Una primera corrida sobre `d347aec2` falló 5 tests de la CLI de Campaign: el texto de uso en errores no coincidía con `--help`; se corrigió respetando ese contrato existente.

## Híbrido con fills nativos: NO-GO para sustituir al Replay fresco

Experimento offline, no una opción de producción. En procesos separados se usó el mismo `BacktestEngine`, instrumento, tape de aggTrades, brackets nativos, estrategia y economía. El control ejecutó los actores normales. En el otro proceso no se registraron los actores de indicadores: antes del `on_bar` real de la estrategia se inyectó `values` del snapshot correspondiente al **timestamp exacto** de 5 min; sólo en el callback coincidente de 4 h se leyó `values_post_htf`. No se usaron fills de `TradeSimulator`. Se interceptó la salida antes de persistir un reporte canónico: estos archivos de diagnóstico no son evidencia promocionable. Cada par comprobó los mismos hashes de tape y snapshot, 288 cierres de 5 min distintos y 6 overlays de 4 h en el híbrido.

| Fixture y fecha UTC | Trades cerrados (fresco / híbrido) | Ledger idéntico | Equity idéntico |
|---|---:|---|---|
| RSI, 01-08 | 12 / 12 | No | Sí |
| RSI, 04-08 | 9 / 11 | No | No |
| CVD, 01-08 | 34 / 34 | No | Sí |
| CVD, 04-08 | 38 / 38 | No | No |

**Contraejemplo:** el 4 de agosto el primer trade RSI del fresco entró en el cierre de **06:40 UTC a 63.663,40**; el híbrido entró en el de **00:15 a 63.440,30**. En CVD ese mismo día hubo 38 trades en ambos, pero los primeros fills también fueron distintos. El 1 de agosto el primer trade en ambos fixtures conservó precio y momento pero cambió el régimen (`RANGE` frente a `TRANSITION`). El chequeo de la primera entrada y salida de cada carril/fixture/día encontró los 16 precios en aggTrades a una distancia de 4–833 ms: pueden ser fills plausibles y aun así **no ser los mismos trades**.

En ambos días, a las 00:05 coincidió el precio de cierre en ambos carriles. El caché declara 60 días de calentamiento logrados y contiene 10 barras en `bar_stats_4h_history`; el Replay recién iniciado tiene 0. En el RSI del 04-08 la clave no estaba publicada en el control y valía 51,4008 en el caché. Se demostró una diferencia de estado **antes** de decidir, sin atribuir toda la divergencia a un único indicador. Resultado: **0/4 pares cumplieron el contrato**. No habilitar el híbrido para validar PnL o WFO. No intentar resolverlo con tolerancias, ignorando el régimen o quitando las entradas del arranque. Una investigación futura tendría que ligar los snapshots al mismo estado inicial, semillas, orden de eventos y fuentes de cada Replay; luego repetir la comparación completa. No se justifica prometer una aceleración de 10× con este experimento.

Evidencia local: `results/replay_speed/{snapshot_probe.py,native_snapshot_ab.py,native-snapshot-ab-summary.json,native-snapshot-tape-sample.json}` más los ocho ledgers `diagnostic_*.json`. Los controles de entrada usaron `enginetest_c_rsi_long` y `enginetest_b_cvd_long`, exclusivamente en 2026-08-01 y 2026-08-04. No se usaron estrategias candidatas ni fechas reservadas en este experimento.

## BarStats: qué se podría cambiar y qué no

El calculador actualiza acumuladores en **cada trade**; detecta el cambio de período e incorpora OI en la frontera. Entrega 9 claves por cada uno de los 5 timeframes y el actor también publica `bar_stats_4h_history`. `current`, `vol_vs_avg_pct` y `delta_vs_avg_pct` pueden variar intrabar. Las medias, dispersiones y última barra cerrada ya se cachean internamente; no tiene sentido volver a optimizar su aritmética. Ver `backend_nautilus/indicators/general/bar_stats.py::update_trade` y `bar_stats_actor.py::on_trade_tick`.

| Lector | Momento | Consecuencia de diferir escrituras |
|---|---|---|
| `MarketModeClassifier.classify` | Cierre de 4 h o contexto inválido durante la evaluación de 5 min | Lee `bar_stats_4h_history`; con menos de seis barras conserva el modo anterior. |
| `BarSnapshotActor` y `_feed_snapshot` | Cierre de 5 min; post-HTF separado | El primero copia todo el registro; el evaluador también contempla `bar_stats_5m_current.close`. Cambiar el orden puede alterar los datos persistidos aunque el PnL de un fixture no cambie. |
| Estrategias YAML y bridge genérico | Condiciones o referencias a indicadores resueltas en ejecución | No encontrar un nombre literal en otro actor **no** prueba que nadie pueda leerlo. Las rutas dinámicas de fill, salida y live deben conservar el valor disponible en el mismo evento. |

**Propuesta:** no mover las 46 publicaciones en bloque al cierre de 5 min. Probar por separado reducir la construcción de diccionarios de barras cerradas, preservando lo observable en cada tick, incluido el momento de publicación y sin exponer objetos mutables compartidos. Comparar contra la versión original el estado que ve cada consumidor y el ledger real. Descartar si no hay ganancia end-to-end reproducible. El 11,7 % de tiempo instrumentado de BarStats en el fixture RSI es el costo de *todo* su callback, no el ahorro esperable.

**Gate del owner:** la verificación por contenido del 2026-11-30 a las 15:10 UTC confirmó **300/300** días válidos (01-01 a 27-10), hash `ccbd18b643bcba36`. La superficie prevista del paquete es `backend_nautilus/indicators/general/bar_stats.py`, `backend_nautilus/indicators/general/bar_stats_actor.py`, `backend_nautilus/backtest/actor_planner.py` (mapeo `value_area_state_4h`) y `backend_nautilus/indicators/general/oi_tracker_actor.py` (rango de `oi_percentile_24h`/`week`). Un cambio en cualquiera modifica la identidad del caché y deja esos 300 días sin reutilizar al desplegar. **No se editó ninguno, ni se inició un rebuild.** Las dos correcciones semánticas llevarían sus propios tests: su cambio intencional no puede usarse para disimular una divergencia de BarStats. Un solo despliegue/rebuild si se autorizan y verifican; sin despliegue implícito.

## Decisión sobre el caché

Por indicación del owner (sólo pruebas, sin arriesgar el caché), el paquete hasheado de BarStats + `value_area_state_4h` + `oi_percentile` queda **diferido**. Ningún archivo hasheado fue modificado; `code_hash` sigue en `ccbd18b643bcba36` y los 300 días instalados siguen válidos. Reabrir sólo con ganancia end-to-end medida y autorización explícita.
