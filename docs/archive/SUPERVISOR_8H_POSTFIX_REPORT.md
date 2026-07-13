# Informe — 8 h de monitoreo en vivo post-fix de la fuga de heap

**Ventana:** 2026-07-10 07:19:36 → 13:25 UTC (más un incidente a las 13:38, ver §5).
**Código:** rama `fix/backend-heap-leak`, worktree `.worktrees/heap-leak`.
**Datos:** 360 muestras de RSS (1/min), 440 minutos de telemetría `[LOOP-LAG]`, WebSocket real de Binance.
**Instrumentación:** `scripts/profile_recorder_flush.py` (offline) + sampler ad-hoc → `rss_curve.csv`.

Este informe complementa `docs/SUPERVISOR_12H_HEALTH_REPORT.md`, cuyo **hallazgo A** (fuga de heap)
queda validado como resuelto de raíz.

---

## 1. Veredicto: el fix está validado en campo

| Métrica | Pre-fix (VPS, 12 h) | Post-fix (8 h) |
|---|---|---|
| RSS | 429 MB → 4.885 MB (kill a 6.211 MB) | 172,7 → pico 385,2 → **250,9 MB final** |
| Recycles por RSS | ~20 | **0** |
| Aborts de `confirm_stop` | ~16 de 20 | **0** |
| Forced recycles | 2 (sin estado seguro) | **0** |
| HTTP 500 al iniciar recorder | recurrente | **0** |
| Líneas `ERROR` | muchas | **0** (salvo la del incidente §5) |
| Diffs descartados | — | **0** |

### La prueba que importa

El bug afirmaba: *el pico de allocación de cada flush crece **4,41 MB por cada 1.000 filas** ya
presentes en el archivo del día (R² ≈ 1,0)*.

En 8 horas el archivo del día pasó de **44 a 261 shards** (0 → 173 MB en disco).

**Regresión post-warmup (>60 min, n = 301):**

```
pendiente RSS/shard = -0,676 MB por shard
correlación r       = -0,942
RSS 384,7 -> 250,9 MB   mientras   shards 79 -> 261
```

La correlación no se debilitó: **se invirtió**. El RSS *baja* mientras el archivo del día crece.

Complemento: el **pico de 385 MB quedó inmóvil durante las últimas 3 horas** mientras el archivo
crecía de 98 a 173 MB. Con el mecanismo viejo ese pico tenía que haber trepado en cientos de MB.

**El mecanismo no está mitigado. No existe.**

### Curva de RSS (medias por tramo, PID 65256)

| minuto | RSS medio | Δ | shards |
|---|---|---|---|
| 0-15 | 224,2 MB | — | 51 |
| 15-30 | 255,2 MB | +31,0 | 60 |
| 30-45 | 267,9 MB | +12,8 | 69 |
| 45-60 | 305,3 MB | +37,3 | 79 |
| 60-75 | **375,7 MB** | +70,4 | 87 |
| 75-90 | 366,6 MB | −9,1 | 96 |
| 90-105 | 339,7 MB | −26,9 | 105 |
| 105-120 | 334,9 MB | −4,8 | 114 |
| … | … | … | … |
| final | **250,9 MB** | | 261 |

Joroba de warmup que se libera. No es una fuga.

---

## 2. Cuatro bugs encontrados — todos **preexistentes en `origin/master`**

Ninguno es regresión de la rama. Los destapó la telemetría `[LOOP-LAG]` reescrita (fix F4).

### 🔴 B1 — Fail-open en la adquisición del writer marker (seguridad de datos) · ALTA

**Dónde:** `backend/recorder/depth_l2_raw_recorder.py:961-967` y `backend/recorder/depth_hf_recorder.py:388`

```python
try:
    result = _sp.run(["tasklist", "/FI", f"PID eq {holder_pid}", "/NH"], ...)
    pid_alive = str(holder_pid) in result.stdout
except Exception:
    pid_alive = False        # "no pude averiguarlo" == "está muerto"
```

Si `tasklist` falla o hace timeout, el recorder concluye que el dueño del lock murió, **le roba el
marker y arranca a escribir**. Resultado: **dos writers sobre el mismo directorio parquet**.

