# Informe de Salud del Supervisor — Observación 12h

**Ventana:** 2026-07-08 22:43 → 2026-07-09 10:50 UTC · 14 snapshots (cadencia horaria)
**Método:** read-only, solo GET (`scripts/supervisor_healthcheck.py`) · sin efectos secundarios sobre el sistema vivo
**Datos crudos:** `tmp/health_monitor/timeline.jsonl` + `snapshot_*.json`

> ## ✅ RESUELTO DE RAÍZ (en esta rama) — hallazgo A: los drivers reales de la fuga, corregidos
>
> Cuando se escribió este informe, la única protección era la red de seguridad
> (`BACKEND_RSS_RECYCLE_MB`, default 2500 MB), que recicla el backend antes de que la fuga lo tumbe.
> Eso evitaba el crash/OOM pero **no curaba la fuga**: el sistema se degradaba durante todo el
> camino hasta el umbral (lag observado de 22–26 s y scheduler stale a 27 s **antes** de llegar a
> los 2500 MB).
>
> **Estado actual:** los dos drivers perfilados están corregidos de raíz **en esta misma rama**:
> (1) el read-modify-write del parquet de día completo en cada flush de los recorders fue
> reemplazado por un shard por flush (`df6d25d7`), y (2) `TimeframeAggregator` ya no retiene los
> trades crudos de la vela — delta/vwap se mantienen con acumuladores O(1) bit-idénticos al path
> retirado (`4cdea58d`, `47b969ad`). La red RSS-recycle **se conserva como defensa en profundidad**,
> ya no como mitigación primaria. La pista anterior (tareas `wall-persistence`, `oi-tracker-general`,
> `delta-broadcast`, `anyio connect_tcp` según `[LOOP-LAG]`) era un artefacto del censo de tasks y
> quedó **descartada**; la caza con `tracemalloc`/`objgraph` tampoco aplicaba (la memoria era pico
> transitorio + fragmentación, no retención).
>
> **Validación pendiente:** confirmar en una nueva ventana de observación de horas que el RSS
> plateaua y el lag no escala con el uptime (este informe conserva la curva "antes" para comparar).

> **Estado de este informe:** DIAGNÓSTICO ORIGINAL + estado de aplicación. Los hallazgos A–G se
> diagnosticaron con **solución sugerida, no aplicada** al momento de escribirlo; el diagnóstico
> original se conserva intacto abajo para poder **comparar** antes/después. Estado de aplicación a hoy:
>
> | Hallazgo | Estado | Dónde |
> |---|---|---|
> | **A** — heap sin techo | **CORREGIDO** (esta rama) | Drivers de raíz corregidos: flush RMW de los recorders → shard por flush (`df6d25d7`) + `TimeframeAggregator` sin retención de trades crudos, delta/vwap con acumuladores O(1) bit-idénticos (`4cdea58d`, `47b969ad`). La red RSS-recycle (`11810dae`) se conserva como defensa en profundidad |
> | **B** — degradado irreiniciable | **CORREGIDO** | `65104849` (escalación a forced recycle tras N aborts) |
> | **C** — restart abortado deja recorders caídos | **CORREGIDO** | `65104849` (re-ensure inmediato de ambos recorders al abortar) |
> | **D** — columna faltante pierde señales | **CORREGIDO** | `028a22e8` |
> | **E** — stop que no detiene | **CORREGIDO** (esta rama) | Heartbeat de propiedad + ownership tri-estado + disown (I-12) |
> | **F** — cold-start al borde del timeout | **CORREGIDO** (esta rama) | Presupuestos de arranque subidos — ver corrección abajo |
> | **G** — errores de red vacíos | **CORREGIDO** (esta rama) | `type(exc)`+repr+`__cause__` y `path`/status en los logs de reintento |

---

## Veredicto

El supervisor **cumple su rol de watchdog** (detecta y recupera crashes), pero el **backend se
degrada con el uptime** hasta quedar inoperable, y el propio mecanismo de seguridad puede **abrir
un hueco en la grabación de datos**.

