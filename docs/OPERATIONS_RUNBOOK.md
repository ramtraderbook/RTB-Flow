# Operación diaria: Data, Lab y bots

Una sola copia del repositorio, tres programas. Estos comandos se ejecutan desde la raíz del checkout operativo en Windows. Warp usa PowerShell: `set "X=Y"` no establece variables de entorno allí; usar los launchers `.cmd`.

## Quién hace qué

| Servicio | Responsabilidad | Dirección habitual |
|---|---|---|
| Data | Binance, captura, recorders, profundidad 3.2 y API que sirve indicadores del nodo | `127.0.0.1:8000` |
| Nodo de indicadores | Actores Nautilus/Rust 3.0/3.1, sin estrategia ni ejecución | `127.0.0.1:8002` |
| Data UI | Tablas TRADING; la inicia el supervisor Data | `127.0.0.1:5174` |
| Lab | Generator, IA, probabilístico, Cribado, backtest Nautilus, compare, robustez, campañas y LIVE/FLEET | `127.0.0.1:8001` |
| Lab UI | Pantallas del laboratorio, proceso separado | `127.0.0.1:5173` |
| Monitor | Consulta Data y alerta por Telegram; no controla procesos | Sin puerto propio |
| Bots | Supervisor y procesos Nautilus independientes; calculan sus indicadores de decisión | Sin puerto fijo aquí |

Hermes y RTB-Flow Public leen Data en `127.0.0.1:8000`; Hermes también consulta `/api/analysis/snapshot`. Los bots pueden usar `--tape-feed` en paper/testnet (mainnet lo rechaza); paper admite `--warm-state-dir`, con gate y exit 3 ante fallo. El diagnóstico testnet está en L25 de `odd/tasks/data-rust-indicator-node.md`.

## Data y Data UI

```cmd
scripts\start_data_split.cmd
python scripts\supervisor.py status
python scripts\supervisor.py log --lines 100
python scripts\supervisor.py stop
```

`scripts\start_data_split.cmd` inicia automáticamente el nodo de indicadores (`scripts\start_indicator_node.cmd`) si aún no está corriendo. Para reiniciar Data, detener y volver a lanzar `scripts\start_data_split.cmd`; planificar el corte de captura. El supervisor arranca la UI Data una vez; no la reinicia automáticamente si cae. Estado y log de la UI: `status` y `logs/frontend.log`.

**Capacidad L2 cruda:** en el próximo reinicio controlado de Data con `scripts\start_data_split.cmd`,
el tope automático del recorder en vivo será **400 GiB** si `DEPTH_L2_RAW_MAX_GB` no está definida
en el entorno de proceso o su valor es inválido. El mismo default aplica al arranque directo
`python scripts/supervisor.py start --split`. Data guarda el valor validado para el watchdog:
se conservan los overrides válidos, incluidas las fracciones y `0` (desactiva la purga automática).
Si un estado split antiguo no tiene el tope guardado, el watchdog usa su override de proceso válido
o 400 GiB. El default genérico (por ejemplo, un arranque no split sin override) sigue siendo 90 GiB.
La configuración no se recarga en caliente ni requiere una purga manual. Antes del corte, confirmar
que el volumen de grabación puede alojar hasta 400 GiB de L2 más margen para escritura y otros datos
del volumen: el tope no reserva espacio ni limita el uso total del disco. Tras el arranque, comprobar
`config.max_gb` con `GET /api/recorder/depth-l2-raw/status` cuando el recorder esté inicializado.

## Lab y Lab UI

```cmd
scripts\start_lab.cmd
.venv-nautilus\Scripts\python.exe scripts\lab_supervisor.py status
.venv-nautilus\Scripts\python.exe scripts\lab_supervisor.py log --lines 100
.venv-nautilus\Scripts\python.exe scripts\lab_supervisor.py stop
```

Al arrancar Lab, el supervisor consulta en segundo plano la evidencia de fidelidad y solicita la verificación compartida si falta o está stale; no espera a que termine para iniciar Lab. Un estado previo `failed` o `interrupted` se registra y no se reintenta automáticamente al arrancar; revisar `logs/lab_supervisor.log` y el directorio de refresh junto al resumen antes de intervenir. Para desactivarla configurar `RTB_LAB_FIDELITY_AUTO_REFRESH=0` en el entorno antes de arrancar Lab; esto no desactiva el gate ni cambia Data.

