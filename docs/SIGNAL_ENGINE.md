# Motor de Señales — Referencia Técnica de Implementación

> El SignalEngine legacy ya no corre en Data; sus endpoints responden HTTP 410 (`legacy_signal_engine_retired`). Las estrategias se evalúan en bots y backtest Nautilus. El contenido legacy siguiente es referencia histórica.

> **⚠️ Carril LEGACY (en retiro).** Este doc cubre el motor de señales del carril
> **Legacy** (`backend/signals/`, modos `fast`/`precise`/`full`). El motor **canónico**
> es **Nautilus** (`backend_nautilus/signals/`), con su propio `FreshnessTracker`/
> `ExitManager` y la ejecución vía `SimulatedExchange`. Todo desarrollo nuevo va al carril
> Nautilus. Para el estado real y la operación del backtester canónico, ver
> `docs/NAUTILUS_STATUS.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`.
>
> Referencia para desarrolladores que trabajan en el código del motor.
> Para diseñar estrategias YAML, ver `manual/ENTRY_DESIGN.md`.
> Para la visión general del sistema, ver `CLAUDE.md`.
>
> **Entradas intrabar del motor Nautilus (canónico):** en `evaluation.mode:
> interval` u `on_change`, además de MARKET se admite `execution.entry_order:
> limit_fok` o `limit_ioc` con `max_slippage_bps` obligatorio (0..1000): LIMIT
> taker (`post_only=False`) con peor precio redondeado a favor, enviado en la
> cotización emparejada siguiente en Replay; en live paper (y `--testnet` simulado) y
> en sesiones testnet supervisadas (`--testnet-exec`) se envía en
> la decisión si el libro real de cotizaciones no es más viejo que el trade de
> decisión (y no lo excede por más de 1 s de tiempo de exchange), si no espera la
> próxima cotización/trade fresco. El libro de paper intrabar se alimenta solo del
> stream real de cotizaciones (`trade_execution=False`); los trades manejan la
> estrategia pero no avanzan el reloj L1 del venue. Una orden muerta no deja
> posición, señal, cooldown ni cupo diario; FOK no llena parcial, IOC puede
> hacerlo usando la cantidad llenada para posición, stop, targets, fees y ledger.
> En un venue real una orden taker (MARKET, FOK o IOC) puede llenarse en varias
> slices: en live intrabar el primer slice arma UN stop reduce-only por la
> cantidad total prevista (si el stop no ya fue pasado), de modo que los slices
> posteriores quedan cubiertos sin reemplazos de growth y un IOC de ocho slices
> no queda descubierto por el límite de 4 stops/s; TP1/TP2 se reparten sobre la
> cantidad confirmada. Mientras la orden de entrada sigue trabajando, el stop
> sobredimensionado permanece; al terminar la entrada, un TP1 parcial lo reduce
> al remanente confirmado. Una sola clasificación de protección rige todos los
> sitios live intrabar que reintentan, aceptan, reemplazan o cancelan un stop o
> arman targets: un cierre a mercado/reduce-only despachado y no terminal es
> salida en vuelo por su cantidad; un STOP que se disparó o empezó a llenarse
> está ejecutando y NUNCA se cancela ni reemplaza (cubre su `leaves_qty` y
> cualquier cantidad abierta más allá recibe su propia cobertura); un stop
> aceptado sin disparar cubre su `leaves_qty`; un objetivo que descansa en el
> venue (`source=bracket_fill`) no cubre nada, llenado en parte o no. La regla
> de no tocar un stop ejecutando aplica solo a live intrabar; maker, bar_close
> e intrabar Replay conservan su comportamiento previo. Mientras la posición
> está descubierta se intenta un stop cada segundo aunque un cierre espere su
> turno, y los cierres se espacian como máximo 2 s; el espaciamiento creciente
> (1s,2s,4s... máx 30s) corre solo con un stop aceptado cubriendo la posición.
> Como máximo 3 cierres y 4 stops por segundo. Un stop rechazado por precio
> pasado (-2021, "would immediately trigger" o el texto del sandbox "was in the
> market") hace el cierre exigible de inmediato bajo ese espaciamiento; si best
> bid/ask vuelve al lado seguro, el stop se reintenta en ese evento sin esperar
> 1 s. Si un cierre live intrabar sigue rechazado tras el techo de 4 intentos,
> se reintenta con espaciamiento acotado (máx 30s), se restaura un stop
> protector si el venue lo acepta, se emite un solo CRITICAL por episodio y se
> ve `exit_wedged`/`exit_retry` en el snapshot. En live intrabar no
> hay modify de `STOP_MARKET` (el adapter 1.231 solo amenda LIMIT y usa
> `new_algo_order` para el stop), así que el reemplazo se ENVÍA PRIMERO y el stop
> viejo se cancela sólo cuando el nuevo fue aceptado; si el nuevo es rechazado
> el viejo sigue activo, dos reducciones reduce-only simultáneas no revierten la
> posición y el cierre no deja stops huérfanos. TP2 nunca excede la cantidad
> abierta menos lo que aún retiene TP1 tras un fill parcial, y un target que ya
> se está cancelando no recibe modificaciones. El estado de protección
> pertenece a un episodio identificado por su orden de entrada: una slice tardía
> de una entrada anterior que llega con otra posición abierta se corrige con su
> propia cantidad sin cerrar la posición nueva de más, no se envía una entrada
> nueva mientras el cierre correctivo está pendiente, y creencia de la
> estrategia, ledger y venue quedan de acuerdo. Un fallo en cualquier callback
> de protección (repetido o no) nunca termina la protección: el fallback lee la
> cantidad abierta real y las órdenes vivas en cache (no un flag
> `close_in_flight` obsoleto) y sigue actuando en eventos posteriores bajo el
> espaciamiento normal. Replay Nautilus
> fresco y live paper (y `--testnet` simulado) y en sesiones testnet supervisadas
> (`--testnet-exec`) con `nautilus_trade_fill` (native brackets automáticos y stream
> de cotizaciones real); se rechaza en `bar_close`, Cribado, compat y L2. En mainnet
> se acepta solo con `MAINNET_NATIVE_PROTECTION_ENABLED=true` (apagado por defecto;
> la misma protección que testnet y los mismos cinco gates). Detalle y métricas (`entry_order`,
> `max_slippage_bps`, `liquidity_assumption`, `entries_killed`,
> `entries_refused`, `entries_refused_by_reason`) en
> `manual/MANUAL_YAML.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`.

> **Disponibilidad hoy (T18/S17):** estos modos/órdenes corren en backtest
> (Replay Nautilus), en paper (fills Sandbox; `--testnet` simulado usa datos de
> testnet con los mismos fills simulados y API `mode=testnet` agrega solo
> `--testnet`) y en **sesiones testnet supervisadas** con `--testnet-exec`
> (envío real de órdenes a Binance testnet, con native brackets automáticos,
> data pump, mass status periódico y el cliente de ejecución propio del
> proyecto instalados en la misma sesión). El supervisor permite
> `--testnet-exec` para estos modos; la API HTTP sigue aceptando solo `paper` o
> `testnet` simulado y nunca arma `--testnet-exec`. El uso **desatendido** en
> testnet no se recomienda hasta verificar T17. `bar_close` sigue igual.
> **Mainnet** sigue rechazado/bloqueado. Las fallas de protección se ven:
> `owner.faults` acotado, conteo por sesión y última falla en snapshot/API
> (`protection_faults`, `protection_fault_count`, `protection_fault_last`), un
> CRITICAL por posición (se resetea con posición nueva), y
> `_service_corrective`/`_last_price_fallback` pasan por el mismo guard.
> **T9 — protección con eventos reales de Nautilus/Binance:** la frontera de
> callbacks normaliza una sola vez ids (`ClientOrderId`), lados (enum/NUMÉRICO
> 1/2), tipos y cantidades; la clasificación de stops/cierres se deriva del
> estado de las órdenes en cache y los reportes duplicados o tardíos son
> idempotentes. Los reintentos/cancelaciones usan tiempo de exchange con
> espaciamiento acotado y presupuesto por segundo (reintentos normales 5/s,
> primera intentona de una acción hasta 12, cancels 4/s; stops 4/s y cierres
> 3/s); un cancel rechazado con `-2011`/`-2013` se reconcilia como orden
> ausente en vez de repetirse. Un fill de entrada reportado tarde por
> reconciliación programa desde el último evento vivo (no desde su `ts_event`
> viejo), evitando un segundo stop completo; una posición plana barre todas las
> órdenes reduce-only restantes. Mientras un stop está ejecutando no se
> modifica/redimensiona ningún target (solo se cancelan patas sobrantes), y un
> resize rechazado conserva el stop viejo hasta que el reintento cubra el
> remanente.
> **T11 — detección primero, reportes perdidos sin reconectar (S6/S12/S19/S20):**
> en sesiones live intrabar de testnet/mainnet se mantiene `reconciliation=True`
> con `position_check_interval_secs=None` y `open_check_interval_secs=None`.
> `PeriodicMassStatusReconciler` (`backend_nautilus/live/mass_status.py`) corre
> sobre tiempo de exchange cada 30 s plano y cada 5 s en la sesión de producción con posición u orden (10 s por defecto en los tests de contrato)
> viva; cada lectura consulta solo posición, órdenes algo abiertas y normales
> abiertas (peso 11) y no escribe nada. Una lectura cuenta solo si las tres
> consultas salieron bien y no hubo un cambio material de orden o posición
> durante su vuelo; un pedido rechazado por el venue no cambia nada, así que no
> descarta la lectura ni extiende el settle. Si se descarta se reintenta a 1 s.
> Cota de liveness: con consultas de hasta T segundos, una lectura programada
> termina y cuenta dentro de la cadencia expuesta más T (5 s + T en producción; REST 1-3 s,
> T <= 3 s ⇒ 13 s) aun con todos los reintentos de la estrategia rechazados.
> Presupuesto: una lectura pesa 11; un reconnect pide detección inmediata y
> permite como máximo una confirmación rápida; toda otra lectura espera ≥1 s
> desde el inicio de la anterior, también con varios reconnects seguidos:
> peor caso 120/min = 1320 de peso/min (660/min sin reconnects). No se hace
> lectura de inicio de sesión: la primera lectura contada sana es el primer
> ancla. Un intento de reparación confirmado se espacia 12 s (máximo 5/min).
> Como máximo pueden faltar 8 órdenes de sesión a la vez (1 entrada + hasta 3
> stops: activo, reemplazo S12, correctivo S18 + 2 targets + hasta 2 cierres)
> y se resuelven como máximo 8 por intento; cada orden ausente usa como máximo
> una consulta de estado/algo (contada como 5) + una de userTrades (5) = 10,
> así que reparar órdenes ausentes son como máximo 8 * 10 = 80 por intento =
> 400/min; reparar posición usa como máximo 3 * 5 = 15 por intento. Lecturas +
> reparaciones suman como máximo 1320 + 400 = 1720 de peso/min, dejando 680/min
> (28 %) del presupuesto de 2.400/min de Binance para el resto de REST del
> proceso.
> Ancla móvil y prueba con trades: el ancla es la última lectura contada en la
> que la posición neta del venue == la del cache, sin orden en vuelo y sin
> orden de sesión ausente; guarda tiempo de exchange, neto, cantidad llenada de
> cada orden de sesión y los trade ids ya contabilizados en ese momento. Cada
> lectura contada sana renueva el ancla. Una diferencia de posición confirmada
> consulta userTrades desde el ancla menos 1 s de solapamiento hasta ahora, en
> ventanas de como máximo 7 días (límite Binance), páginas de 500 con from_id y
> como máximo 3 consultas userTrades por intento (protección de página: hasta
> 1.500 trades en la ventana; tres ventanas vacías de 7 días cubren hasta ~21
> días sin ancla). Los trades ya contabilizados en el ancla se descartan por
> trade id, lo que cubre el borde del mismo milisegundo y un trade visible en
> la consulta de trades pero todavía no en la respuesta de posición o al revés;
> por orden, la cantidad restante del venue se compara con lo que el cache
> contabilizó desde el ancla (llenado actual menos llenado en el ancla), así se
> encuentra una orden con un fill antes del ancla y un fill perdido después.
> Antes del primer ancla, o con respuesta parcial/fallida/truncada o fuera de
> presupuesto, no se prueba diferencia de posición. Solo una diferencia (orden
> viva ausente en el venue o posición neta distinta) vista por dos lecturas
> contadas seguidas y no explicada por una orden en vuelo se repara, y solo
> eso: cada orden ausente se resuelve con su reporte de orden único y sus
> trades (cada trade una vez, sin fills inferidos, exceso rechazado) por la
> reconciliación pública por reporte; una diferencia de posición se repara
> solo si los trades no contabilizados desde el ancla suman esa diferencia y
> no hubo actividad material durante la reparación. Si queda diferencia de
> posición tras reparar órdenes decide una lectura nueva; si no, se aplica en la
> dirección del venue sobre el position id existente, sin inventar un segundo
> id. La confirmación compara la diferencia subyacente venue-cache, así las
> órdenes de reintento en vuelo ya no alternan la firma. Un lock serializa las
> reparaciones con el mass status de fallback del adapter; el pase no bloquea
> el event loop. Un WARNING por reparación; el snapshot añade `reads`,
> `discarded_reads`, `discarded_by_reason`, `differences`,
> `confirmed_differences`, `repairs`, `last_difference`, `next_due_ts`,
> `read_weight`, `retry_interval_s`, `user_trades_query_weight`,
> `user_trades_page_limit`, `max_user_trades_pages`, `anchor_ts`, `anchor_net`,
> `repair_interval_s` y `max_missing_orders_per_repair`. Inicio con posición
> existente: paper Sandbox arranca plano; en testnet/mainnet la reconciliación
> de arranque de Nautilus corre antes de on_start y si la posición/orden del
> venue ya quedó contabilizada en el cache, `_check_native_bracket_start_state`
> bloquea entradas para toda la sesión (salidas permitidas, se pide aplanar/
> cancelar/reiniciar); su primera lectura contada igualada la ancla una vez sin
> contarla doble. Una posición inicial no contabilizada en el cache no produce
> lectura igualada, así que no hay ancla y la detección no prueba diferencia de
> posición (fail-closed; nunca inventa posición). En el cliente Binance un ALGO
> FINISHED se retiene hasta 1 s y se libera en el event loop, contabilizando el
> fill una vez (también si el stop supera lo ejecutado), y lo registra si no
> llegan trades; sus reportes de orden único llevan el position id one-way
> (`{instrument}-BOTH`) cuando Nautilus lo omite (Z2); tras `-2011` no se hace
> `query_order`; los stops pendientes cuentan como cobertura antes de reintentar.
> En un reconnect del user stream se pide detección inmediata y las órdenes
> activas antes del pedido quedan settleadas para esa detección y su
> confirmación (Z1): una entrada sin reportes recupera su stop ~20 ms tras el
> reconnect (probe final 2,0 s totales, gap previo al reconnect, contra 11 s
> antes). Los cierres de verdad sin cobertura se espacian 2 s (Z4). Una fila de
> slice tardía que también es el trade activo pertenece al servicio correctivo
> de cierre/stop; la vía de stop activo nunca apila otro stop (semilla 1801248).
> T15: cada trade faltante de una orden de la sesión se contabiliza por su
> trade id en su propia orden (el fill sintético `ALGO-*` no se duplica) y solo
> los trades de órdenes desconocidas usan la prueba neta; se conservan anclas
> de 120 s para que una respuesta de posición vieja que coincide con un cache
> incorrecto no pierda la prueba. Cota: una diferencia visible se repara (o
> pasa a CRITICAL y retiene entradas) dentro de 30 s más el round trip REST;
> una respuesta vieja puede ocultarla hasta 120 s (150 s + REST). Tras 3
> intentos sin prueba (~36 s) hay CRITICAL, el snapshot marca
> `unproved_difference`/`entries_held`/`entries_hold_reason` y las entradas
> nuevas se rechazan con `mass_status_unproved` (stops y cierres no se
> retienen). El primer read se pide al instalar; un read programado estando
> plano no demora a uno expuesto; un rechazo de cancelación ambiguo para una
> orden de < 5 s se reintenta y se cancela al aceptarse.
> Soak REST lento (20 sesiones, REST 1-3 s, stops perdidos, reintentos
> rechazados): 20/20 recuperadas, peor primera lectura contada 9,4 s (cota 13
> s); peor posición fantasma sin cobertura viva de stop/cierre del venue 10,25
> s con REST 1,297 s contra 7,4 s con REST rápido (diferencia 2,85 s, ~dos
> idas y vueltas; antes 50,6 s). Paper (Sandbox) y `bar_close` mantienen la
> configuración estándar y no instalan reconciliador.
> **T12 — verdad desde el cache y red de seguridad periódica (S6/S12/S20):**
> el dueño de protección (`IntrabarProtection`) decide la posición abierta por
> la posición neta del cache junto con las órdenes de entrada abiertas o de
> resultado desconocido, nunca por un flag aislado que un evento pudo limpiar.
> Cualquier cantidad de la sesión que el cache muestre sin cobertura viva de
> stop/cierre se protege o se cierra reduce-only en el siguiente evento
> (rebanada tardía, segunda entrada, entrada rechazada que luego llena, reporte
> duplicado). Además, en cada tick live intrabar los ticks de trade/quote
> ejecutan una red de seguridad periódica con datos de cache únicamente
> (tiempo de exchange): compara posición neta, cobertura viva y creencia;
> si difieren de forma sostenida más de ~1 s inicia la protección normal, deja
> un solo CRITICAL por episodio y su contador queda en el snapshot
> (`safety_net_count`, `safety_net_last`); calla en sesiones sanas y no actúa
> mientras una orden de la sesión explica la diferencia. El rollback de una
> entrada vencida/rechazada no borra la creencia ni los stops si el cache o una
> fila abierta todavía muestran exposición.
>
> **Tope de pedidos en testnet/mainnet (T9):** el risk engine de Nautilus
> deniega órdenes nuevas por encima de 5 por segundo: ese es el tope duro de
> órdenes nuevas (50 cada 10 s, 300 por minuto). Cancels hasta 4/s y todos los
> pedidos de protección juntos hasta 12 en cualquier segundo móvil (el
> fallback tras un fault espacia su stop y su cierre 1 s y ambos cuentan en el
> presupuesto de pedidos y de órdenes nuevas; son esenciales, así que los
> pedidos no esenciales nunca ocupan sus lugares). Aun 12/s sostenidos (120
> cada 10 s, 720 por minuto) quedan bajo los límites de Binance de 300 órdenes
> cada 10 s y 1.200 por minuto. **Protección primero:** los targets y las
> entradas pueden gastar como máximo 2 de los 5 lugares de órdenes nuevas de
> cada segundo móvil (entrada más un target); los otros 3 quedan para un stop
> protector, un reemplazo/resize de stop, un stop correctivo y un cierre. El
> segundo target que exceda ese presupuesto se difiere al siguiente lugar
> (como máximo 1 s); una entrada nueva se difiere igual y se reintenta en el
> siguiente evento (nunca se cuenta como rechazada). Por eso un stop o cierre
> protector nunca es la orden que el risk engine deniega por targets o por una
> entrada. El techo es 5 órdenes nuevas más hasta 4 cancels y los modifies de
> targets en reposo, nunca más de 12 pedidos en cualquier segundo móvil (pico
> observado en el barrido de 300 semillas: 9 = entrada, stop, un target, dos
> modifies de target, dos cancels y un cierre/reemplazo de stop; el máximo de
> órdenes nuevas en un segundo fue 5). En el techo son 50 órdenes nuevas cada
> 10 s y 300 por minuto, 6x por debajo de las 300 órdenes/10 s de Binance, y
> como máximo 120 pedidos/10 s y 720/minuto aunque todos los segundos estén
> saturados (2,5x por debajo de 300 órdenes/10 s y 1,7x por debajo de 1.200 por
> minuto).
> **Slice tardía tras posición cerrada (S18):** es cantidad abierta como
> cualquier otra: el cierre a mercado reduce-only se envía de inmediato y, si
> ese cierre es rechazado o no es aceptado dentro de su espaciamiento de 1 s,
> un STOP reduce-only propio (`RTB-LEG:corrective_stop`) cubre la cantidad
> correctiva a la distancia de stop de su propia episodio (precio de entrada
> de la slice movido por la distancia de stop del episodio) mientras el cierre
> se reintenta (1 s y luego cada 2 s). Si el precio ya está más allá de ese
> stop, solo se reintenta el cierre (no se manda un stop que el venue
> rechazaría). El stop correctivo nunca toca, reemplaza ni cancela el stop de
> otra posición abierta: se dimensiona a
> `min(remanente correctivo, posición en el venue - hojas del stop activo
> vivo)` para que la suma de stops reduce-only nunca exceda la posición del
> venue, y un stop correctivo en ejecución nunca se cancela. Se cancela apenas
> la cantidad correctiva queda cerrada por la orden que sea (cierre o stop),
> sin huérfanos; el barrido de posición plana omite stops y cierres
> correctivos mientras una slice correctiva siga abierta. Si la fila de la
> slice tardía se cierra por cualquier stop (su stop correctivo o un stop/
> cierre que cierra el remanente del venue cuando el episodio activo ya no
> está), la fila se cierra con su propia cantidad, fees de entrada y salida y
> PnL realizado (`exit_reason=stop_loss`), nunca queda OPEN ni se crea una
> fila fantasma `nautilus_position_closed`; las entradas se aceptan de nuevo
> de inmediato (T10/W3).



---

## Arquitectura del Motor de Señales

### Componentes y sus archivos

| Componente | Archivo | Responsabilidad |
|------------|---------|-----------------|
| `SignalEngine` | `backend/signals/engine.py` | Orquestador principal. Ciclo evaluate() cada 5s. |
| `ContextEvaluator` | `backend/signals/context_evaluator.py` | Produce ContextState (Market Mode). Caché hasta cierre 4H. |
| `MarketModeClassifier` | `backend/signals/market_mode.py` | Clasifica TRENDING_BULLISH / TRENDING_BEARISH / RANGE / TRANSITION. |
| `TriggerEvaluator` | `backend/signals/trigger_evaluator.py` | Evalúa required_conditions (AND) + optional_conditions (N de M). |
| `ExitManager` | `backend/signals/exit_manager.py` | 7 mecanismos de salida en prioridad estricta. |
| `FreshnessTracker` | `backend/signals/freshness.py` | Monitorea edad de los datos por source. Modo HOLD si críticos stale. |
| `SignalLogger` | `backend/signals/signal_logger.py` | Persiste señales en `logs/signals/`. |
| `strategy_loader` | `backend/signals/strategy_loader.py` | Parsea YAML → objetos Strategy, StopLossConfig, ExitConfig, etc. |
| `strategy_validator` | `backend/signals/strategy_validator.py` | Valida que los indicadores del YAML existen en el registry. |
| Modelos | `backend/signals/models.py` | Dataclasses: Signal, Strategy, EvaluationResult, ExitConfig, etc. |

### Flujo de evaluate()

```
evaluate() cada 5s
    │
    ├── [1] ¿Contexto válido? → Si no: _update_context() → ContextState
    │
    ├── [2] ¿Posición abierta?
    │       ├── ExitManager.check_exit() → 7 mecanismos en prioridad
    │       │   ├── SL hit → cerrar 100%
    │       │   ├── TP1 hit → cerrar tp1_close_pct% (partial), mantener posición
    │       │   ├── TP2 hit → cerrar restante (solo si tp1_hit==True)
    │       │   ├── Trailing → actualizar SL, verificar hit
    │       │   ├── Contexto invalidado → cerrar 100%
    │       │   ├── Max hold time → cerrar 100%
    │       │   └── Tape exhaustion → cerrar 100% (solo en profit)
    │       └── Si ExitManager no cerró → _check_exit_conditions() YAML
    │
    └── [3] Sin posición → evaluar triggers por estrategia
            Para cada Strategy:
              - cooldown check
              - daily limit check
              - TriggerEvaluator.evaluate_strategy()
              - Si LONG/SHORT → OpenPosition.from_signal() + callbacks

Cierre vela 4H → on_period_close("4h") → fuerza _update_context()
```

---

## Signal Freshness (FreshnessTracker)

**Archivo:** `backend/signals/freshness.py`

### Thresholds de frescura

| Source | Tipo | max_age | Impacto si stale |
|--------|------|---------|-----------------|
| `aggTrade` | **crítico** | 10s | HOLD total — no abrir posiciones |
| `depth` | **crítico** | 15s | HOLD total — no abrir posiciones (`DEPTH_FRESHNESS_MAX_AGE = 15.0`, tolera cortes/reconnects breves) |
| `markPrice` | no crítico | 10s | Condiciones afectadas se omiten |
| `open_interest` | no crítico | 180s | Condiciones afectadas se omiten |
| `top_traders` | no crítico | 900s | Condiciones afectadas se omiten |
| `ob_depth` | no crítico | 90s | Condiciones afectadas se omiten (OB Depth, libro live por WS; sin touch mientras el libro es inválido) |
| `bar_close_5m` | no crítico | 330s | Condiciones afectadas se omiten |
| `bar_close_15m` | no crítico | 930s | Condiciones afectadas se omiten |
| `bar_close_1h` | no crítico | 3630s | Condiciones afectadas se omiten |
| `bar_close_4h` | no crítico | 14700s | Condiciones afectadas se omiten |

### Comportamiento detallado con datos stale

- **Critical stale (aggTrade o depth):** TriggerEvaluator retorna HOLD antes de evaluar condiciones. ExitManager: solo `context_invalidation` ejecuta; SL/TP siguen activos con precio congelado; trailing y tape exhaustion deshabilitados.
- **Non-critical stale:** la condición afectada se omite de `active_conds`. Si quedan menos opcionales cumplidas que `min_required` → HOLD natural.
- **Backtest:** todos los checks son no-ops. `freshness_tracker=None` en TriggerEvaluator y ExitManager. Guard `_backtest_mode=True` en engine.py.

### Wiring en main.py

```python
touch_source("aggTrade")          # en _on_trade()
touch_source("depth")             # en _on_depth()
touch_source("markPrice")         # en _on_mark_price()
touch_source("bar_close_{tf}")    # en _on_period_close()
touch_source("open_interest")     # en _oi_update_callback()
```

### Endpoints de health

- `GET /api/freshness/health` — reporte OK/stale por source
- `GET /api/signals/health` — formato frontend: `{timestamp_ms, all_healthy, critical_stale, sources}`

### WebSocket: data_health_alert

Emitido via `check_transitions()` en cada `evaluate()` **solo cuando cambia** el estado de un source (fresh→stale o stale→fresh). No hay spam en cada tick.

---

## Sistema de Salidas (ExitManager)

**Archivo:** `backend/signals/exit_manager.py`

### Detalles de implementación

- `OpenPosition` reemplaza los primitivos `position_open` / `position_strategy` de engine.py. Contiene: `entry_price`, `current_sl`, `tp1_hit`, `remaining_pct`, `trailing_activated`, `highest_price`, `lowest_price`.
- `ExitSignal` es interno — describe la decisión de salida. Diferente de `Signal` (que describe apertura).
- Trailing structure: lee `footprint_vpoc_5m`, `footprint_vpoc_15m`, `vwap_session` del registry. Fallback a `trailing_percentage` si no hay candidatos válidos. **Invariante: `current_sl` NUNCA retrocede** (assertion en código).
- Trailing swing: campo `trailing_use_swing: true` en ExitConfig pero **no implementado** — `bar_stats_5m_history` no existe en el registry. Solo VPOC/VWAP (Opción A) disponibles.
- `exit_conditions` del YAML se evalúan en `engine._check_exit_conditions()` como complemento al ExitManager. La primera que dispara cierra todo.

### Cadena de prioridad con freshness

```
aggTrade stale?
  → Solo context_invalidation disponible (los demás necesitan precio fresco)

depth stale?
  → SL, TP1, TP2, context_invalidation, max_hold_time: activos
  → Trailing y tape exhaustion: deshabilitados (dependen de datos de profundidad)
```

---

### Órdenes de resultado desconocido (live, S24–S26)

- Entrada: nunca se reenvía; su ausencia es final solo después de la ventana de `recvWindow`.
- Relojes: la edad de una orden, la ventana de envío y las pausas de reintento se leen de un solo reloj, el monotónico del sistema (`age_ms`): un salto del reloj de pared o del exchange no las mueve. Las cadencias de lectura usan el reloj de exchange de la sesión, que ya no avanza con pasos inventados (dos lecturas en el mismo milisegundo suman 0). Un sustituto de una orden dudosa espera siempre el plazo completo (1,5 s) del anterior.
- Stop/cierre `reduce-only`: sin prueba de vida deja de contar como cobertura (`IntrabarProtection.note_doubtful`; en `bar_close`, `_note_doubtful_order`).
- Apagado: el stop de una entrada tardía cubre solo lo que las órdenes propias prueban haber llenado (`_own_position_qty`); una respuesta plana con dudas pendientes necesita una segunda lectura para quitar un stop (`_flat_answer_may_strip`); el apagado no termina limpio con órdenes propias sin probar (`_shutdown_own_orders_left`).
- Cancelar un stop: un cierre en vuelo no es cobertura (puede no llegar nunca) y el cancel retenido por eso sale en cuanto la posición se sabe plana, sin esperar el turno de reintento; en la lectura REST solo cuenta un `STOP_MARKET` aceptado (`NEW`), del lado que cierra y `reduceOnly` o `closePosition`. Con una identidad sin resolver y exposición propia conocida, el apagado no se da por completo.

## ContextEvaluator y MarketModeClassifier

**Archivos:** `backend/signals/context_evaluator.py`, `backend/signals/market_mode.py`

### Protocolo de caché

```python
# Boundaries Binance 4H (UTC): 00:00, 04:00, 08:00, 12:00, 16:00, 20:00
current_4h_boundary_ms = (int(now_s) // 14400) * 14400 * 1000

if cached_state is None or current_4h_boundary_ms > cached_4h_boundary_ms:
    # Recalcular — nuevo período 4H
else:
    # Retornar caché — mismo período 4H (O(1))
```

**Beneficio en backtest:** evita recalcular Market Mode en cada tick. En un backtest de 3 meses con `indicator_update_interval=5s`, esto elimina millones de clasificaciones innecesarias.

### Inputs del MarketModeClassifier

```python
bar_stats_4h_history   # detectar HH/HL y LH/LL (últimas 6 barras, usa las 3 más recientes)
vwap_session           # VWAP de sesión
vah_4h / val_4h        # extremos del Volume Profile 4H
ohlcv_4h_close         # precio actual
oi_squeeze_4h          # squeeze de Open Interest
cvd_divergence_4h      # divergencia CVD vs Precio
```

### Prioridad de clasificación

```
TRANSITION      → oi_squeeze_4h == True  OR  cvd_divergence_4h in ("BULLISH", "BEARISH")
TRENDING_BULLISH → HH+HL en 3 barras 4H  AND  ≥2 cierres sobre VWAP
TRENDING_BEARISH → LH+LL en 3 barras 4H  AND  ≥2 cierres bajo VWAP
RANGE            → precio dentro de VAH/VAL
fallback         → mantiene el modo anterior
```

---

## Backtesting

**Archivos:** `backend/backtest/`

- Instancias FRESCAS de indicadores y motor en cada run (no reutiliza las del live).
- `initialize_for_backtest()` disponible en General, OrderFlow y DepthModule — NO hace requests REST.
- CLI independiente: funciona sin levantar el servidor web.

### Modos

| Modo | Datos | Módulo 3.2 | `indicator_update_interval` |
|------|-------|-----------|---------------------------|
| `fast` | Klines 1m (~0,5 MB/día) | No | 300s |
| `precise` | aggTrades vectorizado (~300 MB/día) | No | 5s |
| `full` | aggTrades + depth snapshots 1s | Sí | 5s |

> **Nota:** en `fast` el replay fuerza `indicator_update_interval = 300` (`replay.py`: el TF mínimo del sistema es 5m, evaluar cada 60s solo repetiría trabajo sin cambiar señales). El default de config (60s) queda sobreescrito por el replay.

- Datos descargados via Binance Data Vision (bulk, sin rate limits).
- Modo `full` requiere datos del DepthHFRecorder en `data/btcusdt/depth_snapshots/`. Si no hay datos → error claro con rango disponible.

### Comportamiento de módulo ausente (Depth en fast/precise)

Si una condición del YAML referencia el módulo `depth` y ese módulo no existe en el registry:
- **En backtest:** condición = `True` (neutral — no bloquea la señal)
- **En live:** condición = `False` (seguro — no opera sin datos)

### Logs en backtest

- Señales HOLD → `DEBUG` (silenciosas, para reducir I/O)
- Señales LONG/SHORT → `INFO` (visibles para debugging)

---

## Comparación indicador vs indicador (motor canónico Nautilus)

> Nota: el resto de este documento describe el carril Legacy en retiro. La
> comparación entre indicadores está implementada en el motor canónico
> (`backend_nautilus/signals/models.py`, `strategy_loader.py`,
> `strategy_validator.py`, `trigger_evaluator.py`) y corre igual en Replay
> Nautilus, replay de snapshots Cribado y live.

Una condición de entrada (`required_conditions` / `optional_conditions`) puede
comparar dos indicadores en lugar de un indicador contra una constante usando
campos opcionales (ausentes por defecto ⇒ comportamiento existente byte-idéntico):

```yaml
- module: "general"
  indicator: "ohlcv_close"
  operator: ">"
  value_indicator: "donchian_1D_upper"  # reemplaza a `value` (mutuamente excluyentes)
  # value_timeframe: "1D"               # opcional: resuelve base_{tf} como indicator+timeframe
  value_lag_evaluations: 1              # opcional: entero >= 1; valor capturado N evaluaciones 5m atrás
  only_at_close: "1D"                   # opcional: "1D" o "4h"; solo en cierre UTC exacto de ese TF
  description: "cierre diario > canal Donchian 1D previo"
```

### Semántica

- `value_indicator` (+ `value_timeframe` opcional) resuelve el operando derecho
  exactamente como `indicator` + `timeframe` (incluye dot-notation para subfields).
  Para keys con el TF embebido (`donchian_{tf}_upper` = `donchian_1D_upper`), usar el
  nombre completo en `value_indicator` sin `value_timeframe`.
- `value_lag_evaluations` (int >= 1) usa el valor del operando derecho capturado en la
  N-ésima evaluación 5m previa de la estrategia. La captura ocurre exactamente una vez
  por llamada a `evaluate_strategy`, después de evaluar y también ante early returns
  (veto macro/freshness); es causal y no depende del orden de despacho del actor 1D.
- `only_at_close` (`"1D"` o `"4h"`) hace que la condición sea verdadera solo en la
  evaluación 5m cuyo cierre de barra coincide exactamente con un cierre UTC de ese TF
  (00:00 para 1D); fuera de ese cierre devuelve `False`.
- Historial de lag: estado en la instancia del evaluador/estrategia, keyed por
  condición, actualizado una vez por evaluación 5m después de evaluar, usando solo
  sim-time (`bar.ts_event`/`now_ms`), acotado (`deque(maxlen = lag)`).
- `evaluation.mode: interval` / `on_change` (entrada intrabar, Replay Nautilus): una
  condición de entrada con `value_lag_evaluations` o `only_at_close` se rechaza
  fail-closed con error claro (estrategia, modo y campo) al cargar/validar y en runtime
  antes de evaluar: evaluar dentro de la vela no puede preservar la secuencia de
  evaluaciones 5m ni usar una vela terminada en el cierre UTC exacto del timeframe.
  `value_indicator` + `value_timeframe` sin esos campos sí se evalúa dentro de la vela;
  el modo default/`bar_close` conserva la semántica documentada de ambos campos.
- Con `evaluation.mode: on_change`, el conjunto observado incluye ambos operandos de cada
  condición de entrada (izquierdo `indicator`+`timeframe` y derecho
  `value_indicator`+`value_timeframe`, resueltos exactamente como en la evaluación), y
  las suscripciones y retenciones por gap de depth incluyen las claves depth del
  operando derecho.
- **Actor de precio siempre planificado (S11):** la entrada compartida de planeamiento
  (`backend_nautilus/signals/planning.py`, usada por Replay CLI single/batch, live,
  preflight de API, Campaign, evaluador Cribado y Generator) incluye `OHLCVActor` en
  todo plan, en todos los modos y también con `macro_entry_gate_enabled: false` y
  condiciones solo depth/orderflow. Se ordena antes de la estrategia sin alterar los
  conteos de cobertura (`total_required`/`mapped`/`unsupported`) ni los planes que ya
  lo tenían.
- **Evaluaciones de entrada bloqueadas en su totalidad (S11):** se cuentan, por guard
  y cadencia (`bar_close`, `interval`, `on_change`), las evaluaciones bloqueadas y las
  permitidas. Si hubo intentos y ninguna evaluación fue permitida, se emite un único
  WARNING al detener la estrategia nombrando el guard dominante y `metrics.json`
  registra `entry_evaluations_attempted`, `entry_evaluations_allowed`,
  `entry_evaluations_blocked_by_guard` y `entry_evaluation_dominant_guard` solo en
  ese caso anormal (los runs normales quedan byte-idénticos). En vivo se emite una vez
  por sesión tras 60 s de tiempo de exchange (o al detener si termina antes), sin
  repetirse.

### Fail-closed y validación

- `value` y `value_indicator` son mutuamente excluyentes; una condición de entrada
  declara exactamente uno. `value_timeframe` y `value_lag_evaluations` requieren
  `value_indicator`. Los campos nuevos se rechazan si son `null` explícito (ausentes =
  default); los campos nuevos en `exit_conditions` se rechazan explícitamente.
- El loader lee los campos nuevos (sin descarte silencioso) y el validador rechaza
  tipos/combos inválidos (p. ej. lag no entero o < 1, `only_at_close` fuera de
  `{"1D","4h"}`, `value_indicator` vacío). Para condiciones con `value_indicator` el
  diagnóstico de campos faltantes omite `value` de la lista de requeridos; las
  condiciones constantes mantienen la lista histórica con `value`.
- Operando faltante/`None`, operador de orden con operando no numérico, historia
  insuficiente (arranque frío, reinicio o hueco) o captura no contigua (timestamp
  capturado distinto de `now_ms - 5m×N`) ⇒ condición `False`.

### Ejemplo objetivo (breakout diario)

```yaml
required_conditions:
  - module: "general"
    indicator: "ohlcv_close"
    operator: ">"
    value_indicator: "donchian_1D_upper"
    value_lag_evaluations: 1
    only_at_close: "1D"
    description: "cierre diario 00:00 > donchian 1D capturado a las 23:55"
stop_loss:
  type: "none"
exit_config:
  max_hold_seconds: 43200
```

En la evaluación de las 00:00 UTC, `ohlcv_close` es el cierre de la barra 5m
recién cerrada (cierre diario completado) y el canal `donchian_1D_upper` con lag 1
es el capturado en la evaluación previa de las 23:55 (20 días completados previos),
independiente de si el actor 1D publicó antes o después del dispatch 5m.

### Cribado y paridad

- El replay de snapshots 5m del Cribado llama al mismo `YAMLSignalStrategy._evaluate`
  y `TriggerEvaluator` que backtest/live; el historial de lag avanza en orden con los
  snapshots. Si el snapshot actual no provee el operando necesario (clave referenciada
  ausente y no escrita/derivada por el feed para el estado PRE-overlay; el fallback de
  precio `ohlcv_close` derivado se preserva) se limpia a `None` para esa evaluación y la
  condición es `False` (fail-closed; solo claves de condiciones con `value_indicator`).
  Las claves que llegan solo vía `values_post_htf` quedan ausentes para la evaluación
  pre-overlay y se aplican recién en el overlay existente (context refresh).
- El Cribado solo responde "¿genera señales?": nunca rankear ni aprobar por su PnL/WR.
  Ver `manual/MANUAL_YAML.md` §5 "Comparación indicador vs indicador" para el detalle
  de escritura del YAML y `backend_nautilus/tests/test_yaml_indicator_compare.py` para
  la matriz de tests y paridad backtest/live/Cribado.

### Planificador de actores y visibilidad de ausencia

- El planificador de dependencias (`actor_planner.collect_indicator_refs`) es superficie
  hasheada del cache Cribado y solo lee `indicator`/`timeframe` del lado izquierdo. Los
  callers de producción no hasheados (`scripts/run_backtest_nautilus.py`,
  `scripts/run_live_nautilus.py`, `nautilus_cache_evaluator.py`, `campaign/preflight.py`,
  `generator_routes.py`) pasan por el adaptador de solo-planificación
  `backend_nautilus/signals/planning.py::plan_with_indicator_operands`: por cada condición
  con `value_indicator` (required u optional) la vista de planificación agrega una
  referencia sintética con el mismo `module`, `value_indicator` y `value_timeframe`.
  Las estrategias ejecutadas/evaluadas nunca se mutan y las que no usan
  `value_indicator` llegan al planificador sin cambios (mismo plan). Así un operando
  derecho desconocido aparece como `unsupported` igual que uno izquierdo, y una clave
  depth dispara los mismos guards de Cribado y de rechazo live.
- **Límite bound-L2:** el carril authority-bound `nautilus_l2_fill` planifica dentro de
  `engine_runner.py` (superficie hasheada, sin adaptador). El seam no hasheado
  (`scripts/run_backtest_nautilus.py::_run_l2_cli` / `run_l2_manifest_backtest`) rechaza
  fail-loud una estrategia con `value_indicator` antes de llegar al planificador. Una
  invocación programática directa a `run_validated_l2_replay` o
  `scripts/verify_l2_replay.py` no pasa por ese seam y no debe usarse con
  `value_indicator`.
- Si un operando `value_indicator` se buscó en evaluaciones del run y nunca estuvo
  disponible (siempre `None`/ausente), al `on_stop` de la estrategia se emite **un solo
  WARNING** nombrando estrategia, condición y key del registry (resuelta con
  `value_timeframe`). Es solo diagnóstico: no cambia decisiones, no usa wall-clock y no
  loguea por barra. Corre después del trabajo crítico de shutdown (cancelación de
  entradas resting/posiciones) y nunca puede lanzar hacia `on_stop`: si el diagnóstico
  falla, se loguea el fallo; la ausencia del método de diagnóstico no es un error.
  El tracking por evaluación en `TriggerEvaluator` está aislado para no afectar
  decisiones. Aplica a Replay/live y al finalize del Cribado, que también invoca
  `on_stop`.
- El gate de cobertura de feeds live (`_check_live_feed_coverage`) considera ambos
  operandos de cada condición (`indicator`+`timeframe` y `value_indicator`+
  `value_timeframe`): una condición es insatisfacible si cualquiera de los dos no tiene
  feed live, y cada condición cuenta una sola vez para la satisfacibilidad del bloque
  opcional.

---

## Indicadores

- Todos heredan de `BaseIndicatorModule` (`backend/indicators/base.py`) — interfaz estándar.
- Se registran en `IndicatorRegistry` — acceso uniforme via `registry.get(module, indicator_name)`.
- `process_trade()` en sub-calculadores es O(1) — cálculos pesados solo al cierre de período.
- El state del frontend es anidado: `indicators: { general: {}, orderflow: {}, depth: {} }`.
- Alertas P1 (absorción, squeeze, cascada, sweep) llegan como mensajes WS separados.

### Patrón: gate de toxicidad de flujo (VPIN, A-08)

Un gate de toxicidad (bloquear entradas cuando el flujo informado está HIGH/EXTREME) se
expresa como una `required_condition` plana — no requiere código nuevo en `TriggerEvaluator`.
Un valor `None` (warmup, `vpin_percentile`/`vpin_toxicity_active` aún sin sembrar) siempre
evalúa a `False` en un required condition → **fail-closed** durante el warmup, sin campo
`on_missing`. Ver `backend/signals/strategies/vpin_toxicity_gate_scalp_long.yaml`:

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "vpin_toxicity_active"
    operator: "=="
    value: false
    description: "VPIN toxicity gate — bloquea si flujo informado HIGH/EXTREME (o warmup)"
```

---

## Conexión a Binance

- Usar `websockets` directamente, **NO** python-binance (control total sobre reconexión).
- Combined stream URL para 4 streams simultáneos.
- Reconexión automática con backoff exponencial (5s → 60s máx).
- REST con `httpx.AsyncClient`, retry en 429/5xx, respeta rate limits.

---

## Endpoints REST — Motor de Señales y Backtest

### Señales

| Método | Ruta | Descripción |
|--------|------|-------------|
| GET | `/api/freshness/health` | OK/stale report por source |
| GET | `/api/signals/health` | `{timestamp_ms, all_healthy, critical_stale, sources}` |

### Backtest

| Método | Ruta | Descripción |
|--------|------|-------------|
| POST | `/api/backtest/run` | Ejecuta backtest (mode: fast\|precise\|full) |
| GET | `/api/backtest/runs` | Historial de runs |
| GET | `/api/backtest/runs/{id}` | Detalle de un run |
| GET | `/api/backtest/runs/{id}/trades` | Trades de un run |
| GET | `/api/backtest/data-availability` | Verifica datos disponibles para rango+modo |

---

## Bugs de Backtest — ✅ CORREGIDOS (2026-03-20)

Los 4 bugs de timestamp han sido corregidos. Todos los indicadores ahora aceptan `now_ts_s` / `now_ts_ms` como parámetro opcional; si `None`, usan `time.time()` (modo live sin cambio).

| Archivo | Bug | Fix aplicado |
|---------|-----|-------------|
| `aggressive.py` | `_get_rolling()` y `detect_burst()` usaban `time.time()` | `_get_rolling(seconds, now_ts_s=None)`, `detect_burst(now_ts_s=None)`, `get_all_indicators(now_ts_s=None)` |
| `sweep.py` | `get_all_indicators()` usaba `time.time() * 1000` para `sweep_detected` | `get_all_indicators(now_ts_ms=None)` |
| `vwap.py` | `update_trade()` usaba `datetime.now()` para reset de sesión diario | Usa `datetime.fromtimestamp(trade["timestamp"] / 1000)` cuando disponible |
| `price_levels.py` | `_current_period_start()` y `update()` usaban `datetime.now()` | `_current_period_start(period, now)` ahora recibe `now` como parámetro |

**Patrón aplicado:** los métodos con fallback a `time.time()` funcionan en live sin cambio. En backtest, `module.py` pasa `self._last_trade_ts_s` (timestamp del exchange) hacia los sub-calculadores.


## Paper live L2 snapshots (T5/S7)

In live paper `on_change` strategies watching Module 3.2 depth keys receive the
same kind of snapshot events as Replay, delivered on the node's event loop after
every required depth actor processed that snapshot. One public book produces
both the 100 ms raw snapshot for raw-L2 actors and a once-per-second `$100`
bucketed snapshot (recorder bucketing/order/range/mark price) for the bucketed
actors. Raw snapshots follow the same exchange-time sampling rule as Replay
(`backend_nautilus/data/depth_sampling.py`): one snapshot at every 100 ms UTC
grid boundary `T`, containing every diff with `timestamp <= T`; a boundary is
delivered when the first diff with `timestamp > T` proves it complete (at most
one diff of delay, ~100 ms; duplicate states on empty slots are kept). Live and
Replay therefore publish the same raw-L2 actor values (Pulling included) from
the same diffs. Depth arrives from the routed `/public` WS and markPrice from `/market`
on an independent connection; a bucketed snapshot requires a present mark price
at most 10 s older than the snapshot timestamp from the recorder's `@markPrice@1s`
semantics. Missing/stale mark price blocks only strategies reading bucketed
keys (raw-only keeps working). `now_ms` is the snapshot exchange timestamp and
the price is the last already-processed trade; no synthetic quote is invented
live (the real quote stream still decides venue book freshness per T5b).
In intrabar modes raw-L2 actors and the strategy receive the same bounded
nearest-touch book view used by Replay (default 500 levels per side;
`--l2-depth-levels N`; declared in `depth_feed.book_view` and in the session
snapshot's `raw_l2_book_view`). Live storage follows the session: raw-only
intrabar keeps `4 * N` levels/side, while any bucketed actor (only or with raw)
keeps a `$4,000`/side price band (`20 * $100` buckets + `$2,000` margin,
anchored to the per-side extreme touch so leaving-side levels survive, plus a
100,000-level/side pathological cap; bounded by price not level count,
independent of N); `bar_close` stays unbounded. The REST seed is limited to
1000 levels/side, so bucketed depth keys stay blocked for entries (`state:
bucketed_warming_up`, `entry_block_reason: bucketed_warming_up`, progress in
`bucketed_warmup`/`bucketed_warmup_progress`) until both sides show 20 non-empty
buckets and 300 s of valid-book exchange time since the seed/reseed (~92% of
full-book bucket quantity at 5 min); status is read-only and wall clock cannot
complete it. On completion windowed history resets from the complete book;
stacking keys then wait for the 300 s rolling window (`bucketed_window_warming_up`;
total waits DOM/walls/exhaustion 300 s, stacking 600 s). `dom_mid_price` is
exempt (mark price only), raw-only strategies are never blocked and open
positions keep exits; reseed replaces the old book like the Data recorder.
`book_view.may_differ_from_replay` still reports unchanged levels outside the
REST seed. See
`docs/NAUTILUS_RAW_DEPTH_REPLAY.md#shared-intrabar-book-view-raw-l2`.
`depth_feed.state` is not `ok` whenever a required key is held/`None` or an
entry is blocked by depth, with `entry_block_reason` naming it (for example
`mark_price_missing`); one WARNING fires after 15 s without a required feed and
is not repeated each minute. Intrabar HOLD evaluations do not write an INFO
`signal=HOLD` line (bar_close keeps it). Flagged snapshots
(`gap`/`no_data`/`reseed`), disconnect, REST failure and stale stream hold/clear
the depth keys in live paper (both raw and bucketed products share the book), do
not trigger themselves, block entries until a valid book publishes, and keep
exits/protection active; recovered values compare against pre-gap remembered
values once. Feed lag delivers every snapshot to the depth actors in order and
only skips strategy evaluation for superseded snapshots (holding decisions
while lagging); status is visible in `depth_feed` in the session snapshot/API.
This is paper-only behind `--allow-screening-depth-live`, SCREENING-only and
non-promotable; see `docs/NAUTILUS_RAW_DEPTH_REPLAY.md`.

`compare_paper_replay` leaves out of the match (and reports under
`excluded_before_paper_ready`) Replay entries before paper was able to
evaluate: before the live bucketed warm-up completed (when present) and before
paper's first evaluation. A paper live warm-up has no Replay equivalent, so
those early Replay entries are not divergence. Unmatched entries are followed
through the whole chain of position/cooldown shifts on either side to their
first cause: the report gives `first_cause_count`/`consequence_count` (and
lists) for trades and decisions instead of treating every shifted entry as a
new cause. The first cause still names the underlying signal difference or
killed entry.


## T17 — live silence timer, ledger close check and shutdown booking

- **Silence timer (S6/S21, N2).** Live intrabar sessions install one Nautilus
  clock timer (`rtb_live_intrabar_silence`, 250 ms) on the node's kernel clock;
  it runs on the event loop thread as a `call_soon` callback (coalescing a
  clock jump) and only when no quote/trade arrived for at least 250 ms. It
  runs the protection service, safety net and due venue read (never profit
  targets) and is cancelled on `on_stop`. Schedules are monotonic exchange
  time: during silence `exchange = local_clock - measured_offset` and a later
  data tick can never move schedules backwards. Stop/close orders never wait
  for a fresh price: stops use the position's stop trigger; market closes use
  the open quantity and the last trade price (or entry price) only as audit
  price metadata.
- **Ledger close check (S6/S20).** At every live-intrabar position close the
  session rows are compared with the booked fills of their orders (cache
  `OrderFilled` plus strategy order events, each once): missing exits are
  booked from the unassigned booked exit fills, quantities and PnL are checked
  and corrected to the booked cash flow including commissions, and any
  difference is logged CRITICAL; equity is adjusted by the same delta so the
  daily-loss gate sees the venue result.
- **Rounding is not a difference (T33).** The ledger value is always booked,
  however small the change. Only the log level depends on size: up to
  `venue trades x (1e-8 + float ulp)` (Nautilus `Money` rounds every fill to
  1e-8) it is an INFO `rounding absorbed` line; above that it stays CRITICAL.
  The same rule covers the row PnL and the equity correction.
- **Shutdown (S6/S20).** After `node.stop()` the strategy callbacks are
  stopped, so the launcher waits a bounded time (`RTB_SHUTDOWN_CLOSE_WAIT_S`,
  default 5 s) for the cached fills of the `on_stop` close, books them into the
  ledger/equity, then saves state and the final snapshot. If the fills do not
  arrive, the final snapshot carries `result_incomplete: true` and
  `result_incomplete_reason` with `pnl_total`/`pnl_pct` null instead of a wrong
  number.
- **Paper delay baseline.** Without a measured clock offset the sliding
  baseline window is 90 s (was 15 s), so a real delay longer than 15 s is held
  while it lasts and entries resume when normal data returns; a healthy clock
  step still adapts within the window.


## T22 — one rule for orders that are not of the bot (S24, S20)

- **Episodes from flat to flat.** `backend_nautilus/live/episode_ledger.py`
  builds the account's episodes from the venue trades the session knows: own
  fills and foreign fills (user stream, cache external orders, or the trades
  read by the mass status), merged once by trade id with their real commission
  and currency. An episode in which the bot traded is adopted. If a foreign
  order took part in it (manual close, add, partial, reverse, operator
  flatten), the episode is `intervened` and its result is the result of ALL
  the venue trades of that episode, with their real commissions; the row says
  `intervened`. A stretch with only foreign trades is a position opened by
  hand while the bot is flat: not adopted, not protected, not counted; it
  blocks entries while it exists, logs one warning, appears in the snapshot
  (`episode_state.foreign_position`) and disappears without a restart.
- **Intervened position (X2).** While an intervened episode is open the bot
  enters nothing, protects the whole venue open quantity with a stop on its
  real side (a manual reverse changes the side; the old brackets are
  cancelled), closes by its own rules with an explicit reduce-only close on
  the venue net, and settles the strategy flat one second after the venue is
  flat with no live market close, cancelling its leftover orders (no stop
  loop). An entry already in flight when a manual order arrives first is
  allowed to fill and ends protected for the whole venue quantity.
- **Incomplete result (X3).** A commission in another currency is converted
  with a price the session knows; without one the worse of the imputed and
  known value is taken, so equity is never better than the truth. A real
  commission of zero on a venue trade id is not imputed; a synthetic fill
  without a real trade id is imputed at the instrument rate (no constant).
  Missing venue trades, an unbalanced episode or a commission that could not
  be converted mark the result `incomplete`: the daily-loss gate counts the
  worst known value, and the mark clears when the venue trades explain the
  result (mass status reads user trades for an incomplete episode and the
  ledger is reconciled on the same loop).
- **Shutdown and next start.** The snapshot carries `pending_exit` and
  `result_incomplete_reason` next to `episode_state`; the saved state carries
  the reason and the unconfirmed-exit marker. `_read_crash_recovery_state`
  reads them, and paper/testnet/mainnet reconciliation logs the prior
  unconfirmed close / incomplete result and marks the new session result
  incomplete (mainnet/testnet still refuse to arm on a persisted position).


## T24 — hand position at shutdown and lost manual add (S24, S6)

- **Hand position at shutdown.** When the bot is flat and a position opened by
  hand exists (known by its own id, with or without its report), shutdown
  leaves the venue position and every one of its orders exactly as they are: no
  close, stop, cancel or modification is sent by `on_stop`, `close_all_positions`,
  the shutdown-close retry timer, the stale-position watchdog or the safety net.
  One WARNING line names the side and quantity (`[shutdown] leaving position
  opened by hand untouched: ...`). The saved state has `position: null` for the
  bot and `foreign_position: {side, qty, source, operator_action}`; the next
  start reads it, logs it and stays flat for the bot (it never adopts it). The
  explicit operator flatten (`POST /api/nautilus/live/flatten` or the
  `flatten.request` file) keeps today's behaviour: it calls
  `close_all_positions`, which closes the venue position, including a hand one.
- **Intervened episode at shutdown.** A position of the bot with a manual add,
  partial close or reverse is the bot's episode (row `intervened`). On shutdown
  the bot closes the whole venue quantity on its real side with a reduce-only
  market order; before submitting it ensures a stop on the real side covers the
  whole venue open quantity (replacing a smaller or wrong-side stop), keeps the
  stop alive while the close is refused or unanswered, and books the result from
  all venue trades of the episode (including a manual reverse).
- **Lost manual add found by one read + confirmation.** When a position closes
  without a strategy exit, or with trailing enabled, and no venue read has seen
  the lost add, the session schedules one venue read at the exposure cadence
  (`request_close_confirmation_read`, production exposure interval 5 s); the
  second counted read confirms it (1 s retry), so the hidden remainder is
  detected and closed in about 6 s instead of waiting for the 30 s idle read.

## T19 — time stop at the cadence of the strategy (S22)

- `max_hold_seconds` for an `interval` strategy is evaluated at every evaluation
  of its UTC `interval_seconds` grid by exchange trade time, whether or not
  entry evaluation runs (open position, entry guard, cooldown, daily limit).
  For `on_change` it uses a 500 ms grid of exchange trade time (the first trade
  of each cell), independent of quote/depth publication counts, so Replay,
  paper and testnet give the same result over the same trade stream.
- The due close uses the same native path and reason as before (`max_hold_time`,
  market reduce-only via `_submit_native_exit`/`IntrabarProtection`, targets and
  stop cancelled as today). The clock starts at the entry fill, and the remaining
  position after a partial TP1 is included.
- In live, the T17 silence timer evaluates the same time stop with the exchange
  clock when no market event arrives, once per due position (no double close).
  `bar_close` strategies keep the 5m-bar evaluation unchanged (bit-identical
  Replay/metadata).
- `context_invalidation` and `tape_exhaustion` remain on the 5m bar;
  trailing and YAML `exit_conditions` moved to the cadence in T21 (see below).
  The live bracket SL backstop / liquidation halt / funding remain bar-anchored
  (intrabar live skips the legacy backstop because the cadence hook and
  protection owner own the venue stop).


## T21 — trailing and YAML exit_conditions at the cadence of the strategy (S23)

- `interval` and `on_change` evaluate, on the same grid as the time stop and
  also in a silent live market through the T17 silence timer, in this order:
  time stop, crossed trailing level, YAML `exit_conditions`, move of the stop,
  with at most one action (close or stop move) per step. `bar_close` strategies
  are unchanged (bit-identical).
- Trailing watermark follows every processed trade in memory; the level is
  computed at each step with `ExitManager`'s present functions for all YAML
  types (`structure`, `percentage`, `breakeven`). The venue stop moves only in
  favour, by at least one tick and at most once per second of exchange time by
  the same rule in Replay and live. Replay modifies the native stop; live
  submits the new STOP_MARKET first, cancels the old one only after the new one
  is accepted (S12), keeps one replacement in flight and coalesces a TP1 resize
  or late slice into it with the right quantity and newest level. A refused new
  stop keeps the old stop alive and retries with the existing exchange-time
  backoff. A level already crossed by the last price closes as `trailing_stop`
  with the old stop alive until the close is accepted; a trailing stop filled at
  the venue is booked `trailing_stop` in every lane. After a dead process the
  venue keeps the last accepted trailing level. The trailed label belongs to one
  episode: each new entry starts as `stop_loss`.
- A MARKET remainder that the venue will not fill must end. The paper Sandbox
  never reports it, so paper sends the cancel itself after the fill. On a real
  venue only the venue read decides: in `bar_close`, a flat account with a
  reduce-only order open for 5 s asks for one. A refusal of over 60 s with the
  account flat logs one warning (reason `entry_deferred_protective`).
- YAML `exit_conditions` are evaluated at each step with the present freshness
  and depth-hold rules (a held depth key is skipped). Their close reuses the
  native path and leaves the stop at the venue until the close is accepted, with
  no second close. `context_invalidation` and `tape_exhaustion` stay on the 5m
  bar. In `bar_close` with native brackets in live the trailing level is still
  enforced only at the bar close (present behaviour, not changed here).
- Session metadata records the management cadence (`intrabar_management_grid_ms`,
  `trailing_cadence_ms`, `exit_conditions_cadence_ms`).

## T23 — lost reports during trailing and manual orders (S6, S21, S23, S24)

- **Foreign position vs intervened episode (Y1).** `_foreign_hand_trades` only
  classifies a hand position opened while flat when the open stretch walked
  back from the venue open quantity to the last flat moment contains no trade
  of a session order (the flat moment may be inside a crossing trade). A hand
  add that joined a bot position whose own part the bot closed first is still
  the intervened episode: protected, closed by its rules, row `intervened`.
- **Late slice price (Y2).** A recovered entry slice whose exchange timestamp
  is older than the last trade already seen is not the present price: it can
  never say a trailed stop was crossed; only the latest market price can.
- **Stop retry origin (Y4).** The first stop retry after a stop ended at the
  venue counts from the venue event time, clamped to the current exchange
  clock, not from the late report of its end.
- **What an in-flight order may explain (Y3).** An order in flight explains a
  venue-cache position difference only when its side is the direction of that
  difference, its possible fill quantity alone covers it, and its report is
  still inside the settle window a report normally takes. A stop order
  (accepted or submitted, trigger not reached) explains nothing. A trailing
  stop move (accepted/cancelled stop that changes no position) never discards
  a comparison read; only fills and position events do. A real position
  difference keeps its confirmation signature while trailing replacements make
  a missing order flicker, and the same repair attempt can resolve missing
  orders and then the position difference. Within those rules the longest time
  a real difference stays unproved while the trailing moves every second is
  the same as without trailing.
- **Synthetic repair fills are not counted twice.** A position repair already
  booked part of the unknown trades (`RTB-RECON-POS-*`); the net proof subtracts
  that synthetic net (relative to the anchor) so a later lost manual close is
  still proved instead of staying unproved.
- **Real side and foreign position naming (S24).** A stop on the opposite side
  of the venue position never counts as cover, is cancelled and replaced on
  the real side; uncovered cache quantity beyond the belief is closed. When a
  difference stays unproved while the bot is flat and has no session orders,
  the CRITICAL and the snapshot (`mass_status_reconciliation.foreign_position`,
  `operator_action` and `episode_state.foreign_position`) name it as a
  FOREIGN/HAND position, not adopted, not protected, not counted, and tell the
  operator to close/flatten it by hand at the venue (entries stay held).
- **Essential close vs venue throttle.** A crossed-level or exit-condition
  close is risk-reducing and is not delayed by a venue throttle raised by
  earlier stop rejections; its own rejected-close backoff still spaces retries.

## T25 — unanswered lookups, provisional stop and shared trailing clock (S6, S19, S23, S24)

- **Z5 ownership (S19/S24).** An unknown venue trade is of the bot only when
  an own order with an unresolved outcome can explain it: same side, entry
  (non-reduce-only), and remaining quantity at least the trade quantity. A
  locally terminal order counts as unresolved only when a complete venue
  trades answer shows an execution deficit on its own order. With every own
  order resolved the unknown trade is foreign, also when the identity lookup
  fails; an authoritative -2013 with no foreign identity and no own candidate
  is left to the existing net-position proof. Capacity is never reused for
  two unrelated venue orders. Every `await` in the hand/identity path is
  followed by a fresh activity-sequence and cache-net check before anything is
  written (a report arriving during the lookup is not repaired twice).
- **Z6 lookup authority.** Only a real status or an authoritative absence
  (-2013/-2011 under the present rules) changes an order. `-1008`, `-1001`,
  `-1003`, `-1021`, 5xx, timeouts and network errors publish no `OrderRejected`
  and no terminal state: the execution client (`binance_exec_client.py`)
  retries the normal and algo endpoints with per-order exponential backoff
  (1, 2, 4, 8, 16, 30 s, inside the request budget) and raises a transient
  lookup error; a transient error on either endpoint never proves absence.
  `_single_order_report` reports `query_failed` (no synthetic terminal report);
  `_order_cid_at_venue` reports `unknown` with the same backoff; Nautilus'
  in-flight checks (`_resolve_inflight_order` and
  `_resolve_order_not_found_at_venue`) are guarded by the last lookup
  authority: an unanswered lookup resets the retry counter and leaves the
  order open, while authoritative absence still resolves under the present
  rules. The stock full `generate_order_status_reports` remains error-swallowing
  (`[]`) and is not used by the periodic reconciler; the maker-only guard keeps
  its own `-1008`/timeout hold and -2013 absence path. Each behaviour is
  exercised by `test_t25_lookup_authority.py`.
- **Provisional protection (point 3).** Both ambiguous paths share one life:
  (1) a missing order lookup failed while an own entry could explain the venue
  position, and (2) a compatible own order is still live and the unknown venue
  trade cannot be identified. While undecided the session holds new entries,
  books nothing and sends no close; it places one reduce-only stop for the
  whole venue quantity at the entry stop level, tagged
  `RTB-LEG:provisional_stop` (submitted 250 ms after the first read so a
  normal in-flight report can still arrive first). The provisional stop
  becomes the normal stop when the entry is confirmed, is cancelled when the
  position proves foreign or the venue turns flat, and if it fills while
  undecided it is booked once when the entry identity is known (no second
  close). A refused/crossed stop retries with bounded exchange-time spacing
  without closing/booking; a long REST outage logs a periodic CRITICAL naming
  the provisional stop/quantity/trigger and the operator action, and status
  exposes `order_identity_unconfirmed`, `order_identity_hold_reason` and
  `provisional_stop`. At shutdown or process death the venue position and its
  real provisional stop are left untouched: no close, no booking, state saved
  as flat for the bot with `foreign_position.source =
  unresolved_order_identity`; the next start never adopts it. The orphan sweep
  and late-stop sweep skip only the active provisional stop, stale-fill
  rejection logs say whether entries are really halted and
  `entry_execution_result_metadata`/snapshot exposes `entries_halted`.
- **Z7 trailing dispatch clock (S23).** The normal grid move and a successful
  queued/replacement retry share one dispatch clock
  (`_intrabar_trailing_last_move_ms`) and enforce at least 1 s between two
  moves in favour. A quantity change, a restored stop and the first stop of a
  position never wait for it.

## T26 — exact result when reports are lost (S20, S24)

- **One booking per venue fill, whatever its id.** A fill whose stream reports
  were lost can be booked first from an order lookup with a generated trade id
  (UUID) and later from the venue trade id (numeric) in the user-trades journal.
  `merge_venue_trades` replaces generated records by real numeric venue trades
  only one for one, matched by count within the same order/cid, side, quantity
  and price, and never drops below the filled quantity proven by the order (or
  supplied as proof). Distinct equal slices survive; an unproven lookup slice
  stays with its present fee/imputation marking until real ids arrive; when the
  real slice ids cover the proven fill they replace the invented ones.
- **Journal slices recover their own identity.** A journal slice read before its
  venue order id was mapped to the session (`own=False`) is attributed to the
  bot when its order id matches an already booked own fill. It is not treated as
  foreign/intervened and does not create a second episode row.
- **A refused truth close does not hide the difference.** A close order tagged
  `RTB-LEG:truth_close` (the session trying to repair an uncovered cache
  quantity) never explains a venue-cache position difference in the periodic
  mass status; otherwise repeated refused retries could keep the difference
  "in flight" forever and the venue trades of a lost manual add are never read.
- **Rows follow the episode.** When two episodes share one entry order id
  (partial exits), a row with a different non-empty exit order id belongs to
  that other episode; it is not stolen by entry id. At close, row
  `entry_quantity`/`exit_fill_quantity` totals are aligned to the episode's
  venue quantities, and the `intervened` mark follows the final episode.
- **Gate reads the reconciled close value.** In live intrabar sessions the
  episode rows are reconciled before `_record_native_equity_snapshot` and
  before `_maybe_trip_gate_on_daily_loss`, so a sticky daily-loss trip uses the
  corrected close value, not the first Nautilus value. An incomplete episode
  counts for the daily loss and equity with its worst known value. When a later
  correction arrives (venue trades read after the close or an incomplete result
  becomes complete), equity is recorded with the new value and the gate is
  checked again; a trip is never cleared. In the merged real-operation branch
  the close snapshot still emits the single corrected delta through
  `_record_gate_realized_result`; later corrections forward only their equity
  difference once with the exchange timestamp of the closed row, so the
  persistent ledger neither loses the correction nor counts it twice.
  The late shutdown booking from the cache forwards its delta the same way.
  Once the node runs, the ledger is written by its own thread (T37); a session
  that does not end in order leaves it marked and the next armed start of that
  UTC day needs `--declare-daily-result`.

## T27 — one provisional stop from doubt to proof (S6, S24)

The provisional stop life is one pure state machine in
`backend_nautilus/live/provisional_stop.py`; `intrabar_protection.py` and
`mass_status.py` are thin callers that execute the actions it returns and feed
the venue answers back. States: `none`, `sending`, `resting`, `replacing`,
`filled`, `closing`. Rules: the venue net is what is protected (net zero means
no stop alive and none armed again, whatever the cache says); one order is the
stop except for the replacement pair (old goes only when the new is accepted;
proof in the middle cleans or adopts both); doubt has one end per cause (ours,
hand/both, or venue flat with every own order resolved, also after the stop
filled) and the entry hold ends with it; nothing is booked while in doubt and
once known it is booked once.

| Event | `none` | `sending` | `resting` | `replacing` | `filled` | `closing` |
|-------|--------|-----------|-----------|-------------|----------|-----------|
| venue grows | submit -> sending | keep order, update target -> sending | submit replacement -> replacing | update target, wait -> replacing | submit for new net -> sending | wait -> closing |
| venue shrinks > 0 | none -> none | update target -> sending | keep cover -> resting | update target -> replacing | wait (flat stays filled) | wait -> closing |
| venue turns | submit new side -> sending | submit replacement -> replacing | submit replacement -> replacing | cancel old-side pending -> replacing | wait -> filled | wait -> closing |
| venue zero | none -> none | cancel all -> closing | cancel -> closing | cancel pair -> closing | no action -> filled | no action -> closing |
| stop accepted | — | primary accepted -> resting | duplicate -> resting | new primary, cancel old -> resting | cancel orphan -> filled | cancel again -> closing |
| stop refused | — | retry -> sending | ignore -> resting | old stays -> resting | ignore -> filled | wait -> closing |
| stop filled part | — | update fill -> sending | net/order shrink -> resting | update pair -> replacing | ignore -> filled | update fill -> closing |
| stop filled whole | — | net 0: filled, else retry -> sending/filled | net 0: filled, else retry | cancel other / promote survivor -> filled / resting / sending | ignore -> filled | clear -> filled |
| stop cancelled | — | retry -> sending | retry if net > 0 -> sending | pending cancelled: old rests; old cancelled: survivor -> resting/sending | ignore -> filled | last gone: clear -> none |
| price crossed | — | log, wait -> sending | wait fill -> resting | wait -> replacing | wait -> filled | wait -> closing |
| ownership ours (same/other qty) | — | resolve, adopt -> none | resolve, adopt/resize -> none | resolve, adopt one, cancel other -> none | resolve, book once -> none | resolve, cancel all -> closing |
| ownership hand | — | resolve, cancel all -> closing | resolve, cancel -> closing | resolve, cancel both -> closing | resolve, no booking -> none | cancel -> closing |
| ownership both | — | resolve, adopt, book once -> none | resolve, adopt, book once -> none | resolve, adopt one, cancel other, book once -> none | resolve, book once -> none | cancel -> closing |
| ownership flat | — | resolve, cancel all -> closing | resolve, cancel -> closing | resolve, cancel both -> closing | resolve, no booking -> none | wait -> closing |
| own entry resolved without fills | — | net 0: flat else hand -> none/closing | same -> none/closing | cancel both -> closing | net 0: flat no booking -> none | wait -> closing |
| lookups down | — | keep retrying stop -> sending | keep stop -> resting | keep pair -> replacing | no rearm while flat -> filled | wait -> closing |
| lookups back | — | recheck -> sending | recheck -> resting | recheck -> replacing | recheck -> filled | recheck -> closing |
| session stop / death | leave | leave | leave | leave | leave | leave |

Disposable/replacement retries keep at least one cover, a late stop accepted
after resolution is cancelled, and a hand/flat resolution discards the
provisional stop's cache fill so it never becomes a counted episode row.

## T29 — one rule for the episode ledger and its projected rows (S20, S24)

Per own order and side, the booked quantity is the greater of what the real
venue trades prove and what the order itself proves (its filled quantity,
never more than its size); real trades replace invented ones up to their own
quantity, and the rest stays as one invented residual with its price and an
imputed fee; an episode is complete only if every quantity in it comes from
real trades, or if no invented residual remains and the net and the filled
quantity of every own order agree. An aggregate, a split, equal slices and a
repeated report are then the same case. A residual's price is derived from the
invented report after the real trades (the aggregate notional minus the real
notional, or the invented pool's notional); its fee is imputed at the greater
of the instrument rate and the real fee rate observed in the trades. When the
price or the fee cannot be determined the incomplete reason names
`residual_price_unknown` or `residual_fee_unknown`, so the daily loss never
silently reads an optimistic value. The rows of a live intrabar session are a
projection of the closed episodes, one row per episode and exit leg, rebuilt
from the ledger on every reconciliation instead of patched by matching ids;
the sum of the row PnLs therefore equals the ledger by construction, including
the worst known value of an incomplete episode. Ledger and row corrections are
compared exactly (no 1e-3/1e-4 dead zone) before equity and the daily-loss gate
read them, and a gate that tripped stays tripped.

Episode cash is summed in Decimal from quantity, price and commission, then
converted once to float. The daily-loss threshold is one pure rule,
`execution_gate.daily_loss_reached`, used by the entry check, the close check
and the late correction: loss is resolved UP and the cap DOWN at 1e-8 USDT
(the venue resolution), so a float artifact at the exact cap still trips while
a loss 0.00005 below the cap does not. A conflicting venue order id shared by
two client ids no longer consumes the second order's client proof: the shared
id is left ambiguous, the second proof stays and the episode remains marked
incomplete. An empty current journal on restart does not erase a persisted
incomplete mark.

Each projected row keeps the original `opening_quantity` on every leg and sets
`is_partial` true only on the legs that are not terminal. Exits of one episode
that belong to the same leg are one row: a stop with its replacements and
trailing stops, or a close with its retries; `take_profit_1` and
`take_profit_2` stay separate. The row carries the weighted `exit_price`, the
sum of quantities and fees, the reason of the leg, the last executed ids in
`exit_client_order_id`/`exit_order_id` and every id of the leg in
`exit_client_order_ids`/`exit_order_ids`. Two legs of different reason that
fill in turns are two rows ordered by their last execution (the terminal row
is the one with the last fill). The tags that name a leg are those of the
order in the cache (a trade read from the venue journal has none). A
`close_all_positions` order has no tags: it is a close because it is a
reduce-only market order of the bot, all closes of one episode are one leg, and
its reason is the one the strategy recorded when it asked for the close. An
order with another `RTB-LEG:` tag keeps that tag as its reason. A new row takes
the strategy name of its episode; `episode_intervened` only names a row of an
intervened episode. Row readers: `native_trades_for_metrics` and
the snapshot export `opening_quantity` as `entry_quantity` and pass
`is_partial` (`closed_quantity` only on partials); both carry `intervened`
(the export only on the rows a live ledger marked, so Replay output has no such
field); the session list and fleet
page read the snapshot summary (capital/pnl/position), not raw row ids; saved
state persists capital, position, pending exit and the incomplete reason;
`derive_mainnet_evidence.py` reads `pnl_total` and `CLOSED` rows;
`compare_paper_replay.py` reads direction, exit reason, `pnl_net`, fees and
`is_partial`; the daily trade count and cooldown come from `_daily_count` and
`_last_signal_time`, never from the projected rows.

## T47 — una pata que termina sin que el bot lo pida (S31, S24, S20)

El hold de ALGO FINISHED del cliente RTB ya no exige que la orden figure abierta en caché: un stop todavía no aceptado (INITIALIZED/SUBMITTED) con FINISHED se retiene igual (la librería, al ver `order.is_open=False`, lo convertía en CANCELED). Si un stop, target o net del bot termina CANCELED/EXPIRED/FINISHED sin fill sin que el bot lo pidiera, el reconciliador consulta la orden y sus trades con la maquinaria existente (`query_entry_now`/`_single_order_report`/`_collect_order_trades`) y solo su prueba cuenta como cancelado; lo llenado se contabiliza. Un close reduce-only rechazado `-2022` con posición contada dispara la lectura del venue y la cuenta sigue al venue; al cerrar la sesión con el venue plano, los trades explican el episodio (S26/S24) y la fila se cierra sin `result_incomplete`. La espera de la prueba tiene cota de 2 s de tiempo de exchange (`LIVE_TERMINAL_PROOF_BOUND_MS`, timer de 50 ms): si no hay respuesta o la consulta falla, se ejecuta el camino anterior (cuenta cancelado / repone stop o cierra); una respuesta posterior que diga llenado la reconcilia el camino existente y un reduce-only no vende dos veces. Una respuesta "open" mantiene la pregunta pendiente y se vuelve a consultar al ritmo existente hasta la respuesta terminal o la cota; una consulta que salió antes del aviso terminal (aunque siga en vuelo al pedir la prueba) no prueba nada y se desecha. Los timers de la prueba y del reintento de apagado recuerdan el event loop al armarse y solo lo despiertan desde el hilo del `LiveClock`; sin loop guardado no ejecutan la estrategia en el hilo del timer.
En `bar_close`, con stream sano, una posición o una orden protectora propia expuesta lee el venue a la cadencia de exposición (5 s en producción, igual que los modos de evento); plano y quieto conserva el comportamiento previo (sin lecturas con stream vivo). Una lectura que repara algo resincroniza el estado del episodio con la red posterior a la reparación, para no conservar un `venue_net_differs` viejo.
En `bar_close` con venue, un rechazo `-2022` de un close reduce-only o un `-2011` al cancelar el stop a redimensionar pide lectura del venue y no envía el siguiente close hasta la respuesta o una cota de 2 s (timer compartido con la prueba T47); la respuesta que muestra posición no consume el techo de reintentos, y si el venue está plano la reconciliación existente cierra episodio, pending exit y `exit_wedged`. Otros rechazos conservan el camino previo; los modos de evento tienen su propio owner intrabar y no pasan por esta espera.
## T46 — comisiones reales en el libro de una sesión `bar_close` (S24, S31)

El libro S24 aplica a todo carril live con venue real (`_live_venue_ledger_active`: modos de evento y `bar_close`; paper y Replay no). En `bar_close`, al cerrar un episodio con comisión estimada, fill inferido o `trade_id` sintético se pide la lectura existente del reconciliador (`request_read`), que trae los trades del venue por el journal y la misma reconciliación (fila, equity y pérdida diaria), con reintentos acotados (3) al mismo ritmo. Mientras ese episodio espera su reintento, el reconciliador lo tiene en cuenta aunque la sesión esté plana y el stream sano, para que la lectura agendada realmente ocurra. El apagado de `bar_close` entra en la misma resolución S26 que los modos de evento (cota corta), y la prueba de esa resolución (`_shutdown_finish_unanswered_entry`) limpia la marca de entrada sin respuesta; un apagado ordenado con el venue plano y la fila cerrada —como `p2-near-short` de run6— termina completo cuando el venue responde.

## Vigilancia del user stream (T31/S25) y apagado (S26)

`backend_nautilus/live/user_stream.py` (`UserStreamWatcher`) vigila el cliente real de la librería en toda sesión con venue real (intrabar y `bar_close`, testnet y mainnet; mainnet sigue cerrado). NautilusTrader 1.231 deja de intentar tras una reapertura fallida.

- Estados: `alive`, `reopening`, `down` (con la hora). Reapertura: primer intento inmediato, luego 0,5 s, 1 s, 2 s… hasta 30 s con jitter; un stream que se mantuvo arriba menos de 30 s no reinicia la espera. Usa el `_recovery_lock` del adapter, nunca hay dos streams. Cada reapertura pide una lectura de detección.
- Sordo: una orden propia que REST conoce y el stream no informa en 2 s; cada orden lo prueba una sola vez. Un `TRADE_LITE` que el cliente de ejecución descarta (`use_trade_lite=false`, el default de la librería) no cuenta como informe de la orden: antes borraba la prueba de sordera y el fill quedaba invisible (T45).
- `TRADE_LITE` descartado con orden propia abierta (T45 ronda 2, todos los carriles con venue real: `bar_close` y también `interval`/`on_change`, que comparten cliente y watcher): el frame nombra un `client_order_id` de una orden propia abierta (entrada, stop, target o cierre). El watcher lo entrega en el loop dueño del nodo; el reconciliador pregunta en el acto por esa orden —entrada con `query_entry_now` (peso 1), reducidas con la lectura de mass status inmediata (`request_read`)— y ninguna pata se contabiliza desde el frame: decide la respuesta del venue. Se deduplica por orden e id de trade, y una ráfaga se coalesce con una espera mínima de 1 s: una consulta ahora y, como máximo, una más después de la última pata (diez patas no hacen diez consultas). El estado de ese coalescing por orden se elimina cuando la orden se cierra. Con el stream sano (`ORDER_TRADE_UPDATE` llega primero) la orden ya está cerrada en caché y el frame no consulta; si el frame llega antes que el evento completo, la consulta aplica por el reconciliador lo que el venue ya tiene y el evento posterior no duplica el fill.
- Sin stream vivo: no hay entradas nuevas (`user_stream_down`); con posición u orden sin resultado el venue se lee cada 1,5 s (peso 11 por lectura, 440/min de 2.400). Cada reapertura cuesta un `listenKey` (peso 1).
- Toda entrada sin respuesta en 1,5 s se consulta por REST (con el stream caído, toda orden propia). Una entrada llenada con todos sus reportes perdidos recibe su stop a 1,5 s más dos idas y vueltas REST.
- `bar_close` y todos los carriles con venue real (maker, testnet y mainnet) usan el mismo cliente `RTBBinanceExecClientFactory` que los modos de evento (run5). Para `bar_close` esto aporta el registro único de fills ALGO (`ALGO_UPDATE FINISHED` retenido hasta 1 s y sin doble booking), el offset de reloj medido en el connect (y renovado cada 60 s), los deadlines de envío (`_rtb_submit_deadlines`), y las consultas autoritativas (sin `OrderRejected` por fallas transitorias, ausencia sólo con `-2011`/`-2013`, ventana de envío respetada). El reconciliador sigue leyendo con el stream caído o al reabrirse. T45/S31: una entrada aceptada que descansa se consulta por su `client_order_id` cada 1,5 s mientras siga abierta (peso 1), aunque el watcher crea el stream vivo tras reabrirlo; si el venue rechaza la cancelación porque la orden ya no está abierta (`-2011`/`-2013`), esa consulta sale en el acto y aplica el fill o libera el cupo por el reconciliador; una consulta transitoria reintenta con espera acotada.
- `ALGO_UPDATE` del net propio (`RTBNET-`, `closePosition=true`, cantidad 0) ya no llega al parser de la librería, que fallaba con `quantity not a positive real`: el cliente lo entrega a `PositionNet.on_algo_update` (estado y, en FINISHED, el id de la orden real para sus trades) o lo ignora si no hay net; nunca publica error. El `ORDER_TRADE_UPDATE` de la orden que dispara el net sigue su camino normal.
- Aprendizaje de un fill cuando la orden y sus trades no coinciden porque llenó otra pata (`fills_excess`): el reconciliador vuelve a pedir el estado de la orden en el acto (sin espera de pace, reutilizando los trades ya pedidos) hasta 3 veces seguidas; si sigue sin coincidir vuelve al pace actual. El caso de run5 (aviso 16:10:01.630, respuestas de 250 ms) queda reservado y con stop en menos de 1 s.
- Apagado (intrabar): `on_stop` consulta cada orden propia sin resultado, cancela la que el venue informa viva, protege y luego cierra lo que llenó, con cota de 9 s. El cierre de un llenado tardío sale en cuanto el venue acepta su stop, o de inmediato si lo rechaza; si la respuesta del stop se pierde, a los 1,5 s. `protective stop kept` solo se dice si la lectura del venue lo muestra.
- Apagado (`bar_close` con órdenes): solo si hay una entrada sin respuesta —incluida una entrada LIMIT maker todavía abierta, cuyo rechazo de cancelación `-2011` o falta de respuesta dejó el resultado sin confirmar— se consulta por REST, se cancela si vive y se cierra lo que llenó. Con native brackets primero va su stop; sin ellos ese carril no coloca ningún stop y el mensaje lo dice. Un apagado normal envía las mismas órdenes que antes.
- Envío de una entrada respondido con `-1007` (resultado desconocido): no se publica `OrderRejected`; la orden queda `SUBMITTED` y se consulta por REST a los 1,5 s (llenada, viva o inexistente).
- Streams de mercado (`MarketStreamResubscriber`, paper, testnet y mainnet): si tras reconectar falla el `SUBSCRIBE`, o no llegan datos en 5 s, se repite hasta que cada stream envía (espera creciente hasta 30 s). Mientras tanto no hay entradas (`market_stream_resubscribing`), con un CRITICAL y una línea al volver; el snapshot lleva `market_stream`. La medición de `data_delay` (S21) no ve un stream mudo: solo mide eventos que llegan.

Queda sin tocar: la tarea periódica de instrumentos del cliente de datos muere ante un error que no sea `BinanceError`; desde entonces no se recargan las definiciones del instrumento (tick, lote, nocional mínimo) hasta reiniciar.

## T37 — entre el fill y su stop no se espera a nadie (S6)

En live, nada entre el fill de una entrada y el envío de su stop espera disco, pipe ni lock: `flush_now` solo despierta al hilo publicador (también durante el apagado; el último estado lo escribe el dueño del apagado, después del cierre), el `on_stop` de los grabadores no espera al disco, el `LiveFillRecorder` no retiene el lock del buffer durante la escritura y los handlers de `logging` escriben desde un hilo propio. Ver `docs/OPERATIONS_RUNBOOK.md` § «Loop detenido en sesiones live». Replay no cambia.

## Close-position net (S30)

Testnet and mainnet (the latter only with `MAINNET_NATIVE_PROTECTION_ENABLED=true`, and the same five gates), only with native brackets (intrabar, or bar_close with `--native-brackets`). Paper and Replay have none.

After the first fill of an own entry, `backend_nautilus/live/position_net.py` sends one `STOP_MARKET` with `closePosition=true` (client id `RTBNET-...`), 20 bps beyond the initial stop, on last price like the working stop. It is not a Nautilus order, never moves, is never resized and nothing waits for it. It is cancelled when the position is flat, also at the ordered end of the session. A refusal or unknown answer is retried once, then only logged. Snapshot field `position_net`: `none`, `working`, `refused`. If it fires, the fill is part of the episode with exit reason `position_net`.

Known noise: Nautilus 1.231 can still log "Skipping algo order during reconciliation" when REST reconciliation sees the resting net; the live `ALGO_UPDATE` of the net is now intercepted by the RTB client and does not reach that parser.

Known noise: Nautilus 1.231 cannot read a `closePosition` order without quantity and logs "Skipping algo order during reconciliation" when it reconciles with the net resting.


## T43 — live depth evaluation clock (S7, S9)

In live intrabar `on_change`, a held depth sample is evaluated once at its
sample exchange time T, but live clocks (price, protection, cooldown, daily
reset, max hold, freshness/stale guards) and the entry order price keep the
newest market data.  A late sample never moves back the last price or a live
clock; Replay's evaluation path is unchanged.  The offline short90f/short90g
comparison and the 250 ms gate cap measurement are in
[NAUTILUS_RAW_DEPTH_REPLAY.md](NAUTILUS_RAW_DEPTH_REPLAY.md).
