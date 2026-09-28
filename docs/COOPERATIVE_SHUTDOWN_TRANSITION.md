# Transición de apagado cooperativo — Guía operativa (review / runbook)

> **Estado: PROSPECTIVO. Nada de lo que describe este documento está autorizado para ejecutarse hoy.**
> No hay stop, instalación, restart, merge ni push en esta fase. El cambio vive aislado en el
> worktree `RTB-Flow-cooperative-shutdown` (branch `feat/cooperative-shutdown`). Este runbook
> describe la ventana FUTURA, separada y explícitamente autorizada por el owner, y la excepción
> one-time para la PRIMERA parada del backend viejo ya-corriendo.

Fuentes de verdad leídas para este documento: `scripts/cooperative_backend.py` (CS-02a),
`scripts/supervisor.py` § CS-02b, `backend/main.py` (lifespan shutdown + CS-03), `CLAUDE.md`.

---

## 0. Decisión GO / NO-GO (leer primero, orden estricto)

Cualquier respuesta NO en esta lista ⇒ **NO-GO**: no se detiene ni instala nada.
Los controles de autorización, posiciones e identidad preceden al respaldo; el respaldo
verificado precede a cualquier parada. Recuperación requiere una decisión separada (§ 5.3).

1. **Autorización explícita del owner para ESTA ventana.** La ventana de mantenimiento es un
   evento separado, con fecha y aprobación propia. "El código está mergeado" o "estamos en el
   worktree" NO es autorización.
2. **Cero trades/posiciones REALES abiertas o pendientes** (paper/testnet/mainnet). Verificar
   desde el venue y desde el estado interno, no solo por ausencia de UI. Si hay algo abierto o
   pendiente ⇒ **STOP inmediato**, re-evaluar en otra ventana.
3. **PIDs exactos y confiables, con dueño verificado.** Solo procesos cuyo comando corresponde
   a este proyecto (filtro del supervisor: `uvicorn`/`cooperative_backend.py` con el root de
   este worktree). Cualquier PID no identificado, proceso de otro proyecto, Hermes, o PID que
   pudo ser reutilizado ⇒ NO-GO (fail-closed del supervisor: jamás escribe pedido sobre
   identidad no probada).
4. **Sin backlog de recorder activo ni build de cache en curso.** Ningún `build_cache_nautilus.py`
   corriendo, ningún recorder con flush pendiente reportado, ninguna escritura masiva a
   `data/` en progreso. Un build o flush concurrente es una condición de carrera contra la
   parada ⇒ NO-GO.
5. **Backups verificados ANTES de parar** (§ 2): no se para nada hasta que el backup pase
   checksum y lectura de restauración.
6. **Plan de rollback acordado y a mano** (§ 5.3): qué se restaura, desde dónde, en qué orden.
7. **Sin instrucción de "probar y si falla forzamos".** No existe fallback forzado. Ante
   fallo: intervención del operador (§ 5.2).

---

## 1. Qué cambia con el apagado cooperativo (semántica real, resumen)

- Una vez instalada esta versión, el backend se lanza vía `scripts/cooperative_backend.py`
  (wrapper de Uvicorn); el proceso viejo aún activo NO usa ese wrapper.
- **Única vía de parada: cooperativa.** El supervisor escribe un pedido atómico
  `stop-<pid>.json` (`{"token": ...}`) en `logs/cooperative_control/` (local al worktree); el
  token viaja por env (`RTB_BACKEND_STOP_TOKEN`, aleatorio por lanzamiento, jamás en argv ni
  expuesto por HTTP). El token también queda en el state y el recibo en disco;
  las ACL de Windows no están endurecidas por esta implementación. El directorio
  `logs/cooperative_control/` está excluido de Git porque contiene el secreto.
  Antes de instalar, verificar que solo la cuenta operadora pueda leer/escribir
  esos directorios.
  El watcher in-process del wrapper valida el token (comparación en tiempo
  constante, parseo fail-closed: symlinks/reparse points y tamaño >4 KiB rechazados) y setea
  `server.should_exit = True`: **Uvicorn es dueño del apagado** (lifespan, conexiones, señales).