Lab arranca con Rust (27 slots) por defecto; `set RTB_LAB_ENGINE=python` antes de `scripts\start_lab.cmd` vuelve a Python (rollback). Un `RTB_NATIVE_ENGINE` definido se respeta, salvo el rollback explícito.
Construir el caché de Cribado con la misma selección que Lab: Python y Rust tienen hashes distintos.

Para reiniciar Lab, detenerlo y ejecutar `scripts\start_lab.cmd`. Lab puede reiniciarse sin detener Data; **detener primero el supervisor Lab antes de cambiar código**, también para rollback. El log del backend es `logs/lab.log`.

La UI Lab se inicia aparte con `scripts\start_lab_ui.cmd`, en primer plano; Ctrl+C la detiene y se vuelve a ejecutar el launcher para reiniciarla. Revisar su consola para estado y mensajes: no tiene subcomandos propios de status ni log. Vite recarga cambios de frontend; confirmar el banner `Perfil UI: lab`. La cabecera de Lab no muestra los controles de diseño ni el menú de alertas de Trading.

## Nodo de indicadores (independiente de Data)

```cmd
scripts\start_indicator_node.cmd
.venv-nautilus\Scripts\python.exe scripts\indicator_node_supervisor.py status
.venv-nautilus\Scripts\python.exe scripts\indicator_node_supervisor.py log --lines 100
.venv-nautilus\Scripts\python.exe scripts\indicator_node_supervisor.py stop
```

`scripts\start_data_split.cmd` arranca el nodo automáticamente si no está corriendo; usar `scripts\start_indicator_node.cmd` directamente para reinicios o mantenimiento independiente. El supervisor inicia el nodo con estado cálido; al comienzo del día UTC puede tardar varios minutos y la duración crece durante el día (se observaron ~36 minutos al final del día el 2026-12-09). Si falla repetidamente, queda detenido y `status` indica el motivo; revisar `logs/indicator_node/node.log`. Nunca activa `--cold-start`: ese flag es una opción manual explícita del launcher `scripts/run_indicator_node.py` y no reproduce el estado cálido. La salud está en `http://127.0.0.1:8002/health`; una respuesta HTTP sola no prueba frescura. El nodo es independiente de la captura de Data.

El launcher usa los 27 slots Rust por defecto, respeta `RTB_NATIVE_ENGINE` y permite rollback con `RTB_INDICATOR_NODE_ENGINE=python`. El monitor vigila el nodo por defecto: revisa estado, tape, edad del último trade y feeds; `--indicator-node-stale-seconds` ajusta el umbral (15 s por defecto). Para desactivar esa comprobación usar `--no-expect-indicator-node` o `RTB_MONITOR_INDICATOR_NODE=0`; `--expect-indicator-node` vuelve a activarla. La alerta usa el mecanismo existente de incidentes.

## Fuente de indicadores de Data