| Métrica | Valor observado |
|---|---|
| Heap del backend (RSS) | 429 MB → 4.885 MB en ~7,2 h (killed a 6.211 MB) · sin plateau |
| Lag máx del event-loop (log) | 22–26 s (umbral de salud: 5 s) |
| Scheduler stale máx | 27 s (umbral: 10 s) |
| Reinicios del backend | 1 crash orgánico recuperado + 1 degraded-restart abortado |
| Checkpoint L2 | 1,0 s → 5,0 s (fix del commit `6658d216` aplicado al reiniciar) |

### Curva de memoria (RSS del proceso backend, MB)

| Hora UTC | RSS | Nota |
|---|---:|---|
| 22:43 | 2.627 | proceso viejo (pre-commit, checkpoint 1,0 s) |
| 23:49 | 3.723 | |
| 00:51 | 3.422 | GC recupera (oscila) |
| 01:43 | **429** | reinicio manual → código actual, heap limpio |
| 02:46 | 1.811 | |
| 03:35 | — | **crash orgánico #18** (puerto libre) |
| 03:48 | 1.460 | backend nuevo |
| 05:53 | 2.498 | |
| 06:55 | 2.790 | |
| 07:57 | 3.050 | degraded-restart **abortado** (07:00) → gap recorders |
| 09:06 | 3.373 | |
| 10:08 | 3.647 | |
| 10:50 | **4.885** | unreachable · lag 26 s |
| (post) | 6.211 | RSS al matarlo para el reinicio limpio |

El heap crece de forma monótona mientras el proceso vive; cada caída es un reinicio. La degradación
(lag, timeouts, no-responde) **escala con el uptime** y es **independiente del checkpoint** (persiste
igual a 5,0 s).

---

## Hallazgos

### A — CRÍTICO · El heap del backend crece sin techo → degradación creciente → crash/OOM
De 429 MB a 4.885 MB en ~7 h sin estabilizarse. A mayor uptime: lag de ms a 22–26 s, scheduler stale
a 27 s, "backend no responde" de 4 a 28/h.

**Corrección (post-perfilado):** la versión anterior de este hallazgo tomaba la telemetría
`[LOOP-LAG]` como evidencia y apuntaba a `wall-persistence`, `oi-tracker-general`, `delta-broadcast`
y `anyio connect_tcp`. Esas tareas quedan **exoneradas**: aquel `top5` era un censo de tasks vivas
resuelto por orden de inserción (`Counter(...).most_common(5)` con todos los counts en 1), no una
atribución de culpa — los singletons long-lived aparecían en cada warning solo por existir. El conteo
de tasks en 18 h se mantiene plano en ~44 mientras el RSS pasó de 429 MB a 4,9 GB: no hay acumulación
de tareas. (La telemetría ya fue corregida para samplear el stack bloqueante real.)

Los drivers reales, perfilados:
1. **Read-modify-write del parquet de día completo en cada flush de los recorders**: cada flush relee,
   concatena y reordena el archivo del día entero (~4,41 MB por cada 1.000 filas del archivo, ~43×
   de amplificación sobre el peso en disco). Explica los picos rápidos de RSS **y** el lag de ~5 s
   del event-loop: el `pd.concat`/`sort_values` sobre columnas object-dtype dentro de
   `run_in_executor` retiene el GIL lo suficiente como para starvear el loop.
2. **`TimeframeAggregator` retiene cada dict de trade crudo hasta el cierre de la vela**: a 322 B por
   trade y ~150 trades/s, la vela 1D acumula ~4,1 GB hacia el final del día UTC; además
   `calculate_delta` re-escanea la lista 1D completa cada 5 s **en el event loop** (~1,3 s por
   llamada al final del día).

La memoria observada es **pico transitorio de asignación + fragmentación del allocator**, no objetos
retenidos: `tracemalloc` current tras `gc.collect()` se mantiene plano. La caza ingenua con
`tracemalloc`/`objgraph` que recomendaba la versión anterior de este hallazgo no habría encontrado
nada.