Es exactamente la clase de bug del **hallazgo E** ya cerrado (`_is_pid_trusted_supervisor` colapsaba
"PID ajeno vivo" con "WMI no pudo responder"). La lección se aplicó a `scripts/supervisor.py` —que
hoy tiene tri-state y documenta *"liveness indeterminada"* en la línea 585— pero **nunca llegó a los
recorders**, que son justamente los que custodian data irrecuperable.

**Solución:** tri-state y **fail-CLOSED**. Indeterminado ⇒ no arrancar. Reusar el helper del
supervisor en vez de duplicar la lógica en dos archivos.

### 🔴 B2 — `subprocess.run()` sincrónico dentro de un `async def start()` · ALTA

**Dónde:** mismo sitio. `routes.py:1546` hace `await l2.start()`; `routes.py:1379` hace
`await hf.start()`. Ambos `start()` corren `tasklist` **bloqueando el event loop**.

Medido en producción:

| lag | origen |
|---|---|
| 2.324,1 ms | `start(depth_l2_raw_recorder.py:961)` (arranque) |
| 2.276,6 ms | ídem (arranque) |
| **3.433,5 ms** | `start(depth_hf_recorder.py:387)` (durante el reinicio §5) |
| 621,4 ms | ídem |
| 2.730,9 ms | `start(depth_l2_raw_recorder.py:961)` (durante el reinicio §5) |

Se dispara **siempre que existe un writer marker previo**, es decir **en cada recycle** — cuando el
sistema menos puede permitírselo. Durante el reinicio real de §5 sumó **~6,8 s de event loop
congelado**, y produjo el **único evento del bucket `>3s`** de toda la corrida.

**Solución:** `await asyncio.to_thread(...)`. Sale en el mismo commit que B1 (misma función).

### 🟠 B3 — El `IndicatorScheduler` desacopla el scheduling, **no el GIL** · MEDIA (arquitectónico)

`CLAUDE.md` promete: *"El event loop solo acumula datos crudos en buffers O(1). Cada 2 s, un thread
pool calcula todos los indicadores."*

La promesa no se cumple a nivel de GIL. Esos threads hacen cálculo Python puro y **matan de hambre al
event loop**, que es quien lee el WebSocket.

Un ciclo de 3,1 s (`sched_max` saltó de 605 ms a **3.144 ms**) produjo **5 stalls en 30 segundos**.

Culpables reales (campo `busy_thread`):

- `_compute_cycle_sync(indicator_scheduler.py:284)` ×2
- `_analyze_window(sweep.py:196)`
- `bucket(dom.py:102)` ← `_build_levels` ← `process_depth`
- `process_trade_sync(module.py:441)`
- `compute(volume_profile.py:369)`

**No fue volatilidad:** ese minuto tuvo 644 diffs contra una mediana de 594 (+8 %). Un solo ciclo
pesado bastó.

**Solución:** presupuesto de tiempo por ciclo con troceado, o vectorizar con numpy los tramos
O(niveles) y O(trades) — numpy suelta el GIL. Es la misma enfermedad del flush de pandas que se curó
en esta rama, en otro órgano. Merece su propio ciclo, con medición antes/después.

> **🟡 PARTIALLY ADDRESSED** (rama `fix/scheduler-gil-and-book-snapshot`): se implementó el
> presupuesto de GIL — `IndicatorScheduler._maybe_yield()` con `GIL_YIELD_BUDGET_MS=10` y
> `time.sleep(0.001)` (positivo: `sleep(0)` no entrega el GIL en Windows). Se llama en safe
> boundaries que no cambian ningún valor computado: cada 64 trades dentro de los tres loops
> per-trade, entre fases, entre bars y antes de signal_eval — interleaving puro (mismas llamadas,
> mismo orden, solo se intercala un sleep). NO se vectorizó con numpy (prohibido por fidelity:
> reordena acumulación float).
>
> **Alcance honesto:** el budget acota el hold SOLO entre boundaries instrumentados (entre llamadas
> a módulos, cada 64 trades, por bar) y con eso rompe el feedback loop de backlog de trades. NO
> acota todavía un hold atómico DENTRO de una fase: un solo `process_depth_sync()` (la cadena
> completa de detectores del Módulo 3.2 sobre el book entero — `bucket(dom.py:102)` ←
> `_build_levels` ← `process_depth`, nombrado arriba entre los culpables medidos) o un
> `on_period_close_sync` pesado pueden seguir reteniendo el GIL bastante más de 10ms. El
> `yield_hook` per-detector dentro de `backend/indicators/depth/module.py` que cerraría ese gap
> quedó DIFERIDO deliberadamente a un follow-up medido (cruza a `backend/indicators/**`,
> fidelity-sensitive).
>
> Medible via `max_gil_hold_ms` en `GET /api/scheduler/stats` y en la línea `[SCHED-TIMING]`
> (`gil_hold_max`) — esa métrica mide solo GIL hold real del worker (los waits sobre el main loop,
> p.ej. `signal_engine.evaluate()`, corren con el GIL liberado y se excluyen) y es la que va a
> revelar en producción si un hold atómico intra-fase sigue siendo problema. Tests bit-exact:
> `backend/tests/test_scheduler_gil_and_book_snapshot.py`.

