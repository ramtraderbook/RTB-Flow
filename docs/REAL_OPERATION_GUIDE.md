# Guía de operación real (RTB-Flow)

Guía para el dueño que opera, no para programar. Todo se ejecuta en Windows. Los comandos de abajo usan rutas relativas a la raíz del checkout operativo; `flatten_venue.py` funciona desde cualquier directorio actual (su raíz por defecto es la del checkout que contiene el script). Los valores de las variables de entorno viven fuera de esta guía: aquí solo se nombran las variables.

## 1. Qué está listo y qué sigue bloqueado

- **Listo:** el carril real (`--real`/`--mainnet-exec`) existe con los **cinco gates cerrados por defecto**; `--testnet-exec` opera contra Binance testnet; `scripts/flatten_venue.py` muestra y aplana desde el venue; Fleet, sesiones y Telegram muestran los alertas de sesión.
- **`MAINNET_NATIVE_PROTECTION_ENABLED` (mainnet):** por defecto **apagado** y fail-closed: ausente, vacío o cualquier valor que no sea `true` claro = apagado. Con `true`, `interval`/`on_change`, `limit_fok`/`limit_ioc` y `--native-brackets` pasan el control de alcance en mainnet y corren con la **misma protección que testnet** (cliente de ejecución, data pump, lecturas periódicas del venue, watcher del user stream, native brackets, red `closePosition`); sigue exigiendo los mismos **cinco gates** y no abre ninguno. Con `false` los rechazos son los de siempre. Los once actores de profundidad no-Layering siguen rechazados siempre en testnet/mainnet incluso con `--allow-screening-depth-live`; `LayeringActor` sigue SCREENING-only y no promociona (los doce juntos corren solo en paper).
- En `--testnet-exec` se aceptan `interval`/`on_change` y `limit_fok`/`limit_ioc` con native brackets (las sesiones supervisadas de testnet pasaron el 2026-12-25); la sesión debe ser supervisada y no se recomienda uso desatendido hasta verificar T17 de [`odd/tasks/event-trading-live.md`](../odd/tasks/event-trading-live.md).
- No hay bandera HTTP que arme mainnet ni que ponga `MAINNET_NATIVE_PROTECTION_ENABLED`: el arming es CLI y variables del operador; el supervisor tampoco la pone ni arma mainnet. `--execution-mode compat_fixed_slippage` se rechaza en todo carril live. `--tape-feed` se rechaza en mainnet.

## 2. Los cinco gates de mainnet

| Gate | Qué exige | Dónde se comprueba |
|---|---|---|
| 1 | El entorno resuelve a LIVE/mainnet, no testnet | `assert_mainnet_safe` |
| 2 | `MAINNET_EXEC_ENABLED` está activado | `assert_mainnet_safe` |
| 3 | Evidencia de testnet real válida en `MAINNET_EVIDENCE_PATH` | `assert_mainnet_safe` |
| 4 | `--confirm-mainnet` coincide con `MAINNET_CONFIRM_TOKEN` | `run_live_nautilus.py` |
| 5 | `MAINNET_EXEC_DRY_RUN` cambiada a mano a su valor de ejecución real: solo entonces se envían órdenes reales; con su valor por defecto no se envía ninguna | `run_live_nautilus.py` |

Si falla 1, 2, 3 o 4 el proceso sale con código 2 antes de construir el nodo. El gate 5 no rechaza el proceso: con `MAINNET_EXEC_DRY_RUN` en su valor por defecto corre en **dry run** y no se envía ninguna orden; las órdenes reales se envían solo cuando esa variable fue cambiada a mano a su valor de ejecución real. Además de los cinco, el arranque exige `--session-id`, los recibos de latencia y robustez, el venue plano y el ledger de pérdida diaria.

## 3. Antes de armar

0. **Decidir si mainnet usa la protección nativa.** Si la estrategia necesita `interval`/`on_change`, `limit_fok`/`limit_ioc` o `--native-brackets`, exportar `MAINNET_NATIVE_PROTECTION_ENABLED=true` en el entorno del proceso que lanza el runner (no en `.env` salvo que ya lo use para las demás `MAINNET_*`). Si no se usa, no se define: todo sigue rechazado y el arranque sin native brackets avisa en una línea que **no hay stop en el venue** (la posición queda sin stop si muere el proceso). La profundidad sigue siempre rechazada.