**Nota sobre la mitigación:** el rolling-restart programado era **inútil por diseño** contra el driver
(1): el costo escalaba con las horas transcurridas del día UTC, así que el proceso fresco releía de
inmediato el mismo archivo grande.
**Estado:** CORREGIDO (esta rama). Ambos drivers de raíz están aplicados: (1) el flush de los
recorders ya no hace RMW del día completo — cada flush escribe su propio shard (`df6d25d7`); (2)
`TimeframeAggregator` ya no retiene los trades crudos de la vela — delta/vwap se mantienen con
acumuladores incrementales O(1) bit-idénticos al path retirado (`4cdea58d`, `47b969ad`), lo que
elimina tanto la retención (~4,1 GB al final del día UTC en la vela 1D) como el rescan de ~1,3 s
cada 5 s en el event loop. La red RSS-recycle (`11810dae`, `BACKEND_RSS_RECYCLE_MB` default 2500 MB;
`rss_recycle_count` en `status` como señal) se conserva como defensa en profundidad. Queda validar
en una nueva ventana de observación que el RSS plateaua y el lag no escala con el uptime.

### B — CRÍTICO · El backend degradado es irreiniciable por la vía graceful
Cuando se degrada, `confirm_stop` intenta flushear los recorders antes de reiniciar; el backend ya no
responde para flushear el L2 → el reinicio se **aborta** (`"abortando reinicio destructivo del backend"`).
El proceso enfermo sigue vivo horas. La única forma en que se recicló fue **crasheando del todo**
(puerto libre → reinicio inmediato). Confirmado en vivo: al reiniciar manualmente, el `stop` abortó y
hubo que matar el proceso (era seguro: `pending_diff_count=0`).
**Solución sugerida:** tras N degraded-restarts abortados, escalar a kill duro controlado (pérdida
acotada y registrada), o watchdog "backend degradado > X min → recycle forzado".
**Estado:** CORREGIDO (`65104849`). Tras `FORCED_RECYCLE_ABORT_THRESHOLD` aborts consecutivos de
`confirm_stop`, `_restart_backend` escala a un forced recycle (flush best-effort de AMBOS recorders +
espera acotada, luego kill igual). El streak se consume al disparar (no queda pegajoso) y `status`
surfacea `last_forced_recycle_at`.

### C — CRÍTICO · Un reinicio abortado deja los recorders caídos → hueco de grabación (~3–4 min)
Al disparar el reinicio, `confirm_stop` **detiene los recorders antes** de confirmar que el reinicio
podrá completarse. Cuando aborta (07:00 UTC), los recorders quedan STOPPED y el watchdog recién los
relanza ~3–4 min después. El mecanismo anti-pérdida terminó **abriendo un hueco**.
**Solución sugerida:** no detener recorders hasta confirmar que el reinicio procede; si se aborta,
re-arrancarlos de inmediato en el mismo handler sin esperar los 2 ciclos del watchdog.
**Estado:** CORREGIDO (`65104849`). Al abortar el restart destructivo, si el backend sigue vivo,
`_restart_backend` re-asegura AMBOS recorders (`_ensure_recorder` + `_ensure_l2_raw_recorder`) en el
mismo handler, cerrando el hueco sin esperar los 2 ciclos del watchdog.

### D — CRÍTICO · Bug de esquema: se pierden señales por columna faltante
`table signal_history has no column named convergence_score` → tras 3 reintentos, `"señal perdida"`
(observadas `LONG` y `CLOSE_LONG` de `05152026_diagnostic_vwap_tap_fidelity`). Pérdida de datos directa.
**Solución sugerida:** migración de esquema (`ALTER TABLE signal_history ADD COLUMN convergence_score`)
o alinear el INSERT con el esquema real.
**Estado:** CORREGIDO (`028a22e8`).