### 🟡 B4 — `get_book_snapshot()` construye el book entero en el event loop · BAJA-MEDIA

**Dónde:** `backend/engine/dom.py:139-145`, llamado desde `backend/main.py:514` (throttle 0,5 s) y en
cada checkpoint (5 s).

```python
return {
    "bids": [[price, round(qty, 4)] for price, qty in self._bids.items() if qty > 0],
    "asks": [[price, round(qty, 4)] for price, qty in self._asks.items() if qty > 0],
```

Dos list-comprehensions sobre miles de niveles (`level_cap: 0`), con un `round()` por nivel.
**Un outlier medido: 1.079,4 ms.** Normalmente sub-milisegundo.

**Solución:** cap de niveles para el consumo de indicadores, o mover a executor. Prioridad baja por
frecuencia, alta por consecuencia.

> **✅ ADDRESSED** (rama `fix/scheduler-gil-and-book-snapshot`): NO se capearon niveles (el Módulo
> 3.2 necesita el book completo para walls estáticos — ver comentario en `backend/main.py`). En su
> lugar el loop ahora toma solo `DOMProcessor.copy_book_raw()` (copia C-level de los dicts, sin
> comprensiones por nivel) y la materialización legacy VERBATIM (`materialize_snapshot()`, mismo
> filtro `q>0` + `round(q,4)` + orden) corre 1x por ciclo de 2 s en el worker thread del scheduler
> — o en el executor del flush para el checkpoint del L2 raw recorder (`_checkpoint_row` acepta la
> forma cruda; los bytes del parquet quedan idénticos). `get_book_snapshot()` se conserva como API
> síncrona bit-exact (fallback legacy + oráculo). Tests de identidad bit-exact (incluido orden de
> listas): `backend/tests/test_scheduler_gil_and_book_snapshot.py`.
>
> Nota de precisión: el push al scheduler (`push_depth`) corre en CADA evento depth (~10x/s), sin
> throttle de 0,5 s — ese throttle es solo del fallback legacy sin scheduler y del broadcast DOM.

---

## 3. El hallazgo metodológico: `blocked_at` sin `busy_thread` **miente**

En **5 de los 9 stalls**, `blocked_at` apuntó a `permessage_deflate.decode` o `ssl.read`. Es decir:
*"la culpa es de la librería `websockets`"*.

Falso. `zlib` y `ssl` **sueltan el GIL**. El loop no estaba bloqueado ahí: estaba *parado* ahí porque
un thread del scheduler no le devolvía el intérprete.

Solo el campo `busy_thread` reveló al culpable real. Ese campo existe porque un revisor de la ronda 1
de judgment-day (hallazgo R4-004) advirtió que el sampler nuevo *"reproduciría, en forma más suave, la
mala atribución que vino a matar"*. Tenía razón.

**Sin ese campo, este informe habría mandado a optimizar `websockets`.**

### Calibración honesta de severidad

- **9 stalls en 440 minutos observados.**
- Los minutos normales: ~530-554 ciclos, **todos bajo 200 ms**.
- Solo un puñado de minutos con algún ciclo > 500 ms.

Esto no es un sistema en llamas. Son bordes reales en un sistema sano.

### Limitación conocida de la telemetría

Para stalls cercanos al umbral (~500-600 ms) el sampler puede registrar el *cuánto* sin el *quién*
(`blocked_at=n/a busy_thread=n/a`): despierta cada 250 ms y descarta muestras fuera de ventana. Para
los stalls de 1 a 3,4 s sampleó correctamente las 9 veces. Es un compromiso de diseño deliberado —
samplear más seguido cuesta CPU permanente para cazar los stalls menos dañinos.