- Ninguna ruta nueva usa `taskkill`, `proc.kill` ni `os._exit` contra el backend;
  `stop --force` NO omite el protocolo cooperativo del backend. El supervisor conserva
  reglas separadas de terminación del frontend y del propio supervisor.
- Recibo `receipt-<pid>.json` (`{pid, token, event: "cooperative_stop"}`) escrito SOLO si el
  apagado fue cooperativo y el lifespan shutdown terminó limpio. Exit codes del wrapper:
  `0` = recibo escrito · `1` = corrió sin recibo · `2` = error de CLI.
  Un recibo por sí solo NO prueba que el proceso ya salió.
- El supervisor solo acepta **"clean"** = recibo matching **Y** exit del PID **probado**
  (sonda tri-estado: una liveness indeterminada jamás colapsa a "exited"/"clean" ⇒ timeout).
- Timeout acotado: `RTB_COOP_STOP_TIMEOUT_S` (default 30 s, env de PROCESO, debe ser float
  positivo finito). Vencido el timeout ⇒ fail-closed, sin segundo intento automático.

---

## 2. Backup y aislamiento (OBLIGATORIO antes de cualquier parada)

Todo contra **copias**; los originales no se modifican ni se mueven jamás.

1. **SQLite** (`data/*.db`, incluye `depth_history.db`): usar la API de backup consistente
   de SQLite (`.backup` / `sqlite3.Connection.backup`), que es segura bajo WAL y copia
   también el estado WAL/SHM de forma coherente. NO copiar los archivos `.db`/`.wal`/`.shm`
   con el proceso vivo por file-copy simple: no es consistente.
2. **Parquet / datos de recorders** (`data/btcusdt/depth_*`, funding, caches): copiar a un
   directorio de backup **fuera del worktree operativo**, sin tocar los originales. Una copia
   durante escrituras activas no garantiza consistencia: comprobar estabilidad y legibilidad
   de cada archivo; si no se puede establecer un snapshot coherente, NO-GO.
3. **Verificación del backup**: checksum (SHA-256) de cada archivo + prueba de lectura de
   restauración (abrir la copia SQLite y contar filas de las tablas clave —
   `aggressive_orders`, `liquidations`, `signal_history`, `metrics_history` — y abrir al
   menos un Parquet por recorder). Un backup no verificado equivale a no tener backup.
4. El destino del backup NO es `master`, NO es el directorio de datos live, y NO se commitea.

---

## 3. Verificación de drenaje de captura (status + filas, no solo HTTP)

Un `/health` verde NO prueba que el buffer se haya persistido. Antes de dar por terminada la
parada, confirmar **dos evidencias independientes**:

- **Estados**: endpoints de estado del backend (scheduler, recorders, health) reportan sin
  pendientes, Y el proceso ya no existe.
- **Filas persistidas**: contar filas directamente en la DB de respaldo y en la DB del repo
  (lectura read-only) — `aggressive_orders`, `liquidations`, `signal_history` — y verificar
  integridad de los archivos Parquet de HF/L2. Los conteos y estados solo son evidencia
  parcial: sin una fuente externa completa de eventos capturados, un buffer en memoria
  perdido NO se puede reconstruir ni cuantificar comparando dos snapshots de disco.

---

## 4. Excepción one-time: PRIMERA parada del backend viejo (ventana separada)

El backend viejo ya-corriendo fue lanzado **antes** de CS-02b: no tiene token ni control-dir
en el state. Con el nuevo supervisor y sin credenciales válidas, un pedido sobre él se
**rechaza**; ante credenciales residuales podría expirar el timeout, pero nunca autoriza
matarlo. Pararlo exige la **ventana de mantenimiento separada, explícitamente autorizada por
el owner**, que es exactamente la que este runbook regula.

### 4.1 Límites honestos (sin sobre-vender)

- **No existe garantía de pérdida cero en esta primera parada.** El propietario ha aceptado
  el riesgo de pérdida residual para este evento único.
