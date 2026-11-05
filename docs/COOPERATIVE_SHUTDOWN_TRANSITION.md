# Transición de apagado cooperativo — Guía operativa (review / runbook)

> **Estado: PROSPECTIVO. Nada de lo que describe este documento está autorizado para ejecutarse hoy.**
> No hay stop, instalación, restart, merge ni push en esta fase. El cambio vive aislado en el
> worktree combinado `RTB-Flow-retirement-shutdown-integration` (branch
> `feat/retirement-shutdown-integration`, merge `095bc211` que integra el retiro del backtester
> legacy + el apagado cooperativo). Este runbook describe la ventana FUTURA, separada y
> explícitamente autorizada por el owner, y la excepción one-time para la PRIMERA parada del
> backend viejo ya-corriendo.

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
3. **PIDs exactos y confiables, con dueño verificado.** Registrar el root del runtime
   realmente activo: el backend viejo puede estar ejecutándose desde `master`, no desde
   este worktree de integración. Comprobar comando, cwd, root y dueño del puerto para
   cada PID antes de decidir; el filtro del supervisor nuevo sirve solo para procesos
   lanzados desde el root donde se instale. Cualquier PID no identificado, proceso de
   otro proyecto, Hermes, o PID que pudo ser reutilizado ⇒ NO-GO: no detenerlo.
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
  En un venv Windows se invoca el intérprete base de CPython con
  `__PYVENV_LAUNCHER__` apuntando al ejecutable del venv: conserva dependencias y
  `sys.prefix`, pero evita el redirector intermedio. El PID de `Popen` es el
  runtime que recibe el pedido y escribe el recibo; no se confunde con su padre.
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
- `supervisor.py stop` retorna **0** cuando confirma el teardown y **1** cuando
  lo rechaza o no puede confirmarlo (incluye identidad incierta, recorder inseguro,
  timeout cooperativo, puerto residual y huérfanos sin confirmar). No imprime
  «Todo detenido» si el supervisor sigue vivo. `--force` no cambia estas garantías.
- Si un Ctrl+C/SIGTERM no logra el teardown, el loop **continúa supervisando**;
  intenta rearmar HF/L2 mediante los helpers existentes y sus gates de confianza.
  Otro pedido de parada es necesario; no hay force-kill automático del backend.
- Timeout acotado: `RTB_COOP_STOP_TIMEOUT_S` (default 30 s, env de PROCESO, debe ser float
  positivo finito). Vencido el timeout ⇒ fail-closed, sin segundo intento automático.

---

### Captura SQLite acotada de órdenes agresivas

- El buffer de órdenes agresivas pendientes admite **10.000 registros** por
  defecto. El límite es por cantidad, no por segundos; se aplica también si el
  flush se atrasa sin devolver error. No se cambia la configuración del cache.
- Al alcanzar el límite, **solo se pausa la admisión de nuevas filas históricas
  para SQLite**. Los pendientes ya aceptados quedan intactos. El feed de Binance,
  indicadores, precios, resumen y lista live siguen procesando todos los trades.
  Esto no detiene bots ni cambia sus decisiones.
- `GET /api/aggressive-orders` añade `capture`: `pending`, `pending_limit`,
  `paused`, `skipped_total`, `gap_count`, `last_gap_start_timestamp` y
  `last_skipped_timestamp` (timestamps del exchange). `paused` indica falta
  de capacidad; `skipped_total > 0` prueba un hueco de filas históricas.
  Solo cuentan las órdenes LARGE/WHALE que eran elegibles para persistencia.
- El primer registro no capturado abre un hueco y emite ERROR, no un log por
  trade. Un ack tras persistencia confirmada libera capacidad y emite WARNING
  de reanudación. Los contadores y la última ventana permanecen visibles.
- El retry periódico conserva su intervalo de 10 s. Un fallo/cancelación no
  acknowledgea ni descarta pendientes. La parada final mantiene el contrato:
  fallo de persistencia ⇒ sin recibo limpio. No hay force-kill nuevo.
- **Límites honestos:** los registros no admitidos durante la pausa no se
  reconstruyen; pendientes y metadata de huecos son volátiles, por instancia,
  y se pierden si muere el proceso. Se conserva la semántica at-least-once,
  no exactly-once. El helper antiguo `flush_pending()` sigue siendo una
  superficie destructiva deprecated; producción usa snapshot/ack, no ese helper.