`RTB_DATA_INDICATOR_SOURCE` solo acepta `node`; legacy y shadow fueron retirados (#337). `scripts\start_data_split.cmd` inicia el nodo automáticamente si no está corriendo (`scripts\start_indicator_node.cmd` queda para reinicios o mantenimiento independiente). Si falta o está stale, los valores son `None`, sin fallback; consultar `indicator_source` en `/api/analysis/snapshot`. El tag de recuperación es `archive/data-legacy-3x-before-removal`, no un rollback por variable.

El nodo usa tape propio en `data/btcusdt/aggTrades_tape`, IDs contiguos, relleno REST de gaps y barras por tick; recibe funding, net positions, liquidaciones y OI. El checkpoint en `data/indicator_node_state` se inicializa con 60 días mediante `scripts/indicator_node_warm_state.py`; el mantenimiento diario descarga aggTrades de Data Vision, extiende el checkpoint y compara el tape.

El checkpoint en caliente conserva los 2 más recientes en data/indicator_node_state. La cinta del nodo (data/btcusdt/aggTrades_tape) crece ~1 GB/mes: el mantenimiento purga días con Data Vision instalado y checkpoint posterior solo tras comparación coincidente, conservando siempre los 2 días de cinta más recientes, hoy, ayer y cualquier mismatch para diagnóstico.

## Monitor Telegram

`scripts\start_monitor.cmd` corre en primer plano; Ctrl+C lo detiene, y el mismo comando lo reinicia. La consola muestra sus mensajes; no tiene subcomandos de status o log. La prueba opcional `scripts\start_monitor.cmd --send-test` envía un mensaje real.

Arranque manual por decisión del owner (2026-11-19): no se usan tareas programadas, carpeta Inicio ni otra automatización de Windows, porque el VPS es temporal y todo lo necesario para operar debe vivir en el repositorio. Tras un reinicio del host o al cerrar su consola, volver a ejecutar `scripts\start_monitor.cmd`.

Credenciales en `%LOCALAPPDATA%\RTB-Flow\telegram_monitor.ini`, nunca en el `.env` del repositorio; ver formato en [ensayo](RTB_FLOW_DATA_LAB_REHEARSAL.md). El monitor requiere arranque manual; no se ha verificado arranque automático tras reboot ni sustituye vigilancia externa de la caída del host. La evidencia registrada no confirma entrega Telegram en vivo. Además de Data, el monitor lee `logs/sessions/*/snapshot.json` y alerta por sesión (muerte con posible posición abierta con el comando `flatten_venue.py`, falla de protección, diferencia sin probar con el venue, kill switch y retención de entradas por demora de datos); el significado de cada alerta está en [REAL_OPERATION_GUIDE.md](REAL_OPERATION_GUIDE.md). Si el proceso muere con una posición abierta, el stop nativo queda en Binance (probado en testnet): detener el bot, mirar el venue en modo solo lectura y aplanar si hace falta.

## Bots

El supervisor recibe nodos, no tiene subcomandos `start`, `status`, `stop`, `log` ni `restart`. Ejemplo de sintaxis (usar solo una estrategia y configuración autorizadas):

```cmd
python scripts\trading_supervisor.py --node strategy=momentum_long,session_id=ml_001
```

Corre en primer plano; Ctrl+C solicita parada de los nodos y espera su salida. Para volver a iniciarlo, ejecutar otra vez el comando autorizado. Estado en `logs/fleet/supervisor_state.json` y `logs/sessions/<session_id>/snapshot.json`; log en consola y `logs/trading_supervisor.log`. `--hold` mantiene el supervisor vivo cuando todos los nodos terminan para control Fleet. No saltea los gates de promoción ni los cinco gates de mainnet; tampoco aplana una sesión por su cuenta: Fleet y la lista de sesiones muestran el comando exacto de `scripts/flatten_venue.py`. Para operar en real (dry run primero, arming, alertas, parada/desarme y rechazos) usar [REAL_OPERATION_GUIDE.md](REAL_OPERATION_GUIDE.md).

## Retraso de datos en sesiones intrabar (S21)

Las sesiones live con `evaluation.mode: interval` u `on_change` (paper, `--testnet` simulado y `--testnet-exec` supervisado con native brackets; en mainnet solo con `MAINNET_NATIVE_PROTECTION_ENABLED=true`) instalan el *data pump* que cede el event loop cada 2 ms sin prefetch privado: la cola acotada de Nautilus conserva su orden FIFO y su backpressure (con warning de capacidad); las colas pequeñas de prueba (2..7) no ceden para igualar el loop stock, la cola de producción (100000) sí. En `--testnet-exec` la sesión es supervisada; no se recomienda uso desatendido hasta verificar T17 de [`odd/tasks/event-trading-live.md`](../odd/tasks/event-trading-live.md). El snapshot de sesión (`logs/sessions/<session_id>/snapshot.json` y la respuesta LIVE/FLEET) publica:

- `data_delay`: `quote`, `trade`, `l2` y `order_events` con `count`, `p50_ms`, `p99_ms`, `max_ms`, `episodes`, `baseline_ms`, `latest_ms` y `warnings`; el valor es tiempo de procesamiento menos tiempo de exchange. El offset de reloj se elimina con el server time que mide el adapter al conectar (`clock_offset_ms`, con la línea `Exchange clock offset N ms` en el log) o, si no está disponible, con el mínimo de la ventana deslizante de 15 s (`baseline_window_s`): un reloj 0,9 s o 2 s adelantado no retiene entradas toda la sesión y uno 2 s atrasado no oculta un burst de 1,5 s. Solo se aceptan respuestas de server time con round trip <= 1000 ms y offset <= 5 s; las lentas o imposibles se ignoran y se conserva el último offset bueno. Durante la sesión el offset se vuelve a medir cada 60 s (con cualquiera de las dos lecturas periódicas de mass status, peso 1) y un cambio se adopta recién cuando dos mediciones seguidas coinciden, de modo que un salto real del reloj se corrige en el siguiente refresco (hasta ~60 s) sin esperar otro minuto, y una respuesta aislada errónea no reemplaza el offset bueno. Si nunca hubo offset medido, el salto sostenido se absorbe en la ventana deslizante de 15 s. Si el `Exchange clock offset` registrado supera 300 ms en valor absoluto, el reloj del host está desfasado: sincronizarlo con NTP (por ejemplo `w32tm /resync`) y reiniciar la sesión si el offset sigue fuera de rango o si supera 5 s (Binance rechaza las peticiones firmadas fuera de su ventana de recepción y la medición se ignora); mientras tanto los retrasos medidos arrastran ese error (hasta ~medio round trip) y pueden retener entradas o tapar un burst real. Los `OrderInitialized`/`OrderSubmitted` locales no entran en `order_events`.
- `baseline_ms`: mínimo de la ventana deslizante (con reloj medido contra exchange se mantiene el techo `baseline_ceiling_ms` = 500 ms y `absolute_ceiling_ms` = 1000 ms; sin offset se usa el mínimo crudo de la sesión como referencia del reloj). Los campos también están en `data_delay`.
- `threshold_over_baseline_ms` = 500 ms; `hold_ttl_s` = 1.0 s; `l2_enabled` indica si la estrategia usa profundidad; `clock_offset_ms` es el offset local−exchange cuando se conoce.
- `entry_hold`: `true` mientras el retraso actual supera la línea base + 500 ms (o el techo absoluto). `quote`/`trade` son los flujos vivos: la primera muestra normal de cualquiera libera el hold; `order_events` y `l2` solo cuentan mientras su última muestra alta tenga <= 1.0 s (`l2` solo si la estrategia lo usa). Las entradas nuevas se rechazan con `data_delay` en `entries_refused_by_reason`; stops, cierres y protección nunca se retienen.
- `data_pump`: `processed`, `quotes`, `trades`, `max_pending`, `pending_limit`, `yields`, `capacity_warnings` y `errors`.

Cuando aparece el warning `Data delay ...` (limitado por frecuencia, máximo uno cada 5 s por tipo):

1. Revisar `data_delay` y `data_pump` en el snapshot: qué tipo se retrasa, `max_ms`, `episodes`, `baseline_ms`, `pending_limit`/`capacity_warnings` y `errors`.
2. Comparar con el uso de CPU, memoria libre y carga de la máquina; las pausas externas (otro proceso pesado) suben todos los tipos a la vez. El pump cede cada 2 ms, pero no puede compensar una máquina sin CPU o un bloqueo del event loop.
3. Si el retraso vuelve cerca de `baseline_ms`, `entry_hold` pasa a `false` y las entradas se reevalúan solas; un stream que se detiene también deja de retener tras `hold_ttl_s`. Si persiste con CPU libre, revisar la cola de datos, la conectividad del feed y los logs de la sesión antes de reiniciar; no hace falta tocar stops ni posiciones.
4. En `bar_close` y en Replay/Cribado esta medición y el pump no se activan: el snapshot de `bar_close` no añade `data_delay`/`data_pump` y el comportamiento es el histórico.

## Loop detenido en sesiones live (T37/S6)

Si el loop de una sesión paper/testnet se detiene más de 500 ms, al reanudarse queda UN `WARNING` de `live.loop_stall` y una entrada en `loop_stall` del snapshot (`count`, `max_s`, últimos 8 episodios; `in_progress` mientras dura). Cómo leerlo:

- `loop_thread_cpu_s` cercano a `duration_s`: el loop estaba trabajando; mirar `stack`.
- CPU del hilo casi 0 y `stack` en una llamada de disco, pipe o lock: estaba esperando.
- `watcher_max_gap_s` grande o `stack` ausente: tampoco corrió el hilo vigía (GIL retenido o proceso sin CPU o paginando); ver `page_faults` y `process_cpu_s`.
- `machine_cpu_pct` (diferencia de `GetSystemTimes` durante el episodio, `None` fuera de Windows): cerca de 100 % con `process_cpu_s` y `loop_thread_cpu_s` bajos indica que el proceso estaba listo pero la máquina estuvo ocupada (inanición); si es bajo, la máquina no fue la causa.
- `thread_states` y `wait_reasons` (poll de 100 ms con `NtQuerySystemInformation` sólo mientras dura el stall; `unknown` si la API falta o falla, nunca una excepción): `Ready` significa que el procesador no se le dio al hilo; `Waiting` con `PageIn`, o `hard_page_faults` alto junto al total `page_faults`, significa memoria traída de disco; `Waiting` con otro motivo dentro de una llamada C significa esa llamada. `later_stacks` guarda hasta dos stacks más cuando la línea cambió; `thread_state_query_ms` es el máximo medido de la consulta.
- `gc_full_collection_s` o `gc_running_generation`: colección completa de basura.

Durante la sesión los logs de Python se escriben desde el hilo `LogWriter` (mismo orden; se vacían antes de salir): un stdout bloqueado no frena las órdenes. El snapshot de un fill lo escribe el hilo publicador, no el loop.

Con un destino de log bloqueado la cola guarda hasta 20.000 registros; al llenarse descarta primero DEBUG, después INFO, después WARNING/ERROR y por último CRITICAL, y al destrabarse avisa cuántos se perdieron. Al salir espera 30 s como máximo por el hilo de logs.

En el apagado (Ctrl+C o stop-file) los grabadores de ticks y fills no esperan al disco antes de que la estrategia proteja y cierre; la escritura final, el snapshot `offline` y el merge a parquet ocurren después de contabilizar el cierre.

Al arrancar una sesión live (paper, testnet y mainnet), en Windows el propio proceso sube de `NORMAL` a `ABOVE_NORMAL` (nunca `HIGH` ni `REALTIME`) y deja una línea `Process priority class` con la clase antes y después; si el proceso fue lanzado en `IDLE` o `BELOW_NORMAL` se deja como está y la línea lo dice, y los hijos no se tocan. `RTB_LIVE_ABOVE_NORMAL=0` (o `false`/`off`) apaga la subida de prioridad.

## Sesión sin cierre ordenado (T37/S6)

Un snapshot `running` puede ser anterior al último fill: el proceso que muere unos ms después de un fill puede dejarlo diciendo "sin posición". Testnet-exec y mainnet tratan ese caso como **desconocido** y se niegan a armar (se informa como `ambiguous`). Antes de reiniciar, mirar la posición y las órdenes en el venue; después limpiar el diagnóstico (`POST /api/nautilus/live/clear-diagnostic`) o usar un `--session-id` nuevo. Paper no cambia (el venue simulado arranca plano). `snapshot.json` de una sesión caída nunca es evidencia de que esté plana. Además, con órdenes armadas (testnet-exec o real sin dry run) el ledger diario se marca antes de `node.run()` y solo un apagado en orden quita la marca: tras una muerte, el arranque del mismo día UTC se rechaza (exit 2) hasta pasar `--declare-daily-result <USDT>` (ver [REAL_OPERATION_GUIDE.md](REAL_OPERATION_GUIDE.md)). El ledger se escribe en un hilo propio: el loop no espera al disco.

## Reconciliación periódica (S19, S20, S21)

Las sesiones con órdenes contra un venue real (`--testnet-exec` con cualquier modo de evaluación y `--real`/`--mainnet-exec`) fallan cerradas con exit 2 tras `node.build()` si no hay un cliente de ejecución registrado para `BINANCE` (por ejemplo, una factory que no hereda de `LiveExecClientFactory` y el builder rechaza). En sesiones intrabar, el mismo chequeo exige además el *data pump* y el `PeriodicMassStatusReconciler` instalados; ya no alcanza con un warning. El string de error nombra la protección o el cliente faltante. El chequeo corre antes de abrir el ledger diario, así una negativa no deja el lock del ledger tomado. En `--testnet-exec` los modos `interval`/`on_change` y `limit_fok`/`limit_ioc` corren con native brackets (la sesión supervisada de testnet pasó el 2026-12-25; no se recomienda uso desatendido hasta verificar T17). Mainnet comparte el mismo builder de protección y los acepta solo con `MAINNET_NATIVE_PROTECTION_ENABLED=true` (apagado por defecto, fail-closed; los mismos cinco gates; profundidad siempre rechazada; HTTP y supervisor no la ponen ni arman mainnet).

`PeriodicMassStatusReconciler` (`backend_nautilus/live/mass_status.py`) corre en sesiones live intrabar de venue real. El snapshot publica `mass_status_reconciliation` con `anchor_ts`, `anchor_net`, `unproved_in_a_row`, `unproved_difference`, `entries_held`, `entries_hold_reason`, `proof_anchor_history_ms`, `visible_repair_bound_ms`, `stale_proof_bound_ms` y los contadores de lecturas/reparaciones.

- Prueba por identidad de trade: cada trade del venue de una orden de la sesión que el cache no tiene se contabiliza en esa misma orden (nunca como fill separado); un fill sintético `ALGO-*` ya contabilizado no se duplica; solo los trades de órdenes desconocidas usan la prueba neta contra anclas recientes (`PROOF_ANCHOR_HISTORY_MS` = 120 s).
- Cota de estado incorrecto: una diferencia visible en el venue se repara (o pasa a CRITICAL y retiene entradas) dentro de `VISIBLE_REPAIR_BOUND_MS` = 30 s más el round trip REST (cadencia expuesta de 5 s en producción, 10 s por defecto en tests + confirmación 1 s + espaciado de reparación 12 s); una respuesta de posición vieja que coincide con un cache incorrecto puede ocultarla como máximo 120 s (`STALE_PROOF_BOUND_MS` = 150 s más REST), cubriendo también trades visibles antes o después que la posición.
- Diferencia confirmada sin prueba: tras 3 intentos (~36 s) se registra `CRITICAL`, el snapshot marca `unproved_difference`/`entries_held` y las entradas nuevas se rechazan con `mass_status_unproved`; stops, cierres y protección no se retienen.
- S24 (T22): las órdenes que no son del bot se rigen por una sola regla de episodios (`backend_nautilus/live/episode_ledger.py`). Un episodio intervenido se cuenta con TODOS los trades del venue del episodio y la fila dice `intervened`; mientras dura no se entra, se protege con stop toda la cantidad abierta del venue en su lado real y se cierra con las reglas propias; una posición abierta a mano estando plano no se adopta (bloquea entradas, avisa una vez, sale en `episode_state.foreign_position` del snapshot y desaparece sin reiniciar). Comisiones en otra moneda se convierten con precio conocido o se toma el peor de imputado y conocido; una comisión cero real en un trade del venue no se imputa; el resultado `incomplete` cuenta para el daily loss con el peor valor conocido y se limpia cuando los trades del venue lo explican. Al arrancar, el snapshot/estado con `pending_exit` o `result_incomplete_reason` se lee y se informa como cierre previo no confirmado / resultado incompleto (mainnet y testnet siguen sin armar ante una posición persistida). Al apagar con una posición abierta a mano y el bot plano, el bot la deja intacta a ella y a sus órdenes, lo dice en una línea con lado y cantidad, guarda `position: null` y `foreign_position: {side, qty, source, operator_action}` en el estado, y el siguiente arranque lo lee sin adoptarlo; el flatten explícito del operador (`POST /api/nautilus/live/flatten` o `flatten.request`) sigue cerrando la posición del venue, también la abierta a mano. Un episodio intervenido (posición del bot con add, parcial o reverse manual) se cierra entero al apagar, del lado real del venue, con el stop de toda la cantidad abierta vivo hasta que el cierre llene, y su resultado es el de todos los trades del venue del episodio.
- Apagado (T20/S6): el stop protector permanece en el venue hasta que el cierre de `on_stop` llene; un cierre rechazado, parcial o sin respuesta mantiene la cantidad remanente con su stop, reintenta dentro de una cota de 9 s y termina con un `CRITICAL` que nombra `remaining_quantity` y el comando de flatten (`POST /api/nautilus/live/flatten` o `logs/sessions/<id>/flatten.request`). Una entrada en vuelo al Ctrl+C se cancela o se protege (nunca se guarda plana con exposición). Un segundo Ctrl+C omite la espera acotada sin duplicar `node.stop()`.
- Cancelaciones: un `-2011`/`-2013` para una orden que el venue todavía no había aceptado y con menos de 5 s se reintenta (la cancelación pudo adelantarse al envío) y no la deja huérfana; al aceptarse se cancela de inmediato. Si el venue ya había aceptado la orden, `unknown order` significa que ya no existe, sin importar la edad.

## User stream caído y apagado con órdenes sin respuesta (S25, S26)

- El snapshot publica `user_stream` (`state` = `alive`/`reopening`/`down`, `down_since_ms`, `down_reason`, `attempts`, `reconnects`, `deaf_reopens`, `last_error`). Al caer hay un `CRITICAL` con la hora (uno por episodio) y al volver una línea INFO.
- Mientras no está vivo no se entra (`entries_refused_by_reason.user_stream_down`); stops, cierres y targets siguen. No hace falta reiniciar: se reabre sin rendirse (primer intento inmediato, espera creciente hasta 30 s).
- `entries_refused_by_reason.market_stream_resubscribing`: un stream de mercado no volvió tras reconectar; la sesión lo sigue pidiendo sola (`market_stream.pending` en el snapshot).
- Al apagar se consulta cada orden propia sin resultado, se cancela si sigue viva y, si llenó, se protege y se cierra (cota 9 s). En `bar_close` sin native brackets no existe stop: si queda cantidad abierta el mensaje lo dice. Si el `CRITICAL` dice `NO protective stop` (`protective_stop_kept=false`), la posición está descubierta: aplanar ya con `scripts/flatten_venue.py` o a mano en el venue. El estado guardado lleva `protective_stop_kept` y `shutdown_truth`.
- Solo cuenta la última lectura del venue: si falló, el stop es `NOT VERIFIED` (`shutdown_truth.protective_stop = "not_verified"`), aunque una lectura anterior lo haya visto. Verificar a mano.
- `entry_outcome_unresolved=true` en el mensaje y `entries_refused_by_reason.entry_outcome_unresolved`: hay una entrada sin respuesta. `own_orders_left=<ids>`: órdenes reduce-only propias que no se pudo probar que ya no existan. Ambas quedan en `unresolved_entries` del estado guardado; el próximo arranque las consulta antes de operar, cancela las vivas y, si la entrada había llenado, no entra en toda la sesión (revisar posición y stop, aplanar y reiniciar).

## Respuestas desconocidas del venue (S25)

- Un `-2013` sobre un envío propio es definitivo solo pasados el `recvWindow` configurado más 1 s (más 5 s si el desfase de reloj no está medido), y leído con una consulta enviada después. Hasta entonces la orden sigue `SUBMITTED` y no hay entradas nuevas. Una ausencia probada queda `CANCELED` (no `REJECTED`): un fill probado después todavía se aplica.
- Un stop o cierre `reduce-only` sin prueba de vida (~1,5 a 2,5 s) se reemplaza por otro con id nuevo mientras el dudoso se sigue consultando; si ambos están vivos se cancela el sobrante. Ver dos stops en el venue durante unos segundos es esperado.

## Salud y despliegue de código

- Nodo: `curl http://127.0.0.1:8002/health` (inspeccionar estado y frescura, no solo HTTP).
- Data: `curl http://127.0.0.1:8000/api/health`; inspeccionar también `indicator_source` en `curl http://127.0.0.1:8000/api/analysis/snapshot`.
- Lab: `curl http://127.0.0.1:8001/api/lab/health`.
- Un HTTP exitoso no prueba continuidad de captura ni salud de consumidores.

Para una actualización que no cambia Data:

1. Detener el supervisor Lab con el comando anterior, antes de cambiar código.
2. En el checkout operativo de master, hacer fast-forward: `git pull --ff-only origin master`.
3. Comprobar que el code_hash de Cribado permanece igual al registrado antes del cambio: `.venv-nautilus\Scripts\python.exe -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"`. Si difiere, parar y revisar; también influyen los finales de línea del checkout.
4. Ejecutar `scripts\start_lab.cmd` y `curl http://127.0.0.1:8001/api/lab/health`. Vite recarga el frontend; Data queda intacto.

Si cambia código de Data, planificar su despliegue y corte por separado. La base compartida predeterminada de ambos launchers es `<raíz del repo>\rtbflow.db` (`RTB_DB_PATH` puede sobreescribirla y debe apuntar a la misma base). Ejemplo histórico del backup previo al corte: `Desktop\RTB-Flow-backups\rtbflow-pre-split-20261119T111947Z.db`; no implica que siga disponible ni que sea un backup actual.

**Esquema compartido (ADR-0015):** Lab abre la base con `Database.connect_existing` y nunca migra. Si el merge agrega tablas o columnas compartidas (p. ej. `CAMPAIGN_TABLES_DDL`), reiniciar **Data primero**, con plan de captura, y después Lab. Si no se puede reiniciar Data, validar antes la base real en solo lectura comparando el DDL canónico con `PRAGMA table_info`; con backup previo, aplicar el inicializador aditivo e idempotente `CampaignStore.ensure_schema`. Si se omite, Lab sale con código 3 y `logs/lab.log` muestra `Lab database schema incomplete: … initialize with Data`. El 2026-12-14 ocurrió con `campaign_dispatch_ledger`.

Los PRs que agregan tablas compartidas deben indicar «Data antes que Lab» en su descripción.

**Worktrees y junctions:** nunca ejecutar `git worktree remove --force`, `rm -rf` ni `git clean` sobre un worktree con junctions (como `data/` o `frontend/node_modules`): Git en Windows sigue la junction y borra su destino. El 2026-12-13 se perdió así el histórico de `data/btcusdt`. Retirar primero solo cada enlace, por ejemplo `[System.IO.Directory]::Delete('<worktree>\data')`, y verificar cero reparse points con `Get-ChildItem -Recurse -Attributes ReparsePoint` en el worktree. Preferir rutas explícitas a junctions.

## Volver a all-in-one

En ventana planificada, detener primero Lab y luego Data con sus comandos `stop`; detener también la UI Lab con Ctrl+C para liberar 5173. Luego ejecutar `python scripts\supervisor.py start`. No mantener el supervisor Lab activo durante el cambio de código. Un entorno que ya exporta `RTB_LAB_EXTERNAL=1` sigue aplicándolo: quitar ese override antes de arrancar all-in-one.

## Fuentes

- [Tracker del split: estado, ensayo y log](../odd/tasks/rtb-flow-data-lab-split.md).
- [ADR-0015](ADR/ADR-0015-rtb-flow-data-lab-split.md) y [ensayo](RTB_FLOW_DATA_LAB_REHEARSAL.md).
- `scripts/start_data_split.cmd`, `scripts/start_lab.cmd`, `scripts/start_lab_ui.cmd`, `scripts/start_monitor.cmd`.
- `scripts/supervisor.py`, `scripts/lab_supervisor.py`, `scripts/data_freshness_monitor.py`, `scripts/trading_supervisor.py`.
- `docs/DEPTH_AND_SUPERVISOR.md`, `docs/STRATEGY_PROMOTION_WORKFLOW.md` y `CLAUDE.md` (cache y fidelity).

## Close-position net: testnet probe

`scripts/probe_close_position_stop.py` places small real orders on Binance Futures **testnet** (it refuses any other URL) and prints what the venue does with a `closePosition` stop. Run it only with no bot session on that account and with BTCUSDT flat and without orders; it refuses otherwise and always ends that way. Raw answers, without keys, go to `logs/probe_close_position_<time>.json`.

```bash
.venv-nautilus/Scripts/python.exe -B scripts/probe_close_position_stop.py
```

A resting `RTBNET-` order is the net of a session (see `docs/SIGNAL_ENGINE.md`); an armed start refuses while it rests, as with any order.
