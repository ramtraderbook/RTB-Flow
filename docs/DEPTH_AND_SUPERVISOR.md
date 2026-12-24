# DepthRecorders + Supervisor 24/7

> Este archivo contiene detalles de implementación. Para la visión general, ver `CLAUDE.md` en la raíz.

---

## DepthRecorder (30s/SQLite) — `backend/recorder/depth_recorder.py`

- **Activación:** automática en `lifespan` startup. Toggle via API: `POST /api/recorder/depth/start|stop`
- **Intervalo:** 1 snapshot cada 30 segundos
- **Storage:** `data/depth_history.db` (SQLite con WAL)
  - Tabla `depth_snapshots`: id, timestamp, price
  - Tabla `depth_levels`: snapshot_id, price_level, bid_qty, ask_qty
- **Retención:** 14 días con auto-limpieza cada 100 ciclos (~50 min)
- **Tamaño:** ~150 MB con la ventana de 14 días llena (medido 2026-08-03: 154 MB). El "~30-40 MB" que decía esta línea estaba desactualizado por un factor de ~4 — no usarlo para dimensionar disco.
- **Usos:** `WallPersistenceAnalyzer` — que a su vez alimenta **(a)** el panel de muros persistentes del frontend y **(b)** el bloque de niveles DOM del **AI Analysis Engine**, donde es la **fuente primaria** de niveles del horizonte swing (ventana 168h; ver `docs/AI_MODULE.md` § "Horizonte swing"). Si este recorder está caído, el módulo AI pierde su fuente primaria de niveles y lo declara en `confidence_metadata.persistent_depth`.
- **API:**
  - `GET /api/recorder/depth/status` — estado + tamaño + snapshots + fechas
  - `POST /api/recorder/depth/start` — activar
  - `POST /api/recorder/depth/stop` — pausar
  - `GET /api/depth/recorder/stats` — stats legacy (compatible)
  - `GET /api/depth/persistent-walls` — análisis de muros persistentes
  - `GET /api/depth/wall-history` — historial de un nivel de precio

---

## DepthHFRecorder (1s/Parquet) — `backend/recorder/depth_hf_recorder.py`

- **Activación:** manual via API o CLI. `start()` NO se llama en el startup.
- **Intervalo:** 1 snapshot por segundo (throttle interno en `on_depth()`)
- **Storage:** `data/btcusdt/depth_snapshots/YYYY-MM-DD.parquet` (snappy)
- **Formato:** 82 columnas planas:
  `timestamp(int64 ms), mark_price(float64), bid_price_0..19, bid_qty_0..19, ask_price_0..19, ask_qty_0..19`
- **Buffer:** 3.600 registros en memoria (1h) → flush non-blocking via `asyncio.run_in_executor`
- **Append compatible:** conserva el archivo diario y sus 82 columnas. Si el schema
  (incluida metadata pandas) coincide y los timestamps existentes/nuevos son estrictamente
  crecientes y sin solapamiento, reescribe el histórico por bloques de hasta 4.096 filas,
  sin materializar el DataFrame completo del día. Cierra reader/writer antes del replace.
  Duplicados, desorden o diferencias de schema conservan el merge pandas original:
  concat + deduplicación por timestamp (gana la primera fila existente) + ordenamiento.
  Un archivo nuevo conserva el comportamiento previo, sin normalización adicional.
  Esto reduce copias en memoria en el caso habitual; **no elimina el I/O de reescribir
  el día ni convierte HF a shards**. Los buffers internos del codec también consumen memoria.
  Un error de escritura/replace conserva el original y el buffer pendiente; un fallo
  de lectura vuelve al camino original de merge/recovery. No modifica locks ni cancelación.
  Medición sintética aislada (2026-11-05, una ejecución por tamaño/versión): con 82.800
  filas previas + 3.600 nuevas, pico trazado 60,5→4,7 MiB, pero flush 0,66→0,76 s y
  RSS posterior 260,3→269,0 MiB. Datos/schema idénticos. Es una reducción del pico de
  asignaciones, no una promesa de menor RAM retenida, mayor velocidad o ausencia de fugas.
- **Single-writer safety:** Usa un marker atómico (`depth_snapshots/.writer_lock`) creado
  con `os.O_CREAT | os.O_EXCL`. Solo una instancia puede grabar al mismo directorio.
  El marker contiene PID + timestamp de inicio. Se libera en `stop()` ordenado.
  El supervisor barre markers huérfanos al arrancar (`_sweep_stale_depthhf_marker`).
- **Sidecar recovery:** Si un Parquet existente está corrupto, los nuevos datos se
  escriben a `*recovery_*.parquet` (NUNCA se sobreescribe el original). Los sidecars
  se reportan en `get_status()` (`recovery_sidecars_count`, `recovery_sidecars`) y
  se loguean en cada `start()`. El operador debe revisarlos y resolverlos manualmente;
  el sistema NO los auto-mergea.
- **Tamaño estimado:** ~50-80 MB/día · ~350-560 MB/semana · ~1,5-2,5 GB/mes
- **Auto-limpieza:** NO. El usuario limpia manualmente via CLI o API.
- **Shutdown:** flush automático del buffer al cerrar el backend (estuviera corriendo o no)
- **API:**
  - `POST /api/recorder/depth-hf/start` — inicia (409 si ya está activo; **500 si `start()` falla** — writer_lock ocupado/liveness indeterminada, fix C1)
  - `POST /api/recorder/depth-hf/stop` — detiene + flush → retorna resumen de sesión
  - `GET /api/recorder/depth-hf/status` — estado + sesión actual + archivos en disco
  - `DELETE /api/recorder/depth-hf/clean?before=YYYY-MM-DD` — elimina archivos anteriores

### Estados de los recorders y compatibilidad

HF no inicializado conserva HTTP **503** y `detail="DepthHFRecorder no inicializado"`,
con campos adicionales `status="not_initialized"`, `running=false`. L2 conserva HTTP
**200** con esos dos campos. No se modifican los contratos de start/stop ni los gates de identidad.
El supervisor reconoce también el `detail` exacto de versiones anteriores, pero un 503
sin motivo explícito, un error distinto o datos contradictorios (running, buffer pendiente,
stop_failed o writer_lock) **no** prueban ausencia ni permiten dar por asentada esa espera.

La CLI muestra `Estado: NO INICIALIZADO (DepthHFRecorder)` y conserva **exit 1**;
los fallos genéricos siguen siendo errores. El healthcheck añade el estado explícito al
snapshot, pero conserva `HTTP 503` en `endpoint_errors`: no convierte ausencia en salud verde.

### CLI: `scripts/depth_recorder_cli.py`

```bash
python scripts/depth_recorder_cli.py start              # Inicia grabación (Ctrl+C para detener)
python scripts/depth_recorder_cli.py status             # Estado, rango disponible, lista de archivos
python scripts/depth_recorder_cli.py clean --before 2025-03-15  # Elimina archivos anteriores
```

## DepthL2RawRecorder (diffs L2 crudos + checkpoints) — `backend/recorder/depth_l2_raw_recorder.py`

- **Activación:** manual via API únicamente (no hay CLI dedicado — usar `curl`/HTTP directo,
  ver endpoints abajo). `start()` NO se llama en el startup ni en el supervisor.
- **Qué graba:** DOS streams separados, con los IDs de secuencia REALES de Binance
  (`U`/`u`/`pu`, no sintetizados):
  - `diff/` — un row por mensaje `@depth@100ms` aplicado después del puente.
  - `checkpoint/` — semilla tras el puente de cada segmento, más snapshots a cadencia
    configurable (`checkpoint_interval_s`, default 5.0s). Se toma `copy_book_raw()` justo
    después del update; el executor materializa el Parquet sin redondear las cantidades
    del carril alineado, para que coincidan con los diffs absolutos.
  - Dentro de un segmento, con `level_cap=0`, se puede reconstruir cada checkpoint
    desde el checkpoint anterior y los diffs intermedios. Un `level_cap` explícito
    sigue truncando las fotos y no ofrece esa garantía de libro completo.
- **Alineación REST/WS (también en startup):** Data espera el stream antes de pedir
  `/depth`. Conserva `lastUpdateId`, descarta `u < lastUpdateId` y exige
  `U <= lastUpdateId <= u` para el primer diff. Después, exige `pu == u` anterior.
  REST se parsea fuera del loop; un solo owner síncrono del loop aplica el puente,
  los diffs y el tap al recorder. Una respuesta de una generación de alineación
  invalidada no puede activar un libro; el timer no reemplaza un libro sano ni
  elimina niveles profundos. REST solo vuelve al recuperar un libro inválido.
- **Cortes:** un gap, reconnect, pérdida de cola o agotamiento del buffer de alineación
  (512 mensajes) cierra el segmento. Se pausa la grabación de diffs hasta otro puente.
  Si el libro supera 50.000 niveles activos totales, también se corta en vez de podar
  niveles en silencio. La nueva semilla usa timestamp y `u` reales del puente, que se
  pliega al checkpoint sin emitir un diff de enlace ni reescribir `pu`. Ese checkpoint
  es una referencia independiente: `DepthL2Reconstructor.has_reference_boundary()`
  detecta el salto sin modificar el esquema. Esto no declara automáticamente un
  intervalo de gap a todos los lectores puntuales ni recupera los niveles que nunca
  llegaron en el REST de 1.000 niveles por lado o en diffs.
- **Formato:** nested list-columns (`bid_prices`/`bid_qtys`/`ask_prices`/`ask_qtys` como
  `list<float>`), validado empíricamente (round-trip pyarrow snappy, ancho variable,
  lado vacío, qty=0 — ver tests).
- **Storage (layout SHARDED, un shard NUEVO por flush — append-only):**
  `data/btcusdt/depth_l2_raw/{diff,checkpoint}/YYYY-MM-DD/{first_ts:013d}-{last_ts:013d}.{time_ns}.parquet`
  - **Por qué:** el layout viejo (un `YYYY-MM-DD.parquet` plano por día) hacía
    read-modify-write del día COMPLETO en cada flush. Con list-columns object-dtype eso
    aloca transitoriamente ~4,4 MB por cada 1.000 filas ya en el archivo — el pico crecía
    con las horas transcurridas del día UTC y un solo flush avanzado el día cruzaba el
    RSS-recycle de 2500 MB del supervisor (hallazgo A), además de lag del event loop por
    el trabajo pandas multi-segundo con el GIL tomado. Medido: pico de flush 32,6→255,4 MB
    (lineal con el día) antes; **6,4 MB planos** después. Test de regresión:
    `backend/tests/test_depth_l2_flush_peak.py`.
  - El writer ordena y dedupea SOLO dentro del batch ((timestamp,U,u,pu), estable); el
    orden/dedup GLOBAL vive en el reader (`DepthL2Reconstructor.load()` re-ordena y
    dedupea en memoria — ningún consumidor depende del orden en disco). Duplicados
    cross-flush (posibles tras `_requeue_after_failed_write` con un write parcial
    fallido) los absorbe el reader; un diff duplicado es idempotente para el book y el
    dedup en lectura evita que dispare `gap` en falso.
  - El rango `[first_ts, last_ts]` del nombre permite al reader podar shards sin abrir
    footers de parquet; `time_ns` hace el nombre único entre restarts.
  - **Legacy sin migración:** los `YYYY-MM-DD.parquet` planos pre-shard siguen siendo
    leídos (dual-read del reconstructor: legacy + shards del mismo día se mergean — el
    día del deploy convive un legacy parcial congelado con un shard-dir creciente),
    contados y purgados por el size-cap, hasta expirar por retención.
- **Cadencia de checkpoint:** gateada por el TIMESTAMP DEL EVENTO (`depth["timestamp"]`,
  sim-time/trade-clock), NO wall-clock — determinístico, cumple la regla de fidelity.
