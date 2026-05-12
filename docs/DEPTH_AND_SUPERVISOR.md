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
- **Tamaño máximo:** ~30-40 MB
- **Usos:** `WallPersistenceAnalyzer` (persistent walls) + AI Analysis Engine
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
- **Append:** si el archivo del día ya existe, hace concat + deduplicación por timestamp
- **Tamaño estimado:** ~50-80 MB/día · ~350-560 MB/semana · ~1,5-2,5 GB/mes
- **Auto-limpieza:** NO. El usuario limpia manualmente via CLI o API.
- **Shutdown:** flush automático del buffer al cerrar el backend (estuviera corriendo o no)
- **API:**
  - `POST /api/recorder/depth-hf/start` — inicia (409 si ya está activo)
  - `POST /api/recorder/depth-hf/stop` — detiene + flush → retorna resumen de sesión
  - `GET /api/recorder/depth-hf/status` — estado + sesión actual + archivos en disco
  - `DELETE /api/recorder/depth-hf/clean?before=YYYY-MM-DD` — elimina archivos anteriores

### CLI: `scripts/depth_recorder_cli.py`

```bash
python scripts/depth_recorder_cli.py start              # Inicia grabación (Ctrl+C para detener)
python scripts/depth_recorder_cli.py status             # Estado, rango disponible, lista de archivos
python scripts/depth_recorder_cli.py clean --before 2025-03-15  # Elimina archivos anteriores
```

### Notas técnicas de ambos recorders
- Los dos recorders son INDEPENDIENTES y pueden correr simultáneamente
- BookTracker es el CORE del Módulo 3.2: compara snapshots consecutivos del orderbook
- `BookTracker.process_depth(depth)` acepta `{"bids": [[p,q],...], "asks": [[p,q],...]}` — formato usado tanto en live como en replay
- `DepthModule.initialize_for_backtest()` skippea la tarea periódica `_periodic_ob_depth_refresh`

---

## Supervisor 24/7 — `scripts/supervisor.py`

Script supervisor que mantiene el backend FastAPI, el frontend Vite y el DepthHFRecorder corriendo sin intervención manual. Solo stdlib + `requests`.

### Qué hace
- **Health check cada 30s:** `GET /api/recorder/depth-hf/status`. Si no responde en 5s → backend caído.
- **Reinicio automático del backend:**
  1. Mata el proceso en puerto 8000 (`netstat -ano + taskkill /PID /F`)
  2. Espera 3s para liberar el puerto
  3. Lanza `uvicorn backend.main:app --host 0.0.0.0 --port 8000`
  4. Polling hasta 30s esperando que responda
  5. Espera 10s adicionales (conexiones WS de Binance)
  6. Inicia el DepthHFRecorder (retry x3 con 5s entre intentos; 409 = ya activo)
- **Arranque del frontend (una sola vez al inicio):**
  - Si el puerto 5173 ya está ocupado → detecta el PID y no hace nada
  - Si no → lanza `npm run dev` desde `frontend/` con `shell=True` (Windows PATH)
  - **No se reinicia si se cae** — el frontend no es crítico para la grabación
- **Protección anti-loop:** 3 reinicios en 10 min → cooldown de 30 min con alerta en log
- **Log periódico cada 2h:** estado compacto (recorder on/off, snapshots, MB, frontend, reinicios)
- **Scheduler health:** El supervisor verifica que el IndicatorScheduler complete ciclos cada <10s. Si se traba, reporta degradación.
- **Apagado limpio (Ctrl+C / stop):** flush recorder → kill frontend (puerto 5173) → kill backend

### Archivos generados
| Archivo | Descripción |
|---------|-------------|
| `logs/supervisor.log` | Log del supervisor (rotación 5 MB × 5 archivos, UTC) |
| `logs/backend.log` | Logs de uvicorn (append, sin rotación automática) |
| `logs/frontend.log` | Logs de npm run dev (overwrite en cada arranque) |
| `logs/supervisor_state.json` | Estado persistente: PIDs, reinicios, cooldown |

### Comandos
```bash
python scripts/supervisor.py start              # Foreground (Ctrl+C para apagado limpio)
python scripts/supervisor.py start --daemon     # Background (Windows — DETACHED_PROCESS)
python scripts/supervisor.py status             # Estado: supervisor + backend + frontend + recorder
python scripts/supervisor.py log --lines 100    # Últimas N líneas del log
python scripts/supervisor.py stop               # Flush recorder + kill frontend + kill backend
```

### Decisiones técnicas
- Síncrono puro: `requests` + `subprocess` + `time.sleep()` en bucle. Sin asyncio.
- Daemon mode: `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` (Windows). stdout/stderr del hijo → DEVNULL; el file handler escribe en `supervisor.log`.
- Helpers genéricos `_kill_port(port)` / `_get_pid_from_port(port)` — usados para puerto 8000 (backend) y 5173 (frontend).
- Frontend: `shell=True` necesario en Windows para que `npm` se encuentre en PATH.
- Frontend logs en overwrite (`"w"`) — se sobreescriben en cada arranque del supervisor.
- Backend logs en append (`"a"`) — se acumulan entre reinicios.
- El supervisor NO necesita ser resiliente a sus propios crashes. Si muere, reiniciar manualmente.
- Al arrancar con backend ya corriendo: detecta el PID vía `netstat`, no lo reinicia, solo asegura recorder y frontend.

### Detección y eliminación de orphan uvicorns

El supervisor solo mata el proceso LISTENING en puerto 8000, pero en ciertos escenarios queda un proceso `python.exe` huérfano corriendo `uvicorn backend.main:app` que perdió el puerto (otro backend se lo tomó) y sigue corriendo su `DepthRecorder` asyncio task, escribiendo en paralelo a `depth_history.db`. El resultado es **dos recorders concurrentes** con feeds de mercado distintos → snapshots intercalados → tablas de OB Changes con valores artificiales.

**Cómo se detecta** (`_find_rtb_backend_pids`):
- Usa `Get-CimInstance Win32_Process` via PowerShell (`wmic` está deprecado en Win11).
- Filtra procesos cuyo CommandLine incluya `uvicorn` y `backend.main`.
- Excluye el PID del propio supervisor.

**Cuándo se ejecuta el barrido**:
1. **Al startup del supervisor** — ANTES de aceptar cualquier backend ya corriendo en puerto 8000. Mata cualquier uvicorn no rastreado.
2. **En cada `_restart_backend()`** — después del kill por puerto, caza orphans que sobrevivieron.

**Síntoma visible cuando hay orphans no detectados**: la tabla de OB Changes en el frontend muestra patrones imposibles (todo rojo, valores enormes, o filas con qty negativas mayores al qty actual del DOM). Si lo notás, parar y arrancar el supervisor de nuevo limpia la situación.
