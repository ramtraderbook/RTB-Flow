# ADR-0016 — Ejecución maker en Replay Nautilus

**Estado:** Aceptado por el owner (2026-12-16); fase 1 solo backtest.
**Tracking:** [maker-execution](../../odd/tasks/maker-execution.md).
**Relacionado:** [ADR-0009 — Brackets nativos intrabar](ADR-0009-native-intrabar-bracket-exits.md).

## Contexto

El [edge scan](../EDGE_SCAN.md) no encontró condiciones robustas en los barridos
estudiados: cero supervivientes entre condiciones individuales y combinaciones
exploradas, incluidos cortes por sesión y régimen en horizontes de 15 minutos a
8 horas ([registro de investigación](../../odd/tasks/setup-lab.md#log)). La
[búsqueda de candidatas](../research/CAMPAIGN_CANDIDATE_SEARCH_2026_11.md#antes-de-la-próxima-búsqueda)
documenta una barrera de alrededor de **13 bps ida y vuelta** (5,5 bps de taker
+ 1 bp de haircut por lado, con los defaults). Una entrada y una salida que
ambas llenen como maker costarían **~4 bps en comisiones** (2 bps por lado), antes
de slippage, funding y selección adversa. Es una hipótesis de costo, no un
resultado de rentabilidad ni un ahorro garantizado. Un SL es taker y un TP que
cruza después de un rechazo puede serlo también.

El owner pidió: «ya pues vamos con: 1. Ejecución maker: entrar y salir con orden
limit. El costo de ida y vuelta baja de ~0,11–0,13 % a ~0,04 %.»

## Decisión

El owner eligió **«Backtest primero; live bloqueado»**, **«Cancelar y no entrar»**,
**«Conservadora (cruce) + reporte de ambas»** y **«Solo los take profit»**.

- **Entrada opt-in.** `execution.entry_order: limit` coloca una LIMIT post-only
  GTC con offset pasivo y redondeo hacia afuera del tick. El reloj del replay
  solicita cancelación al vencer el timeout. No hay conversión a MARKET ni
  cambio de precio para perseguir un fill. Solo un fill confirmado abre posición
  y consume el cupo/cooldown; los fills previos a la cancelación terminal son
  exposición real. El default de offset sigue en `0` bps: con spread sintético
  cero, si el redondeo deja el precio en el bid/ask común, la orden tomaría
  liquidez y normalmente se rechaza por post-only. Un experimento útil requiere
  offset positivo y precio redondeado pasivo; eso no garantiza aceptación ni fill.
- **Validación antes de enviar.** El offset YAML admite de 0 a 1.000 bps
  (10 %), inclusive. La LIMIT redondeada debe ser positiva y respetar los
  límites del instrumento; si no, se cuenta en `limit_entry.invalid_price_rejected`.
  Con SL, el precio LIMIT redondeado debe ser
  estrictamente mayor al SL para LONG y menor para SHORT. Con brackets nativos,
  también debe respetar esa separación frente al trigger del STOP_MARKET,
  cuantizado con el mismo `instrument.make_price(float(sl))` que al enviarlo.
  Con salidas al cierre de vela solo se compara con el SL sin cuantizar.
  El YAML limita el timeout a `18446744073` segundos completos (rango de duración en nanosegundos
  `uint64`). Antes de crear la orden o armar su alerta, se comprueba que la
  suma con el timestamp real del reloj de simulación tampoco exceda
  `2^64 - 1`. Estos rechazos previos al envío emiten aviso y contador maker,
  sin consumir cupo ni cooldown; no cambian entradas MARKET.
- **Drenaje del ciclo maker.** Después de una entrada LIMIT o de una entrada MARKET con TP
  post-only, ninguna señal nueva (MARKET ni LIMIT) puede abrir posición hasta que la entrada, la protección y
  los cierres reduce-only de ese ciclo consten como terminales en Nautilus, el
  venue esté plano y las cantidades del ledger concilien con sus fills. Un
  fill tardío sigue perteneciendo a su orden y ciclo originales. No se encolan
  señales bloqueadas: una evaluación posterior puede generar una señal nueva.
  Al fin de la cinta no se puntúa un ciclo ambiguo. Solo al exportar después
  de parar, el estado terminal de la orden de entrada en la caché del venue
  prevalece si Nautilus no notificó su cancelación al parar. Una entrada
  ausente o aún no terminal bloquea la exportación. Si el venue y el ledger ya
  concilian, una cancelación de protección pendiente no impide exportar: no
  queda cinta ni se admite otro ingreso. El runner no agrega trades inventados
  ni cotizaciones al fin de datos en carriles maker. Con latencia, llama al
  cierre de parada en el último instante de la cinta y usa un lote vacío para
  liquidar los comandos con el reloj de simulación, sin publicar más velas.
  El cierre contable de fin de datos permanece no puntuado y exige un fill
  confirmado del cierre de parada asociado.
  La barrera no se agrega a ciclos MARKET con TP normal.
- **Protección.** SL STOP_MARKET y TP LIMIT reduce-only usan la cantidad
  confirmada. Se arman con el primer fill y se ajustan in-place al crecer la
  posición. Un fill del SL que deja exposición vuelve a calcular la división
  de TP; si una orden ya tiene una modificación pendiente, se conserva la
  cantidad objetivo más reciente hasta su confirmación. Una pata cuya cantidad
  restante redondea a cero se cancela. `execution.tp_order: limit_post_only` afecta solo a TP1/TP2. Un
  rechazo por cruce permite un único reenvío del mismo precio y cantidad como
  LIMIT reduce-only normal. El reenvío conserva el rol del TP en el bracket;
  puede llenar como taker o quedar pasivo si el mercado se movió. No se convierte
  en MARKET. El SL no cambia de tipo.
- **Dos reglas de fill.** `cross` es el default maker: el mero toque no llena
  una orden pasiva. `touch` reproduce el supuesto anterior, más optimista.
  Comparar ambos en el mismo replay y reportar fills y comisiones maker/taker
  efectivas, no la intención de la orden. El YAML sin opt-in conserva el
  comportamiento anterior.

### Patrones adoptados de NautilusTrader 1.231.0

Referencias al código fuente de la versión instalada, relativas a `nautilus_trader/`:

| Patrón | Fuente y uso |
|---|---|
| `order_factory.limit(post_only=True, time_in_force=GTC)` y `reduce_only` | `common/factories.pyx:312` define los parámetros. `common/component.pyx:675` implementa la alerta `set_time_alert_ns` del reloj de simulación para el timeout. |
| `OrderRejected.due_post_only` | `model/events/order.pyx:2145`; `backtest/engine.pyx:5438–5448` marca la orden marketable rechazada. Entrada: no reintentar. TP: reenviar una LIMIT normal. |
| `MakerTakerFeeModel` | `backtest/engine.pyx:644` lo instala por defecto; `backtest/models/fee.pyx:67–111` calcula comisión por nocional y lado de liquidez. El reporte contabiliza los `OrderFilled` reales por leg. |
| `FillModel(prob_fill_on_limit=0)` | `backtest/models/fill.pyx:60,109`: probabilidad aplicada al toque; el default es `1.0`. Se fuerza `0` con `cross`. |
| `liquidity_consumption=True`, `queue_position=True` | Replay maker consume liquidez con ambas reglas; solo `cross` activa `queue_position`. Nautilus reinicia la prioridad al modificar una LIMIT. |
| Órdenes protectoras individuales | La fábrica ofrece `bracket()` (`common/factories.pyx:1193`), pero conservamos el patrón de ADR-0009: SL/TP1/TP2 individuales y cancelación de hermanas al cerrar la posición. `trading/strategy.pyx:1011` expone `modify_order(quantity=...)`; evita un cancel/replace al crecer el fill y mantiene post-only en la orden. |

### Binance y límites del modelo

En Binance USDⓈ-M, la semántica post-only es **GTX** (rechazar si tomaría
liquidez); no hay una combinación nativa **GTD + post-only**. GTC post-only con
cancelación gestionada por la estrategia es el modelo del replay, no una
promesa de que la cancelación llegue antes que un fill. La protección se envía
como órdenes separadas: no se presupone que los brackets sean atómicos en
Binance.

Replay maker empareja cada aggTrade con una cotización sintética del mismo
precio y tamaño, procesada justo antes. El matching usa la cotización, no la
actualización unilateral del libro que produce el TradeTick. Así se evita
reutilizar el lado opuesto obsoleto; el trade sigue alimentando los indicadores.
Los aggTrades y las cotizaciones sintéticas reconstruidas desde ellos no son
un libro L2. No observan el volumen delante, las cancelaciones ni el FIFO real;
una modificación puede perder prioridad en la cola del simulador. Ni siquiera
`cross` calibra la probabilidad de fill, la selección adversa o la latencia real.
Si la estrategia solo gana con `touch`, no se considera confiable.

En NautilusTrader 1.231.0 la cola de comandos usa `heappush` al insertar y
`pop(0)` al extraer. Una cancelación con más latencia que un envío puede
bloquear un stop de reemplazo. El CLI rechaza cualquier diferencia entre
`--insert-latency-ms` y `--cancel-latency-ms` en estrategias maker (exit 2);
`--latency-ms` sigue disponible. Esto no parchea Nautilus ni modela la cola
real del exchange.

## Carriles y consecuencias

- **Replay Nautilus fresco** (`nautilus_trade_fill`, sin caché) simula fills maker.
  En el carril nativo, el trailing usa solo el cierre de la vela en que abrió
  una entrada LIMIT; no usa extremos previos al fill. El addendum describe
  las salidas por vela y los demás carriles.
- **Replay compat** sin caché y el carril L2 experimental no admiten estos
  opt-ins maker. El soporte maker no cambia la superficie de hash de Cribado
  ni concede promoción.
- Menos órdenes pueden ejecutarse y la muestra de trades puede cambiar respecto
  de MARKET, incluso con las mismas señales. Comparar fill rate, remanentes,
  costos por leg y PnL neto antes de atribuir una mejora al costo maker.

### Resultado real (T7)

En Replay Nautilus con brackets nativos, para la candidata 3867, variante B
(TP1 0,8 %), del 2026-08-12 al 2026-10-26 (señales desde el 2026-08-26),
maker redujo las comisiones alrededor de un 40 % (de 3,93 a 2,36 USDT), pero el
PnL neto empeoró 0,20 USDT (de -0,6975 a -0,8981 USDT). Cuatro señales
vencieron sin fill y los fills parciales redujeron el tamaño de las operaciones
ganadoras. `cross` y `touch` dieron el mismo PnL: el resultado no depende del
supuesto optimista de `touch`.

Las comisiones no eran el problema principal y maker no volvió rentable a esta
estrategia. Es una estrategia y un período, no un veredicto general sobre maker.
Próximo paso sugerido: evaluar maker solo en candidatas cuyo edge bruto en
MARKET ya supere el costo maker de ida y vuelta. Ver el registro L22 en
[maker-execution](../../odd/tasks/maker-execution.md#log).

## Maker en todo el programa (2026-12-18)

[Maker everywhere](../../odd/tasks/maker-everywhere.md#specs) amplía el opt-in
`execution` sin cambiar el default MARKET:

- **Replay y Lab.** El selector **Regla de fill LIMIT** del Replay fresco envía
  `cross` (default) o `touch` al CLI; no cambia el matching de YAML sin opt-in
  maker. Ambos modelos de salida usan las mismas cotizaciones sintéticas con
  tamaño. Con `--legacy-bar-exits`, los checks de salida y trailing de la vela
  de entrada LIMIT solo usan precios desde el fill confirmado; la vela siguiente
  vuelve al OHLC completo. Con `tp_order: limit_post_only`, TP1/TP2 descansan
  como LIMIT reduce-only sobre cantidad confirmada, con un reenvío LIMIT normal
  ante rechazo post-only. SL, trailing y las demás salidas siguen al cierre de
  vela. Sigue vigente el drenaje de órdenes y exposición antes de reentrar y al
  fin de datos. Lab muestra `limit_entry` para entrada LIMIT y `limit_execution`
  para fills y comisiones maker/taker por pata. El Replay maker rechaza latencias
  distintas de inserción y cancelación (exit 2); usar `--latency-ms` común.
- **Cribado.** Evaluador, CLI y batch evalúan señales como MARKET con TP normal,
  sin reescribir el YAML. El resultado `SCREENING` es aproximado y marca
  `execution_ignored: maker`: no mide fills, equity, PnL ni WR maker. Lab
  muestra el motivo (`execution_note`) y el recuento `entry_signal_count` o
  la longitud de `entry_times`, en vez de métricas financieras vacías. Para
  medir PnL histórico se requiere Replay Nautilus fresco con el YAML maker.
- **Campaign.** Replay y WFO conservan los dos carriles exigidos (brackets
  nativos y `--legacy-bar-exits`). Cada Replay maker usa `cross` y los recibos
  exponen métricas maker donde corresponden. En la optimización pre-mint y el
  train de true WFO, Cribado no aplica prefiltro ni ranking financiero: la
  shortlist empieza por `p0000` y sigue el orden de grilla; decide Replay fresco.
- **Generator.** El operador elige MARKET o maker en cada corrida (offset,
  timeout y tipo de TP). La misma configuración se aplica a todas las
  candidatas sin cambiar el prompt ni el contrato estructurado del LLM.
  Cribado solo cuenta señales; la validación usa Replay fresco con `cross`.
- **Live.** Paper, testnet y mainnet admiten entrada LIMIT post-only (GTX en
  Binance): se solicita cancelar el remanente al vencer el plazo del reloj de
  estrategia, sin perseguir el precio ni reintentar como MARKET. La protección
  se dimensiona por cantidad confirmada. Paper/testnet admiten TP post-only
  con o sin `--native-brackets`; en Binance, redimensionar un `STOP_MARKET`
  nativo maker exige cancelar y reemplazar, no enmendar. Paper avisa que su
  Sandbox usa matching al toque con aggTrades, sin cotizaciones emparejadas,
  consumo de liquidez ni modelo de cola: solo sirve como diagnóstico. Mainnet
  mantiene los cinco gates fail-closed y dry-run por defecto, sin otra vía de
  armado. Rechaza `--native-brackets` y `tp_order: limit_post_only` antes de
  conectar. Antes de armar testnet o mainnet se comprueba que la cuenta no
  tenga posiciones ni órdenes abiertas (incluidas las condicionales) para
  BTCUSDT, incluso si la nueva estrategia es MARKET. También se comprueba
  el estado reconciliado al iniciar la estrategia; si está sucio o no puede
  verificarse, no se permiten entradas. No es un lock de cuenta.
- **Incidentes live maker.** Un rechazo definitivo de envío (por ejemplo,
  GTX, margen, nocional o precisión) termina la entrada incluso tras una
  alerta local de estado incierto. Un timeout de envío conserva el slot,
  consulta por ID de cliente y solicita cancelar el remanente si la orden
  se confirma. Si nunca fue aceptada localmente, solo el `-2013` de una consulta
  por ese ID después de terminar el envío y esperar `recvWindow + 1 s` prueba
  ausencia. Un error distinto, un reporte ausente o una cancelación inferida
  no liberan la barrera. Si no se puede conciliar, verificar la orden y la
  exposición en Binance antes de reiniciar. Si un flatten encuentra la
  posición plana con solo protección pendiente, informa esa condición y la
  deja al barrido existente; no inicia otra cancelación desde el watcher. El log de entradas
  bloqueadas registra cada causa una vez por ciclo. El backstop SL nativo
  no usa extremos anteriores al fill LIMIT en la vela de entrada. Al parar,
  el snapshot live conserva el ledger, incluidas filas `OPEN`, y marca
  `maker_cycle_undrained: true` si el ciclo no estaba drenado al iniciar la
  parada. No cambia la negativa de Replay a puntuar un ciclo ambiguo.
  Validación en testnet el 2026-12-28 con órdenes reales, LONG y SHORT: entradas
  cerca y lejos del precio, TP post-only, cortes de conexión y cierres con orden
  en reposo y con posición (`odd/tasks/event-trading-live.md`, L147 a L159). Prueba
  el manejo de órdenes, no la tasa de fills ni rentabilidad; mainnet sin validar.
- **Un solo cliente real y net/fill (run5).** Todos los carriles con venue real
  usan `RTBBinanceExecClientFactory` (también `bar_close` y maker), con registro
  único de fills ALGO, offset de reloj al conectar, deadlines de envío y
  consultas autoritativas. El `ALGO_UPDATE` del net `closePosition` (cantidad 0)
  se entrega a `PositionNet` o se ignora, nunca al parser de la librería. Si la
  orden y sus trades no coinciden porque llenó otra pata, se repite la consulta
  de la orden en el acto hasta 3 veces antes de volver al pace.
- **Cancelación rechazada como orden no abierta (T45/S31).** Si el venue
  responde `-2011` (o `-2013`) al cancelar una entrada LIMIT, la estrategia
  consulta esa orden por su `client_order_id` en el acto (peso 1) y aplica el
  resultado por la reconciliación existente: un fill total o parcial abre la
  posición y envía su protección; una cancelación o expiración libera el cupo.
  Los fallos transitorios reintentan con espera acotada. Mientras una entrada
  `bar_close` aceptada siga abierta se vuelve a consultar cada 1,5 s, también
  si el watcher reabrió el stream y lo cree vivo. Un `TRADE_LITE` que el
  cliente descarta (`use_trade_lite=false`) ya no cuenta como informe para la
  prueba de sordera. Al parar, una entrada LIMIT maker aún abierta entra en la
  regla S26: se pregunta, se protege si llenó y se cierra antes de terminar.

## Pendientes

1. Ampliar la comparación de `cross` y `touch` contra MARKET a otras candidatas
   reales, fuera de muestra y con estrés de latencia; revisar trades, no solo
   el resumen.
2. Calibrar book/queue/fills con L2 capturado y medir selección adversa, fills
   parciales, expiraciones y coste por leg; no extrapolar desde aggTrades.
3. Validar paper/testnet con trazas por orden: GTX/rechazos, carreras de
   cancelación, protección parcial y reconciliación. Antes de armar mainnet
   sigue haciendo falta la validación exigida por los gates y una decisión
   separada del owner.

Ver el [manual YAML](../../manual/MANUAL_YAML.md#execution-opcional) y la
[guía operativa](../NAUTILUS_BACKTESTER_USAGE.md#maker-limit-execution).