1. **Sesiones de testnet que cuenten como evidencia.** Deben ser sesiones `--testnet-exec --session-id <id>` terminadas (snapshot `offline`) con `gate_status.enabled`, `gate_status.dry_run` desactivado, `execution_venue` = `binance_testnet` y al menos un trade `CLOSED` con `entry_order_id` y `exit_order_id`. Una sesión `--testnet` normal (fills simulados) o un snapshot viejo nunca cuentan. Variables: `BINANCE_FUTURES_TESTNET_API_KEY`, `BINANCE_FUTURES_TESTNET_API_SECRET`, `TESTNET_EXEC_ENABLED`, `TESTNET_EXEC_DRY_RUN`, `TESTNET_MAX_POSITION_USDT`, `TESTNET_MAX_DAILY_LOSS_USDT`, `TESTNET_MAX_LEVERAGE`, `TESTNET_USE_REDUCE_ONLY`.
2. **Derivar la evidencia** (nunca escribir el JSON a mano):

```cmd
.venv-nautilus\Scripts\python.exe scripts\derive_mainnet_evidence.py --sessions-dir logs\sessions --out logs\mainnet_evidence.json
```

Debe verse `Session dirs scanned:`, `Testnet + status=offline:` y `Written to ... (net_pnl > 0.0): N session(s)`. El gate exige al menos `MAINNET_MIN_TESTNET_SESSIONS` sesiones netas positivas, distintas y dentro de `MAINNET_EVIDENCE_MAX_AGE_DAYS`.

3. **Recibo de latencia** (obligatorio también en mainnet, sin escape):

```cmd
.venv-nautilus\Scripts\python.exe scripts\latency_stress_sweep.py --strategy <nombre> --from <AAAA-MM-DD> --to <AAAA-MM-DD>
```

Debe quedar `summary.json` con `verdict.passes_latency_gate` verdadero, `meta.strategy` igual al nombre y `meta.strategy_yaml_sha256` igual al YAML actual; si se edita el YAML hay que repetirlo. Caduca según `LATENCY_RECEIPT_MAX_AGE_DAYS`.

4. **Recibo de robustez** (obligatorio también en mainnet):

```cmd
.venv-nautilus\Scripts\python.exe scripts\run_scenarios_nautilus.py --strategy <nombre> --from <AAAA-MM-DD> --to <AAAA-MM-DD> --yes
```

Debe quedar `results\scenarios_...\scenarios.json` con `promotion_gate=ROBUST` ligado al YAML actual; `CAUTION` solo pasa con `ROBUSTNESS_GATE_ACCEPT_CAUTION`, y caduca según `ROBUSTNESS_RECEIPT_MAX_AGE_DAYS`.

5. **Venue plano.** Primero solo mostrar, sin enviar nada (testnet por defecto):

```cmd
.venv-nautilus\Scripts\python.exe scripts\flatten_venue.py
```

Para mirar mainnet agregar `--mainnet` (sigue siendo solo lectura). Debe verse `Posición: PLANA`, `Órdenes normales: 0` y `Órdenes condicionales (algo): 0`. Si no está plano:

```cmd
.venv-nautilus\Scripts\python.exe scripts\flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT
.venv-nautilus\Scripts\python.exe scripts\flatten_venue.py --mainnet --flatten --confirm FLATTEN-MAINNET-BTCUSDT
```