- **Config (defaults):** `checkpoint_interval_s=5.0, retention_days=7, level_cap=0
  (uncapped), max_gb=90.0, buffer_size=2000, fmt="nested"`. El checkpoint es un PISO FIJO de disco
  (~70% del footprint medido a 1s; a 5s ese peso cae ~5x) que solo actúa de semilla
  del reconstructor; los diffs @100ms
  llevan la señal. 5s (vs 1s) recorta ese piso sin perder fidelidad — el book se
  reconstruye a 100ms igual; solo crece la ventana de recuperación tras un gap de
  secuencia (≤5s). Override: env var `DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S` (env de
  PROCESO, ver abajo — NO se lee del `.env`).
- **Hot path:** `on_depth(diff_message, book_snapshot_or_none)` es estrictamente O(1)
  (append a buffers en memoria, cero I/O). El caller (`backend/main.py`) decide con
  `checkpoint_due()` si arma el snapshot — y desde B4 arma solo `copy_book_raw()` (copia
  C-level de dicts, síncrona en el loop justo tras aplicar el diff, preservando el acople
  con `last_u`); la materialización a listas ya no corre en el event loop.
- **Single-writer safety:** marker atómico propio en `depth_l2_raw/.writer_lock`
  (independiente del de `DepthHFRecorder`/`DepthRecorder` — no los toca ni los lee).
- **Sidecar recovery: YA NO APLICA al L2 raw.** El writer sharded nunca lee un Parquet
  existente, así que "archivo existente corrupto" no puede ocurrir en el write — la rama
  de sidecars `.recovery_*.parquet` se eliminó por construcción. **OJO con los sidecars
  legacy que queden en disco:** el reconstructor **NO los lee** (solo matchea
  `YYYY-MM-DD.parquet` y day-dirs `YYYY-MM-DD/`) — su contenido NO está cubierto por
  ninguna lectura automática. Por eso el size-cap los **cuenta para el presupuesto pero
  NUNCA los borra** (`preserved_sidecars` en el resultado): son data potencialmente
  irrecuperable **pendiente de revisión manual** (se loguean al start). El operador debe
  revisarlos y borrarlos/mergearlos a mano. (`DepthHFRecorder` conserva su propio patrón
  de sidecar, sin cambios.)
