# Auditoría de 15 h — Supervisor, estabilidad de conexión y manejo de data

**Ventana:** 2026-07-10 18:52 → 2026-07-11 11:54 UTC (15 h nominales; ~10,5 h de operación
real efectiva, el resto perdido por dos suspensiones del host — ver Hallazgo 1).
**Foco (brief del operador):** estabilidad de la conexión con Binance, integridad del feed
(cadena `pu→last_u` del depth), seguridad de la data grabada, backend ocupado/lag/timeouts,
reinicios/recycles del supervisor, y todo lo que afecte a la **operativa real**.
**Método:** sampler dedicado (`conn_sampler.py`) a 1 muestra/min sobre `/api/health/hot-path`,
`/scheduler/stats`, freshness y ambos recorders; monitores incrementales sobre `backend.log`
y `supervisor.log`; derivación por logs de lo que el backend **no expone** (reconexiones WS,
gaps del DOM). Complementa `docs/SUPERVISOR_12H_HEALTH_REPORT.md` y `docs/SUPERVISOR_8H_POSTFIX_REPORT.md`.

---

## Titular

**La operativa, la conexión y la data están sólidas. La vulnerabilidad real es el HOST y la
INSTRUMENTACIÓN, no el pipeline.** Durante 9,6 h de operación continua ininterrumpida: **100 %
de muestras sanas, cero desconexiones de Binance, cero gaps del book, cero drops del recorder,
cero parquets corruptos, RSS plano.** Todo lo que se rompió fue externo (suspensión de la
laptop) o cosmético (logs que mienten). Ningún hallazgo tocó la generación de señales ni la
fidelidad de la data en sí.

---

## Lo que funcionó impecable (9,6 h de operación real, 576/576 muestras)

| Dimensión | Resultado |
|---|---|
| Salud (`/health/hot-path`) | **576/576 = 100 % `healthy=True`** |
| Conexión Binance WS | **Cero desconexiones**, cero errores de socket, `reconnect_delay` clavado en 5 s (reset limpio) |
| Integridad del book (DOM) | **Cero gaps de secuencia, cero invalidaciones** de la cadena `pu→last_u` |
| Recorder L2 | **>325.000 diffs grabados, cero drops, cero errores de tap** |
| Data en disco | 177 shards/día verificados: **cero corruptos**, 103.415 filas legibles |
| RSS del backend | **Plano 250–304 MB** en 9,6 h (fuga de heap confirmada muerta en prod real) |
| Loop lag / scheduler | máx 155 ms / 380 ms — muy por debajo del umbral de degradación (500 ms/5 s) |
| Recuperación de fallo | El tri-state de ownership del writer marker limpió el huérfano **en las 3 recuperaciones** |

---

## Hallazgos, ordenados por impacto en la operativa real

### 🔴 H1 — CRÍTICO · La suspensión del host tumba TODO el stack, sin recuperación automática

**Qué pasó.** A las 04:27 y de nuevo a las ~05:24 UTC, **backend + supervisor + recorders**
murieron simultáneamente. Diagnóstico: **suspensión/sleep de la laptop**, no un bug.

**Evidencia que descarta bug:**
- `LastBootUpTime` sin cambios (la máquina no rebooteó) → no fue crash del SO.
- `Get-Process python` = 0 tras el evento → murieron TODOS los procesos python de TODAS las
  terminales a la vez, no uno solo.
- El backend estaba **perfectamente sano hasta el último log** (loop-lag <200 ms, sin traceback,
  sin `MemoryError`) — simplemente dejó de loguear.
- Es el mismo patrón del "incidente sin causa raíz" del `docs/SUPERVISOR_8H_POSTFIX_REPORT.md`
  (backend muerto sin traceback) → aquel también fue casi con certeza una suspensión.

**Por qué es crítico para la operativa real:**
1. La grabación de data de mercado se DETIENE (gaps medidos: 10 min en la 1.ª caída; ~6,5 h en
   la 2.ª, porque la máquina quedó suspendida hasta intervención manual). **Data irrecuperable.**
2. **El supervisor —el guardián 24/7 que debería reiniciar— también muere en el sleep.** No hay
   guardián del guardián: nada se recupera solo. El sistema queda caído hasta que un humano lo
   levanta.
3. "Dejar la laptop prendida" NO protege: Windows suspende igual salvo configuración explícita.

