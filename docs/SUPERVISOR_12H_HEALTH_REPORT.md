# Informe de Salud del Supervisor — Observación 12h

**Ventana:** 2026-07-08 22:43 → 2026-07-09 10:50 UTC · 14 snapshots (cadencia horaria)
**Método:** read-only, solo GET (`scripts/supervisor_healthcheck.py`) · sin efectos secundarios sobre el sistema vivo
**Datos crudos:** `tmp/health_monitor/timeline.jsonl` + `snapshot_*.json`

> **Estado de este informe:** DIAGNÓSTICO. Los hallazgos A–G son problemas de código del
> backend/supervisor con **solución sugerida, no aplicada** al momento de escribirlo. Este doc
> se versiona para poder **comparar** contra el estado después de aplicar los fixes.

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
a 27 s, "backend no responde" de 4 a 28/h. La telemetría interna `[LOOP-LAG]` del backend apunta
siempre a las mismas tareas en el loop: `wall-persistence`, `oi-tracker-general`, `delta-broadcast`
y conexiones REST (`anyio connect_tcp`) apilándose.
**Solución sugerida:** perfilar la retención de memoria (tracemalloc/objgraph) empezando por esas
tareas y los buffers acumulativos de indicadores cross-day. Mitigación inmediata: rolling-restart
programado del backend cada N horas en ventana de baja actividad.

### B — CRÍTICO · El backend degradado es irreiniciable por la vía graceful
Cuando se degrada, `confirm_stop` intenta flushear los recorders antes de reiniciar; el backend ya no
responde para flushear el L2 → el reinicio se **aborta** (`"abortando reinicio destructivo del backend"`).
El proceso enfermo sigue vivo horas. La única forma en que se recicló fue **crasheando del todo**
(puerto libre → reinicio inmediato). Confirmado en vivo: al reiniciar manualmente, el `stop` abortó y
hubo que matar el proceso (era seguro: `pending_diff_count=0`).
**Solución sugerida:** tras N degraded-restarts abortados, escalar a kill duro controlado (pérdida
acotada y registrada), o watchdog "backend degradado > X min → recycle forzado".

### C — CRÍTICO · Un reinicio abortado deja los recorders caídos → hueco de grabación (~3–4 min)
Al disparar el reinicio, `confirm_stop` **detiene los recorders antes** de confirmar que el reinicio
podrá completarse. Cuando aborta (07:00 UTC), los recorders quedan STOPPED y el watchdog recién los
relanza ~3–4 min después. El mecanismo anti-pérdida terminó **abriendo un hueco**.
**Solución sugerida:** no detener recorders hasta confirmar que el reinicio procede; si se aborta,
re-arrancarlos de inmediato en el mismo handler sin esperar los 2 ciclos del watchdog.

### D — CRÍTICO · Bug de esquema: se pierden señales por columna faltante
`table signal_history has no column named convergence_score` → tras 3 reintentos, `"señal perdida"`
(observadas `LONG` y `CLOSE_LONG` de `05152026_diagnostic_vwap_tap_fidelity`). Pérdida de datos directa.
**Solución sugerida:** migración de esquema (`ALTER TABLE signal_history ADD COLUMN convergence_score`)
o alinear el INSERT con el esquema real.

### E — ALTO · "Stop que no detiene": el supervisor huérfano resucita el backend
`supervisor.py stop` mató el backend pero no al loop supervisor (el trust-gate no lo reconoció como
propio) → el loop huérfano relanzó el backend solo, con estado inconsistente. Riesgo de dos supervisores.
**Solución sugerida:** el `stop` debe terminar de forma fiable el loop rastreado (PID+heartbeat del
state file) o exponer `stop --force`; `status` debe reflejar el loop realmente vivo.

### F — ALTO · Cold-start al borde del timeout de 30 s → reinicio espurio al arranque
El primer arranque tardó > 30 s (seeding de indicadores) → `"reinicio fallido"` → reintento.
**Solución sugerida:** subir el timeout de arranque (45–60 s) o hacerlo adaptativo, separado del
timeout de salud en régimen.

### G — MENOR · Observabilidad: el cliente REST loguea errores de red vacíos
`backend.binance.rest_client` emite `"Error de red en intento 1/3: . Reintentando"` con el mensaje
en blanco.
**Solución sugerida:** incluir `type(exc).__name__` + `repr(exc)` en el log del reintento.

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