---

## 4. Integridad de datos tras un kill duro: intacta

- **454/454 shards legibles. 267.085 filas. Cero corruptos.**
- **Cero archivos `tmp*` huérfanos.** Ninguna escritura truncada.
- Cero líneas de pérdida/truncado en el supervisor.

Esto valida empíricamente una decisión de diseño de F1: se **rechazó** la opción de appendear
row-groups con un `ParquetWriter` de larga vida, porque un kill a mitad de row-group deja el archivo
del día **sin footer, ilegible entero**. Ocurrió exactamente ese kill (§5) y el diseño
shard-por-flush lo absorbió sin perder un byte.

**Salvedad honesta:** un kill duro siempre se lleva los buffers en memoria — hasta ~2.000 diffs
(≈ 3 min de datos). Es por diseño y está documentado.

---

## 5. Incidente sin causa raíz: muerte súbita del backend (13:38 UTC)

El backend (PID 65256) **desapareció sin dejar rastro**:

- Sin traceback. Sin `MemoryError`. Sin excepción.
- RSS en 250 MB, ciclos de indicadores en 0,4 ms.
- El log corta limpio a las 13:37:59, en medio de una línea normal.

Un crash de Python deja traza. Este no dejó ninguna. Tres hipótesis, **sin datos para elegir**:

1. **Crash en código nativo** (pyarrow/pandas en el executor) — no genera traceback de Python. La
   integridad perfecta de los parquet le juega en contra.
2. **Kill externo del entorno** (ver §6).
3. Fallo del propio uvicorn.

Queda **abierto como incidente sin causa raíz**. No se le atribuye una causa sin evidencia.

### La recuperación, en cambio, funcionó sola

```
13:38:11  ERROR  Backend esperado ausente y puerto 8000 libre — declarado caído, reiniciando
13:38:30  INFO   Uvicorn lanzado (PID 132496)
13:40:03  INFO   Marker huérfano del PID muerto limpiado; recorders GRABANDO
```

- Reinicio en **12 segundos**.
- El `.writer_lock` huérfano se detectó y limpió, distinguiendo **PID muerto** de **PID ajeno vivo**.
- **0 HTTP 500, 0 locks robados, 0 pérdida de archivos.**

El hallazgo E, funcionando en campo sobre kills duros reales (ocurrió 3 veces en la sesión).

---

## 6. Incidentes de método (del operador, no del producto)

1. **Job Object de Windows.** Los procesos lanzados desde la herramienta Bash quedan en un Job Object
   con `KILL_ON_JOB_CLOSE`. Ni `supervisor.py start --daemon` ni `Start-Process -WindowStyle Hidden`
   escapan: los hijos heredan el job y mueren con la sesión de shell. Se perdió 1 h 20 de ventana en
   dos muertes silenciosas a los ~38 min. **Solución:** `Invoke-CimMethod Win32_Process Create` (WMI),
   que crea el proceso desde el servicio WMI, fuera del job.

2. **Un snapshot horario que repite los mismos números no es estabilidad: es un sampler muerto.** La
   segunda caída se descubrió porque H2 devolvió exactamente los valores de H1. Todo monitoreo debe
   validar la **frescura** del dato (mtime del CSV), no solo su valor.

3. **`logs/supervisor.log` del worktree ya traía 36 líneas `"reciclando proactivamente"`** escritas
   por la suite de tests. Sin restar ese baseline, este informe habría reportado 36 recycles y
   concluido que el fix falló. **Los contadores deben acotarse al rango de la corrida viva.**

---

## 7. Recomendación

1. **B1 + B2 primero, en un solo commit.** B1 es corrupción silenciosa de data irrecuperable; la
   lógica correcta ya existe en `supervisor.py`. B2 vive en la misma función y escaló a ALTA con
   evidencia de campo (6,8 s de loop congelado durante un recycle real).
2. **B4** después: cambio acotado, bajo riesgo.
3. **B3** es el de mayor valor a mediano plazo, pero es arquitectónico. Merece su propio ciclo con
   medición antes/después, no un parche.

El **hallazgo A** de `docs/SUPERVISOR_12H_HEALTH_REPORT.md` puede darse por **cerrado con validación
empírica**.