**Solución (por impacto):**
1. **Prohibir el sleep del host** que corre la operativa: `powercfg /change standby-timeout-ac 0`
   + `/hibernate-timeout-ac 0` + desactivar sleep por tapa cerrada. *(El operador ya desactivó la
   suspensión automática durante esta auditoría.)*
2. **No correr la operativa real en una laptop.** El host correcto es un VPS/servidor sin sleep
   (el operador ya dispone de uno). Es la solución de fondo.
3. **Watchdog externo al supervisor**: un Windows Service o Task Scheduler con trigger
   *at-startup* + *on-wake* (Event ID 107 Kernel-Power) que verifique y relance el stack. Hoy el
   supervisor no tiene quién lo levante si muere.
4. **Detección de gap por suspensión**: al arrancar, comparar el último heartbeat persistido con
   `now`; si el salto es >> intervalo, loguear explícitamente *"posible suspensión — gap de N
   min, posible pérdida de data"* para que el operador sepa que hubo un hueco.

---

### 🟠 H2 — `restart_count` no se resetea por sesión del supervisor

`scripts/supervisor.py:330` carga el estado del archivo y lo devuelve tal cual; el
`"restart_count": 0` de la línea 338 solo aplica cuando **no existe** archivo previo. Cada
arranque del supervisor **hereda el contador acumulado de vida** (se observó `19` durante toda
la auditoría, sin relación con la sesión actual). El cooldown usa `restart_timestamps` (ventana
deslizante), así que la lógica no se rompe — pero el `[STATUS]` y `supervisor.py status`
**mienten sobre la salud actual**: un operador ve "Reinicios: 19" y cree que el backend está
inestable *ahora*.
**Solución:** separar el contador de vida (persistido) de un `session_restart_count` que arranca
en 0 cada vez que el supervisor inicia, y mostrar ese en el status.

### 🟠 H3 — `backend.log` no se rota entre sesiones

El archivo abarcaba **2 días (2026-07-09 → 07-11), 26.201 líneas**, mezclando los 19 reinicios y
todas las sesiones previas. Consecuencia concreta: **cualquier análisis confunde historia con
presente.** Durante esta auditoría, un `grep LOOP-LAG` mostró "148 stalls, uno de 24 s" — todos
de hace 2 días (el de 24 s fue el flush de pandas de la fuga de heap *pre-fix*); de la sesión
estable actual hubo **1 solo stall**. Un operador entra en pánico por un problema resuelto.
**Solución:** rotar `backend.log` de verdad al arrancar el backend (el mecanismo actual no está
rotando), o usar rotación por tamaño/fecha con retención acotada.

### 🟠 H4 — Los tests del supervisor contaminan `logs/supervisor.log` de producción

Mientras corría un `pytest backend/tests/` (otra terminal), aparecieron en el log de producción
líneas **sintéticas** de emergencia: `El proceso uvicorn (PID 321) terminó inesperadamente`,
`Backend RSS 2600MB ≥ umbral 2500MB — reciclando`, `reinicio fallido`. PID de 3 dígitos y RSS
redondo delataron el origen, pero **imitan exactamente el patrón de una falla real** en el log
que un operador (o un monitor automático) lee para evaluar la salud. Peor que H3: no es historia,
es ruido sintético *en tiempo real*.
**Solución:** los tests deben escribir a un log/tmp aislado (fixture con `LOGS_DIR` temporal),
nunca al `logs/` del checkout. Ningún test debería poder tocar el log que la producción usa.

### 🟡 H5 — El resync periódico del DOM (cada 60 s) puede congelar el event loop

El único stall real de la sesión estable (**1.268 ms**) coincidió exacto con
`Libro DOM re-sincronizado desde REST (periódico 60s)`: el `get_depth(limit=1000)` de httpx +
reprocesamiento del book, en el loop. Es 1 de ~330 resyncs (raro), pero es una operación **de
rutina cada minuto** que toca el loop y puede, bajo latencia de red, freezarlo >1 s.
**Solución:** mover el `get_depth` REST y el rebuild del book fuera del event loop (a un
executor), igual que el fix B3/B4 hizo con el snapshot. El resync es I/O + construcción pesada,
no tiene por qué correr en el loop.