### E — ALTO · "Stop que no detiene": el supervisor huérfano resucita el backend
`supervisor.py stop` mató el backend pero no al loop supervisor (el trust-gate no lo reconoció como
propio) → el loop huérfano relanzó el backend solo, con estado inconsistente. Riesgo de dos supervisores.
**Solución sugerida:** el `stop` debe terminar de forma fiable el loop rastreado (PID+heartbeat del
state file) o exponer `stop --force`; `status` debe reflejar el loop realmente vivo.
**Estado:** CORREGIDO (esta rama). El loop estampa un heartbeat (`supervisor_heartbeat_at`/`_pid`) cada
ciclo y alrededor de sus esperas largas de restart. `stop`/`status` usan un contrato de propiedad
**tri-estado** (`ours`/`foreign`/`unknown`) donde el heartbeat solo avala un kill cuando WMI está mudo
(`unknown`), nunca cuando identifica un proceso ajeno (evita matar a un inocente bajo reutilización de
PID). Tier de **disown** (foreign + heartbeat viejo → descarta la referencia sin matar, exit 0) y
**preserve-on-doubt** (no probable + sin `--force` → preserva + exit 1). Ver invariante I-12 en
`docs/DEPTH_AND_SUPERVISOR.md`.

### F — ALTO · Cold-start al borde del timeout de 30 s → reinicio espurio al arranque
El primer arranque tardó > 30 s (seeding de indicadores) → `"reinicio fallido"` → reintento.
**Solución sugerida:** subir el timeout de arranque (45–60 s) o hacerlo adaptativo, separado del
timeout de salud en régimen.
**Estado:** CORREGIDO (esta rama). **Corrección del registro:** el diagnóstico original asumía que solo
el cold-start siembra indicadores y que los restarts steady-state NO re-siembran — eso es FALSO. **CADA**
restart lanza un uvicorn nuevo que re-corre `initialize()` → seeding completo (klines/OI, sin guard de
"ya-sembrado"), así que TODOS los restarts pagan el seeding, no solo el primer arranque. Por eso se
subieron AMBOS presupuestos, no solo el de cold-start: `BACKEND_STARTUP_WAIT_S` 45→**90** (cubre el
seeding en cada restart) y `BACKEND_COLD_START_WAIT_S` **120** (primer arranque paga además el
page-cache/imports fríos). El split viejo (45/90) dejaba los restarts degraded/RSS/crash — los que
ocurren justo cuando el host ya está lento — en el presupuesto MÁS corto, reproduciendo F en el path que
más importa.

### G — MENOR · Observabilidad: el cliente REST loguea errores de red vacíos
`backend.binance.rest_client` emite `"Error de red en intento 1/3: . Reintentando"` con el mensaje
en blanco.
**Solución sugerida:** incluir `type(exc).__name__` + `repr(exc)` en el log del reintento.
**Estado:** CORREGIDO (esta rama). El log de reintento de red ahora surfacea `type(exc).__name__` + `str`
(fallback a `repr` cuando el mensaje está vacío) + `exc.__cause__` cuando existe (httpx suele encadenar
el `OSError`/error ssl subyacente), y ambos logs de reintento (red y 5xx) incluyen el `path`; el de 5xx
además incluye el status code — para saber QUÉ endpoint está flapeando.

---

## Lo que funcionó bien

- **El supervisor recupera crashes:** el crash orgánico (03:35) se detectó por puerto libre y se
  reinició limpio en ~1 min.
- **El flush graceful no perdió datos:** en los `stop` manuales, HF y L2 flushearon sin pérdida.
- **El fail-closed protege el buffer:** el diseño que aborta el teardown cuando no puede confirmar
  estado seguro evita corrupción — el problema (C) es el **orden** de las operaciones, no el principio.
- **El fix del checkpoint quedó vivo:** L2 pasó de 1,0 s a 5,0 s; crecimiento en disco de ~50 a ~30 MB/h.
- **Cooldown anti-loop y caza de huérfanos** funcionaron sin falsos positivos.

---

## Herramienta de diagnóstico

`scripts/supervisor_healthcheck.py` — read-only, solo GET a `localhost:8000` contra una allowlist,
sin efectos secundarios. Corre un snapshot por invocación (pensado para schedule horario) y agrega el
timeline con `--report`. Revisado por JD (2 jueces ciegos + reliability + resilience): contrato
read-only confirmado, 0 blockers.