- **No se puede probar que el buffer de liquidaciones/aggressive orders pendientes esté
  vacío**, ni que los buffers no guardados del DepthHFRecorder (1s/Parquet) y DepthL2Raw
  estén descargados: el proceso viejo no emite recibo ni participa del protocolo CS-03.
- **La pérdida no es cuantificable de antemano**: puede ser cero filas o el contenido de los
  buffers en memoria. El postflight (§ 6) puede detectar diferencias observables; NO
  cuantifica los eventos que nunca llegaron a disco sin una fuente independiente.

### 4.2 Control del operador y gate de rollback

La primera parada del proceso viejo es una secuencia **controlada por el operador, paso a
paso, con decisión humana en cada gate**. Este documento **no incluye ningún comando
incondicional ejecutable hoy**: los pasos se ejecutan solo dentro de la ventana autorizada,
con los PIDs verificados en ese momento, y cada paso exige confirmación explícita antes del
siguiente.

Gate de rollback: **si el proceso viejo no termina de forma observable dentro del timeout
acordado, o su identidad cambia, o aparece cualquier condición NO-GO (§ 0), el operador
ABORTA** — no se insiste, no se fuerza, no se busca una vía alternativa de kill. Se pasa a
recuperación (§ 6) y se reevalúa la ventana. Un backend viejo que no quiso terminar sigue
siendo dueño de sus datos: no se le arranca encima.

---

## 5. Parada cooperativa de backends futuros (los lanzados con el wrapper)

### 5.1 Flujo normal

Pedido (`stop-<pid>.json`) → watcher valida token → Uvicorn ejecuta el shutdown del lifespan
(en orden: tasks canceladas, scheduler/telemetry, DepthRecorder 30s, flush HF/L2/Liquidation,
`ws_manager.stop()`, flush final de aggressive orders a SQLite, cierre de REST) → recibo +
exit probado ⇒ **"clean"**. La espera es acotada (`RTB_COOP_STOP_TIMEOUT_S`); no hay
fallback forzado en ningún punto.

### 5.2 Intervención del operador (fail-closed, no automática)

El supervisor aborta y requiere intervención humana ante cualquiera de:

- **Recibo ausente o inválido** tras el pedido (apagado no cooperativo, lifespan fallido).
- **Timeout**: PID sigue vivo tras `RTB_COOP_STOP_TIMEOUT_S`, incluido el caso "recibo
  matching pero exit no probado".
- **Liveness indeterminada** de la sonda (jamás se interpreta como muerto).
- **`refused`**: proceso sin credenciales (viejo), PID que ya no es backend de este proyecto
  (posible reutilización de PID), o dueño del puerto 8000 ambiguo.
- **Huérfanos** que no terminan limpios en el barrido cooperativo (quedan listados como
  remaining; jamás se matan).

En todos los casos: no se relanza nada; se diagnostica el estado real (proceso, puerto,
archivos de control, DB) antes de decidir manualmente. Un reintento posterior puede
escribir otro pedido para el mismo proceso; no habilita una parada forzada.

> **Nota sobre el guard del puerto 8000 (evitar malinterpretar el `refused`).**
> El `refused` por "dueño del puerto 8000 ambiguo" es una guarda INTERNA de
> `_request_cooperative_backend_stop(state, pid, port_pid=...)`: rechaza pedir la parada de un
> PID cuando el puerto lo posee OTRO. En producción NINGÚN caller le forwardea un `port_pid`
> explícito distinto del PID objetivo: `cmd_stop` solo pasa `port_pid` cuando coincide con el
> objetivo y, si el ocupante es otro, lo trata como candidato propio (con su propia
> identidad), nunca como "puerto desajustado" del PID rastreado. El guard REAL contra un
> ocupante residual es el **probe tri-estado final del puerto 8000** posterior a las paradas
> cooperativas: `free` ⇒ se continúa; `occupied` ⇒ se ABORTA sin adoptar ni detener al
> ocupante; `indeterminate` ⇒ se ABORTA fail-closed. En el camino Ctrl+C
> (`_graceful_shutdown`), un ocupante residual en el puerto 8000 directamente aborta el
> teardown (no se adopta ni se le pide la parada).