### 🟡 H6 — El endpoint de salud subreporta stalls (`eventloop_monitor` vs `[LOOP-LAG]`)

`/api/health/hot-path.eventloop.max_lag_ms` reportó **155 ms** en la misma ventana en que el
`[LOOP-LAG]` capturó **1.268 ms**. Los dos medidores discrepan por casi 10×. Si el gate de
degradación (`healthy=False` a >5 s) se apoya en el monitor que no ve estos picos, un stall real
podría no disparar la alarma.
**Solución:** reconciliar ambos medidores o alimentar el gate con el mismo muestreo que
`[LOOP-LAG]`; documentar qué mide cada uno.

### 🟡 H7 — El barrido de tmp huérfanos (fix W3) tiene un punto ciego

`backend/recorder/depth_l2_raw_recorder.py:1481` hace `os.listdir(fpath)` donde `fpath` es
siempre un **day-dir** (`diff/2026-07-07/`). Un tmp huérfano en la **raíz** de `diff/` (residuo
del layout pre-shard) nunca se barre. Se encontró uno real: `diff/tmp109ssw5k.parquet`, 0 bytes,
de hace 3 días, muy por encima del umbral de 1 día que debería haberlo eliminado. Benigno (0 B),
pero es exactamente el residuo que W3 pretendía limpiar.
**Solución:** el barrido debe escanear también la raíz de `diff/`/`checkpoint/`, no solo los
day-dirs.

### 🟢 H8 — Ruido de log: desconexión normal de cliente frontend imprime traceback crudo

Cada vez que un cliente frontend (navegador) cierra su WS, `websockets` imprime un **traceback
de ~25 líneas** al `backend.log`, seguido de `Cliente WS desconectado`. Es un evento rutinario
que parece un error; infla el conteo de `grep Traceback`.
**Solución:** capturar el cierre limpio del cliente y loguear una línea, no el stack.

### 🔵 H9 — Puntos ciegos de instrumentación (del reconocimiento inicial)

- **No existe contador de reconexiones/desconexiones WS** en ningún endpoint; solo
  `reconnect_delay_s` y `connected`. Hoy solo se puede derivar contando líneas de log.
- **No hay `last_success`/`last_error` por poller REST** (OI 60 s, top-traders 5 min, OB depth
  30 s); su salud solo se infiere de la edad de freshness.
- **`forceOrder` (liquidaciones) no tiene tracking de freshness** — es el único stream crítico
  sin vigilancia de staleness.
**Solución:** exponer contadores de reconexión y `last_success`/`last_error` por poller en
`/health/hot-path`, y sumar `forceOrder` al `FreshnessTracker`.

---

## Conclusión para la operativa real

El pipeline —conexión, feed, book, recorders, señales— demostró **estabilidad de grado
producción durante 9,6 h continuas sin una sola falla operativa**. Las mejoras que mueven la
aguja no están en el código del trading, sino en dos frentes:

1. **El host.** Una laptop con sleep es incompatible con operativa 24/7: una suspensión tumba
   todo el stack, incluido el guardián. Mover a un VPS sin sleep (o prohibir el sleep + watchdog
   externo con auto-arranque on-wake) es la **prioridad #1** para no volver a perder data.
2. **La observabilidad.** El sistema es más confiable que las herramientas para diagnosticarlo:
   logs sin rotar, logs contaminados por tests, contadores que mienten, un medidor de lag que no
   ve picos, y streams sin vigilancia. Endurecer esto (H2–H4, H6, H9) hace que la próxima
   anomalía real sea legible en vez de estar enterrada en ruido.

Nada de esto bloquea operar. Todo esto hace que, cuando algo falle de verdad, el operador lo vea
a tiempo y con la causa correcta.

---

# Addendum — Segunda auditoría de 15 h (post-fix, corrida COMPLETA)

**Ventana:** 2026-07-11 17:43 → 2026-07-12 04:49 UTC. **15 h completas** (16,1 h de uptime del
backend, sin un solo reinicio). A diferencia de la primera corrida (cortada a las ~9,6 h por la
suspensión del host, ver H1), esta **completó las 15 h** — el operador desactivó la suspensión
automática, validando en vivo la mitigación de H1.

Esta corrida arrancó desde el `master` con los fixes de higiene (H2/H3/H4) mergeados, así que es a
la vez (a) una segunda auditoría de estabilidad y (b) la **validación en producción de esos fixes**.