- **Retención (por PESO, automática):** el recorder se auto-enforcea un **size-cap**
  (`max_gb`, default genérico de 90 GiB) desde su timer periódico
  (~1x/h): borra los días más viejos (`diff/` + `checkpoint/`, archivos planos legacy Y
  shard day-dirs, orden oldest-first cruzando ambos layouts; los day-dirs vaciados se
  eliminan) hasta bajar del cap, con un **piso de 2 días** (nunca toca el día en escritura). Preferido sobre por-fecha para
  un presupuesto de disco fijo: se autoajusta a días volátiles (el diff se dispara).
  `max_gb=0` desactiva. `retention_days` YA NO purga solo — quedó como cutoff por defecto
  de `delete_before()` para limpiezas manuales por fecha (el endpoint `/clean` exige
  `?before`; nada lo llama en loop).
  **Data split en vivo:** si `DEPTH_L2_RAW_MAX_GB` no está definida en el entorno de
  proceso, el tope es 400 GiB desde el primer arranque, tanto con `scripts\start_data_split.cmd`
  como con `python scripts/supervisor.py start --split`. No se lee `.env`. El campo
  conserva el nombre `max_gb`, pero la unidad es GiB (1 GiB = 1024³ bytes).
  La purga automática sigue habilitada con 400. Los overrides numéricos finitos y no
  negativos (incluidas fracciones y `0`) se guardan normalizados en `split_environment`
  y conservan su efecto al reiniciar el backend o cuando el watchdog relanza Data.
  Un valor inválido se reemplaza por 400 GiB, sin guardar el texto original. Si un
  estado split anterior no tiene el tope guardado, el watchdog toma un override válido
  de su entorno o usa 400 GiB en vez de volver a 90 GiB silenciosamente. El arranque
  manual recomendado es el próximo reinicio controlado con el launcher; no hay recarga
  en caliente ni purga manual. Ver [capacidad y comprobación](OPERATIONS_RUNBOOK.md#data-y-data-ui).
  **Visibilidad:** la medición es el TOTAL del recorder en disco (no un contador de
  sesión). Se ve en la línea `[STATUS]` del supervisor (`X.X/<cap> GB disco`, etiqueta
  histórica), con un WARNING al ≥90% del cap y un milestone cada 10 GiB en `backend.log`.
  `get_status` expone `config.max_gb`, `disk_total_gb`, `last_size_cap` y `last_size_cap_error`.
- **Fuera de alcance (este slice):** queue-position/por-orden (no se modelan IDs de
  orden individuales), y cualquier consumidor (replay/detector/Nautilus) — solo captura.
- **⚠️ Rollback tras el layout SHARDED:** un binario PRE-shard no lee los day-dirs
  `YYYY-MM-DD/` — todo lo grabado como shards queda invisible para ese binario (recorder
  Y reconstructor viejos), y su writer volvería a crear/append el `YYYY-MM-DD.parquet`
  plano del día. La data sharded NO se corrompe (el binario nuevo la vuelve a ver), pero
  el día del rollback queda partido en dos vistas que solo el reconstructor dual-read
  nuevo mergea. Si hace falta revertir, aceptar ese hueco de visibilidad o re-grabar.
  **⚠️ Consecuencia de DISCO (no solo de lectura):** el `enforce_size_cap_gb` PRE-shard
  solo matchea archivos planos `YYYY-MM-DD.parquet` — los day-dirs **ni se cuentan ni se
  purgan** para ese binario. Tras ≥7 días en el layout sharded, un revert puede dejar
  hasta ~90 GB de shards congelados INVISIBLES para el size-cap viejo **más** hasta
  90 GB de archivos planos sí contados, sobre un presupuesto de ~100 GB → disco lleno →
  fallas de flush en AMBOS recorders (L2 y HF) → pérdida de data. **Remediación del
  operador tras un rollback:** borrar manualmente los day-dirs `diff/YYYY-MM-DD/` y
  `checkpoint/YYYY-MM-DD/` que ya no se necesiten (o correr `delete_before` /
  `DELETE .../clean?before=...` desde el binario NUEVO antes de revertir), y vigilar el
  espacio en disco hasta que el layout quede homogéneo.
- **⚠️ Rollback UNSAFE tras el fix G6 (`last_u`):** los checkpoints incluyen la columna
  `last_u` (`final_update_id` del último diff aplicado antes del snapshot — ver
  `CHECKPOINT_COLS`). Con el layout sharded ya no hay concat/backfill en el write (el
  reader normaliza `last_u` ausente → sentinel -1 por archivo), pero hacer rollback a un
  binario PRE-G6 sobre un `checkpoint/YYYY-MM-DD.parquet` plano legacy ya tocado por G6
  sigue siendo **inseguro** (el código viejo contamina la columna con `NaN`). No reusar
  ese archivo plano — rotar o aceptar la pérdida de continuidad de `last_u` de ese día.
- **API:**
  - `POST /api/recorder/depth-l2-raw/start` — instancia bajo demanda + inicia (409 si ya activo; **500 si `start()` falla** — writer_lock ocupado, fix D2)
  - `POST /api/recorder/depth-l2-raw/stop` — detiene + flush final → resumen de sesión
  - `GET /api/recorder/depth-l2-raw/status` — estado + buffers pendientes + config
  - `DELETE /api/recorder/depth-l2-raw/clean?before=YYYY-MM-DD` — limpieza manual por
    fecha (`before` es **obligatorio** — no acepta "sin fecha")
  - `DELETE /api/recorder/depth-l2-raw/enforce-size-cap?max_gb=X` — purga por peso
    manual/ad-hoc (borra días viejos hasta bajar de X GB; la automática ya la corre el recorder)

### Spike de medición: `scripts/measure_l2_raw_size.py`

Script **USER-RUN** (NO ejecutable por un agente en esta sesión — requiere horario de
mercado real y una conexión WS en vivo). Reutiliza el mismo tap point que el recorder
(REST snapshot init + `@depth@100ms` vía `DOMProcessor`), pero NO toca `backend/main.py`,
no adquiere ningún `.writer_lock`, y escribe solo en un directorio temporal efímero — no
en el directorio de producción.

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/measure_l2_raw_size.py --minutes 30 --checkpoint-secs 1 --cap 0
```

El reporte imprime:
- **bytes/día extrapolados** para el archivo DIFF y el CHECKPOINT (formato nested)
- **distribución de niveles por checkpoint** (p50/p95/p99/max) → para fijar `level_cap`
- **distribución de ancho por diff** (niveles cambiados) → para dimensionar el archivo DIFF

Con esos números reales, ajustar `retention_days` / `checkpoint_interval_s` / `level_cap`
en la config del `DepthL2RawRecorder` (constructor o `start()` del control surface) —
**NO requiere cambio de código**, solo config. El spike **NO bloquea** el ship del
recorder con sus defaults documentados (`checkpoint_interval_s=5.0, retention_days=7,
level_cap=0`); solo refina esos defaults post-deployment.

### Notas técnicas de ambos recorders
- Los dos recorders son INDEPENDIENTES y pueden correr simultáneamente
- BookTracker es el CORE del Módulo 3.2: compara snapshots consecutivos del orderbook
- `BookTracker.process_depth(depth)` acepta `{"bids": [[p,q],...], "asks": [[p,q],...]}` — formato usado tanto en live como en replay
- **OB Depth (Módulo 3.2) ya no hace polling REST.** `OBDepthCalculator` calcula 1/2/5/10% desde el libro live completo (WS `depth@100ms` mantenido por diffs); el snapshot REST `limit=1000` fue retirado porque se truncaba en ~0.25-0.30% del precio. Una banda solo se publica si se cumplen AMBAS: (a) **time-gate** desde el último seed/swap — 1%/2%: 5 min, 5%: 30 min, 10%: 60 min — y (b) **reach** (≥2 niveles en cada lado más allá del borde). El time-gate usa el timestamp de evento del exchange; `DepthModule` detecta nuevos seeds por el cambio de `generation` aditiva expuesta en el snapshot (`copy_book_raw`/`materialize_snapshot`), y sin esa clave cuenta desde el primer snapshot visto. Mientras no hay cobertura, `bid/ask/ratio/total` son `None` y `ob_depth_pressure` es `None`. La freshness `ob_depth` se toca desde el timestamp del evento depth live, no desde un poller de 30s. Si el libro live queda inválido (gap de secuencia o pérdida de transporte), el scheduler limpia las 17 keys de OB Depth a `None` en su ciclo de cómputo (sin tocar freshness) y descarta snapshots encolados previos a la invalidación; vuelven solo tras un nuevo seed con age y reach. El reach solo no bastaba: tras el reseed real del 2026-12-23 02:55:34 UTC, el ratio live/Binance (bid/ask) era ~0.48-0.65 a los 0.2 min pese a tener niveles lejanos; recién ~5 min (1%/2%), ~30 min (5%) y ~60 min (10%, sin referencia Binance más allá de 5%) estabiliza:

  | min desde seed | 1% bid/ask | 2% bid/ask | 5% bid/ask |
  |---:|---|---|---|
  | 0.2 | 0.65/0.48 | 0.52/0.49 | 0.48/0.44 |
  | 2 | 0.99/0.79 | 0.85/0.82 | 0.77/0.74 |
  | 5 | 0.97/0.95 | 0.99/0.97 | 0.96/0.89 |
  | 30 | 1.00/1.02 | 1.00/1.00 | 0.97/0.96 |
  | 60 | 1.03/1.00 | 1.00/0.99 | 0.97/0.97 |
- `DepthModule.initialize_for_backtest()` no tiene tareas periódicas de OB depth (no hay poller REST que saltar). Binance publica bandas de referencia de profundidad solo hasta 5%; el 10% es cálculo honesto sobre el mismo libro live, con time-gate conservador de 60 min, no una banda de referencia oficial.

---

## Monitor opcional de frescura Data

`scripts/data_freshness_monitor.py` es un proceso independiente, solo lectura: no
inicia ni detiene procesos ni recorders y no cambia el supervisor. Consume
`GET /api/health/hot-path` y, solo con `--expect-l2-recorder`,
`GET /api/recorder/depth-l2-raw/status`. El recorder L2 está desactivado por
expectativa por defecto; solo activar el flag si debe estar grabando. Distingue
stopped de unknown/unreachable. Con `running`, compara `current_session_diffs` solo dentro de la misma sesión `recording_since`: tras `--failures` lecturas consecutivas sin avance alerta `recorder_stalled`; solo el avance dentro de una sesión recupera ese incidente. Una sesión nueva establece otra referencia sin recuperar un stall activo; una fecha de sesión ausente o inválida o un contador inválido es unknown, y una baja reinicia la referencia sin acreditar avance. Esto no prueba frescura persistida en disco.
El hot-path reporta edad de aggTrade, conexión WS y salud; no verifica que un
frontend o consumidor externo reciba datos end-to-end.

Configurar `RTB_MONITOR_TELEGRAM_TOKEN` y `RTB_MONITOR_TELEGRAM_CHAT_ID` en el
entorno del proceso, no en argumentos CLI ni en `.env` para este monitor. El
sender usa únicamente HTTPS oficial de Telegram, sin redirects ni proxy, y no
imprime excepciones o URLs. Ejemplo (con variables ya configuradas):

```bash
python scripts/data_freshness_monitor.py --interval 30 --timeout 5 --failures 3
python scripts/data_freshness_monitor.py --expect-l2-recorder
```

Solo se acepta una URL HTTP loopback (`--base-url`, default
`http://127.0.0.1:8000`). Tras tres polls no-ok consecutivos por defecto se
encola una alerta, incluso si cambia el motivo; el incidente termina solo ante
un poll ok. Las alertas y recuperaciones se conservan en orden en una cola de
memoria de hasta 128 mensajes, con un único intento por poll, sin bloquear la
observación de nuevos incidentes. Si la cola se llena, se descarta el mensaje
nuevo con un aviso genérico: pueden perderse alertas o recuperaciones. Una
respuesta incierta de Telegram puede producir duplicados al reintentar. El estado
es solo memoria: un reinicio pierde cola, deduplicación y recuperación pendiente. El intervalo se suma al
tiempo de las peticiones; un timeout no es garantía de plazo total DNS/OS. El
monitor en el mismo host no puede alertar si el host, proceso, red o Telegram
caen; para cobertura de host completo se necesita monitor externo independiente.
Sin telemetría adicional no certifica persistencia L2 ni disponibilidad de todos
los consumidores. No instalar ni arrancar automáticamente este proceso.

---

## Supervisor 24/7 — `scripts/supervisor.py`

Script supervisor que mantiene el backend FastAPI, el frontend Vite y el DepthHFRecorder corriendo sin intervención manual. Solo stdlib + `requests`.

### Qué hace
- **Health check cada 30s:** `GET /api/health/hot-path`. Requiere `healthy: true`
  (no solo HTTP 200). Si no responde en 5s → backend caído.
- **Trust gate (port-8000 ownership):** Antes de cualquier acción de control
  (kill, restart, flush, recorder), el supervisor verifica que el ocupante del
  puerto 8000 pertenezca a este proyecto mediante `BackendTrust` y el marcador
  `--app-dir <ROOT_DIR>`. Procesos no confiables reciben ERROR log + wait; NUNCA
  se matan ni se gestionan. Ver la sección "Invariantes (test-backed)" más abajo en
  este mismo archivo para la lista completa (I-1..I-12).
- **Reinicio automático del backend:**
  1. `confirm_stop()`: flush del DepthHF recorder + confirmar detenido (protegido
     por trust gate — solo flushea recorders de backends confiables).
  2. Parada COOPERATIVA de TODO backend del proyecto (ocupante del puerto con
     trust probado, PID rastreado y huérfanos): pedido atómico `stop-<pid>.json`
     al wrapper → Uvicorn ejecuta el shutdown del lifespan → el resultado
     "clean" exige recibo matching Y exit del PID probado (sonda tri-estado:
     una liveness indeterminada jamás colapsa a "muerto"). NO existe fallback
     forzado: ante timeout, recibo ausente/inválido, proceso viejo sin
     credenciales (`refused`) o dueño del puerto ambiguo, el reinicio ABORTA
     sin lanzar un segundo escritor — intervención del operador (ver
     `docs/COOPERATIVE_SHUTDOWN_TRANSITION.md` § 5). Un huérfano sin parada
     confirmada bloquea el reinicio.
  3. Espera 3s para liberar el puerto
  4. Lanza el backend vía el wrapper cooperativo `scripts/cooperative_backend.py`
     (uvicorn `backend.main:app --app-dir <ROOT_DIR> --host 0.0.0.0 --port 8000`),
     con el token de parada cooperativa inyectado SOLO por env. En venv Windows
     usa el intérprete base + `__PYVENV_LAUNCHER__` para conservar el venv sin
     redirector: el PID rastreado es el runtime real del backend.
     Al recibir la parada, el wrapper espera como máximo
     `--graceful-shutdown-timeout` (default 10s) a requests/WebSockets en curso;
     después Uvicorn los cancela y el lifespan shutdown (flush de recorders)
     corre igual. Con un flush de recorders normal (segundos) el recibo llega
     dentro del plazo de 30s del supervisor; el lifespan en sí no tiene tope,
     así que un flush excepcionalmente lento todavía puede excederlo. El valor
     debe ser finito y > 0. Sin ese tope, un request que nunca termina dejaba el backend
     con el puerto cerrado, vivo y sin recibo ("Waiting for background tasks
     to complete"), y el supervisor fail-closed no podía reiniciarlo
     (incidente 2026-11-13).
  5. Polling esperando `healthy: true`, acotado por `BACKEND_STARTUP_WAIT_S` (default 90s) en un
     restart de régimen, o por `BACKEND_COLD_START_WAIT_S` (default 120s) en el arranque inicial.
     Ambos son env de PROCESO (ver más abajo). El loop late (`_beat`) durante la espera.
  6. Espera 10s adicionales (conexiones WS de Binance)
  7. Inicia el DepthHFRecorder (retry x3 con 5s entre intentos; 409 = ya activo).
     Gated behind trust: nunca inicia un recorder contra un backend no confiable.
- **Cooldown con backoff específico por razón:** El supervisor distingue busy
  (carga transitoria ≤ 90s) de dead (sin respuesta tras el ceiling) mediante
  backoff exponencial (`_compute_no_response_backoff()`: base 5s, ceiling 90s).
  Contadores separados por modo de falla: `backend_no_response_count`,
  `hot_path_degraded_count`, `recorder_status_timeout_count`,
  `recorder_not_running_count`. Ver invariante I-3 en el contrato de seguridad.
- **Arranque del frontend (una sola vez al inicio; 5173 en all-in-one, 5174 en split):**
  - Si el puerto del perfil ya está ocupado → detecta el PID y no hace nada
  - Si no → lanza `npm run dev` desde `frontend/` con `shell=True` (Windows PATH)
  - **No se reinicia si se cae** — el frontend no es crítico para la grabación
- **Protección anti-loop:** 3 reinicios en 10 min → cooldown de 30 min con alerta en log
- **Log periódico cada 2h:** estado compacto (recorder on/off, snapshots, MB, frontend, reinicios)
- **Scheduler y captura:** `/api/health/hot-path` considera crítico un ciclo del IndicatorScheduler de más de 10s y la frescura de aggTrade (más de 15s); también comprueba la conexión WS. El supervisor reinicia Data tras tres lecturas degradadas consecutivas. La frescura del nodo de indicadores se reporta como no crítica: si el nodo cae o está calentando, eso por sí solo no reinicia Data (#340).
- **Apagado limpio (Ctrl+C / stop):** flush recorders → backend detenido SOLO
  por vía cooperativa (fail-closed: si el backend vivo no termina limpio, NO se
  detiene frontend ni supervisor) → barrido COOPERATIVO de huérfanos (los sin
  parada confirmada abortan el teardown) → verificar puerto 8000 libre → kill
  frontend del perfil (5173 all-in-one, 5174 split) → terminar o descartar el loop supervisor rastreado
  (contrato tri-estado, ver I-12). `stop` sale con
  código 1 ante cualquier rechazo o parada no confirmada, no solo por la
  pertenencia del loop. Un Ctrl+C/SIGTERM rechazado conserva el loop activo y
  reintenta habilitar HF/L2 con los gates de confianza existentes; no declara
  «Supervisor detenido» ni fuerza el backend.

### Archivos generados
| Archivo | Descripción |
|---------|-------------|
| `logs/supervisor.log` | Log del supervisor (UTC). Rotación por tamaño (5 MB × 5 archivos) **y por sesión** (H3): cada `start` foreground hace `doRollover()` si el archivo tiene contenido, así una sesión del supervisor nunca se mezcla con la anterior. Los comandos CLI (`status`/`log`/`stop`) NO rotan. Ancla grep-able del boundary: `NUEVA SESIÓN DEL SUPERVISOR {UTC} PID {pid}` |
| `logs/backend.log` | Logs de uvicorn. Rotación **por lanzamiento** (H3): cada `_start_uvicorn` rota el archivo si tiene contenido — un archivo rotado = una sesión del backend (`backend.log.1` … `.10`, retención `BACKEND_LOG_BACKUPS=10`, ≤~100 MB acotados; ya NO es por umbral de 10 MB). Cada sesión arranca con banner `=== NUEVA SESIÓN BACKEND {UTC} (supervisor PID …, reinicio de sesión #N, motivo=…) ===`, escrito directo al handle (sobrevive el fallback degradado a append si el rename falla por un lock ajeno) |
| `logs/backend.first-crash.log` | **Retención de crash loop (C3)**: en un crash loop sostenido la rotación por lanzamiento recicla los 10 slots (~2.2 h con cooldown) y expulsaría la PRIMERA sesión del burst (la causa raíz). La primera rotación tras una sesión previa **NO sana** copia el log acá ANTES de rotar y sella `backend_first_crash_captured` en el state — el archivo NO se sobreescribe durante el resto del burst. "Sesión sana" = acumuló ≥ `BACKEND_HEALTHY_SESSION_MIN_S` (600 s) entre `backend_started_at` y su último poll healthy (`backend_last_healthy_at`, sellado por el loop en cada health check OK — robusto a pausas de cooldown). Una sesión sana resetea el marcador; el PRÓXIMO incidente recaptura (sobreescribiendo el incidente viejo, ya obsoleto). Las sesiones sanas nunca se mezclan (H3 intacto) |
| `logs/frontend.log` | Logs de npm run dev (overwrite en cada arranque) |
| `logs/supervisor_state.json` | Estado persistente: PIDs, reinicios, cooldown, y el **heartbeat del loop** (`supervisor_heartbeat_at` = ISO UTC del último latido, `supervisor_heartbeat_pid` = PID que lo escribió). El loop refresca ambas claves cada ciclo de salud Y alrededor de sus esperas largas de restart (`_beat`); son la prueba positiva de propiedad que usan `stop`/`status` (ver I-12) |

#### Contadores de reinicio: sesión vs histórico (H2)

`restart_count` es el acumulado **de por vida** (persistido, nunca se resetea).
`session_restart_count` cuenta los reinicios de **ESTA sesión del supervisor**: se resetea a 0
exactamente en el boot de un proceso supervisor nuevo (`_stamp_session_boot`, mismo precedente que
`confirm_stop_abort_streak`) y se incrementa junto al histórico en `_record_restart_attempt` — nunca
divergen en cadencia. Cargar el estado (`_load_state`) NO es boundary de sesión y no lo resetea.
Los lectores muestran la sesión como señal de salud actual y el histórico como contexto:
`[STATUS] … Reinicios: N (histórico: M)` y `status` → `Reinicios: N en esta sesión (histórico: M,
último: …)`. El cooldown anti-loop NO usa estos contadores: sigue con la ventana deslizante de
`restart_timestamps`.

#### Aislamiento de tests: `RTB_SUPERVISOR_LOGS_DIR` (H4)

`LOGS_DIR` (y por derivación `supervisor.log`, `backend.log`, `frontend.log`,
`supervisor_state.json`) es overrideable con la env var de PROCESO `RTB_SUPERVISOR_LOGS_DIR`
(misma convención que `BACKEND_STARTUP_WAIT_S`: se lee de `os.environ`, **NO del `.env`**). Sin la
var, producción es idéntica. `backend/tests/conftest.py` la setea a un tmpdir **a import-time**
para TODOS los tests del scope pytest (sobrevive `importlib.reload` y se propaga a subprocesos;
el tmpdir se limpia al salir vía `atexit`, best-effort), limpia por test los handlers agregados al
logger singleton `supervisor`, y arma un **tripwire** que falla ruidosamente si un test llega a
modificar los 4 archivos reales de producción (`supervisor.log`, `supervisor_state.json`,
`backend.log`, `frontend.log` — snapshot `(mtime_ns, size)` por test). Los tests nunca deben
escribir líneas sintéticas de emergencia en el log que el operador usa para evaluar salud.

**Coexistencia con un supervisor vivo (C1):** el loop 24/7 late en `supervisor_state.json` cada
~30 s y escribe los logs continuamente — escrituras EXTERNAS que dispararían el tripwire como
falso positivo. Por eso el conftest detecta UNA vez por sesión pytest si hay un supervisor vivo
(heartbeat < 90 s de edad, o `supervisor_pid`/`supervisor_heartbeat_pid` vivo) y en ese caso
**desactiva el tripwire para toda la sesión** con un warning ruidoso. La Capa 1 (env var) sigue
garantizando el aislamiento; correr `pytest` con el supervisor arriba es soportado y la suite
debe pasar.

> ⚠️ **PELIGRO — split-brain**: `RTB_SUPERVISOR_LOGS_DIR` es **SOLO para tests/herramientas**.
> **NUNCA** la exportes en el entorno de un supervisor de producción: parte logs+estado en dos —
> `stop`/`status` desde una shell normal leen el estado del path default, no pueden probar
> pertenencia del loop, y un segundo `start` puede armar un **segundo supervisor** peleando por el
> puerto 8000 y los writer markers de los recorders (exactamente el desastre que el guard de
> instancia única existe para prevenir). Si el tripwire dispara porque hay un supervisor vivo, la
> remediación es **detener el supervisor antes de correr los tests o correr la suite desde otro
> worktree** — no tocar el entorno del supervisor. El boot del supervisor loguea siempre los
> `LOGS_DIR`/`STATE_PATH` resueltos y emite un WARNING ruidoso si detecta la var seteada.

### Comandos

En split, `scripts\start_data_split.cmd` inicia Data y su frontend en 5174;
`scripts\start_lab.cmd` inicia Lab independientemente y `scripts\start_lab_ui.cmd`
inicia su UI en 5173 en otra consola Windows. `python scripts/supervisor.py start --split`
persiste el modo Data; el watchdog lo conserva y un `start` sin `--split` limpia
solo el flag guardado para all-in-one. Un `RTB_LAB_EXTERNAL=1` heredado sigue
aplicando (legacy). El modo guardado no describe un backend ya activo ni lo reinicia
para aplicar el cambio. Lab se controla independientemente con
`python scripts/lab_supervisor.py start|stop|status|log` (start admite `--daemon`).
Perfiles: `frontend/README.md`. Operación y rollback: [`OPERATIONS_RUNBOOK.md`](OPERATIONS_RUNBOOK.md).

```bash
python scripts/supervisor.py start              # Foreground (Ctrl+C para apagado limpio)
python scripts/supervisor.py start --daemon     # Background (Windows — DETACHED_PROCESS)
python scripts/supervisor.py status             # Estado: supervisor + backend + frontend + recorder
python scripts/supervisor.py log --lines 100    # Últimas N líneas del log
python scripts/supervisor.py stop               # Flush recorder + parada cooperativa del backend + kill frontend
python scripts/supervisor.py stop --force        # Ver "doble sentido de --force" abajo (NUNCA fuerza el backend)
python scripts/supervisor.py clear-l2-marker    # Limpia marker huérfano del L2Raw (fail-closed)
python scripts/supervisor.py clear-hf-marker    # Ídem para el DepthHF (W3 — antes no existía)
python scripts/supervisor.py clear-l2-marker --force  # Override manual: borra SIN verificar liveness
python scripts/supervisor.py clear-hf-marker --force  # (solo tras verificar a mano — ver runbook I-7)
```

#### Doble sentido de `--force` en `stop`

`--force` cubre DOS escenarios distintos (ver I-12). **NUNCA fuerza la parada del
backend**: el protocolo cooperativo no tiene bypass (no existe taskkill/proc.kill
contra backends del proyecto; `stop --force` no omite el protocolo).

1. **Backends huérfanos del proyecto sin flushear** — si el puerto 8000 estaba ocupado por un PID no
   confiable esta corrida, un huérfano uvicorn de ESTE proyecto puede tener su buffer L2 sin flushear;
   sin `--force` se lista y se omite su parada; con `--force` se le envía igualmente el pedido
   COOPERATIVO (sin flush previo). Si no termina limpio (`timeout`/`refused`), queda sin parar y
   bloquea el teardown — jamás se mata.
2. **Loop del supervisor rastreado** — cuando ni la línea de comandos (WMI `"unknown"`) ni el heartbeat
   confirman que es nuestro loop, `--force` lo mata de todas formas (avisando que no se probó pertenencia).
   Esta semántica de kill aplica SOLO al PID del propio supervisor, nunca a un backend.

Sin `--force`, ambos casos se rehúsan y `stop` sale con **código 1** (preserve-on-doubt). El tier de
**disown** (PID `"foreign"` + heartbeat viejo más allá del margen) NO necesita `--force`: descarta la
referencia sin matar nada y sale con código 0.

#### Env vars de PROCESO del presupuesto de arranque del backend

`BACKEND_STARTUP_WAIT_S` (default **90**s) y `BACKEND_COLD_START_WAIT_S` (default **120**s) acotan la
espera a que el backend responda `healthy: true` tras un (re)arranque. **CADA** restart lanza un uvicorn
nuevo que re-corre `initialize()` → seeding completo de indicadores (klines/OI, sin guard de
"ya-sembrado"), así que el presupuesto steady-state YA cubre el seeding; el de cold-start es mayor solo
por el overhead extra de primer arranque (page-cache frío / imports). C9: cold se clampea hacia ARRIBA
a steady si un override los invierte. Ambas se leen de `os.environ`, **NO del `.env`** (mismo gotcha que
las vars del L2RawRecorder — pydantic-settings puebla `Settings`, no `os.environ`): para overridear hay
que exportarlas en el entorno del proceso que lanza el supervisor, no en `.env`. Un override por debajo
del piso (`_STARTUP_WAIT_FLOOR_S=10`) se clampea al piso; cualquier clamp se surfacea como warning
(bufferizado en import, emitido al iniciar logging y por stdout en los comandos CLI `start`/`status`/
`log`/`stop` — C8. `clear-l2-marker`/`clear-hf-marker` no las emiten).

### Decisiones técnicas
- Síncrono puro: `requests` + `subprocess` + `time.sleep()` en bucle. Sin asyncio.
- Daemon mode: `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` (Windows). stdout/stderr del hijo → DEVNULL; el file handler escribe en `supervisor.log`.
- Helpers genéricos `_kill_port(port)` / `_get_pid_from_port(port)`: con el
  protocolo de parada cooperativa ya NO se usan contra el backend (el bloque de
  kill por puerto 8000 fue retirado); `_get_pid_from_port` sigue usándose para
  identidad del frontend (5173). La parada del backend es exclusivamente
  cooperativa (`_request_cooperative_backend_stop`).
- Frontend: `shell=True` necesario en Windows para que `npm` se encuentre en PATH.
- Frontend logs en overwrite (`"w"`) — se sobreescriben en cada arranque del supervisor.
- Backend logs en append (`"a"`) dentro de una sesión, con rotación por lanzamiento entre sesiones (ver "Archivos generados" — H3).
- El supervisor en sí NO implementa auto-resiliencia interna (no hay un hilo que se
  supervise a sí mismo). El caso que SÍ importa — el host completo cayendo/suspendiéndose y
  llevándose al supervisor con él — lo cubre el **watchdog externo** (fix H1, ver sección
  "Watchdog externo + auto-arranque" más abajo), no el propio proceso.
- Al arrancar con backend ya corriendo: detecta el PID vía `netstat`, no lo reinicia, solo asegura recorder y frontend.

### Listener perdido: backend vivo con el puerto 8000 libre

**Incidente 2026-11-29.** En Windows, `ProactorEventLoop` de asyncio cierra el
socket de escucha para siempre cuando un `accept` falla con un error de
conexión del cliente (`OSError [WinError 64] The specified network name is no
longer available`; log: `Accept failed on a socket ... laddr=('0.0.0.0', 8000)`).
El proceso seguía vivo, capturando y atendiendo las conexiones ya abiertas, pero
no aceptaba nuevas. `status` lo mostraba `🔴 CAÍDO` y cada reinicio abortaba en
`confirm_stop` (flush HTTP de recorders imposible con el puerto libre) hasta
quedar en "requiere intervención del operador".

Dos defensas, ambas en el repo (sin configuración por máquina):

1. **Backend** (`scripts/cooperative_backend.py`): en Windows el wrapper corre
   Uvicorn sobre `AcceptResilientProactorEventLoop`. Los errores transitorios
   de accept (`ConnectionAbortedError`/`ConnectionResetError`, WinError
   64/1236/10053/10054) re-emiten el accept con backoff acotado (≤1 s) sin
   cerrar el listener; los errores no transitorios conservan el comportamiento
   de asyncio. Warning rate-limited en `backend.log`. En Linux/macOS no cambia nada.
2. **Supervisor** (`_restart_backend`): si el puerto 8000 está confirmado libre
   pero el PID rastreado (o un huérfano) sigue vivo, se omite el flush HTTP y se
   exige directamente la parada cooperativa por archivo. Sigue siendo
   fail-closed: requiere salida del proceso y recibo limpio tras el lifespan
   shutdown. Fallos del flush final HF/L2/liquidaciones se propagan y no producen recibo;
   el buffer no persistido permanece en memoria solo hasta que termine el
   proceso, no es recuperación durable (ver I-5). Sin recibo el reinicio
   aborta ese ciclo. El wrapper escribe atómicamente `unclean-<pid>.json` en
   el directorio de control cuando falla el lifespan shutdown o termina una
   parada cooperativa sin recibo; no lo hace en una parada limpia ni ante un
   fallo de arranque. El loop consume cada marcador nuevo con un ERROR y lo
   renombra a `.acked.json`, reteniendo los 20 reconocidos más recientes.
   También consume marcadores justo antes de lanzar y registra un ERROR de
   relanzamiento cuando encuentra uno nuevo. `status` y `stop` leen sin
   consumir y muestran el marcador más reciente, reconocido o no; la alerta no
   se guarda en `supervisor_state.json` ni se borra con una parada limpia.
   Una salida posterior al timeout puede así alertarse en un ciclo posterior.
   Si el proceso sigue vivo o su estado es indeterminado, nunca se lanza otro
   writer. Con puerto libre, un escaneo inicial o re-escaneo indeterminado
   bloquea el lanzamiento; los huérfanos del primer escaneo se incluyen en
   los candidatos de parada. `stop` devuelve 1 al observar salida sin recibo.
   Tras la parada limpia se resetea `confirm_stop_abort_streak`.

Tests: `backend/tests/test_cooperative_backend.py` (incluye reproducción real
del cierre del listener con el loop stock y recuperación con el resiliente) y
`backend/tests/test_supervisor_reliability.py::TestRestartBackendSafety::test_restart_backend_with_lost_listener_*`.

### Detección y eliminación de orphan uvicorns

El supervisor ya NO mata procesos de backend por puerto: en ciertos escenarios queda un proceso `python.exe` huérfano corriendo el backend (`uvicorn backend.main:app` o el wrapper `cooperative_backend.py`) que perdió el puerto (otro backend se lo tomó) y sigue corriendo su `DepthRecorder` asyncio task, escribiendo en paralelo a `depth_history.db`. El resultado es **dos recorders concurrentes** con feeds de mercado distintos → snapshots intercalados → tablas de OB Changes con valores artificiales.

**Cómo se detecta** (`_find_rtb_backend_pids`):
- Usa `Get-CimInstance Win32_Process` via PowerShell (`wmic` está deprecado en Win11).
- Filtra procesos cuyo CommandLine incluya `uvicorn`/`backend.main` o `cooperative_backend.py` (wrapper).
- Excluye el PID del propio supervisor.

**Cuándo se ejecuta el barrido (SOLO por vía cooperativa — nunca kill)**:
1. **Al startup del supervisor** — ANTES de aceptar cualquier backend ya corriendo en puerto 8000. Cada huérfano recibe pedido cooperativo; los que NO terminan limpios quedan listados como remaining, NO se matan, el barrido queda pendiente (`startup_orphan_sweep_pending`) y se reintenta en el próximo ciclo.
2. **En cada `_restart_backend()`** — los huérfanos vivos entran entre los candidatos de parada cooperativa; si alguno no termina "clean", el reinicio ABORTA (fail-closed: jamás se lanza un segundo escritor con un backend vivo sin parada limpia).

El proceso viejo pre-wrapper (lanzado sin token ni control-dir en el state) recibe `refused` — o, ante credenciales residuales, expira el timeout — pero NUNCA se mata: su parada exige la ventana de mantenimiento separada y explícitamente autorizada por el owner (ver `docs/COOPERATIVE_SHUTDOWN_TRANSITION.md` § 4).

**Síntoma visible cuando hay orphans no detectados**: la tabla de OB Changes en el frontend muestra patrones imposibles (todo rojo, valores enormes, o filas con qty negativas mayores al qty actual del DOM). La remediación es la parada cooperativa (que los huérfanos terminen limpios); un huérfano que no termina limpio no se limpia sola: requiere intervención del operador (ver `docs/COOPERATIVE_SHUTDOWN_TRANSITION.md` § 5.2).

---

## Watchdog externo + auto-arranque (fix H1)

Hallazgo de la auditoría de 15h (H1): cuando el host Windows entra en **suspensión**,
TODO el stack muere de golpe — backend, recorders Y el propio proceso supervisor. Nada
lo relanza: se perdieron hasta **6.5h** de grabación de mercado irrecuperable esperando
a que un humano notara la caída y corriera `start` a mano. El supervisor por sí solo NO
puede resolver esto (si el proceso muere, no hay código corriendo que lo relance) — hace
falta un "guardián del guardián" **externo** al proceso, y externo también al hecho de
que el host haya estado suspendido.

### Decisión: Scheduled Task, no un Service

Se eligió un **Windows Scheduled Task** en vez de un Windows Service:
- Tiene un trigger **nativo** para "el sistema acaba de despertar de Modern Standby"
  (evento `Kernel-Power` 107/507 del Event Log) — un Service no tiene equivalente sin
  polling propio.
- No requiere `pywin32` ni un wrapper de service control (`ServiceFramework`).
- El watchdog es **stateless** (una sola pasada de decisión por invocación) — no necesita
  el lifecycle de un proceso residente que un Service sí exige.
- Sobrevive la suspensión igual que cualquier otro Scheduled Task: Windows lo re-arma al
  volver de sleep/hibernate.

### Instalación

```powershell
# Consola de PowerShell ELEVADA (admin) — registrar triggers de arranque/evento lo exige
.\scripts\install_watchdog.ps1

# Python explícito (si no es el que resuelve `Get-Command python`)
.\scripts\install_watchdog.ps1 -Python "C:\ruta\a\python.exe"

# Desinstalar (NO detiene el supervisor si sigue corriendo — son procesos independientes)
.\scripts\install_watchdog.ps1 -Uninstall
```

El script registra el Scheduled Task `RTBFlow-SupervisorWatchdog` desde un bloque XML
(los triggers de evento no se pueden armar con `New-ScheduledTaskTrigger`). Es
**idempotente**: si ya existe, lo desregistra y lo vuelve a registrar. La ruta de
`python.exe` queda **bakeada** en el XML al momento de instalar — si cambiás de venv,
hay que reinstalar. El instalador **valida que el python bakeado ejecuta**
(`& $Python --version`) y falla la instalación si no — el alias de WindowsApps que
suele resolver `Get-Command python` puede ser un stub roto, y eso tiene que cazarse
al instalar, no en silencio cuando el guardián nunca guarda. Todos los paths se
**escapan XML** antes de interpolarse (un path con `&`/`<`/`>` rompería el
`Register-ScheduledTask -Xml` DESPUÉS de desregistrar el task viejo, dejando la
máquina sin watchdog).

**Cuenta del task (C3): el usuario interactivo, NO SYSTEM.** El task se registra con
el usuario que instala (`LogonType=InteractiveToken`, `RunLevel=LeastPrivilege`).
Bajo SYSTEM (lo que había antes): (a) el python per-user es a menudo inaccesible bajo
SYSTEM → el task falla ANTES de loguear y el guardián nunca guarda; (b) el supervisor
spawneado podría perder overrides **env-de-proceso** del operador que no se guardan
(p. ej. `DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S` y `BACKEND_STARTUP_WAIT_S`/`BACKEND_COLD_START_WAIT_S`).
El tope L2 se restaura en split como se describe arriba; fuera de split, sin override,
rige el default genérico de 90 GiB. (c) un `supervisor.py stop` sin elevar no puede matar un proceso de
SYSTEM → el operador pierde el control de stop. Con InteractiveToken el stack corre
exactamente como un `supervisor.py start` manual. **Trade-off**: el task solo corre
mientras ese usuario tiene **sesión iniciada** — aceptable para una laptop/VPS de
operador con sesión abierta. Alternativa si se necesita "run whether logged on or
not": registrar con `LogonType=S4U` (sin password guardada, token no interactivo) o
`Password` (credenciales almacenadas) — caveats: S4U no tiene acceso a recursos de
red con credenciales del usuario y algunos entornos lo deshabilitan por policy;
credenciales guardadas caducan con los cambios de password. Si se cambia, revisar
que las env vars de proceso del operador sigan aplicando (no vienen "gratis" fuera
de la sesión interactiva).

**Triggers registrados:**
1. `AtLogon` del usuario que instala, con 1 minuto de retraso. **No es un
   `AtStartup`** (A2-007): con `LogonType=InteractiveToken` un trigger de boot no
   puede lanzar — en el boot todavía NO hay sesión interactiva, así que quedaba
   muerto (error/skip silencioso del task). El logon del operador es el momento
   más temprano en que este task puede correr de verdad; entre el boot y ese
   logon la cobertura la da el tick de 3 min una vez iniciada la sesión (es parte
   del trade-off InteractiveToken ya documentado arriba).
2. Evento `Kernel-Power` **107** (resume de sleep clásico) **o** **507** (resume de
   Modern/Connected Standby) del canal `System`, con ~30s de retraso.
3. Repetición cada **3 minutos**, indefinidamente — respaldo para el caso de un crash sin
   suspensión de por medio (ni el evento ni el `AtLogon` dispararían).

**Settings:** `AllowStartIfOnBatteries`, `DontStopIfGoingOnBatteries`,
`MultipleInstances=IgnoreNew` (nunca dos pasadas del watchdog en simultáneo),
`ExecutionTimeLimit=5min`, `StartWhenAvailable` (corre en cuanto sea posible si el
trigger se perdió por el sistema apagado), **wake-to-run OFF** (el watchdog no debe ser
la RAZÓN de que la máquina despierte de suspensión — solo actúa cuando algo más ya la
despertó).

### Qué hace cada pasada (`scripts/supervisor_watchdog.py`)

Standalone y stdlib-only a propósito (no puede importar `backend.*` — igual convención
que `scripts/supervisor.py`). Cada invocación:

1. Lee `logs/supervisor_state.json` (o el path redirigido por `RTB_SUPERVISOR_LOGS_DIR` —
   ver más abajo). Distingue **ausente** de **ilegible** (W5): archivo que no existe =
   primer arranque genuino; archivo presente pero ilegible/no parseable = indeterminación
   (podría pertenecer a un supervisor vivo) → nunca lanzar a ciegas.
2. Decide con `decide()` (función **pura**, sin I/O):
   - Sin estado (archivo AUSENTE) → `LAUNCH_NO_STATE` (primer arranque de siempre).
   - **Marker de stop intencional** (C1): si `supervisor_intentionally_stopped` está
     seteado y no hay supervisor vivo → `STOPPED_INTENTIONALLY`, **no relanza**. Un
     `supervisor.py stop` (o Ctrl+C/SIGTERM del foreground) deja este marker; el próximo
     `start` real lo limpia. Consecuencia práctica: **para mantener el stack ABAJO
     (mantenimiento, mover `data/`, editar `.env`) alcanza con `stop` — ya no hace falta
     desinstalar el Scheduled Task.** El marker es **pegajoso a propósito** (sin TTL:
     un auto-relanzamiento por tiempo contradiría el intent del `stop`); la mitigación
     de un "me olvidé de que estaba stopeado" es **visibilidad**, no auto-restart:
     `python scripts/supervisor.py status` muestra `⏸️ Detenido INTENCIONALMENTE
     (stop manual) — el watchdog NO lo va a relanzar` con el `stopped_at` (R4b-002).
   - PID rastreado **confirmado vivo** con imagen `python.exe`/`pythonw.exe` y latido
     **rastreable** no-fósil (misma sonda tri-estado `tasklist` que
     `scripts/supervisor.py::_pid_liveness`, ahora leyendo también el **nombre de
     imagen** de la misma fila CSV — C2) → `HEALTHY`, no hace nada — incluso si el
     heartbeat está algo viejo (un loop vivo-pero-wedged no es cosa del watchdog
     matarlo; se loguea WARNING a partir de ~190s).
   - PID "vivo" pero con imagen **NO python** → `LAUNCH_FOREIGN_PID` (C2): el PID fue
     reciclado por otro proceso (reboot/outage largo) — el supervisor real está muerto.
     Se loguea ERROR, se **limpia la referencia stale** del estado (excepción acotada y
     documentada al principio "nunca escribe el state file": sin el clear, el gate F1 del
     hijo vería ese PID vivo y rehusaría arrancar para siempre) y se relanza. Nada se mata.
     El clear tiene dos guardas propias: **(A2-001)** re-verifica que el
     `supervisor_pid` actual del estado siga siendo EL MISMO pid que la sonda vio como
     ajeno — si cambió (el ocupante murió y un `start` humano concurrente ya stampeó un
     pid fresco), el clear Y el lanzamiento de esa pasada se abortan (limpiar/spawnear
     igual sería un segundo supervisor = split-brain); y **(A2-002)** solo nulifica
     `supervisor_pid`/`supervisor_heartbeat_pid`, **preservando
     `supervisor_heartbeat_at`**: ese latido fósil es la evidencia que el
     `_boot_detect_and_stamp` del hijo relanzado usa para detectar y loguear el gap de
     suspensión (H1) — borrarlo cegaría la detección justo en el escenario de
     outage largo que produce el PID reciclado.
   - PID vivo como python pero **latido más viejo que el margen de disown** (espejo de
     `SUPERVISOR_DISOWN_STALE_S`; 760s con defaults — ver abajo el cálculo por env),
     **o SIN latido rastreable** (keys ausentes, timestamp no parseable, o heartbeat de
     otro pid — A2-006: un supervisor vivo SIEMPRE stampea/refresca su heartbeat, así
     que "python vivo sin latido atribuible" es firma de PID reciclado por otro python
     o de estado corrupto post-outage, nunca `HEALTHY`) → `SUSPECT_STALE` (C2): no se
     puede probar que es ajeno (podría ser nuestro loop colgado) — **no lanza** (riesgo
     split-brain) pero escala con **ERROR** cada pasada hasta que un operador intervenga
     (`status`/`stop`/`start`). El umbral de disown **no está hardcodeado** (R4b-003):
     el watchdog lo deriva con la MISMA fórmula que el supervisor —
     `max(90, cold + 70) * 4` con `cold = max(BACKEND_COLD_START_WAIT_S,
     BACKEND_STARTUP_WAIT_S)` leídos del env de PROCESO (mismos defaults 120/90, mismo
     piso 10s, mismo clamp cold≥steady) — así un presupuesto de arranque ensanchado
     para un host lento no convierte cada restart legítimo en un ERROR cry-wolf.
     OJO: para que aplique, las env vars tienen que estar en el entorno del Scheduled
     Task además del entorno que lanza el supervisor.
   - PID rastreado **confirmado muerto** (sin marker) → `LAUNCH`.
   - Liveness **indeterminada** (glitch de `tasklist`) o estado **ilegible** →
     `REFUSE_INDETERMINATE`, nunca lanza a ciegas — mismo criterio fail-closed que el
     gate F1 de `cmd_start`. Si la indeterminación **persiste** (W4: 5 pasadas
     consecutivas ≈ 15 min, contador sidecar `logs/watchdog_indeterminate.count`),
     escala a **ERROR** ("no puede determinar el estado… posible outage sin
     recuperación") — sigue sin lanzar a ciegas.
3. Si decide lanzar: toma un **launch lock** (`logs/watchdog_launch.lock`,
   `O_CREAT|O_EXCL`, se rompe solo si tiene más de 5 min). **Alcance honesto del lock
   (W1)**: protege SOLO contra otra pasada concurrente del propio watchdog — un
   `supervisor.py start` humano NO toma este lock; la protección real cross-process
   contra un doble supervisor es el **gate F1 de `cmd_start`** (liveness fail-closed) más
   los writer markers de los recorders. Después spawnea `python scripts/supervisor.py
   start` **desacoplado** (mismo recipe que `start --daemon`:
   `DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP` — un hijo normal moriría con el watchdog
   en cuanto el Scheduled Task termine su ejecución efímera), espera ~10s y re-verifica
   (W2) que el estado muestre un `supervisor_pid` **DISTINTO del pre-spawn Y vivo** —
   el pid viejo stale nunca se lee como confirmación; si el hijo crasheó al instante se
   loguea "lanzamiento incierto/fallido", no un falso OK.
4. **Nunca** escribe `supervisor_pid` — deja que el propio hijo lo selle en su
   `_stamp_session_boot()` (evita el race F6 documentado en `cmd_start`). Única
   excepción acotada: el **clear a `None`** de una referencia probadamente ajena en
   `LAUNCH_FOREIGN_PID` (ver arriba) — jamás escribe un pid.
5. Loguea una línea por pasada en `logs/watchdog.log` (rota sola a ~5MB) y **siempre**
   sale con código 0 (un Scheduled Task no debe marcarse "failed" por esto).

**Ventana de recuperación worst-case (SLO honesto):** con el tick de respaldo de 3 min,
un supervisor muerto puede tardar hasta ~3 min en ser notado + ~10s de re-verificación +
el cold start del backend (`BACKEND_COLD_START_WAIT_S`, default 120s) — **~5-6 min sin
grabar** en el peor caso (más si el primer intento falla y lo cubre la pasada
siguiente). Los triggers de evento (resume 107/507, +30s) suelen recortarlo bastante
por debajo de eso.

Probar sin arriesgar un lanzamiento real:
```bash
python scripts/supervisor_watchdog.py --dry-run   # decide + loguea, nunca spawnea
```

### `RTB_SUPERVISOR_LOGS_DIR` también aplica acá

El watchdog respeta la MISMA env var de redirección que `scripts/supervisor.py` (H4):
si `RTB_SUPERVISOR_LOGS_DIR` está seteada, `logs/watchdog.log` y la lectura del
`supervisor_state.json` se redirigen ahí. Es el mecanismo que usan los tests para nunca
tocar `logs/` de producción — **nunca** la exportes en el entorno de un Scheduled Task
real (mismo peligro de split-brain documentado arriba para el supervisor).

### Qué significa el warning de gap de heartbeat

Independientemente del watchdog, el supervisor **mismo** detecta y loguea (fix H1,
`_detect_heartbeat_gap`) cuando su PROPIO heartbeat anterior quedó viejo — la señal de
que el host estuvo suspendido/caído mientras nada grababa. La detección corre en **DOS
momentos** (mismo helper puro, mismo umbral churn-safe de ~190s):

1. **Al boot** (`_boot_detect_and_stamp`): compara contra el heartbeat persistido por la
   sesión anterior ANTES de sellar el nuevo — cubre el caso "el host mató todo y algo
   (watchdog u operador) relanzó".
2. **En el loop corriendo** (`_beat_and_detect_loop_gap`, C4): en cada iteración compara
   contra el latido PREVIO antes de re-sellarlo — cubre el caso **más común** de la
   suspensión de Windows, que SUSPENDE los procesos sin matarlos: el supervisor
   sobrevive al resume (el watchdog lo ve HEALTHY, no hay boot) pero los recorders no
   grabaron nada durante toda la ventana. Una iteración normal (~30s) jamás dispara; el
   mismo congelamiento no se reporta dos veces (el re-sello posterior corta la ventana).
   Además (A2-003), la MISMA detección corre dentro de **`_beat()` mismo** — los beats
   emitidos durante las esperas largas de `_wait_for_backend`/`_restart_backend`
   también comparan contra el fósil antes de pisarlo. Sin eso, una suspensión que
   pegara mientras el loop estaba BLOQUEADO en un restart se tragaba en silencio: el
   `_beat` post-resume re-sellaba sin mirar y el loop-top ya no veía el fósil.
   El single-fire vale **incluso entre representaciones de estado distintas** (B3-001):
   `_restart_backend` retiene UN dict en memoria mientras sus esperas anidadas laten vía
   `_beat(None)` (round-trip de disco propio). Antes de detectar, `_beat(state)` y
   `_beat_and_detect_loop_gap` re-sincronizan el fósil contra el disco
   (`_resync_heartbeat_from_disk` — solo adopta un heartbeat más fresco escrito por el
   MISMO pid), así el gap ya reportado por el `_beat(None)` anidado no se re-reporta
   contra la copia stale del caller, ni su registro persistido se pisa.

**Canal de aviso = SOLO logs + `status` (decisión explícita, R4b-004).** No hay
email/webhook/EventLog: este stack corre en una laptop/VPS de operador único y no
existe infraestructura de notificaciones en el proyecto. Los ERROR del watchdog
(`logs/watchdog.log`), los WARNING de gap del supervisor (`logs/supervisor.log`) y
`python scripts/supervisor.py status` (que muestra hold-down intencional, última
interrupción detectada y salud del loop) son la superficie completa de
observabilidad — el hábito operativo es correr `status` al volver al equipo.
Nota menor (A2-004, aceptado): justo tras un resume, la primera pasada del watchdog
puede loguear un `SUSPECT_STALE` transitorio si dispara antes de que el loop
re-selle su latido; se auto-corrige en la pasada siguiente (~3 min).

Un **stop deliberado** (cmd_stop confirmado, o Ctrl+C/SIGTERM que completa el teardown)
limpia `supervisor_heartbeat_at` (C5) — el próximo boot manual NO grita "POSIBLE
SUSPENSIÓN" por un stop legítimo. Un crash/kill que no corre el teardown deja el estado
sucio a propósito: ese SÍ es un gap real y se reporta. Si ves en `supervisor.log`:

```
⚠️ POSIBLE SUSPENSIÓN/CAÍDA DEL HOST DETECTADA — el supervisor no latió durante N min
(HH:MM:SS+00:00 → HH:MM:SS+00:00 UTC). Posible pérdida de datos de mercado en esa ventana.
```

significa que hubo una ventana de **N minutos** sin ningún recorder grabando — revisar
si coincide con un evento de suspensión/reinicio del host y si hace falta rellenar el
hueco desde otra fuente. El gap queda persistido en `supervisor_state.json` bajo
`last_detected_gap` y `python scripts/supervisor.py status` lo muestra como
`Última interrupción detectada: N min (HH:MM → HH:MM UTC del DD-MM)`. Un gap
**absurdamente grande** (>30 días) igual se reporta (nunca se suprime — un salto real de
6.5h siempre tiene que verse) pero con el sufijo `[gap absurdo — posible timestamp
corrupto]`, señal de que el timestamp persistido puede estar corrupto en vez de reflejar
una caída real.

---

## Invariantes (test-backed) — Supervisor Data Safety Contract

> Fuente de verdad de los invariantes que gobiernan la frontera supervisor/data-pipeline.
> Cada invariante está respaldado por un test de nivel escenario en
> `backend/tests/test_supervisor_reliability.py` (consolidado desde el antiguo
> `SUPERVISOR_DATA_SAFETY_CONTRACT.md`).

### I-1: Propiedad del puerto 8000 (Trust Gate)

El supervisor DEBE tratar el puerto 8000 como propiedad del proyecto. El ocupante se confía solo
cuando pasa el chequeo boundary-safe del marker `--app-dir <ROOT_DIR>` vía `_get_backend_trust()`.
Cuando el ocupante NO es confiable: se loguea un ERROR con identidad (PID, razón); el supervisor
entra en wait state (sin no-op silencioso); todas las acciones de control-plane (restart, stop,
flush, recorder) se saltan con razón `untrusted_occupant`.
**Test:** `test_trust_gate_escalation` · **Helper:** `BackendTrust` frozen dataclass
(`status: free | trusted | untrusted`, `pid`, `reason`).

### I-2: Healthy-True Gate

`_wait_for_backend()` DEBE exigir `healthy: true` en la respuesta de `/health/hot-path`. Un HTTP 200
pelado o `healthy: false` se trata como no-listo. **Test:** `test_healthy_true_gate`.

### I-3: Restart Debounce (reason-specific)

El supervisor DEBE distinguir busy (carga transitoria ≤ 90s) de dead (irresponsivo más allá del
ceiling) vía backoff exponencial acotado: `_compute_no_response_backoff()` (base 5s, ceiling 90s);
por debajo del ceiling → BUSY, sin restart; en el ceiling → DEAD, restart con razón `dead`. Contadores
separados por modo de falla:

| Contador | Condición | Significado |
|----------|-----------|-------------|
| `backend_no_response_count` | Health endpoint retorna `None` | Backend inalcanzable |
| `hot_path_degraded_count` | Respuesta `healthy: false` | Subsistemas no listos |
| `recorder_status_timeout_count` | Timeout del endpoint del recorder | Backend ocupado (carga) |
| `recorder_not_running_count` | Status `running: false` | Recorder crasheó/paró |

**Tests:** `test_cooldown_persistence`, `test_no_response_backoff_constants_exist`,
`test_compute_backoff_increases`, `test_compute_backoff_capped_at_ceiling`,
`test_backoff_hits_ceiling_exactly`.

### I-4: Sin interacción control-plane con backend no confiable

El supervisor NO DEBE matar, adoptar, flush, restart ni consultar un ocupante no confiable del puerto
8000. Cada path de control-plane gatea por `_is_port_8000_trusted()` o `_get_backend_trust()` antes de
actuar. **Test:** `test_untrusted_action_block`.

### I-5: DepthHF Flush-Before-Stop

Antes de la parada del backend, el supervisor DEBE flushear el recorder DepthHF y confirmar que paró
(`confirm_stop()`). Previene pérdida del buffer en memoria. La parada del backend es SOLO cooperativa
(pedido al wrapper + recibo matching + exit probado): NO existe kill de backend — si el flush no
confirma, el reinicio ABORTA fail-closed (el "recycle forzado" de backends fue retirado bajo el
protocolo cooperativo). **Test:** `test_confirm_stop`.

### I-6: DepthHF Orphan Sweep

En el startup del supervisor, los markers stale de writer DepthHF (`.writer_lock`) cuyo PID holder
está **CONFIRMADO muerto** DEBEN removerse, para que un recorder muerto no bloquee una sesión nueva
indefinidamente. **FAIL-CLOSED (C2):** los sweeps (`_sweep_stale_depthhf_marker` /
`_sweep_stale_l2_raw_marker`) usan `_pid_liveness` tri-estado directo, NO `_pid_alive` — solo un
`False` confirmado habilita el unlink; `None` (indeterminado) preserva el marker y loguea un ERROR
accionable con el remedio manual (`clear-{hf,l2}-marker --force`). Un glitch transitorio de tasklist
en el boot del supervisor nunca puede borrar el marker de un writer posiblemente vivo.

**Unlink nunca ciego (C2, JD round 2):** el unlink confirmado-muerto de ambos sweeps pasa por
`_locked_compare_and_unlink`: re-lee el marker DESPUÉS de la sonda (ventana de hasta 10 s de
tasklist) **bajo el reclaim lock inter-proceso** (`.writer_lock.reclaim`, el mismo que usan los
recorders — ver I-7) y solo borra si el contenido sigue **byte-idéntico** a lo sondeado. Si un
backend huérfano/ya corriendo reclamó el marker stale durante la sonda y escribió el suyo fresco,
el sweep lo preserva (test: `test_sweep_preserves_marker_reacquired_during_probe`, con un proceso
real reclamando dentro de la ventana). Lock ocupado o marker ilegible en la primera lectura ⇒
fail-closed (se preserva). El reclaim legítimo de un marker confirmado muerto sigue intacto
(`test_sweep_still_reclaims_confirmed_dead_marker`) — es lo que permite recuperarse de hard kills.
**Tests:** `TestOrphanSweep`, `TestSweepStaleL2RawMarker`, `TestWriterMarkerSweepFailClosed`,
`backend/tests/test_supervisor_marker_sweep_race.py`.

### I-7: DepthHF Single-Writer Safety

`DepthHFRecorder` DEBE forzar acceso single-writer vía marker atómico
(`os.O_CREAT | os.O_EXCL` en `depth_snapshots/.writer_lock`); un segundo writer concurrente se
rechaza. Guard TOCTOU: al remover y re-adquirir un marker stale, el código captura `FileExistsError`
y retorna `False` en vez de crashear. **Tests:** `test_writer_marker_created_on_start`,
`test_writer_marker_released_on_stop`, `test_start_fails_when_marker_held_by_live_process`.

**Liveness tri-estado FAIL-CLOSED (fix B1/B2 del 8h report + JD round 1 — aplica a AMBOS
recorders, DepthHF y L2Raw):** la liveness del PID holder del marker se sondea con el helper
compartido `backend/utils/process_liveness.py` (`pid_liveness_async`), que retorna
`True`/`False`/`None`. `None` (indeterminado: la sonda lanzó, expiró, `tasklist` devolvió rc != 0,
o rc == 0 con **stdout vacío** — W1: un tasklist sano siempre imprime una fila CSV o la línea INFO
de no-match) DEBE tratarse como "marker ocupado" ⇒ `start()` se rechaza sin tocar el marker. Un
PID no-int-positivo también da `None` (W4). Solo un `False` confirmado (sonda limpia, PID ausente)
habilita el barrido — el sweep de PID muerto sigue funcionando igual (el supervisor depende de eso
para recuperarse de hard kills). La sonda es cross-platform (Windows: `tasklist /FO CSV` con
chequeo de rc + match exacto del campo PID; POSIX: `os.kill(pid, 0)` con `PermissionError` ⇒ vivo)
y corre **off-loop** con await **acotado** (`asyncio.wait_for(asyncio.to_thread(...),
timeout_s + ASYNC_PROBE_GRACE_S)` — W5: si el executor default está saturado por writes de parquet,
el timeout del wrapper garantiza que `start()` no queda colgado; timeout ⇒ `None`).

**Reclaim serializado con lock inter-proceso (C1, JD round 2 — supersede el compare-and-delete
"a secas" de C3):** la sección crítica ENTERA del reclaim de un marker stale (re-read → compare →
remove → create O_EXCL, `_replace_stale_writer_marker`) corre bajo un **lock exclusivo del SO**
sobre el archivo compañero `.writer_lock.reclaim` (`backend/utils/reclaim_lock.py` —
`msvcrt.locking(LK_NBLCK)` en Windows, `flock(LOCK_EX|LOCK_NB)` en POSIX; el supervisor usa su
copia `_reclaim_lock`, misma razón standalone que `_pid_liveness`). El compare-and-delete solo
ANGOSTABA el TOCTOU: dos procesos podían re-leer el mismo marker stale (ambos matchean) y el
perdedor ejecutar su remove ya decidido sobre el marker FRESCO del ganador. Con el lock, el
perdedor entra a la sección después del create del ganador, su re-read ya no matchea y aborta.
Adquisición no bloqueante: lock ocupado ⇒ fail-closed (no se reclama, `start()` se rechaza). El
lock file NUNCA se borra (evita la carrera unlink-vs-open); un lock file residual es inocuo — el
SO libera el lock al morir el holder (test:
`test_reclaim_lock_released_by_dead_holder_does_not_block_next_reclaim`).

**Garantía delivered (test-backed):** ningún interleaving de reclaims — entre recorders,
supervisor y procesos separados — puede producir dos writers sobre el mismo árbol; el test
cross-process `test_cross_process_interleaved_reclaim_yields_single_writer` fuerza la
interleaving exacta con dos procesos reales y verifica exactamente UN ganador. **Residuo
conocido que queda fuera:** PID-reuse en la sonda (un PID reciclado lee "vivo") — mitigado por
runbook + `--force`, no por el lock.

**Residuo propio (W7 + nonce W1):** un marker con el PID propio que ESTA instancia adquirió y
cuyo `stop()` no pudo liberar se re-adquiere en vez de quedar en stalemate de por vida — pero
solo si **también** matchea el **nonce por instancia** (`uuid4` escrito en el marker JSON): el
par (PID, flag `_writer_marker_owned`) solo no alcanza, porque un flag stale (release con
early-return) permitiría robarle el marker a una instancia hermana del mismo proceso. Todos los
paths de release que determinan que el marker ya no es verificablemente nuestro limpian el flag.
**Backward-compat:** un marker escrito por el código anterior (sin campo `nonce`) NUNCA califica
como residuo propio ⇒ fail-closed (start rechazado; remedio: `clear-{hf,l2}-marker` tras
verificación manual).

**Observabilidad del rechazo (W3):** cada `start()` rechazado deja el motivo en
`get_status()["last_start_error"]` (reason + marker_path + holder_pid + started_at + remedio) y
loguea un ERROR accionable; la causa concreta de una sonda `None` (excepción / rc / stdout vacío)
se loguea a WARNING en `process_liveness.py` (visible con el nivel INFO default del proyecto).

Consecuencia operativa del fail-closed: un glitch transitorio de la sonda demora el arranque del
recorder, pero el supervisor reintenta `/start` 3 veces cada 5 s (`RECORDER_RETRY_COUNT`/
`RECORDER_RETRY_WAIT_S` en `_ensure_recorder`/`_ensure_l2_raw_recorder`) — y las rutas
`/recorder/depth-{hf,l2-raw}/start` devuelven **500** (no 200) cuando `start()` falla (C1/D2),
así que el retry realmente dispara. `scripts/supervisor.py` mantiene su PROPIA copia Windows-only
de la sonda (`_pid_liveness`, fix C1) porque es un script standalone sin `backend.*` importable —
desde W2 esa copia usa el MISMO match exacto por campo CSV y la MISMA semántica de stdout vacío
(paridad real, test-backed); si cambiás la semántica en una, revisá la otra.

**Runbook del operador — el recorder rehúsa arrancar por el writer marker:**
1. `python scripts/supervisor.py status` o `GET /api/recorder/depth-{hf,l2-raw}/status` → mirar
   `last_start_error` (reason, holder_pid, marker_path) y el ERROR del log del backend.
2. `reason=holder_alive`: hay otro writer grabando (o el SO **recicló el PID** hacia un proceso
   ajeno — riesgo residual conocido: desambiguar por process-start-time quedó fuera de alcance;
   este runbook + la alarma son la mitigación acordada). Verificá a mano qué proceso es ese PID
   (`tasklist /FI "PID eq N" /V`).
3. `reason=holder_liveness_indeterminate` persistente (tasklist deshabilitado/roto, PID absurdo de
   un marker corrupto): verificá a mano que NINGÚN proceso esté grabando sobre el árbol.
3b. **Causas de un reclaim fallido — cada una con reason propio** (antes colapsaban en un mismo
   reason genérico; ahora `last_start_error.reason` las distingue):

   | `reason` | Qué significa | Qué hacer |
   |---|---|---|
   | `reclaim_lock_busy` | El lock del SO `.writer_lock.reclaim` estaba tomado: OTRO reclaim corría en ese instante. | **Benigno/transitorio, se auto-repara**: el supervisor reintenta `/start` 3x cada 5 s y el próximo intento adquiere el lock. No requiere acción manual; solo investigar si persiste a través de varios ciclos de retry. |
   | `marker_changed_during_reclaim` | El contenido del marker cambió bajo el lock durante la re-adquisición del residuo propio: un competidor VIVO ganó el marker. | Si persiste, verificá que no haya un **segundo recorder/proceso rogue** escribiendo sobre el mismo árbol (`tasklist /FI "PID eq N" /V` con el `holder_pid` del status). |
   | `marker_reacquired_by_other_process` | Ídem anterior pero en el path de marker stale/corrupto: otro proceso re-adquirió el marker entre la sonda y el reclaim. | Igual que el anterior: en general es el ganador legítimo de una carrera de arranque (benigno una vez); si persiste, buscar un segundo writer. |
   | `marker_recreated_during_reclaim` | `FileExistsError` en el create O_EXCL: alguien recreó el marker en la ventana remove→create (un `start()` competidor ganó por el path directo, sin pasar por el lock de reclaim). | Misma familia "un competidor ganó": verificar que no haya un segundo writer si se repite. |
4. Solo tras confirmar que no hay writer vivo:
   `python scripts/supervisor.py clear-{hf,l2}-marker` (fail-closed) o, si la liveness sigue
   indeterminada, `... --force` (override manual DELIBERADO: borra igual, pero desde W2/JD-r2
   sondea el PID holder ANTES y anuncia fuerte el veredicto — en particular si el holder está
   **VIVO ahora mismo**, para atrapar el force-clear del árbol equivocado).
**Tests:** `backend/tests/test_process_liveness.py` (helper, incl. contrato real de tasklist
Windows-only), `backend/tests/test_supervisor_pid_liveness.py` (paridad W2 + causas a WARNING),
`backend/tests/test_recorder_writer_marker_liveness.py` (fail-closed + preservación del marker +
alive-rechaza + dead-readquiere + TOCTOU + residuo propio/nonce + last_start_error + no bloqueo
del loop, parametrizado sobre ambos recorders),
`backend/tests/test_writer_marker_reclaim_cross_process.py` (exclusión mutua real entre procesos)
y `backend/tests/test_supervisor_marker_sweep_race.py` (sweeps + --force).

### I-8: DepthHF Sidecar Visibility

Los Parquet sidecar (`*recovery_*.parquet`) de crash recovery DEBEN reportarse al operador para
revisión; el sistema NO DEBE auto-mergearlos a los archivos diarios. Se loguean a WARNING en el start
(path, size, row count) y se exponen en `get_status()` bajo `recovery_sidecars_count`/`recovery_sidecars`.
**Tests:** `test_recovery_sidecars_in_status`, `test_sidecar_logging_in_start`.

### I-9: Ventanas de día UTC para downloads

Todos los cálculos de day-boundary de klines y OI en `data_downloader.py` DEBEN usar medianoche UTC
(`_utc_day_bounds()`) sin importar el timezone local del host (produce `datetime` tz-aware con
`tzinfo=utc` → ms vía `.timestamp()`). **Tests:** `test_utc_day_bounds_*` (5 casos).

### I-10: Validación estructural de Parquet

El data loader DEBE validar la integridad estructural del Parquet (footer/schema legibles) vía
`_validate_parquet_structural()` antes de tratar un archivo como disponible. Archivos corruptos se
marcan como faltantes en `check_data_availability()` → re-download. **Tests:** `test_valid_parquet_passes`,
`test_corrupt_file_fails`, `test_empty_file_fails`, `test_missing_file_fails`.

### I-11: Consistencia de la constante Heartbeat

Tanto `backend_nautilus/api/live_routes.py` como `scripts/trading_supervisor.py` DEBEN importar
`HEARTBEAT_STALE_S` de una única fuente compartida `backend_nautilus/heartbeat_contract.py`
(valor `45.0` s). **Tests:** `test_heartbeat_constant_shared_source`,
`test_trading_supervisor_uses_shared_constant`, `test_heartbeat_constant_is_positive`.

### I-12: Contrato de propiedad del loop del supervisor (ownership tri-estado)

El `stop`/`status` DEBEN identificar el loop del supervisor rastreado (`supervisor_pid` +
heartbeat del state file) mediante un contrato de propiedad de **tres estados**, no un booleano
ambiguo. `_supervisor_pid_ownership(pid)` retorna:

- **`"ours"`** — WMI leyó la línea de comandos y coincide con el script de ESTE proyecto → se puede matar.
- **`"foreign"`** — WMI leyó la línea de comandos y es definitivamente OTRO proceso (el SO reutilizó el PID).
- **`"unknown"`** — WMI no pudo responder (`_get_process_info` retornó None: timeout de PowerShell/WMI, etc.).

Reglas (test-backed):

1. **El heartbeat solo avala un kill cuando WMI está mudo (`"unknown"`).** Si WMI dice `"foreign"`,
   ningún heartbeat lo sobreescribe: bajo reutilización de PID, WMI reporta la línea de comandos REAL
   del proceso ajeno, así que matar por heartbeat mataría a un inocente. Ensanchar la ventana de
   staleness del heartbeat (`SUPERVISOR_LOOP_HEARTBEAT_STALE_S`, derivada del peor caso de bloqueo del
   loop durante un restart) es seguro SOLO por esta restricción.

   **Riesgo residual ACEPTADO:** un kill avalado por heartbeat en el caso `"unknown"` puede, en teoría,
   matar a un proceso AJENO si se combinan DOS fallas simultáneas dentro de la ventana de frescura
   (~190s): (a) WMI no logra leer la línea de comandos (timeout) justo cuando (b) el SO ya reutilizó el
   PID de un loop nuestro recién muerto sobre otro proceso, con el latido todavía fresco. Se asume a
   conciencia: rehusar ante `"unknown"` reproduciría el bug E original — la flakiness rutinaria de
   PowerShell/WMI volvería a un loop sano imposible de detener sin `--force`. Fuera de esa ventana el
   latido se enfría y deja de avalar el kill.
2. **Tier de disown (sin matar):** `"foreign"` + heartbeat viejo más allá de `SUPERVISOR_DISOWN_STALE_S`
   ⇒ el PID rastreado es demostrablemente ajeno → se LIMPIA la referencia (supervisor_pid + heartbeat)
   SIN matar nada, y `stop` sale con código 0. Un `"foreign"` con heartbeat FRESCO es contradictorio
   (archivo forjado / estado corrupto) → se rehúsa (no mata, no descarta).
3. **Preserve-on-doubt + exit no-cero:** cuando la propiedad no se puede probar (`"unknown"`+viejo, o
   `"foreign"`+viejo-pero-dentro-del-margen) y no hay `--force`, NO se mata y se PRESERVA la referencia
   (para que `status` y el guard de instancia-única de `start` sigan viéndola); `stop` sale con
   **código 1** para surfacear el "stop que no detuvo". Igual si la liveness de entrada es **indeterminada**
   (glitch transitorio de `tasklist`): se trata como "posiblemente vivo", se preserva, exit 1 — un fallo
   de herramienta nunca debe descartar un loop vivo (`_pid_liveness` tri-estado, C1).
4. **Cadena de kill de `cmd_stop`:** `ours`→kill · `unknown`+fresco→kill · `foreign`+viejo-más-allá-del-disown→disown ·
   `--force`→kill (avisando que no se probó pertenencia) · resto→rehúsa (exit 1).

**Constante:** `SUPERVISOR_LOOP_HEARTBEAT_STALE_S` es DISTINTA de `HEARTBEAT_STALE_S`
(`heartbeat_contract.py`, I-11) — otro concepto (freshness del nodo live de Nautilus), otro valor; no
se comparten.

**Tests:** `TestPidLivenessTriState`, `TestPollPidDeadDirect`, `TestSupervisorPidOwnershipTriState`,
`TestCmdStopKillChainTriState` (incl. `test_foreign_fresh_refuses_no_kill` [C3 lock],
`test_foreign_stale_beyond_disown_disowns_without_kill` [C4],
`test_liveness_none_at_entry_gate_preserves_and_exits_nonzero` [C1]),
`TestHeartbeatFreshnessEdgeCases`, `TestCmdStatusSupervisorHeartbeat`, `TestBeatHelper`,
`TestWaitForBackendBeatsWhilePolling`.

### Fuera de alcance (otros cambios)

Trust gate del puerto frontend 5173 (P2); auto-merge de sidecars al Parquet diario; reescritura amplia
del supervisor / cambios de arquitectura de Nautilus live; ejecución real-money B5.

### Verificación

```bash
python -m pytest backend/tests/test_supervisor_reliability.py -v   # todos los contract tests
python -m pytest backend/tests/test_data_downloader.py -v          # regresión targeted
python -m pytest backend/tests/test_depth_hf_recorder.py -v
```

---

## Pendientes abiertos de supervisor (rescatados de auditorías 15H)

> Rescatados del Addendum de `docs/archive/SUPERVISOR_15H_CONNECTION_AUDIT.md` antes de
> archivarlo. Son los residuales que quedaron **abiertos** tras el ciclo de higiene (H2/H3/H4
> ya mergeados y validados en producción). Ninguno bloquea operar; endurecen observabilidad y
> robustez para que la próxima anomalía real sea legible.

- **H5 — Stall histórico en el resync REST del DOM.** La corrida estable observó un stall
  de **1.268 ms** coincidiendo con el antiguo reemplazo periódico. El carril alineado
  ya no reemplaza libros sanos; parsea REST en el executor y aplica en el loop un
  buffer acotado de diffs. El costo de esa recuperación no se ha medido en producción.

- **H6 — El endpoint de salud subreporta stalls (`eventloop_monitor` vs `[LOOP-LAG]`).**
  `/api/health/hot-path.eventloop.max_lag_ms` reportó **155 ms** en la misma ventana en que el
  `[LOOP-LAG]` capturó **1.268 ms** — los dos medidores discrepan por casi 10×. Si el gate de
  degradación (`healthy=False` a >5 s) se apoya en el monitor que no ve estos picos, un stall real
  podría no disparar la alarma. **Solución:** reconciliar ambos medidores o alimentar el gate con
  el mismo muestreo que `[LOOP-LAG]`; documentar qué mide cada uno.

- **H7 — El barrido de tmp huérfanos (fix W3) tiene un punto ciego.**
  `backend/recorder/depth_l2_raw_recorder.py` hace `os.listdir(fpath)` donde `fpath` es siempre un
  **day-dir** (`diff/2026-07-07/`). Un tmp huérfano en la **raíz** de `diff/` (residuo del layout
  pre-shard) nunca se barre. Se encontró uno real: `diff/tmp109ssw5k.parquet`, 0 bytes, de hace 3
  días, por encima del umbral de 1 día que debería haberlo eliminado. Benigno (0 B), pero es
  exactamente el residuo que W3 pretendía limpiar (sigue presente en la 2.ª corrida). **Solución:**
  el barrido debe escanear también la raíz de `diff/`/`checkpoint/`, no solo los day-dirs.

- **H8 — Ruido de log: la desconexión normal de un cliente frontend imprime traceback crudo.**
  Cada vez que un cliente frontend (navegador) cierra su WS, `websockets` imprime un traceback de
  ~25 líneas al `backend.log`, seguido de `Cliente WS desconectado`. Es un evento rutinario que
  parece un error e infla el conteo de `grep Traceback`. **Solución:** capturar el cierre limpio
  del cliente y loguear una sola línea, no el stack.

- **H9 — Instrumentación: monitoreo de pollers implementado; otros hallazgos históricos.**
  El punto (b) de la auditoría original ya está resuelto: `backend/utils/poller_health.py`
  registra resultados por poller y `GET /api/health/pollers` (`backend/api/routes.py`)
  expone `oi_tracker_general` (OI 60 s) y `top_traders` (5 min), con
  contadores, último éxito/error, mensaje de error acotado y fallos consecutivos.
  El antiguo poller REST `ob_depth` (30 s) fue retirado: OB Depth se calcula
  desde el libro live, por lo que ya no aparece en `/api/health/pollers`.
  La cobertura está probada en `backend/tests/test_poller_health.py`; no incluye el poller
  OI separado de `backend/engine/open_interest.py` ni reemplaza el tracking de freshness.
  No hace falta volver a implementar este monitoreo ni buscarlo en `/api/health/hot-path`.
  Los puntos originales (a), contadores de reconexión/desconexión WS, y (c), freshness de
  `forceOrder`, son hallazgos históricos separados: este cierre de (b) no certifica su
  resolución; verificar su estado actual antes de planificar cambios.

> **Contexto de fondo (H1, no es follow-up de código):** la prioridad estructural #1 sigue siendo
> mover la operativa 24/7 fuera de una laptop con sleep (un VPS/servidor sin suspensión, o prohibir
> el sleep + watchdog externo con auto-arranque on-wake). Una suspensión del host tumba todo el
> stack, incluido el propio supervisor. Se mitigó desactivando la suspensión automática durante las
> auditorías, pero la solución de fondo es de infraestructura, no de este repo.