### 5.3 Rollback / restauración segura

- NO restaurar automáticamente tras una parada fallida. Primero verificar que todos
  los escritores estén detenidos; solo con autorización de recuperación independiente,
  decidir si conviene restaurar y qué datos nuevos se perderían. Entonces usar los
  backups de § 2 (copia → checksum → lectura de prueba → reemplazo controlado).
  Los originales del backup nunca se editan.
- La restauración de datos NO implica que la automatización de trading pueda reanudarse:
  reanudar exige pasar de nuevo los gates de promoción y un arranque verificado (health,
  recorders, frescura de datos). No asumir continuidad operativa.
- Si el rollback toca el proceso: un backend nuevo se lanza por el wrapper cooperativo;
  jamás se "recupera" matando al que quedó.

### 5.4 Límites del recibo (durabilidad — leer antes de confiar)

- El recibo prueba **únicamente** que el lifespan de Uvicorn completó limpio. **NO es prueba
  global de durabilidad de los recorders.**
- El flush final de aggressive orders es fail-closed (si el insert falla, la excepción se
  propaga ⇒ lifespan `shutdown.failed` ⇒ **sin recibo**). Pero los recorders HF/L2 y de
  liquidaciones pueden registrar errores de flush sin propagarlos; algunos módulos de
  indicadores también omiten errores al detenerse. Por eso **un recibo limpio puede
  coexistir con buffers de captura no persistidos**.
- El flush de aggressive orders es **at-least-once**: si SQLite confirma el commit pero
  la llamada devuelve un error antes del ack, un reintento en el mismo proceso puede
  **duplicar filas**. Auditar duplicados; el recibo no certifica unicidad.
- Por eso la verificación real es siempre § 3 (status + conteos), nunca "hubo recibo ⇒ todo
  persistido".

---

## 6. Postflight (después de CUALQUIER parada)

1. Confirmar que no queda ningún backend del proyecto vivo (ni ocupando el puerto 8000).
2. Confirmar archivos de control residuales: `stop-<pid>.json` consumido; `receipt-<pid>.json`
   presente solo para el apagado efectivamente realizado.
3. Conteos de filas y archivos Parquet vs. snapshot previo (§ 3). Documentar solo las
   diferencias comprobables. En la primera parada del proceso viejo, la pérdida de datos
   nunca persistidos puede seguir siendo **no cuantificable** aun después del hecho.
4. Backups intactos y sin tocar (checksums re-verificados).
5. Dejar asentado: qué se paró, con qué vía (cooperativa / excepción), qué gaps se midieron,
   y qué queda pendiente para la siguiente ventana.

---

## 7. Aprobaciones separadas y repos pristine

- **Release** (merge/install) y **recovery** (restauración de datos/servicio) son aprobaciones
  SEPARADAS: una no habilita la otra.
- `master` y el candidato de retiro `099b695ab56742f3313a4f33673266af2e4d6e01` permanecen
  **pristine**: ningún commit, merge, push, build ni instalación desde este worktree.
- No editar código fuera de este worktree; las pruebas usan temporales de pytest aislados
  fuera de `data/` y los eliminan al terminar. Nunca usar la DB ni el puerto de producción.

---

## 8. Evidencia / tests (solo sintéticos, temporales y seguros)

En esta fase solo corresponde evidencia **sintética aislada del entorno operativo** (procesos dummy en
puertos efímeros, DBs bajo `tmp_path` de pytest fuera de `data/`): los suites `backend/tests/test_cooperative_*`
y `test_supervisor_*` ya cubren el protocolo con recursos temporales. **No** correr tests
contra el backend real, no ejecutar el supervisor `stop` sobre servicios vivos, y borrar
cualquier artefacto temporal al terminar. La validación sobre el proceso viejo real solo
existe dentro de la ventana autorizada (§ 4).