## Resultado — validación completa, sin caídas

| Métrica (963 muestras, 15 h) | Resultado |
|---|---|
| Salud | **961/963 = 99,8 % `healthy`** (los 2 restantes = la ventana de 6 s de una desconexión WS) |
| Reinicios del backend | **0** en 16,1 h de uptime |
| Conexión Binance | 1 desconexión, recuperada limpia (ver abajo); reconnect_delay siempre 5 s |
| Integridad del book (DOM) | **cero gaps, cero invalidaciones** de `pu→last_u` en 15 h |
| Recorder L2 | **567.597 diffs, cero drops, cero errores de tap** |
| Data en disco | 1.220 shards, 721.908 filas — **cero corruptos** |
| RSS | plano **226–302 MB** en 16 h (fuga de heap confirmada muerta bajo carga sostenida) |
| Stalls del loop (≥500 ms) | **1** (710 ms, I/O SQLite, aislado) |
| Recycles / aborts / forced / cooldowns | **0 / 0 / 0 / 0** |

## Los tres fixes de higiene, validados en producción

- **H2 (contador por sesión):** el `status` mostró **`Reinicios: 0 en esta sesión (histórico: 20)`**
  durante toda la corrida; el state confirma `session_restart_count=0`. El display dejó de mentir.
- **H3 (rotación real):** al arrancar, `backend.log` rotó (la mezcla de 2 días previos quedó en
  `.log.1`); el archivo activo abarcó **una sola sesión** (17:43 → 04:49) en vez de acumular
  historia. `supervisor.log` rotó al boot con el banner `NUEVA SESIÓN DEL SUPERVISOR` grep-able.
- **H4 (aislamiento de tests):** sin líneas sintéticas de emergencia en el log de producción
  durante toda la corrida (la contaminación de la sesión 1 no reapareció).

## Evento de conexión — desconexión de Binance manejada de manual

A las **20:03:38** Binance cerró el socket sin frame de cierre (`no close frame received`). Cadena
de recuperación, íntegra:
1. Detección inmediata → reconexión programada a 5 s.
2. Durante los ~6 s de caída, el `FreshnessTracker` marcó `aggTrade` stale y el `ExitManager`
   degradó a **solo `context_invalidation`** — el sistema **no tomó ni una decisión con precio no
   confiable**.
3. **20:03:44** reconectado a ambos streams; sin gap de secuencia del book (cero `DOM INVALIDATED`).
4. Recuperación completa: freshness restaurada, backoff reset a 5 s.

Es el comportamiento ideal ante la desconexión periódica de Binance, y valida la cadena de freshness
del proyecto bajo un evento real.

## Observaciones menores (sin impacto operativo)

- **`sched_max` creció y se estabilizó en ~1,8 s** (un ciclo pesado del `IndicatorScheduler`), pero
  **nunca produjo un stall del event loop** (`lag_events` se mantuvo en 1, el stall SQLite no
  relacionado). Es exactamente el comportamiento que predijo el fix B3: el ciclo del worker puede
  alargarse sin starvear el loop. La cota dura del ciclo atómico sigue siendo el follow-up
  `yield_hook` per-detector que se difirió (cruza a `backend/indicators/**`).
- **1 stall del loop de 710 ms** (`blocked_at=read(core.py:1552)`, I/O SQLite — probablemente
  `wall-persistence`), con `busy_thread=n/a` (el punto ciego del sampler cerca del umbral, ya
  documentado). Aislado, único en 15 h.
- **1 `tmp` huérfano de 0 bytes** persiste (hallazgo H7 del informe original — el barrido no cubre
  la raíz de `diff/`; sigue pendiente, no se tocó en el ciclo de higiene).

## Conclusión

La primera auditoría dejó la hipótesis de que el pipeline era sólido pero no pudo probarlo por la
caída del host. **Esta segunda corrida lo prueba: 15 h continuas, 99,8 % sano, cero pérdida de data,
cero degradación de la conexión que no se recuperara sola.** Los tres fixes de higiene funcionan en
producción y el sistema toleró una desconexión real de Binance sin comprometer la integridad ni
tomar decisiones con data stale. La prioridad de fondo (mover el host fuera de una laptop con sleep,
H1) sigue siendo la única mejora estructural pendiente; el resto es pulido.