## 2. Backup y aislamiento (OBLIGATORIO antes de cualquier parada)

Todo contra **copias**; los originales no se modifican ni se mueven jamás. En esta fase de
preautorización **no se abre ni se copia ninguna DB real**: este apartado define el inventario
correcto y el procedimiento que solo se ejecuta dentro de la ventana autorizada.

### 2.1 Registrar el contexto del runtime (antes de cualquier copia)

- **cwd del backend efectivamente lanzado** y **ROOT_DIR** del supervisor
  (`scripts/supervisor.py` lanza uvicorn con `cwd=str(ROOT_DIR)` y `--app-dir <ROOT_DIR>`).
  La ruta de cada DB relativa depende de ese cwd; no asumir `data/` por defecto.
- **Identidad de cada escritor vivo** en ese momento: PID, comando, y para los recorders el
  PID dueño del marker (`data/btcusdt/depth_snapshots/.writer_lock`,
  `data/btcusdt/depth_l2_raw/.writer_lock`). Sin dueño probado no se copia ese árbol.
- Para cada artefacto: **origen**, **destino** (fuera del worktree operativo), **checksum** y
  **prueba de lectura de restauración**. Un backup sin las cuatro no cuenta.

### 2.2 SQLite — API de backup consistente

- **`rtbflow.db` (canónico, en la RAÍZ del repo, NO bajo `data/`).**
  `backend/storage/database.py` define `DB_PATH = "rtbflow.db"` (relativo); como el supervisor
  lanza el backend con `cwd=ROOT_DIR`, el archivo resuelve a
  `<ROOT_DIR_DEL_RUNTIME_ACTIVO>/rtbflow.db`, **no al root de este worktree de integración**.
  En la primera parada, usar el cwd/root del proceso viejo registrados en § 2.1. El router
  de campaña (`backend_nautilus/api/campaign_routes.py`) apunta al archivo de SU instalación
  por ruta absoluta (`PROJECT_ROOT / "rtbflow.db"`); comprobar que ambos escritores, si están
  activos, señalan el mismo archivo. La DB incluye `aggressive_orders`, `signal_history` y
  `metrics_history`. Existe una tabla `liquidations` en el schema, pero el recorder activo
  escribe liquidaciones en Parquet (§ 2.4): no usar esa tabla vacía como evidencia de drenaje.
- **`data/depth_history.db`** (DepthRecorder 30s; creado por `backend/main.py` con
  `db_path="data/depth_history.db"`, `backend/recorder/depth_recorder.py`). Segunda DB SQLite
  distinta; NO confundir con `rtbflow.db`. Contiene `depth_snapshots` y `depth_levels`.
- **Otros SQLite descubiertos** (p. ej. el store de approval, DBs de smoke): incluir **solo si
  un escritor del backend lanzado realmente los usa**. Confirmarlo desde el cwd/identidad del
  writer, nunca asumirlo.

Para cada DB: usar la API de backup consistente de SQLite (`.backup` /
`sqlite3.Connection.backup`), que es segura bajo WAL y copia el estado WAL/SHM de forma
coherente sin copiar archivos `-wal`/`-shm` por separado. Usar un busy timeout acotado:
si el backup devuelve `SQLITE_BUSY` o no se puede verificar su lectura, **NO-GO**; nunca
reemplazarlo por una copia cruda. **NO** copiar `.db`/`-wal`/`-shm` con file-copy simple
mientras hay escrituras: no es consistente.

### 2.3 Snapshot pre-stop y segundo backup (dos momentos)

- **Con el backend aún vivo**, un backup por la API de SQLite es el **punto de consistencia**
  acordado: captura un estado coherente sin parar nada.
- **Después de confirmar la salida del writer** (backend y PIDs de recorders), tomar un
  **segundo backup verificado** antes de instalar si es posible. Si no puede probarse que todos
  los escritores salieron, no se instala.
- Un snapshot **nunca recupera registros que solo existieron en memoria**: si un buffer no se
  persistió, no está en ninguna copia y no se reconstruye desde dos snapshots de disco.

### 2.4 Árboles Parquet / datos de recorders

Copiar a un destino **fuera del worktree operativo**, sin tocar los originales. Inventario:

- **DepthHF**: `data/btcusdt/depth_snapshots/` (Parquet diario `YYYY-MM-DD.parquet`, 1s).
- **L2 crudo**: `data/btcusdt/depth_l2_raw/diff/YYYY-MM-DD/*.parquet` y
  `data/btcusdt/depth_l2_raw/checkpoint/YYYY-MM-DD/*.parquet` — incluye los **day-dirs
  sharded** y los `.parquet` planos legacy; no omitir subdirectorios.