Debe verse `Posición plana confirmada.` y `Resultado: PLANO`. **Orden recomendado:** detenga el bot primero (Ctrl+C o pedido de stop), verifique el venue en modo solo lectura y recién después aplane. Si hay un proceso vivo aparece `AVISO: hay una sesión viva en el carril`; `--confirm-live-process` es solo para una emergencia con el bot vivo (puede reabrir la posición). Credenciales: `BINANCE_FUTURES_TESTNET_API_KEY`/`BINANCE_FUTURES_TESTNET_API_SECRET` (testnet) o `BINANCE_API_KEY`/`BINANCE_API_SECRET` (mainnet), sin respaldo cruzado. Se leen del entorno del proceso o del archivo `.env` de la raíz del proyecto operativo (el mismo archivo y la misma prioridad que el launcher: lo que ya está en el entorno del proceso no se pisa); nunca se imprimen. La raíz por defecto es la del checkout que contiene el script y se puede indicar con `--project-root <ruta>`. El comando solo cierra con órdenes reduce-only exactas y cancela el resto; vuelve a leer el venue para probar que terminó plano. Un cierre de mercado lleno se reconoce y termina el comando en pocos segundos (consulta la orden por su id de venue, no depende de que el id de cliente no cambie). Si el cierre llenó y el bot vivo abrió **otra** posición, el comando sale con código `3`, muestra `AVISO: la posición se cerró; el bot vivo abrió otra.` con el tamaño y la protección de la nueva posición, no toca las órdenes que la protegen y pide detener el bot primero. Códigos de salida: `0` mostró o quedó plano; `3` el cierre llenó pero apareció una posición nueva (bot vivo): deténgalo y verifique antes de aplanar; `2` uso/confirmación/hedge/credenciales faltantes/dependencia faltante/sesión viva sin `--confirm-live-process`; `1` no pudo leer el venue (red caída, credenciales rechazadas, reloj desincronizado o error del venue) o no quedó plano. Si no pudo leer el venue nunca dice `PLANA`: muestra un `ERROR:` en español (por ejemplo `sin respuesta del venue`, `el venue rechazó las credenciales o los permisos`, o `reloj desincronizado (código -1021, recvWindow=60000 ms)` con el remedio `w32tm /resync`).

## 4. Armar: primero en dry run, después de verdad

**Testnet, dry run.** Con `TESTNET_EXEC_ENABLED` activado y `TESTNET_EXEC_DRY_RUN` en su valor por defecto:

```cmd
.venv-nautilus\Scripts\python.exe scripts\run_live_nautilus.py --strategy <nombre> --testnet-exec --session-id <id-unico>
```

Debe verse `ExecutionGate injected: enabled=True dry_run=True` y, si hay señal, `[gate] Entry DRY-RUN — reason=dry_run` (no se envía ninguna orden). Recién cuando esté listo, cambie `TESTNET_EXEC_DRY_RUN` a su valor de ejecución real y repita: debe verse `ExecutionGate injected: enabled=True dry_run=False`.