- **Liquidaciones**: `data/btcusdt/liquidations/YYYY-MM-DD.parquet` (sumidero activo;
  no sustituirlo por la tabla SQLite `liquidations`, que no recibe los eventos del recorder).
- **Funding / caches**: si el respaldo los incluye, tratar igual (`data/btcusdt/funding_rate/`,
  caches).

Una copia durante escrituras activas **no prueba que no haya datos sin flush**: comprobar
estabilidad (tamaño/mtime) y **legibilidad de cada Parquet** (abrir y leer schema/filas). Si no
se puede establecer un snapshot coherente de un árbol con writer vivo, ese árbol ⇒ **NO-GO**
para la parada.

**Markers de writer (`.writer_lock`) = estado de diagnóstico, NO dato a restaurar.**
Excluirlos de la copia recursiva de datos, registrar su identidad por separado y **no
reinstalarlos a ciegas**: reinstalar un marker puede habilitar
dos writers. Su limpieza se rige por el fail-closed del supervisor (§ 5.3).

### 2.5 Verificación y destino

- Checksum (SHA-256) de cada archivo + prueba de lectura de restauración: abrir la copia de
  `rtbflow.db` del runtime activo y contar filas de `aggressive_orders`, `signal_history`,
  `metrics_history`; abrir la copia de `depth_history.db` y contar `depth_snapshots`,
  `depth_levels`; abrir y comprobar archivos Parquet de liquidaciones, HF y L2. Un backup
  no verificado equivale a no tener backup.
- El destino del backup NO es `master`, NO es el directorio de datos live, y NO se commitea.

---

## 3. Verificación de drenaje de captura (status + filas, no solo HTTP)

Un `/health` verde NO prueba que el buffer se haya persistido. Antes de dar por terminada la
parada, confirmar **dos evidencias independientes**:

- **Estados**: antes de la parada, consultar los endpoints de estado del backend
  (scheduler, recorders, health) y anotar cualquier pendiente; después, confirmar que
  el proceso salió. Un endpoint que ya no responde no es prueba retrospectiva de drenaje.
- **Filas persistidas**: contar filas directamente en las copias de `rtbflow.db` del
  **root del runtime activo registrado en § 2.1** (nunca en la DB ausente de este worktree)
  — `aggressive_orders`, `signal_history`, `metrics_history` — y verificar integridad y
  recuento de los Parquet de liquidaciones, HF y L2. Los conteos y estados solo son evidencia
  parcial: sin una fuente externa completa de eventos capturados, un buffer en memoria
  perdido NO se puede reconstruir ni cuantificar comparando dos snapshots de disco.

---

## 4. Excepción one-time: PRIMERA parada del backend viejo (ventana separada)

El backend viejo ya-corriendo fue lanzado **antes** de CS-02b: no participa del canal
cooperativo (sin token, sin control-dir en el state, sin watcher que lea `stop-<pid>.json`),
es decir **no existe IPC cooperativa** para pedirle la parada. Con el nuevo supervisor y sin
credenciales válidas un pedido sobre él se **rechaza**; ante credenciales residuales podría
expirar el timeout, pero eso nunca autoriza matarlo. Pararlo exige la **ventana de
mantenimiento separada, explícitamente autorizada por el owner**, que es exactamente la que
este runbook regula — y **este documento NO es esa autorización**.

> **El owner ha aceptado el riesgo residual (pérdida de mercado/captura no cuantificable)
> SOLO para una ventana de mantenimiento futura, separada y autorizada explícitamente. Eso NO
> es permiso para pararlo hoy.** Mientras no exista esa autorización, el backend viejo se deja
> como está.

### 4.1 Límites honestos (sin sobre-vender)

- **No existe garantía de pérdida cero en esta primera parada.** El propietario ha aceptado
  el riesgo de pérdida residual para ese evento único.
- **No se puede probar que el buffer de liquidaciones/aggressive orders pendientes esté
  vacío**, ni que los buffers no guardados del DepthHFRecorder (1s/Parquet) y DepthL2Raw
  estén descargados: el proceso viejo no emite recibo ni participa del protocolo CS-03.
- **La pérdida no es cuantificable de antemano**: puede ser cero filas o el contenido de los
  buffers en memoria. El postflight (§ 6) puede detectar diferencias observables; NO
  cuantifica los eventos que nunca llegaron a disco sin una fuente independiente.

### 4.2 Excepción explícita, de riesgo y controlada por el operador (exact-PID)

Dentro de la ventana autorizada, el proceso viejo —que no tiene IPC cooperativa— solo puede
pararse por una **terminación forzada MANUAL, exact-PID, de riesgo aceptado una sola vez**.
Es irreversible para sus buffers en memoria: NO es una parada limpia ni una instrucción para
hacerla hoy. No se añade ese mecanismo al código del supervisor:

- **Nunca es retry/fallback automático**, ni una vía alternativa de kill del supervisor.
- **Solo el PID exacto y verificado** del backend viejo. **Jamás PIDs no relacionados**
  (frontend, supervisor, otro proyecto, Hermes, un PID reutilizado); nunca `/T` ni un barrido
  de huérfanos. La acción excepcional prevista, SOLO dentro de esa ventana y tras repetir el
  preflight, es `taskkill /PID <OLD_BACKEND_PID_VERIFICADO> /F` sin `/T`: el placeholder no es
  un PID operativo y este documento no autoriza ejecutarlo ahora. Ante duda de identidad ⇒
  ABORT.
- **Preflight obligatorio** — si CUALQUIER condición es incierta ⇒ ABORT y NO se lanza un
  writer nuevo:
  1. Cero posiciones/órdenes REALES abiertas o pendientes, verificado contra el venue y el
     estado interno, no solo por ausencia de UI.
  2. Restart/watchdogs independientes detenidos (supervisor u otro relanzador que pueda
     resucitar el backend).
  3. Propiedad probada del PID (comando + root del proyecto), no solo el número.
  4. Sin build de cache ni flush de recorder en curso, y escritores identificados (§ 2.1).
- La secuencia es paso a paso. Una vez aprobada la ventana, los **subpasos rutinarios ya
  cubiertos por este preflight no exigen una respuesta humana nueva cada vez**; lo que sí
  exige intervención inmediata es cualquier **riesgo inesperado** (identidad que cambió,
  posición/orden que aparece, writer nuevo, timeout sin salida observable, probe
  indeterminado).

Gate de rollback: **si el proceso viejo no termina de forma observable dentro del timeout
acordado, o su identidad cambia, o aparece cualquier condición NO-GO (§ 0), el operador
ABORTA** — no se insiste ni se ejecuta un segundo force/kill; la única terminación
manual excepcional era la del PID previamente autorizado y ya verificado. Se pasa a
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

- **Rollback de CÓDIGO ≠ restauración de DATOS.** Volver a una revisión previa del código no
  restaura ni revierte datos; y restaurar un backup no revierte código. Son decisiones y
  riesgos separados.
- **Nunca restaurar automáticamente** un backup sobre datos nuevos recolectados después del
  snapshot. Primero verificar que **no sobreviva ningún escritor** (backend y recorders / PIDs
  dueños de markers); solo con autorización de recuperación **independiente** decidir si
  conviene restaurar y qué datos nuevos se perderían. Recién entonces usar los backups de § 2
  (copia → checksum → lectura de prueba → reemplazo controlado). Los originales del backup
  nunca se editan.
- **Un rollback no recupera registros de mercado que solo existieron en memoria.** Si un
  buffer no llegó a disco, ninguna restauración lo trae de vuelta.
- **Limpieza de watchdogs/markers: fail-closed, sin atajo `--force`.** No usar
  `clear-l2-marker --force` / `clear-hf-marker --force` como parte del rollback: el `--force`
  habilita dos writers y corrompe el árbol. Cualquier limpieza de markers pertenece a una
  **recuperación separadamente autorizada**, no al retry del apagado. (Distinto de
  `stop --force`, que NO omite el protocolo cooperativo del backend — ver § 1.)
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
- Este **tercer candidato combinado** (`feat/retirement-shutdown-integration`, merge
  `095bc211`) es la **única copia de trabajo que se edita**: el runbook se actualiza acá.
- `master`, el candidato de retiro original `099b695ab56742f3313a4f33673266af2e4d6e01`
  (branch `feat/legacy-backtester-retirement`) y el candidato de apagado cooperativo
  `c95e96bb9e72bc967352db2383356f27e431fabc` (branch `feat/cooperative-shutdown`) permanecen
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