**Mainnet, dry run.** Con `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `MAINNET_EXEC_ENABLED`, `MAINNET_CONFIRM_TOKEN`, `MAINNET_MAX_POSITION_USDT`, `MAINNET_MAX_DAILY_LOSS_USDT`, `MAINNET_MAX_LEVERAGE`, `MAINNET_USE_REDUCE_ONLY`, `MAINNET_EVIDENCE_PATH`, `MAINNET_MIN_TESTNET_SESSIONS`, `MAINNET_EVIDENCE_MAX_AGE_DAYS` configuradas, `MAINNET_EXEC_DRY_RUN` en su valor por defecto y, si se usan modos de evento/FOK-IOC/native brackets, `MAINNET_NATIVE_PROTECTION_ENABLED=true`:

```cmd
.venv-nautilus\Scripts\python.exe scripts\run_live_nautilus.py --strategy <nombre> --real --confirm-mainnet <token> --session-id <id-unico> --leverage <n>
```

Debe verse `ExecutionGate injected (MAINNET): enabled=True dry_run=True` y ninguna orden enviada. En dry run la sesión se construye completa y protegida (cliente real, data pump, lecturas del venue, watcher del stream, native brackets y red `closePosition`) pero **no escribe nada en el venue**: ni órdenes, ni algos, ni cancelaciones, ni leverage; la red directa también queda bloqueada por el mismo gate. `--leverage` debe ser menor o igual a `MAINNET_MAX_LEVERAGE` (por defecto 3; el de la CLI es 5 y sería rechazado). Recién cuando esté listo, cambie `MAINNET_EXEC_DRY_RUN` a su valor de ejecución real y repita el mismo comando: debe verse `ExecutionGate injected (MAINNET): enabled=True dry_run=False`. En la ejecución real (no dry run), antes de construir el nodo el runner verifica que el venue esté plano y abre el ledger diario.

## 5. Qué mirar y qué significa cada alerta

Las alertas se ven en Fleet, en la lista de sesiones (LIVE) y en Telegram (que lee `logs/sessions/*/snapshot.json`). Lo ausente se ve como `SIN DATO`, nunca como sano.

| Alerta / campo | Qué significa | Qué hacer |
|---|---|---|
| `SESIÓN MUERTA CON POSICIÓN ABIERTA POSIBLE` / Telegram `muerte con posible posición abierta` | El proceso dejó de latir y su último snapshot tenía posición u órdenes abiertas | Ejecutar el comando `Aplanar con:` / `aplanar con:` de la alerta |
| `FALLAS PROT.` / `protection_fault_count`, Telegram `falla de protección (count=N)` | Falló la protección de una posición | Revisar la sesión; verificar el venue con `flatten_venue.py` y aplanar si hace falta |
| `RED SEG.` / `safety_net_count` | Actuó la red de seguridad de salida | Revisar la sesión y el venue; no ignorarlo |
| `RETENCIÓN DATOS` / `data_delay.entry_hold`, Telegram `retención de entradas por demora de datos (>Ns)` | Se retienen entradas nuevas por demora de datos; stops, cierres y protección siguen | Esperar a que baje la demora; si persiste, revisar CPU, feed y logs |
| `DIF. NO PROBADA` / `unproved_in_a_row`, Telegram `diferencia sin probar con el venue` | Diferencia entre la estrategia y el venue sin prueba | Verificar el venue con `flatten_venue.py` y aplanar si corresponde |
| `KILL SWITCH` / `kill_switch_tripped`, Telegram `kill switch activado` | Se alcanzó el límite de pérdida; las entradas quedan bloqueadas | Verificar/aplanar; no reiniciar para recuperar presupuesto |
| `FALLA FLATTEN` / `flatten_failure` | Falló el aplanado pedido a la sesión | Aplanar directo desde el venue con `flatten_venue.py` |
| `PÉRDIDA DIARIA` | Gastado / límite del día | Si se acerca al límite, preparar salida; al tope se bloquean entradas |

Telegram avisa una vez por episodio y emite `RECUPERACIÓN SESIÓN` al desaparecer.

## 5b. La red `closePosition` (S30)

En sesiones con órdenes y native brackets (testnet, o mainnet con `MAINNET_NATIVE_PROTECTION_ENABLED=true`), después del primer fill de una entrada propia se envía una única orden `STOP_MARKET` con `closePosition=true`, 20 bps más allá del stop inicial (Binance la dimensiona sola al dispararse). No se mueve ni se redimensiona, no reemplaza al stop de trabajo, no bloquea entradas/cierres y se cancela al quedar plano o al cerrar la sesión. Existe para lo que el bot no ve: un stop de trabajo que desapareció, un tamaño equivocado o una add manual. Si dispara, el trade se registra como salida propia del episodio (`position_net`) y su resultado cuenta para el límite diario. Después de un kill switch la red sigue funcionando igual que stops y cierres. Binance permite una sola `closePosition` por dirección (`-4130`).

Si se cancela a mano el stop de trabajo en la web del venue (o el venue lo cancela, vence o falta en una lectura completa sin que el bot lo haya pedido), el bot lo vuelve a colocar en el acto para toda la cantidad abierta; si el precio ya lo pasó o el venue lo rechaza, cierra reduce-only a mercado.

## 6. Parar y desarmar

- **Parar** una sesión: Ctrl+C en su consola; escribe el snapshot final `status=offline`, guarda el estado y termina. Ctrl+C en el supervisor de bots pide la parada de sus nodos.
- **Desarmar**: detener el proceso y quitar `--real`/`--mainnet-exec` o `--testnet-exec`; desactivar `MAINNET_EXEC_ENABLED`/`TESTNET_EXEC_ENABLED` y dejar `MAINNET_EXEC_DRY_RUN`/`TESTNET_EXEC_DRY_RUN` en su valor por defecto. Desarmar no aplana una posición abierta: verificarla y, si existe, aplanarla con `flatten_venue.py`. Un kill switch activado sigue cerrado hasta el siguiente día UTC.

## 7. Si ocurre un problema

- **Muere el proceso con posición o sola con órdenes:** si el proceso muere con una posición abierta, la posición sigue protegida en el venue **solo con native brackets** (probado en testnet). **Sin native brackets no hay stop en el venue** y la posición queda descubierta: hay que aplanar de inmediato con el comando `flatten_venue.py --flatten --confirm FLATTEN-<SÍMBOLO>` (en mainnet `--mainnet --flatten --confirm FLATTEN-MAINNET-<SÍMBOLO>`); el mensaje de la alerta trae el comando exacto, por ejemplo `.venv-nautilus\Scripts\python.exe scripts\flatten_venue.py --flatten --confirm FLATTEN-BTCUSDT`. Orden: detener el bot, mirar el venue en modo solo lectura con `flatten_venue.py` y recién después aplanar si hace falta (agregar `--mainnet` si es mainnet). Si el bot sigue vivo, detenerlo primero (parada limpia o Ctrl+C); mirar la alerta y el comando `flatten_venue.py` que muestra. Verificar el venue en modo solo lectura antes de volver a armar. Al reiniciar puede pedir `--declare-daily-result`: ver la tabla siguiente.
- **La cancelación de una entrada maker responde `-2011`/`-2013`:** el bot consulta esa orden por su id de cliente en el acto; si llenó abre la posición y envía su protección, si ya no vive libera el cupo. Una entrada `bar_close` que descansa se vuelve a consultar cada 1,5 s mientras siga abierta; al parar se pregunta, se protege y se cierra antes de terminar. Un mensaje `TradeLite event received but not enabled in config` significa que ese fill no llegó por el stream: la defensa REST lo encuentra igual.
- **Se corta la conexión:** no se abren entradas nuevas (retención por datos); stops y cierres siguen. Si `aggTrade` queda críticamente viejo más de `RTB_STALE_POSITION_FLATTEN_S` (por defecto 120 s), el vigilante cancela la entrada pendiente y aplana con una orden reduce-only de mercado. El latido del proceso puede seguir fresco: no confundir corte de datos con sesión muerta.
- **Salta el límite (kill switch):** bloquea entradas nuevas; las salidas se permiten. Una pérdida que cruza el límite mientras hay una posición abierta no cierra la posición ni dispara el kill switch por sí sola: el límite se comprueba en cada entrada y en cada cierre. No cierra la posición por sí solo: verificar y aplanar si hace falta. El ledger diario queda cerrado para ese día UTC; el día siguiente se puede armar sin editar archivos.
- **La sesión armada no terminó en orden** (proceso muerto, corte de energía, o un cierre de apagado sin confirmar): el ledger queda marcado y el siguiente arranque se rechaza hasta declarar el resultado, aunque la sesión estuviera plana, aunque use un `session_id` nuevo y aunque sea otro día UTC. Un reinicio automático del supervisor de bots también se rechaza. La declaración se hace una sola vez por incidente (sesión y día UTC): `--declare-daily-result <USDT>` (o `0` si no falta nada). Si al declarar la misma posición desaparecida ya declarada queda una marca pendiente porque puede faltar otra pérdida, el arranque también se rechaza nombrando el día UTC y la salida: declarar la pérdida separada con `--declare-daily-result <USDT>` (o `0`) y repetir el mismo comando con el mismo `--session-id`; la próxima declaración se registra una sola vez contra la marca y la limpia, sin necesitar una sesión nueva.
- **Se rechaza el arming:** mensajes existentes y su remedio:

| Mensaje que se ve | Remedio |
|---|---|
| `ERROR: no PASSING (non-expired) latency-stress receipt found` | Correr `latency_stress_sweep.py` para el YAML actual |
| `ERROR: no ACCEPTABLE (non-expired, content-bound) Fase C stress-scenario receipt found` | Correr `run_scenarios_nautilus.py --yes`; buscar `promotion_gate=ROBUST` |
| `[gate] MAINNET BLOCK: MAINNET_EXEC_ENABLED is not 'true'` | Activar `MAINNET_EXEC_ENABLED` |
| `[gate] MAINNET BLOCK: evidence gate failed` | Derivar evidencia nueva con `derive_mainnet_evidence.py`; revisar cantidad, frescura y PnL |
| `MAINNET BLOCK: --confirm-mainnet does not match MAINNET_CONFIRM_TOKEN` | Pasar `--confirm-mainnet` con el mismo valor que `MAINNET_CONFIRM_TOKEN` |
| `--real/--mainnet-exec requires --session-id` / `--testnet-exec requires --session-id` | Agregar `--session-id <id-unico>` |
| `ERROR: --native-brackets is only allowed for paper or --testnet-exec` | En mainnet, activar `MAINNET_NATIVE_PROTECTION_ENABLED=true` o quitar `--native-brackets` |
| `ERROR: --allow-latency-unvalidated and --allow-robustness-unvalidated are refused together with --real/--mainnet-exec` | Quitar esas banderas; mainnet no las admite |
| `ERROR: Maker execution requires reduce-only exits.` / `MAINNET_USE_REDUCE_ONLY=false is refused` | Dejar `TESTNET_USE_REDUCE_ONLY`/`MAINNET_USE_REDUCE_ONLY` en su valor por defecto |
| `ERROR: --execution-mode compat_fixed_slippage is not permitted for any live lane` | Omitir `--execution-mode` o usar `nautilus_trade_fill` |
| `STARTUP ERROR: --leverage` ... `exceeds ExecutionGate.max_leverage` | Bajar `--leverage` o subir `MAINNET_MAX_LEVERAGE`/`TESTNET_MAX_LEVERAGE` |
| `AVISO: la posición se cerró; el bot vivo abrió otra.` | El cierre llenó, pero el bot vivo abrió una posición nueva; sus órdenes de protección no se tocaron (código 3) | Detener el bot primero (parada limpia o Ctrl+C), verificar el venue en modo solo lectura y recién después aplanar |
| `ERROR: Armed live execution refused:` | El venue no está plano o no se pudo leer; el mensaje trae el comando `flatten_venue.py` para mirarlo y para aplanar. `--declare-daily-result` no saltea esta lectura |
| `Faltan credenciales para el carril ...` | Cargar las variables del carril en el entorno o en el `.env` de la raíz del proyecto operativo (sin respaldo cruzado) |
| `el venue rechazó las credenciales o los permisos` | Revisar claves/permisos del carril; el comando sale con código 1 y no informa posición |
| `sin respuesta del venue (red caída o timeout)` | Revisar conexión/proxy del equipo y reintentar solo lectura antes de aplanar |
| `reloj desincronizado (código -1021, recvWindow=60000 ms)` | Sincronizar la hora de Windows (`w32tm /resync`) y reintentar |
| `falta la dependencia nautilus_trader` | Ejecutar con `.venv-nautilus\Scripts\python.exe` |
| `ERROR: mainnet daily-loss ledger refused` / `ERROR: testnet daily-loss ledger refused` | Si dice `kill switch was tripped on UTC day`: esperar el día UTC siguiente. Si dice `a realized result may be missing`: mirar en Binance el resultado del día y agregar `--declare-daily-result <USDT>` con lo que el ledger no tiene (negativo = pérdida; `0` si no falta nada). Si dice `still has an unresolved-result mark`: declarar la pérdida separada de ese día UTC con `--declare-daily-result <USDT>` (o `0`) y repetir el mismo comando con el mismo `--session-id`; la próxima declaración se registra una sola vez contra la marca y la limpia. Si dice `repair or unlock`: cerrar la otra sesión viva o reparar el archivo |
| `--declare-daily-result requires --testnet-exec or --real/--mainnet-exec.` | Usarlo solo con `--testnet-exec` o `--real` |
| `MAINNET ARM REFUSED — reconciliation could not safely proceed:` / `TESTNET-EXEC ARM REFUSED` | `mid-trade restart`/`anomaly`: aplanar/verificar el venue y sesión nueva. `kill-switch sticky`: esperar al siguiente día UTC; una sesión nueva el mismo día UTC también se rechaza por el ledger diario. `unknown realized result`: pasar `--declare-daily-result <USDT>` con el resultado real |
| `--native-brackets refused:` (testnet) | Aplanar y cancelar todas las órdenes, incluida la condicional, y reiniciar |
| `requires native bracket exits` (testnet) / `not supported on MAINNET` | En testnet usar native brackets (se activan solos para `interval`/`on_change`; sesión supervisada, no desatendida hasta verificar T17). En mainnet activar `MAINNET_NATIVE_PROTECTION_ENABLED=true` o quitar `interval`/`on_change`/`limit_fok`/`limit_ioc` (usar `bar_close`/`market`); aun activado siguen los cinco gates |
| `ERROR: paper-only depth actors cannot run on testnet/mainnet` / `ERROR: replay-only depth actors cannot run live` | Quitar los actores de profundidad no permitidos fuera de paper; la profundidad sigue siempre rechazada en testnet/mainnet |
| `Native brackets OFF ... there is NO stop at the venue` | No hay stop en el venue para esa sesión: usar native brackets si se quiere stop persistente en el venue |

`--declare-daily-result <USDT>` registra el resultado realizado del día UTC cuando una posición desapareció sin proceso vivo; un valor positivo no aumenta el presupuesto disponible. Si la misma posición desaparecida ya fue declarada, no se vuelve a contar: la marca de resultado pendiente se conserva porque puede representar otra pérdida real, que hay que declarar aparte (el mensaje lo indica) y el arranque se rechaza hasta que esa declaración se registre una sola vez contra la marca. Un ledger anterior de otro checkout se valida con las mismas reglas estrictas que el activo, sin tocarlo: con `session_open: true`, con una marca de resultado pendiente de cualquier día, con un día o marca que el ledger activo rechazaría o ilegible rechaza el arranque armado; un archivo antiguo válido sin el campo más nuevo `declared_incidents` se acepta si es inocuo. Credenciales faltantes: se informa `BINANCE_FUTURES_TESTNET_API_KEY is not set` o `BINANCE_API_KEY is not set`.

## 8. Límites y lo que no cubren

- Los límites **bloquean entradas nuevas**; no cierran por sí solos una posición abierta ni garantizan una salida. Las órdenes reduce-only de protección/cierre no son bloqueadas por el tope de posición ni por el límite de pérdida.
- El tope de posición cuenta exposición abierta más entradas en curso más la orden nueva (`over_position_cap`).
- El límite de pérdida diaria usa el **ledger de sesión/lane/cuenta** (resultados realizados con comisiones más pérdida abierta), **no el saldo/equity real del venue**. Un reinicio o un `session_id` nuevo no regala presupuesto nuevo; el mismo día UTC y la misma cuenta comparten el ledger.
- Las operaciones hechas a mano en la misma cuenta **no se cuentan** en ese ledger: pueden desalinear el límite respecto de la cuenta real. Si se opera a mano, verificar y aplanar con `flatten_venue.py` antes de volver a armar.
- **No operar BTCUSDT a mano en la misma cuenta de un bot `bar_close` mientras el bot tiene posición:** al parar el bot (Ctrl+C), su cierre puede tomar también la posición abierta a mano. Con el bot plano, una posición abierta a mano no se toca: el bot no la adopta, no la protege ni la cuenta en el ledger.
- El ledger cerrado o ilegible impide armar; el kill switch no se reinicia por reiniciar el proceso. Las salidas de barra viven al cierre de vela 5m: un hueco puede saltar el stop; en testnet y en mainnet con `MAINNET_NATIVE_PROTECTION_ENABLED=true`, `interval`/`on_change` usan native brackets que actúan dentro de la vela. La red `closePosition` cubre un stop ausente o una add manual, pero no sustituye el stop de trabajo ni garantiza precio de salida. Por eso seguí mirando la posición y el venue.
