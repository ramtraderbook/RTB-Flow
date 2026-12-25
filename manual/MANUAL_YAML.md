# Manual Completo — Cómo Escribir un YAML de Estrategia RTB-Flow v1.0

**Versión:** 1.0
**Fecha:** 2026-03-23
**Propósito:** Referencia línea por línea para escribir, entender y depurar archivos
YAML de estrategia para el motor de señales y el backtester.

---

## Índice

1. Estructura general del YAML
2. Campos de identidad (name, version, description, direction, enabled)
3. Configuración operativa (timeframe, cooldown, daily trades)
4. Market Modes permitidos (allowed_market_modes)
5. Condiciones de entrada — required_conditions + optional_conditions
6. Referencia completa de indicadores
7. Sistema de Convergencia (required + optional + convergence score)
8. Position Sizing basado en convergencia
9. Stop Loss (stop_loss)
10. Take Profit (take_profit, take_profit_2)
11. Condiciones de salida (exit_conditions)
12. Configuración de salidas avanzada (exit_config)
13. Tags
14. Ejemplo completo comentado línea por línea
15. Errores comunes y cómo depurarlos

---

## 1. Estructura General del YAML

Un archivo YAML de estrategia tiene esta estructura:

```yaml
# ── IDENTIDAD ──
name: "..."
version: "..."
description: "..."
direction: "..."
enabled: true/false

# ── CONFIGURACIÓN OPERATIVA ──
primary_timeframe: "..."
cooldown_seconds: N
max_daily_trades: N
execution:                     # Opcional; omitilo para conservar la ejecución estándar
  entry_order: market
  tp_order: limit
evaluation:                    # Opcional; omitilo para evaluar al cierre de vela 5m
  mode: interval               # "interval" (con interval_seconds) o "on_change"
  interval_seconds: 5          # solo con mode: interval; 0.5 o entero divisor de 300
  l2_update_ms: 500            # opcional intrabar: 100, 200, 300, 400 o 500 (default 500)

# ── CONTEXTO DE MERCADO ──
allowed_market_modes:
  - MODE_1
  - MODE_2

# ── CONDICIONES DE ENTRADA — SISTEMA DE CONVERGENCIA ──
required_conditions:           # TODAS deben cumplirse (AND)
  - module: "..."
    indicator: "..."
    timeframe: "..."
    operator: "..."
    value: N
    description: "..."

optional_conditions:            # N de M deben cumplirse
  min_required: N
  conditions:
    - module: "..."
      indicator: "..."
      ...

# ── CONDICIONES DE SALIDA (opcionales) ──
exit_conditions:
  - module: "..."
    indicator: "..."
    ...

# ── GESTIÓN DE RIESGO ──
stop_loss:
  type: "..."
  value: N

take_profit:
  type: "..."
  value: N

take_profit_2:
  type: "..."
  value: N

# ── SALIDAS AVANZADAS ──
exit_config:
  trailing:
    enabled: true/false
    ...
  tp1_close_pct: N
  context_invalidation: true/false
  max_hold_seconds: N

# ── POSITION SIZING — BASADO EN CONVERGENCIA ──
position_size:
  base_pct: N
  per_extra_optional: N
  max_pct: N

# ── ETIQUETAS ──
tags:
  - tag1
  - tag2
```

El archivo se guarda en `backend/signals/strategies/` con extensión `.yaml`.
El nombre del archivo no importa para el motor — lo que importa es el campo `name`
interno. Pero por convención usá el mismo nombre (ej: `mi_estrategia_long.yaml`
con `name: "mi_estrategia_long"`).

---

## 2. Campos de Identidad

### name (obligatorio)
```yaml
name: "sweep_continuation_short"
```
Nombre único de la estrategia. Es el identificador en logs, base de datos, y reportes.
- Debe ser único entre todas las estrategias cargadas
- Usar snake_case, sin espacios
- Incluir la dirección en el nombre (\_long / \_short) para claridad
- Máximo ~50 caracteres recomendado

### version (obligatorio)
```yaml
version: "2.0"
```
Versión para tracking de cambios. El motor no la usa para lógica — es puramente
informativa. Incrementar cuando cambiás parámetros para saber qué versión corrió.

### description (obligatorio)
```yaml
description: "Short post-sweep con burst agresivo confirmando continuación bajista"
```
Descripción legible de la tesis de la estrategia. Aparece en logs y en el frontend.
Escribir en 1-2 líneas qué fenómeno de mercado explota la estrategia.

### direction (obligatorio)
```yaml
direction: "LONG"    # Comprar primero, vender después (apuesta alcista)
direction: "SHORT"   # Vender primero, comprar después (apuesta bajista)
```
La dirección es fija por estrategia. Si querés operar LONG y SHORT, creá dos YAMLs
separados (ej: `mi_estrategia_long.yaml` y `mi_estrategia_short.yaml`).

El motor usa la dirección para:
- Calcular SL/TP (LONG: SL abajo, TP arriba. SHORT: SL arriba, TP abajo)
- Filtrar por Market Mode en la dirección correcta (TRENDING_BULLISH permite LONG, bloquea SHORT)

### enabled (obligatorio)
```yaml
enabled: true     # La estrategia se evalúa y puede generar señales
enabled: false    # La estrategia se ignora completamente
```
Útil para deshabilitar temporalmente sin borrar el archivo.

---

## 3. Configuración Operativa

### primary_timeframe (obligatorio)
```yaml
primary_timeframe: "5m"     # Scalping — evalúa cada 5 minutos
primary_timeframe: "15m"    # Intradía corto
primary_timeframe: "1h"     # Intradía largo
primary_timeframe: "4h"     # Swing (no recomendado en RTB-Flow)
```
Define el horizonte temporal de la estrategia. Afecta:
- La frecuencia esperada de señales (5m genera más trades que 1h)
- La calibración interna de algunos indicadores

**Para RTB-Flow (scalping/intradía):** Usar "5m" o "15m". El sistema está
optimizado para estos timeframes.

### cooldown_seconds (obligatorio)
```yaml
cooldown_seconds: 300     # 5 minutos entre señales de la misma estrategia
cooldown_seconds: 600     # 10 minutos
cooldown_seconds: 60      # 1 minuto (muy agresivo)
```
Después de generar una señal (entrada o salida), la estrategia no puede generar
otra durante este tiempo. Evita re-entradas rápidas después de un SL.

**Recomendación:** 300s (5 min) para scalping 5m. 600s (10 min) para 15m.

**Default por modo de evaluación:** si `cooldown_seconds` se omite, `bar_close`
(o sin bloque `evaluation`) usa 300 s; `evaluation.mode: interval` y
`evaluation.mode: on_change` usan 1 s (el default del ejemplo de Nautilus
`min_seconds_between_triggers`). Un valor explícito en el YAML, incluido 0 o
300, siempre gana. `max_daily_trades` no cambia: su default sigue siendo 10.

### max_daily_trades (obligatorio)
```yaml
max_daily_trades: 10      # Máximo 10 operaciones por día
max_daily_trades: 5       # Conservador
max_daily_trades: 20      # Agresivo
```
Límite duro de trades por día (00:00 UTC se reinicia). Protege contra
estrategias que generan demasiadas señales en condiciones de alta volatilidad.

### evaluation (opcional)

Controla **cuándo se evalúan las entradas** de la estrategia. Omitir el bloque (o
usar `mode: bar_close`) conserva el comportamiento histórico: evaluación al cierre
de cada vela de 5 minutos. `interval` y `on_change` funcionan hoy en
backtest/Replay Nautilus y en live paper (fills simulados Sandbox) y `--testnet`
simulado (datos de testnet, mismos fills simulados; API `mode=testnet` agrega
solo `--testnet`), con native brackets automáticos y el stream de cotizaciones
real; el runner avisa que los activó. La **ejecución real en testnet**
(`--testnet-exec`, toda abreviatura de argparse y el supervisor) está cerrada
para `interval`/`on_change` y `limit_fok`/`limit_ioc` hasta verificar T8: exit 2
antes de red/nodo con el mensaje "intrabar execution on testnet is closed until
the pending protection work (T8) is verified; use paper." `bar_close` en
testnet-exec no cambia. Cribado y mainnet los rechazan fail-closed; mainnet
rechaza `interval`/`on_change` y `limit_fok`/`limit_ioc` con exit 2 antes de
cualquier red o nodo, en CLI, API y supervisor.

```yaml
evaluation:
  mode: interval              # "bar_close" (default) | "interval" | "on_change"
  interval_seconds: 5         # obligatorio con mode: interval; 0.5 o entero >= 1 divisor de 300
  l2_update_ms: 500           # opcional en interval/on_change; 100, 200, 300, 400 o 500 (default 500)
```

- **L2 depth en paper (S7):** una estrategia `interval`/`on_change` puede exigir
  cualquiera de los doce actores depth del Módulo 3.2 en **paper** con
  `--allow-screening-depth-live` (sin la flag el launcher rechaza antes de red o
  nodo; testnet/mainnet rechazan los once actores no-Layering aunque esté la
  flag; el comportamiento previo de Layering fuera de paper no cambia). El libro
  público de la sesión alimenta los actores raw a 100 ms y a los bucketed con un
  snapshot por segundo construido con el mismo bucketing `$100`/orden/rango/mark
  price del recorder; los actores corren antes que la estrategia en el loop del
  nodo. Gaps/reseed/desconexión/stale/REST failure retienen o limpian las claves
  a `None`, bloquean entradas, conservan la protección/salidas de posiciones
  abiertas y recuperan con un libro válido. Sigue siendo SCREENING-only, no
  promovible. El snapshot bucketed exige mark price presente y fresco (edad
  máxima 10 s respecto del timestamp del snapshot; `markPrice@1s` en la ruta
  `/market`, depth en `/public`): si falta o está viejo, solo se bloquean las
  estrategias que leen claves bucketed (las raw-only siguen andando) y el estado
  `depth_feed` lo nombra (`entry_block_reason` p. ej. `mark_price_missing`).
  Ejemplo mínimo de condiciones (una raw y una bucketed):

```yaml
evaluation:
  mode: on_change
required_conditions:
  - module: depth
    indicator: layering_signal      # raw-L2 100 ms
    operator: "!="
    value: "NONE"
    description: layering raw
  - module: depth
    indicator: dom_mid_price        # bucketed 1 s (recorder $100 + mark price)
    operator: ">"
    value: 0
    description: DOM mid price
```

- `mode: bar_close` (o bloque ausente): evalúa solo en `on_bar(5m)`, con precio de
  `ohlcv_close` y sin cambios en los archivos de resultado. `max_hold_seconds`
  sigue evaluándose solo al cierre de vela 5m, como siempre. Un `evaluation.mode`
  ausente o inválido lista `bar_close`, `interval` y `on_change` entre los
  valores esperados (S31).
- `mode: interval`: evalúa entradas desde ticks de aggTrade en la grilla UTC de
  `interval_seconds`, una vez por paso (el primer trade en cada paso; los pasos sin
  trade se saltean), con `now_ms` = timestamp del trade y precio = precio de ese
  trade. Las salidas de precio (SL/TP/trailing) son órdenes nativas intrabar.
  En `interval` y `on_change` se evalúan en la grilla de la estrategia (también
  con mercado silencioso en live por el timer de T17): `max_hold_seconds`,
  trailing (todos los tipos: structure/percentage/breakeven) y `exit_conditions`
  YAML, en ese orden y con una sola acción por paso. El trailing sigue cada
  trade en memoria y mueve el stop en el venue solo a favor, por ≥ 1 tick y
  como máximo una vez por segundo de tiempo de exchange (misma regla en Replay
  y live); en live manda primero el nuevo STOP_MARKET y cancela el viejo tras su
  aceptación (S12). `context_invalidation` y `tape_exhaustion` siguen al cierre
  de vela 5m. `bar_close` no cambia; con brackets nativos en live el trailing de
  `bar_close` se sigue aplicando solo al cierre de vela (comportamiento actual).
  En el cierre de la vela de entrada, el trailing, los chequeos de precio del
  ExitManager, los extremos MTM y el chequeo de liquidación solo usan precios
  desde el fill de entrada en adelante (sin wicks previos). **Excepción por
  diseño:** los `exit_conditions` YAML comparan indicadores del registry tal
  como se publican y no se recortan por posición; los indicadores de vela como
  `ohlcv_5m_high`/`ohlcv_5m_low` incluyen precios anteriores a la entrada dentro
  de la vela de entrada. Los indicadores nunca se recortan por posición: elegí
  indicadores cuya definición coincida con la intención. El funding y la
  liquidación siguen anclados a la vela de 5m; `exit_decision_ms` es un
  marcador de vela, no el timestamp del fill (`exit_fill_time_ms` es el fill).
  El `cooldown_seconds` default es 1 s en `interval` y `on_change`; un valor
  explícito siempre gana y `bar_close` conserva 300 s. El límite diario mantiene
  su default de 10. `l2_update_ms` fija el throttle de publicación de
  `LayeringActor`: 100 publica cada muestra raw-L2 de 100 ms, 500 (default)
  conserva el comportamiento existente byte-idéntico; 100, 200, 300, 400 y 500
  son los únicos valores válidos y solo se aceptan en `interval`/`on_change`
  (en `bar_close` se rechazan).
  Mantiene los mismos guards que el cierre de vela: warm-up válido de
  `ohlcv_close`, sin liquidation halt, ventana `--signal-start` (el fin se
  deriva de `--to`), posición/exit in-flight, cooldown y límite diario. Una
  entrada MARKET decidida en un trade se envía en un trade posterior y nunca se
  llena contra el trade que produjo la decisión; el precio de evaluación sigue
  siendo el del trade disparador (S24). En live paper (y `--testnet` simulado), la estrategia se
  suscribe al stream de cotizaciones real (el venue tiene best bid/ask real), usa
  solo tiempo de evento del exchange, ignora cotizaciones anteriores al último
  trade procesado, reintenta el stop pendiente en la siguiente cotización fresca
  y activa native brackets automáticamente (el run lo informa); una entrada MARKET
  diferida se envía en el siguiente trade y una `limit_fok`/`limit_ioc` en la
  siguiente cotización o trade.
- `mode: on_change`: evalúa en el trade donde cambia alguna clave usada por las
  condiciones de entrada. No acepta `interval_seconds`; acepta únicamente
  `l2_update_ms` opcional (mismos valores y default 500 que `interval`).
  - **Conjunto observado (watched set):** toda clave de registry que leen las
    condiciones de entrada de la estrategia (required y optional, todos los
    lados/estrategias cargadas), **ambos operandos**: el izquierdo
    (`indicator` + `timeframe`) y, si la condición compara contra otro
    indicador, el derecho (`value_indicator` + `value_timeframe`), resueltos
    exactamente igual que en la evaluación de entrada: base antes de la
    notación con punto y sufijo `_{tf}` si el operando declara timeframe. Se
    calcula una sola vez, de forma determinística, sin lista YAML que mantener.
    Las `exit_conditions` **no** se observan.
  - **Disparo:** en cada tick de trade, después de que los actores procesaron
    ese trade, la estrategia compara el valor actual en el registry de cada
    clave observada contra el valor recordado del tick anterior. Si al menos una
    difiere, corre **una** evaluación de entrada con `now_ms` = timestamp de ese
    trade y precio = precio de ese trade (mismo S4 que interval), y luego
    recuerda los valores actuales. Antes del primer trade no hay nada recordado,
    así que el primer trade evalúa. `None` es igual a `None`; `NaN` es igual a
    `NaN`; cualquier otra diferencia de valor o de tipo es un cambio. Como
    máximo una evaluación por tick. `max_hold_seconds` se evalúa aparte de los
    cambios, sobre una rejilla de **500 ms de tiempo de exchange de trades**
    (el primer trade de cada celda; no depende de la cantidad de cotizaciones o
    snapshots que entregue cada feed, así que Replay y live coinciden sobre el
    mismo stream de trades). En live, si el mercado queda silencioso, el timer
    de T17 evalúa el vencimiento con el reloj de exchange y cierra una sola vez
    por el mismo camino nativo (`max_hold_time`); el reloj arranca en el fill de
    entrada y cubre el remanente tras TP1 parcial. En la misma grilla de 500 ms
    se evalúan el trailing y las `exit_conditions` YAML (después del time stop y
    del nivel de trailing cruzado, antes de mover el stop, una acción por paso);
    `context_invalidation` y `tape_exhaustion` siguen al cierre de vela 5m. El
    cierre de vela 5m hace todo lo de hoy
    salvo llamar a la evaluación de entrada; una clave que solo cambia al
    cierre de vela se detecta en el primer trade posterior al cambio. Aplica los
    mismos guards que `mode: interval` (warm-up, sin liquidation halt, ventana
    `--signal-start`, posición/exit in-flight, cooldown y límite diario) y el
    mismo recorte de la vela de entrada desde el fill (con la excepción
    documentada de `exit_conditions`). Un cambio bloqueado por cualquier guard
    distinto de que las condiciones de entrada de la estrategia sean falsas
    (warm-up, liquidation halt, ventana de señales, posición abierta o exit
    in-flight, cooldown, límite diario, gate macro / market-mode) queda pendiente
    por estrategia y se reintenta en los trades siguientes con el timestamp y el
    precio de cada trade hasta que deja de estar bloqueado; entonces se evalúa
    una vez y se limpia. Condiciones de entrada falsas limpian la evaluación
    pendiente (ya se evaluó), y un reintento pendiente junto con un cambio nuevo
    en el mismo trade producen una sola evaluación. Un rechazo de la entrada antes
    de enviar la orden (sizing / qty no positiva o redondeada a cero, mínimo
    notional, gate de ejecución, latch de inicio nativo o bloqueo por orden
    protectora abierta, halt por overfill no recuperado, rechazo del plan limit o
    fallo de envío) también mantiene el cambio pendiente y se reintenta en el
    siguiente trade; su línea de log y cualquier contador de rechazo se emiten una
    vez por cambio pendiente, no en cada reintento. Una vez enviada la orden, el
    cambio se consume aunque el venue después la rechace o cancele. Una condición
    sobre una clave que cambia continuamente (por ejemplo un VWAP refrescado cada
    250 ms) hace que este modo evalúe a la cadencia de refresco de esa clave.
  - **Evento de snapshot de profundidad:** si el conjunto observado incluye
    claves publicadas por actores del Módulo 3.2 depth, `mode: on_change`
    también corre la misma comparación cuando llega un snapshot de libro:
    `RawL2Snapshot` para actores raw-L2 (Layering/Pulling/Spoofing/Flipping/
    LTHT/PassiveAbsorption/PayMovement/Refreshing) o `BucketedDepthSnapshot`
    para los bucketed DOM, WALLS, STACKING y EXHAUSTION. La clase de dato se
    deriva una vez del mapeo clave→actor del planificador (sin lista de claves
    a mano); la suscripción y las retenciones por gap incluyen las claves depth
    del operando derecho (`value_indicator` + `value_timeframe`), resueltas con
    el mismo mapeo. Una estrategia sin clave depth observada no se suscribe a
    nada. En modos intrabar (`interval`/`on_change`) los actores raw-L2 y la
    estrategia reciben la misma vista acotada del libro que en Replay: los N
    niveles más cercanos al touch por lado (default 500; opción
    `--l2-depth-levels N`, 1–100000, mismo nombre en Replay y live; declarada en
    `metrics.json` como `raw_l2_book_view` y en el snapshot live bajo
    `depth_feed.book_view`). El libro almacenado en live sigue lo que la sesión
    necesita: solo actores raw en intrabar mantiene `4 * N` niveles por lado;
    cualquier actor bucketed (solo o con raw) mantiene una banda de precio de
    `$4,000` por lado (`20 * $100` buckets + margen de `$2,000`, anclada al
    extremo de touch por lado para no descartar el lado que el precio deja y
    puede necesitar al volver, con tope patológico de 100.000 niveles por lado,
    acotada por precio y no por cantidad de niveles, independiente de N);
    `bar_close` queda sin acotar. El seed REST trae hasta 1000 niveles por lado,
    así que las claves bucketed de profundidad quedan bloqueadas para entradas
    (`state: bucketed_warming_up`, `entry_block_reason: bucketed_warming_up`,
    progreso en `bucketed_warmup` y `bucketed_warmup_progress`) hasta tener 20
    buckets no vacíos por lado y 300 s de tiempo de exchange con libro válido
    desde el seed o reseed (~92% de la cantidad de buckets del libro completo a
    los 5 min); `status()` es solo lectura. Al completarse la cobertura la
    historia de los actores con ventana se reinicia desde el libro completo y
    las claves de stacking esperan la ventana de 300 s
    (`bucketed_window_warming_up`; espera total DOM/walls/exhaustion 300 s,
    stacking 600 s). `dom_mid_price` queda exento (solo mark price), las
    estrategias solo-raw no se bloquean y una posición abierta conserva sus
    salidas; un reseed reemplaza el libro anterior como el recorder de Data.
    `book_view.may_differ_from_replay` declara cuándo niveles sin cambios fuera
    del seed pueden hacer que la vista live difiera de Replay. `bar_close`
    conserva su feed anterior. La
    comparación corre solo después de que todos los actores depth procesaron el
    mismo snapshot (Nautilus inicia actores antes que estrategias; fijado por un
    test con `BacktestEngine` real). `now_ms` es el `ts_event` del snapshot y el
    precio de evaluación es el del último trade ya procesado, nunca un trade
    posterior ni un precio de libro. Antes del primer trade no se evalúa y el
    cambio queda pendiente. Solo `RawL2Snapshot` lleva los flags `gap`,
    `no_data` y `reseed`; `BucketedDepthSnapshot` no tiene ninguno y su formato
    no cambia. Un snapshot marcado no dispara por sí solo una evaluación. Hasta
    que los actores raw-L2 que alimentan una clave retenida publiquen de nuevo
    desde un libro válido, las claves depth raw-L2 quedan fuera de la
    comparación y conservan sus valores recordados pre-gap; las claves de otras
    fuentes (claves depth bucketed y claves no-depth) se siguen comparando,
    también en trades durante el gap. Mientras cualquier clave depth de una
    estrategia esté retenida, esa estrategia no se evalúa: un cambio en sus
    otras claves queda pendiente hasta que el libro sea válido de nuevo. Los
    cambios pendientes completados siguen pendientes mientras su estrategia
    observe una clave retenida. Cuando los actores raw-L2 relevantes publican
    desde un libro válido, la comparación se reanuda contra los valores
    pre-gap, así un cambio a través del gap se evalúa una sola vez y los
    valores que los actores limpiaron nunca cuentan como cambio. El throttle
    de publicación de 0,5 s de tiempo simulado de LAYERING, DOM, WALLS,
    STACKING y EXHAUSTION hace que un actor con throttle pueda saltear el primer
    snapshot válido después de un gap; la retención raw-L2 continúa hasta que
    ese actor publica valores válidos (los actores raw sin throttle esperan su
    propio estado de publicación válida), así el valor aún limpiado en el
    registry nunca se trata como cambio. Una entrada MARKET evaluada desde un snapshot se envía en
    el siguiente tick de trade y se llena ahí; el recorte de la vela de entrada
    sigue arrancando en ese fill. El stop, el target, la cantidad y el mínimo
    notional se toman de la decisión del snapshot y no se recalculan en el
    siguiente trade, así un salto de precio puede abrir más allá de un stop o
    target ajustados; si el siguiente trade ya está más allá del stop de
    decisión, la posición se cierra a mercado en el siguiente trade posible y se
    registra como `stop_loss` (S26), nunca queda abierta sin stop. La ventana de
    señales se chequea primero con el timestamp
    propio del snapshot y otra vez en el trade que envía la orden. Con latencia
    de venue mayor que cero, la latencia cuenta desde el tick de trade que envía
    la orden diferida, no desde el snapshot. El L2 crudo se muestrea cada
    100 ms; DOM, WALLS, STACKING, EXHAUSTION y LAYERING publican con throttle de
    0,5 s de tiempo simulado, así que la comparación ve sus valores
    post-throttle. Depth sigue siendo SCREENING-only: sin fidelidad de
    cola/fill, no Cribado, no live, no promoción.
- **Sin fill en el trade de decisión (S24) y re-chequeo diferido (S25):** en
  `interval` y `on_change`, una entrada MARKET decidida en un trade (o en un
  snapshot) se envía en un trade posterior y nunca se llena contra el
  trade/snapshot que produjo la decisión; el precio y timestamp de la
  evaluación siguen siendo los del evento de decisión. Antes de enviar una
  entrada diferida se re-chequean los guards de entrada y se rechaza si alguna
  clave depth observada por la estrategia está retenida por un gap S21; el
  rechazo no deja posición, señal, cooldown ni cuenta diaria, y en `on_change`
  el cambio queda pendiente y se reintenta cuando la clave retenida se libera.
  Cada entrada cuenta para el día UTC en que se envía: una entrada diferida
  decidida en el último trade de un día UTC ocupa su cupo diario en el día nuevo
  al enviarse. Si el día nuevo no tiene cupo disponible, la entrada diferida se
  rechaza y se reembolsa antes de enviar; un reembolso nunca deja un contador
  negativo ni toca el cupo de otro día UTC. Esta regla de cupo diario por día de
  envío aplica solo a los modos intrabar; `bar_close`, live y maker no cambian.
  En `interval` y `on_change`, un fill cuyo timestamp coincide con el cierre de
  una vela entregada después también se recorta como cualquier vela de entrada
  (S30); esa vela y la siguiente quedan recortadas desde el fill, de modo que
  ningún trade de esa frontera anterior al fill entra en los extremos de la
  vela siguiente (S35). Los modos `bar_close`/default conservan su comparación
  estricta.
- **Sin posición sin protección (S26) y orden de la alimentación (S33):** en
  `interval` y `on_change`, el replay entrega cada trade con su cotización
  sintética inmediatamente antes (el mismo orden que ya usa maker), y la
  estrategia rechaza estas modalidades si la alimentación no tiene ese orden.
  Por eso el venue nunca tiene una cotización anterior al último trade
  procesado y no recibe, después de una entrada, la cotización de un trade
  previo: ningún stop, target o entrada se llena a un precio que ningún trade
  desde el fill imprimió. Tras el fill de una entrada el venue debe aceptar su
  stop nativo, o la posición se cierra a mercado en el siguiente trade posible
  y se registra como salida `stop_loss`. El stop que se usa para chequear y para
  la orden es el mismo trigger redondeado al tick del instrumento (S34); un
  stop redondeado en o más allá del mercado cuenta como pasado y la posición se
  cierra en el siguiente trade como `stop_loss`. Los take-profit se arman solo
  después de aceptado el stop. Un stop rechazado por estar en el mercado vuelve
  a esa misma decisión en vez de cerrar a ciegas. Si el mercado ya pasó el
  stop, la posición se cierra a mercado en el siguiente trade posible, nunca
  queda abierta sin stop; un cierre por stop programado bloquea las salidas
  evaluadas en el cierre de vela 5m (salvo una liquidación real) y se registra
  una sola vez como `stop_loss` en el siguiente trade. Si un envío de cierre
  programado falla o lanza una excepción antes de despachar, no deja la
  estrategia creyendo que hay un cierre en vuelo: se reintenta en el siguiente
  trade (S36). Si los datos terminan antes de otro trade, la posición se cierra
  como `END_OF_DATA`.
  **Tocar un target no es un fill (S28):** mientras el stop de una entrada
  intrabar no fue aceptado por el venue, cada trade procesado desde el fill en
  adelante se chequea contra el stop, sin importar qué targets se tocaron antes
  (tocar un target nunca suprime el chequeo de stop pasado). Si el stop fue
  pasado y el venue no lo aceptó, la posición se cierra a mercado en el
  siguiente trade como `stop_loss`, una sola vez; solo una orden de target
  ejecutada cuenta como salida de target. Un stop aceptado después de programar
  o enviar un cierre se cancela en vez de armar take-profits, para que nunca
  duplique ni revierta la salida. Un cierre programado no se pierde mientras
  otra salida está en vuelo ni si su envío es rechazado: se reintenta en el
  siguiente trade. Una orden de cierre en vuelo rechazada o parcialmente
  ejecutada conserva su estado pendiente para reintento (la posición no se trata
  como plana antes de tiempo), y un resize de stop rechazado tras un TP1 parcial
  deja el remanente en su stop con una sola salida completa y sin reversión.
  Este camino aplica a `interval`/`on_change` en Replay y live; el modo
  default/bar-close y maker no cambian. En live, un stop rechazado como
  inmediatamente disparable (p. ej. Binance -2021) cierra a mercado si un trade
  procesado pasó el stop; si solo lo rechazaría una cotización atrasada, espera
  una cotización fresca sin cerrar.
  **Eventos de una posición anterior (S37):** en `interval`/`on_change` Replay y
  live (nunca en `bar_close` ni maker), un rechazo, denegación,
  cancelación, expiración o fill de una orden de una posición anterior (entrada,
  stop, TP1, TP2 o cierre) se decide por su `client_order_id` y nunca hace
  rollback, refund, ni pierde el tracking de una entrada nueva; señales,
  entradas llenadas y posiciones seguidas coinciden. Si un fill ignorado deja la
  posición del venue distinta de la seguida, no se descarta en silencio: se
  reconcilia cerrando el exceso con una orden a mercado.
- Límites fail-closed de `mode: interval` y `mode: on_change` (mismos límites):
  Replay Nautilus y live paper (`--testnet` simulado incluido;
  `--execution-mode nautilus_trade_fill`; `compat_fixed_slippage` y
  `nautilus_l2_fill` rechazados), no Cribado/cache (tampoco en batch paralelo,
  que rechaza todo el lote antes de abrir cache o workers), no testnet real
  (`--testnet-exec` cerrado hasta T8) y no mainnet; admite `execution.entry_order: market`, `limit_fok` o
  `limit_ioc` (rechaza ejecución maker `entry_order: limit` y
  `tp_order: limit_post_only`) y exige brackets nativos en Replay; en live
  paper (y `--testnet` simulado) los native brackets se activan automáticamente
  y se avisa en el run (`--legacy-bar-exits` rechazado). `limit_fok`/`limit_ioc`
  se rechazan en `bar_close`, Cribado, compat, `nautilus_l2_fill`, testnet real
  (`--testnet-exec`, cerrado hasta T8) y mainnet (no en paper ni `--testnet`
  simulado) con un mensaje que nombra la estrategia y la orden. La propia estrategia rechaza el modo
  intrabar antes de cualquier evaluación si `execution_mode` no es
  `nautilus_trade_fill` o falta `backtest_config` (S27), así un caller que no
  pasa por el CLI no puede correrlo sobre otro modelo de fill. La estrategia
  también rechaza los modos intrabar si la alimentación Replay no entrega el
  par cotización-antes-de-trade (S33). Cargar un
  directorio completo es tolerante a estrategias con distinto `evaluation`
  (S32); si esas estrategias se van a correr juntas en un mismo motor, la
  configuración mixta sigue fallando con un error claro antes de cualquier
  evaluación.
  - **Comparaciones con lag / `only_at_close` rechazadas dentro de la vela:**
    `value_lag_evaluations` y `only_at_close` mantienen su significado
    documentado solo en evaluación al cierre de vela (`mode: bar_close`):
    dependen de la secuencia de evaluaciones 5m y de una vela completa en un
    cierre UTC exacto del timeframe. En `mode: interval` y `mode: on_change` una
    condición de entrada con cualquiera de esos campos se rechaza fail-closed
    con un error claro (estrategia, modo y campo) al cargar/validar y en
    runtime antes de evaluar. Las comparaciones `value_indicator` +
    `value_timeframe` sin esos campos sí se permiten y se evalúan dentro de la
    vela.
- Cualquier otra forma o valor (bloque no mapping, clave desconocida, modo
  desconocido, `interval_seconds` ausente/0/negativo/no divisor de 300/no es
  0.5 ni entero, `interval_seconds` con `mode: on_change`, `l2_update_ms`
  fuera de 100..500 o no entero o usado con `mode: bar_close`, claves
  duplicadas dentro de `evaluation`, `evaluation` duplicado en el nivel
  superior o duplicado de `evaluation` o de sus claves provisto vía merge a
  cualquier profundidad
  (incluidos merges `<<` anidados y listas de merge), o claves de merge `<<`
  dentro de `evaluation`) falla al cargar la estrategia con un error claro; nunca
  se ignora en silencio. Los aliases YAML simples que no crean duplicados siguen
  funcionando. La validación de YAML de la API, los caminos manuales/guardado
  del Generator y la ingesta de YAML crudo de Campaign aplican el mismo chequeo
  de texto crudo que el loader de archivos para duplicados/merges de `evaluation`
  (S29). La validación manual del Generator además parsea y valida el contenido de
  `evaluation` con el parser del loader, devolviendo HTTP 400 con su mensaje ante
  una forma o valor inválido; como esos caminos manuales corren en Cribado,
  rechazan una estrategia válida con `evaluation.mode: interval` u `on_change`
  antes de correr, con un mensaje que nombra el modo e indica que requiere un
  fresh Replay Nautilus. Un YAML sin `evaluation` (o con `bar_close`) se comporta
  como antes.
- Un run interval registra `evaluation_mode: interval`,
  `evaluation_interval_seconds` (0.5 se reporta como 0.5; los enteros siguen
  siendo enteros) y `evaluation_l2_update_ms` en `metrics.json`; un run
  `on_change` registra `evaluation_mode: on_change`,
  `evaluation_l2_update_ms` (sin `evaluation_interval_seconds`); el path
  default/bar_close no agrega claves y sigue byte-idéntico.
- **Precio siempre disponible y guards ruidosos (S11):** el planeamiento compartido
  incluye `OHLCVActor` en toda estrategia y modo, incluso con
  `macro_entry_gate_enabled: false` y condiciones solo depth/orderflow, sin cambiar
  los números de cobertura ni los planes existentes que ya lo tenían. Si las
  evaluaciones de entrada se intentaron y un guard bloqueó todas (precio faltante,
  warm-up/freshness, ventana de señal, liquidation halt, posición, cooldown, cupo
  daily, etc.), se emite un único WARNING al detener (en vivo, una vez por
  sesión tras 60 s de tiempo de exchange) nombrando el guard dominante y
  `metrics.json` agrega `entry_evaluations_attempted`,
  `entry_evaluations_allowed`, `entry_evaluations_blocked_by_guard` y
  `entry_evaluation_dominant_guard` solo en ese caso anormal; los runs normales no
  cambian.

### execution (opcional)

> Ver también los límites de `evaluation.mode: interval` y
> `evaluation.mode: on_change` arriba: admiten entrada MARKET o taker LIMIT
> `limit_fok`/`limit_ioc`, exigen brackets nativos y rechazan maker
> (`entry_order: limit` o `tp_order: limit_post_only`) y `--legacy-bar-exits`.

Configuración de órdenes del Motor Nautilus. Omitir el bloque, o usar
`entry_order: market` y `tp_order: limit`, conserva el comportamiento estándar.

| Campo | Default | Valores y efecto |
|---|---|---|
| `entry_order` | `market` | `market`, `limit`, `limit_fok` o `limit_ioc`. `limit` es LIMIT **post-only** GTC maker. `limit_fok` y `limit_ioc` son LIMIT taker (`post_only=False`) con TIF FOK/IOC y precio peor aceptable (`max_slippage_bps`); solo válidos con `evaluation.mode: interval` o `on_change` y `nautilus_trade_fill`. |
| `entry_offset_bps` | `0` | Número finito entre `0` y `1000` (inclusive; 1000 bps = 10 %). Solo con entrada `limit`: distancia pasiva en bps respecto al precio de la señal (1 bps = 0,01 %). No se acepta junto a `limit_fok`/`limit_ioc`. |
| `entry_timeout_seconds` | Sin valor | Entero de `1` a `18446744073`, obligatorio con `entry_order: limit`. Solicita cancelar el remanente al vencer el plazo del reloj de la estrategia desde el envío; no persigue el precio ni reintenta con una MARKET. No se acepta junto a `limit_fok`/`limit_ioc` (FOK/IOC son inmediatas). |
| `max_slippage_bps` | Sin valor | Número finito entre `0` y `1000` (inclusive; 1000 bps = 10 %), obligatorio con `entry_order: limit_fok` o `limit_ioc` y rechazado en `market`/`limit`. Es el precio peor aceptable: para LONG se calcula sobre el precio de decisión `× (1 + bps/10.000)` y se redondea hacia abajo al tick; para SHORT `× (1 − bps/10.000)` y se redondea hacia arriba al tick. Así un fill nunca es peor que el peor precio declarado, tampoco tras el redondeo al tick. |
| `tp_order` | `limit` | `limit` o `limit_post_only`. Con brackets nativos, TP1/TP2 son LIMIT reduce-only. Con salidas por vela solo `limit_post_only` coloca esos TP en el venue. Si el venue los rechaza por cruce, se reenvían una sola vez (mismo precio y cantidad) sin post-only. El stop-loss conserva el comportamiento del carril elegido. |

Ejemplo LONG — con referencia `50.000,04` USDT y tick de `0,1`, compra
al `50.000,04 × (1 − 10/10.000)`, redondeado hacia abajo a `49.950,0`:

```yaml
direction: "LONG"
execution:
  entry_order: limit
  entry_offset_bps: 10
  entry_timeout_seconds: 45
  tp_order: limit_post_only
```

Ejemplo SHORT — con la misma referencia y tick, vende al
`50.000,04 × (1 + 10/10.000)`, redondeado hacia arriba a `50.050,1`:

```yaml
direction: "SHORT"
execution:
  entry_order: limit
  entry_offset_bps: 10
  entry_timeout_seconds: 45
  tp_order: limit
```

**El default sigue siendo 0 bps.** Con spread sintético cero, el bid coincide
con el ask: si el redondeo deja el precio de entrada en ese nivel, la LIMIT
tomaría liquidez y normalmente se rechaza por post-only. Para un experimento
maker útil, elegí un offset positivo cuyo precio redondeado quede del lado
pasivo. Eso no garantiza aceptación ni fill.

Con un SL, el precio LIMIT ya redondeado debe quedar estrictamente por encima
del SL para LONG, o estrictamente por debajo para SHORT. Con brackets nativos
también debe quedar estrictamente de ese lado del trigger cuantizado por el
instrumento, que puede coincidir con la LIMIT aunque el SL original no coincida.
La LIMIT redondeada también debe ser positiva y estar dentro del rango de
precios del instrumento. Si falla alguna de estas comprobaciones o si el
tiempo de simulación más el timeout supera el máximo de nanosegundos del reloj
(`2^64 - 1`), la estrategia avisa y no envía la orden ni consume cupo o cooldown.

Una entrada rechazada por post-only no abre posición. El primer fill confirmado
consume el cupo diario e inicia el cooldown. Si vence una orden parcialmente
ejecutada, solo se cancela el remanente; la posición y sus salidas se dimensionan
sobre la cantidad confirmada.
### Entradas taker LIMIT FOK/IOC (`limit_fok`, `limit_ioc`)

Ejemplo LONG con `max_slippage_bps: 10` sobre precio de decisión `50.000,0`
y tick `0,1`: el peor precio declarado es `50.050,0` (redondeado hacia abajo) y
la orden es LIMIT BUY FOK a ese precio. Si el precio se movió por encima al
llegar la orden, el venue la mata sin abrir posición.

```yaml
direction: "LONG"
evaluation: {mode: interval, interval_seconds: 1}
execution:
  entry_order: limit_fok
  max_slippage_bps: 10
```

Semántica y garantías:

- La orden se envía en Replay en la **cotización emparejada** del evento
  siguiente; en live intrabar paper (y `--testnet` simulado) se envía en la decisión cuando el
  libro real de cotizaciones no es más viejo que el trade de decisión (y no lo
  excede por más de 1 s de tiempo de exchange), y si no espera la próxima
  cotización/trade fresco. El precio de decisión sigue siendo el del evento que
  disparó la señal. Si al llegar la orden el precio quedó más allá del peor
  precio, FOK o IOC se cancelan sin fill.
- **Una entrada muerta no deja estado:** no abre posición ni deja señal,
  cooldown, cupo diario ni tracking de entrada; la estrategia puede volver a
  entrar en un evento posterior. Un fill parcial de IOC sí es una entrada
  aceptada: la posición, stop, targets, comisiones y ledger usan la cantidad
  efectivamente llenada, una sola vez, y el remanente no se llena después. FOK
  nunca llena parcialmente (todo o nada).
- La protección (stop nativo y targets) se arma inmediatamente después del fill,
  igual que en una entrada MARKET intrabar. En un venue real MARKET, FOK e IOC
  pueden llenarse en varias slices: en live intrabar el primer slice arma UN
  stop reduce-only por la cantidad total prevista (si el stop no ya fue pasado),
  así los slices posteriores quedan cubiertos sin reemplazos de growth y un IOC
  de ocho slices no queda descubierto por el límite de 4 stops/s; TP1/TP2 se
  reparten sobre la cantidad confirmada. Mientras la orden de entrada sigue
  trabajando el stop sobredimensionado permanece; al terminar la entrada, un TP1
  parcial lo reduce al remanente confirmado. En live intrabar el `STOP_MARKET`
  no se puede modificar (adaptador Binance 1.231 sólo amenda LIMIT y envía el
  stop por `new_algo_order`): el stop nuevo se envía primero y el viejo se
  cancela recién cuando el nuevo fue aceptado; si el nuevo es rechazado, el
  viejo aceptado sigue protegiendo. Clasificación única de protección (solo live
  intrabar): un cierre a mercado/reduce-only despachado y no terminal es salida
  en vuelo por su cantidad; un STOP disparado o que ya empezó a llenarse está
  ejecutando y nunca se cancela ni reemplaza (cubre sus `leaves_qty` y lo abierto
  más allá necesita su propia cobertura); un stop aceptado sin disparar cubre sus
  `leaves_qty`; un objetivo que descansa no cubre nada (lleno en parte o no).
  Maker, bar-close e intrabar Replay conservan su comportamiento previo. Mientras
  la posición está descubierta se intenta un stop cada segundo aunque un cierre
  espere su turno; los cierres se espacian como máximo 2 s y el espaciamiento
  creciente (1s,2s,4s... máx 30s) corre solo con un stop aceptado cubriendo la
  posición. Como máximo 3 cierres y 4 stops por segundo. Un stop rechazado por
  precio pasado (-2021, "would immediately trigger" o el texto del sandbox "was
  in the market") hace el cierre exigible de inmediato bajo ese espaciamiento;
  si best bid/ask vuelve al lado seguro, el stop se reintenta en ese evento sin
  esperar 1 s. Los cierres live intrabar rechazados siguen reintentando con
  espaciamiento acotado, restauran un stop protector cuando el venue lo acepta,
  emiten un solo CRITICAL por episodio y exponen `exit_wedged`/`exit_retry` en el
  snapshot. Un segundo resize mientras hay un reemplazo pendiente actualiza el
  objetivo sin abrir otro stop; los ids de todos los stops se siguen para que un
  fill del viejo en vuelo, dos stops reduce-only disparados o un cierre de
  posición no dejen stops huérfanos ni reviertan, y cierren el ledger una sola
  vez. Tras un TP1 parcial (con la entrada terminada) el stop se reduce al
  remanente confirmado por el venue en todas las entradas intrabar
  (MARKET/FOK/IOC), no solo en maker, para que el clamp reduce-only no vuelva a
  llenar una orden sobredimensionada. TP2 nunca excede la cantidad abierta menos
  lo que aún retiene TP1 tras un fill parcial, y un target que ya se está
  cancelando no recibe modificaciones. Un modify rechazado recupera el stop o
  cierra el remanente; una slice tardía que llega cuando el stop ya se disparó o
  hay un cierre en vuelo también se cierra, sin reversión ni remanente. El
  estado de protección pertenece a un episodio identificado por su orden de
  entrada: una slice tardía de una entrada anterior que llega con otra posición
  abierta se corrige con su propia cantidad sin cerrar la posición nueva de más,
  no se envía una entrada nueva mientras el cierre correctivo está pendiente, y
  creencia de la estrategia, ledger y venue quedan de acuerdo. Un fallo en
  cualquier callback de protección (repetido o no) nunca termina la protección:
  el fallback lee la cantidad abierta real y las órdenes vivas en cache (no un
  flag `close_in_flight` obsoleto) y sigue actuando en eventos posteriores bajo
  el espaciamiento normal. El ledger, la fee, el VWAP de entrada, el precio de
  stop de referencia, el cupo diario y la señal se cuentan una sola vez por
  entrada; las asignaciones de TP por debajo del mínimo del instrumento se
  cancelan/omiten en vez de enviarse en cero. Comisiones: la orden es taker y
  paga `taker_fee` según la liquidez real del fill. El `execution_haircut`
  existente sigue siendo un recorte post-hoc de fitness/ranking
  (`--slippage-pct`) que no modifica fills ni ledger y no se suma como costo al
  fill: `max_slippage_bps` es el límite de precio de la orden, no un cargo
  adicional.
- En Replay, solo la orden de ENTRADA LIMIT de corridas que usan
  `limit_fok`/`limit_ioc` recibe liquidez simulada de tamaño completo al precio de
  toque (`EntryOnlyTakerFillModel`); las cotizaciones emparejadas conservan el
  tamaño real del trade, de modo que stops, targets y salidas market ven el mismo
  libro que el resto de las corridas (supuesto etiquetado
  `liquidity_assumption: full_order_at_touch`). Se modelan el precio de
  protección y la latencia (`--latency-ms` etc.), no la cantidad disponible. El
  resto de las corridas conserva la alimentación byte-idéntica. En `metrics.json`
  se registran `entry_order`, `max_slippage_bps`, `liquidity_assumption`,
  `entries_killed` y el desglose `limit_tif_entry` (`submitted`, `filled`,
  `killed`). Si hubo entradas rechazadas antes de enviarse, se agregan
  `entries_refused` y `entries_refused_by_reason` (p. ej. `native_min_notional`,
  `native_qty_non_positive`, `native_qty_rounded_zero`, `daily_limit`,
  `cooldown`, `execution_gate`) en `metrics.json` y en el snapshot/listado live;
  corridas sin rechazos no agregan esas claves. En `on_change` los reintentos de
  un mismo cambio pendiente cuentan una vez por cambio pendiente y motivo, no
  por evento/log.
- Alcance fail-closed: solo `interval`/`on_change` con
  `--execution-mode nautilus_trade_fill`. Replay y live paper (y `--testnet`
  simulado) los admiten; se rechazan en `bar_close`, Cribado/caché,
  `compat_fixed_slippage`, `nautilus_l2_fill`, testnet real (`--testnet-exec`
  cerrado hasta T8) y mainnet (testnet-exec y mainnet antes de cualquier red o
  nodo). No es
  ejecución maker: `post_only=False` y no requieren `entry_timeout_seconds`.


**Protección live con eventos reales (T9):** los callbacks normalizan en una
sola frontera `ClientOrderId`, `OrderSide` (enum o 1/2), `OrderType` y
cantidades; stops/cierres se clasifican desde el cache y reportes duplicados o
tardíos son idempotentes. Reintentos y cancelaciones se espacian en tiempo de
exchange y tienen presupuesto por segundo (5 reintentos normales/s, primera
intentona hasta 12, cancels 4/s; stops 4/s y cierres 3/s); un cancel rechazado
por orden inexistente (`-2011`/`-2013`) se reconcilia sin repetirlo. Un fill de
entrada tardío de reconciliación programa desde el evento vivo más reciente (no
su `ts_event` viejo), sin apilar un segundo stop; posición plana cancela todo
reduce-only restante. Con un stop ejecutando no se redimensionan targets (solo
se cancelan patas sobrantes) y un resize rechazado mantiene el stop viejo
hasta el reintento cubriente. Las sesiones live intrabar testnet/mainnet usan reconciliación Nautilus 1.231
con `reconciliation=True` y SIN open-check ni position-check
(`position_check_interval_secs=None`: una consulta de posición fallida se traga
como `[]`, Nautilus la lee como plana e inventa un fill de cierre;
`open_check_interval_secs=None`: el only-open nunca resuelve una orden ausente
y el modo `False` deja huérfanos con algo stops de Binance). El reconciliador
(`backend_nautilus/live/mass_status.py`) detecta primero en tiempo de exchange
cada 30 s plano y cada 10 s con posición u orden viva: lee solo posición,
órdenes algo abiertas y órdenes normales abiertas (peso 11; 22/min plano,
66/min expuesto), sin escribir nada. Una lectura cuenta solo si las tres
consultas salieron bien y no hubo evento de orden, submit, cancel, modify ni
fill de la sesión durante la lectura; si se descarta se reintenta a 1 s (hasta
660/min = 27,5 % de 2.400/min). Solo una diferencia vista por dos lecturas
contadas seguidas y no explicada por una orden en vuelo se repara: cada orden
ausente con su reporte único y sus trades una sola vez (sin fills inferidos) y
una diferencia de posición restante en la dirección del venue sobre el position
id existente. Un lock serializa la reparación con el mass status del reconnect;
un WARNING por reparación; `mass_status_reconciliation` expone `last_ts`,
`result`, `count`, `reads`, `discarded_reads`, `differences`, `repairs`,
`last_difference` y `next_due_ts`. Peor caso medido de stop con reporte perdido:
11,2 s. La subclase del cliente Binance
(`backend_nautilus/live/binance_exec_client.py`) retiene el fill sintético de
ALGO FINISHED hasta 1 s para los trades reales y contabiliza una sola vez
(también si el stop excede la cantidad ejecutada); si los trades no llegan, el
fill se registra igual. Un `-2011` al cancelar un stop ya no llama a
`query_order`; los stops pendientes cuentan como cobertura antes de un
reintento forzado. Paper y `bar_close` no cambian.
**Tope de órdenes y prioridad de protección (T9):** el risk engine limita a 5
órdenes nuevas por segundo; targets y entradas gastan como máximo 2 (entrada
más un target) y el resto queda reservado para stop protector, reemplazo de
stop, stop correctivo y cierre, así que un segundo target o una entrada nueva
se difieren al siguiente lugar (≤1 s) en vez de desplazar a la protección.
Todos los pedidos de protección caben en 12 por segundo y 4 cancels por
segundo (muy por debajo de 300 órdenes/10 s y 1.200/min de Binance); el
fallback tras un fault cuenta su stop y su cierre en ese presupuesto.
**Slice tardía tras posición cerrada (S18):** el cierre a mercado se envía de
inmediato; si se rechaza o no se acepta en 1 s, recibe un stop reduce-only
propio a la distancia de stop de su episodio mientras el cierre se reintenta
(cada 1–2 s); si el precio ya está más allá del stop solo se reintenta el
cierre. Ese stop no toca el stop de otra posición abierta y la suma de stops
reduce-only nunca excede la posición; desaparece cuando la cantidad se cierra
por cualquier orden. Si la slice tardía se cierra por cualquier stop, su fila
queda CLOSED con su cantidad, fees y PnL (`exit_reason=stop_loss`) y las
entradas se liberan de inmediato (T10/W3).

**Fallas de protección visibles (T5k):** `owner.faults` está acotado a las
últimas 10 excepciones; se mantiene un conteo por sesión y la última falla
(`label`, `type`, `message`), expuestos en el snapshot/API live como
`protection_faults`, `protection_fault_count` y `protection_fault_last`. Se
emite un CRITICAL por posición (se rearma al abrir una posición nueva), y
`_service_corrective` y `_last_price_fallback` pasan por el mismo guard de
fallas.

**Dónde se admite.**

- **Replay Nautilus fresco** (`nautilus_trade_fill`, sin caché) admite los dos
  opt-ins con brackets nativos o `--legacy-bar-exits`. En el carril por vela,
  SL, trailing y otras salidas se evalúan al cierre; para la vela de entrada
  LIMIT solo cuentan los precios desde el fill. Los TP post-only quedan en el
  venue antes del cierre. Ambos carriles usan las cotizaciones sintéticas del
  CLI; un `BacktestConfig` sin ese feed no habilita matching maker. Replay compat
  sin caché y el carril L2 experimental no ejecutan estos opt-ins.
- **Cribado** acepta el YAML sin modificarlo; evalúa señales como MARKET con TP
  normal, sin fills, PnL ni WR maker. **Campaign** usa Replay fresco con `cross`,
  en ambos carriles cuando corresponde. El **Generator** aplica el bloque según
  la opción del operador por corrida, no por decisión del LLM.
- **Live** admite la entrada LIMIT post-only en paper, testnet y mainnet (GTX en
  Binance). Paper/testnet admiten TP post-only incluso sin brackets nativos.
  Mainnet mantiene sus cinco gates y rechaza `tp_order: limit_post_only` y
  `--native-brackets`. Los fills al toque de paper son diagnósticos; no validan
  la ejecución real.

Ver [reglas de fill y reporte](../docs/NAUTILUS_BACKTESTER_USAGE.md#maker-limit-execution).

**Errores de validación:** el loader rechaza un bloque que no sea un mapping,
campos desconocidos, enums inválidos y valores inválidos. Mensajes del parser:

- `execution must be a mapping`
- `execution has unknown keys: '...'` (enumera las claves)
- `execution.entry_order must be 'market', 'limit', 'limit_fok' or 'limit_ioc'`
- `execution.tp_order must be 'limit' or 'limit_post_only'`
- `execution.entry_offset_bps must be a finite number >= 0`
- `execution.entry_offset_bps must be <= 1000`
- `execution.entry_offset_bps is not valid when execution.entry_order is 'limit_fok' or 'limit_ioc'`
- `execution.entry_timeout_seconds must be an integer > 0`
- `execution.entry_timeout_seconds must be <= 18446744073 (uint64 nanosecond clock)`
- `execution.entry_timeout_seconds is required when execution.entry_order is 'limit'`
- `execution.entry_timeout_seconds is not valid when execution.entry_order is 'limit_fok' or 'limit_ioc'`
- `execution.max_slippage_bps must be a finite number >= 0`
- `execution.max_slippage_bps must be <= 1000`
- `execution.max_slippage_bps is required when execution.entry_order is 'limit_fok' or 'limit_ioc'`
- `execution.max_slippage_bps is only valid when execution.entry_order is 'limit_fok' or 'limit_ioc'`
- `Strategy '<name>': execution.entry_order=limit_fok requires evaluation.mode=interval or on_change (got bar_close)` (mismo mensaje para `limit_ioc`)
- `ERROR: taker LIMIT FOK/IOC entries (execution.entry_order=limit_fok/limit_ioc) are not supported on MAINNET (--real/--mainnet-exec): '<name>' (execution.entry_order=...). limit_fok/limit_ioc run in paper and testnet only; use execution.entry_order=market.` (exit 2, antes de red/nodo)

---

## 4. Market Modes Permitidos

```yaml
allowed_market_modes:
  - TRENDING_BULLISH      # Mercado alcista sostenido (HH + HL en 4H)
  - TRENDING_BEARISH      # Mercado bajista sostenido (LH + LL en 4H)
  - RANGE                 # Mercado lateral (precio entre VAH y VAL)
  - TRANSITION            # Mercado en transición (squeeze de OI o divergencia CVD)
```

La estrategia SOLO opera cuando el MarketModeClassifier detecta uno de los modos
listados. Si el modo actual no está en la lista, la estrategia emite HOLD.

### Cómo funciona el MarketModeClassifier

El clasificador evalúa cada 4 horas mirando las últimas 6 barras de 4H (24 horas):

| Modo | Condición |
|---|---|
| TRANSITION | OI squeeze activo en 4H O divergencia CVD en 4H |
| TRENDING_BULLISH | Patrón HH+HL (higher high + higher low) en últimas 3 barras Y 2+ cierres sobre VWAP |
| TRENDING_BEARISH | Patrón LH+LL (lower high + lower low) en últimas 3 barras Y 2+ cierres bajo VWAP |
| RANGE | Precio dentro del Value Area (VAL ≤ precio ≤ VAH) |
| Default | Mantiene el modo anterior si ninguna condición se cumple |

### Combinaciones típicas por tipo de estrategia

| Tipo de estrategia | Market Modes | Razón |
|---|---|---|
| Momentum LONG | [TRENDING_BULLISH] | Solo opera a favor de la tendencia alcista |
| Momentum SHORT | [TRENDING_BEARISH] | Solo opera a favor de la tendencia bajista |
| Mean-reversion LONG | [TRENDING_BULLISH, RANGE] | Compra en soporte en tendencia o rango |
| Mean-reversion SHORT | [TRENDING_BEARISH, RANGE] | Vende en resistencia |
| Breakout | [RANGE, TRANSITION] | Opera la ruptura del rango |
| Aggressive scalping | [TRENDING_BULLISH, TRENDING_BEARISH, RANGE] | Opera en cualquier contexto direccional |

---

## 5. Condiciones de Entrada — Sistema de Convergencia

Esta es la sección más importante del YAML. Define CUÁNDO abrir una posición.

### Estructura: Required + Optional

```yaml
required_conditions:               # TODAS deben cumplirse (AND)
  - module: "orderflow"           # ① Módulo del indicador
    indicator: "delta_current"      # ② Nombre del indicador en el registry
    timeframe: "5m"               # ③ Timeframe (opcional según indicador)
    operator: ">"                  # ④ Operador de comparación
    value: 100                    # ⑤ Valor de referencia (threshold)
    description: "Delta spike"     # ⑥ Descripción legible

optional_conditions:                # N de M deben cumplirse
  min_required: 2                  # Mínimo de opcionales requeridas
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid confirmando"
```

### ① module — Módulo del indicador

```yaml
module: "orderflow"     # Módulo 3.1 — delta, CVD, absorción, sweep, OI, etc.
module: "depth"         # Módulo 3.2 — DOM, walls, stacking, pulling, spoofing
module: "general"       # Módulo 3.0 — VWAP, price levels, bar stats
```

### ② indicator — Nombre del indicador

El nombre EXACTO como está registrado en el IndicatorRegistry.
Ver la sección 6 para la referencia completa.

**IMPORTANTE sobre timeframes en el nombre:**
Algunos indicadores tienen el timeframe como SUFIJO en el registry, pero en el YAML
el timeframe va en un campo separado:

```yaml
# CORRECTO — timeframe como campo separado:
indicator: "delta_current"
timeframe: "5m"
# → El motor busca "delta_current_5m" en el registry

# INCORRECTO — no incluir el timeframe en el nombre:
indicator: "delta_current_5m"    # ❌ ERROR — el motor buscaría "delta_current_5m_5m"
```

Indicadores SIN timeframe (realtime, datos instantáneos):
```yaml
indicator: "dom_imbalance_pct"    # No lleva timeframe — dato del DOM en tiempo real
indicator: "sat_on_bid"           # Estado instantáneo del book
indicator: "level_rejection_long" # Evaluado en tiempo real
```

### ③ timeframe — Timeframe del indicador (opcional)

```yaml
timeframe: "5m"      # Barras de 5 minutos
timeframe: "15m"     # Barras de 15 minutos
timeframe: "1h"      # Barras de 1 hora
timeframe: "4h"      # Barras de 4 horas (para condiciones de contexto)
timeframe: "1D"      # Barras diarias (raro en scalping)
```

**Cuándo poner timeframe:**
- Indicadores que acumulan por barra: delta, CVD, absorption_count, imbalance, etc.
- Indicadores de OI que se calculan por período: oi_longs_entering, oi_squeeze, etc.
- Indicadores de footprint: footprint_vpoc, footprint_vah, etc.

**Cuándo NO poner timeframe (omitir la línea):**
- Indicadores realtime del DOM: dom_imbalance_pct, nearest_bid_wall, sat_on_bid, etc.
- Indicadores realtime del tape: level_rejection_long, sweep_direction, aggressive_burst
- Indicadores de estado: spoofing_detected, price_above_vwap_session

### ④ operator — Operador de comparación

```yaml
operator: ">"       # Mayor que (para floats: delta > 100)
operator: "<"       # Menor que (para floats: delta < -100)
operator: ">="      # Mayor o igual
operator: "<="      # Menor o igual
operator: "=="      # Igual (para bools: == true, strings: == "BULLISH")
operator: "!="      # Diferente (para filtros negativos: spoofing_detected != true)
```

**Regla de oro por tipo de dato:**

| Tipo de dato | Operadores típicos | Ejemplo |
|---|---|---|
| float | >, <, >=, <= | delta_current > 100 |
| bool | == | level_rejection_long == true |
| string | == | cvd_divergence == "BULLISH" |
| float (que puede ser null) | != | nearest_bid_wall != null |

### ⑤ value — Valor de referencia (threshold)

El tipo del value debe coincidir con el tipo de dato del indicador:

```yaml
# Float:
value: 100           # Número entero → se compara como float
value: 0.5           # Número decimal
value: -100          # Número negativo (para SHORT: delta < -100)

# Bool:
value: true          # Booleano (sin comillas)
value: false

# String:
value: "BULLISH"     # String (con comillas)
value: "SELL"
value: "BUYERS"

# Null (para verificar existencia):
value: null          # Usado con != para "indicador existe y tiene valor"
```

**CUIDADO con los tipos:**
```yaml
# ✅ CORRECTO — bool sin comillas:
value: true

# ❌ INCORRECTO — string "true" no es bool true:
value: "true"

# ✅ CORRECTO — string con comillas:
value: "BULLISH"

# ❌ INCORRECTO — BULLISH sin comillas puede interpretarse mal:
value: BULLISH       # Depende del parser YAML — mejor siempre con comillas
```

### Comparación indicador vs indicador (campos opcionales)

Además de comparar un indicador contra un valor constante (`value`), una condición de
entrada puede comparar **dos indicadores entre sí** con estos campos opcionales
(todos ausentes por defecto ⇒ comportamiento existente idéntico):

```yaml
required_conditions:
  - module: "general"
    indicator: "ohlcv_close"       # operando izquierdo (se resuelve + timeframe como siempre)
    operator: ">"                  # operadores: >, <, >=, <=, ==, !=
    value_indicator: "donchian_1D_upper"  # operando derecho: nombre EXACTO del registry
    # value_timeframe: "1D"        # opcional: se concatena como indicator+timeframe (base_{tf})
    value_lag_evaluations: 1        # opcional: entero >= 1; valor capturado N evaluaciones 5m atrás
    only_at_close: "1D"             # opcional: "1D" o "4h" — solo en cierre UTC exacto de ese TF
    description: "cierre diario > canal Donchian 1D previo"
```

Reglas semánticas (motor canónico `backend_nautilus/signals/trigger_evaluator.py`):

- **`value_indicator`** reemplaza a `value` como operando derecho. Se resuelve exactamente
  como `indicator` + `timeframe`: nombre base del registry, punto para subfield
  (`nombre.subfield`), y `value_timeframe` opcional que agrega `_{tf}` al final. Para keys
  con el TF embebido (p. ej. `donchian_{tf}_upper` = `donchian_1D_upper`) usá el nombre
  completo en `value_indicator` y omití `value_timeframe`.
- **`value` y `value_indicator` son mutuamente excluyentes**: una condición de entrada
  declara exactamente uno de los dos. `value_timeframe` y `value_lag_evaluations`
  requieren `value_indicator`. Los campos nuevos son opcionales solo si están
  ausentes; un `null` explícito (`value_indicator: null`, `value_timeframe: null`,
  `value_lag_evaluations: null`, `only_at_close: null`) se rechaza con un mensaje
  que nombra el campo. El validador de carga (`strategy_validator.py`) rechaza
  combinaciones/tipos inválidos con mensaje explícito; el loader lee estos campos (no
  se descartan en silencio). El diagnóstico de campos faltantes de una condición con
  `value_indicator` lista los requeridos sin `value`
  (`module`, `indicator`, `operator`, `description`); las condiciones constantes
  conservan el mensaje histórico con `value` incluido.
- **`value_lag_evaluations`**: entero >= 1. Usa el valor del operando derecho **capturado
  en la N-ésima evaluación 5m previa de la estrategia** (causal: la evaluación actual
  siempre usa capturas de evaluaciones anteriores; la captura se registra exactamente
  una vez por llamada a `evaluate_strategy`, después de evaluar y también si hay un
  early return como veto macro o freshness stale; los skips de posición/cooldown que
  no llaman al evaluador siguen cortando la contigüidad). Es independiente del orden
  de despacho de actores 1D.
- **`only_at_close`**: `"1D"` o `"4h"`. La condición solo puede ser verdadera en la
  evaluación 5m cuyo cierre de barra coincide exactamente con un cierre UTC de ese TF
  (`00:00` para 1D; `00/04/08/12/16/20:00` para 4h); fuera de ese cierre es `False`.
- **Fail-closed:** operando faltante/`None`, operador de orden con operando no numérico,
  historia insuficiente (arranque en frío, reinicio o hueco), o una captura no contigua
  (el timestamp capturado no está exactamente `5m × N` antes en sim-time) ⇒ condición
  `False`. El estado de lag vive en la instancia del evaluador/estrategia y usa solo
  sim-time; su historial está acotado (`deque(maxlen = max lag)`).
- **Intrabar (`evaluation.mode: interval` / `on_change`):** `value_indicator` +
  `value_timeframe` sin lag ni cierre de TF se evalúa normalmente dentro de la vela. Una
  condición de entrada con `value_lag_evaluations` o `only_at_close` se rechaza con
  error claro (estrategia, modo y campo) al cargar/validar y en runtime antes de evaluar:
  evaluar dentro de la vela no puede conservar la secuencia de evaluaciones 5m ni usar
  una vela terminada en el cierre UTC exacto del TF. Ambos campos siguen soportados en
  el modo default/`bar_close`.
- **Cribado (cache Nautilus):** estas condiciones se evalúan desde los snapshots 5m en
  orden por el mismo `YAMLSignalStrategy._evaluate`/`TriggerEvaluator`; si el snapshot no
  provee el operando necesario (clave referenciada ausente del snapshot actual y no
  escrita/derivada por el mismo feed para el estado PRE-overlay — p. ej. el fallback
  `ohlcv_close` derivado de `ohlcv_5m_close` se preserva — incluso si un snapshot previo
  la tenía) se limpia a `None` para esa evaluación y la condición es `False` (fail-closed;
  solo claves de condiciones con `value_indicator`, sin alterar el comportamiento de otras
  claves). Las claves que solo llegan vía `values_post_htf` no cuentan como escritas para
  la evaluación pre-overlay y se aplican recién cuando el overlay existente las aplica
  (context refresh). Igual que siempre, el Cribado solo responde "¿genera señales?": nunca
  se rankea por su PnL/WR aproximado.
- **Paridad backtest/live:** el mismo camino de código corre en backtest, replay de
  snapshots Cribado y live (solo cambia la fuente de datos y el `FreshnessTracker`).
- **Dependencias de actores:** el planificador hasheado solo lee `indicator`; los
  callers de producción no hasheados usan el adaptador de solo-planificación
  (`backend_nautilus/signals/planning.py`) que agrega una referencia de planning para
  cada `value_indicator` (mismo `module` + `value_timeframe`, required u optional) sin
  mutar la estrategia ejecutada. Un operando derecho desconocido se reporta unsupported
  igual que uno izquierdo, y una clave depth dispara los mismos guards de Cribado/live.
  Las estrategias sin `value_indicator` conservan el plan idéntico.
- **Límite bound-L2 (`nautilus_l2_fill`):** ese carril planifica dentro de
  `engine_runner.py` (superficie hasheada). El CLI/seam no hasheado rechaza fail-loud
  toda estrategia con `value_indicator` antes de llegar al planificador; no usar
  `value_indicator` en una invocación directa a `run_validated_l2_replay` ni en
  `scripts/verify_l2_replay.py`.
- **Diagnóstico de ausencia:** si un operando `value_indicator` nunca estuvo disponible
  en las evaluaciones del run, el `on_stop` de la estrategia emite un solo WARNING con
  estrategia, condición y key del registry (resuelta con `value_timeframe`), sin cambiar
  decisiones ni loguear por barra. El diagnóstico corre después del shutdown crítico y
  nunca puede lanzar hacia `on_stop`; un método ausente no es error y un fallo real se
  loguea. Aplica a Replay/live y al finalize del Cribado.
- **Cobertura de feeds live:** `_check_live_feed_coverage` evalúa ambos operandos de la
  condición (izquierdo y `value_indicator`+`value_timeframe`); si cualquiera carece de
  feed live la condición es insatisfacible, contando cada condición una sola vez en el
  bloque opcional.

Ejemplo objetivo (breakout diario, cierre 00:00 UTC contra el canal Donchian 1D previo):
```yaml
name: "daily_donchian_breakout_long"
version: "2.0"
description: "Cierre diario por encima del canal Donchian 1D de los 20 días previos"
direction: "LONG"
required_conditions:
  - module: "general"
    indicator: "ohlcv_close"
    operator: ">"
    value_indicator: "donchian_1D_upper"
    value_lag_evaluations: 1
    only_at_close: "1D"
    description: "cierre diario > canal donchian 1D capturado a las 23:55"
stop_loss:
  type: "none"                    # o un stop amplio (ver §9); type none es opt-in explícito
exit_config:
  max_hold_seconds: 43200         # 12 horas
```
En la evaluación de las 00:00 UTC, `ohlcv_close` es el cierre de la barra 5m recién cerrada
(23:55–00:00 = cierre diario completado) y el valor de `donchian_1D_upper` con lag 1 es el
capturado en la evaluación 5m previa (23:55), que contiene el canal de los 20 días
completados anteriores — inmune al orden de despacho del actor 1D en el mismo instante.

### Required vs Optional

**Required conditions:** TODAS deben cumplirse para generar señal.
Son los indicadores core que definen la tesis del trade.
Si cualquier required falla, no hay señal.

**Optional conditions:** Al menos `min_required` de las `M` condiciones deben cumplirse.
Son indicadores de soporte que añaden confianza.
El **position sizing** NO se basa en `convergence_score` (que es binario), sino en
`extra_optionals = max(0, opcionales_cumplidas − min_required)` (ver §8).

**Gate de toxicidad (ejemplo — VPIN):** un `required_condition` también sirve como gate
binario (bloquear entrada). Un valor `None` (indicador aún en warmup) SIEMPRE evalúa a
`False` en un required condition, sin importar el operador → fail-closed durante warmup,
sin campo `on_missing`:
```yaml
- module: "orderflow"
  indicator: "vpin_toxicity_active"
  operator: "=="
  value: false
  description: "VPIN toxicity gate — bloquea si flujo informado HIGH/EXTREME (o warmup)"
```
Ver `backend/signals/strategies/vpin_toxicity_gate_scalp_long.yaml` para el ejemplo completo.

### ⑧ description — Descripción legible
```yaml
description: "Delta spike comprador en 5m (>100 BTC)"
```
Texto libre que aparece en logs y reportes. No afecta la lógica.
Útil para debugging — cuando un trade se abre, el log muestra qué condiciones
se cumplieron con sus descripciones.

---

## 6. Referencia Completa de Indicadores

### 6.1 — Módulo "orderflow" (Order Flow)

#### Delta — Diferencia entre volumen comprador y vendedor

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| delta | 5m/15m/1h/4h | float | Delta de la ÚLTIMA barra cerrada |
| delta_current | 5m/15m/1h/4h | float | Delta de la barra EN CURSO (se actualiza con cada trade) |
| delta_accum_24bars | 4h | float | Delta acumulado de las últimas 24 barras (contexto macro) |
| delta_dominance | 5m/15m/1h | string | "BUYERS" / "SELLERS" / "NEUTRAL" |
| delta_ratio | 5m/15m/1h | float | buy_volume / sell_volume |

Ejemplos YAML:
```yaml
# required — spike de compra en barra activa de 5m
- module: "orderflow"
  indicator: "delta_current"
  timeframe: "5m"
  operator: ">"
  value: 100
  description: "Delta spike comprador >100 BTC en 5m"

# Mismo para SHORT (delta negativo):
- module: "orderflow"
  indicator: "delta_current"
  timeframe: "5m"
  operator: "<"
  value: -100
  description: "Delta spike vendedor <-100 BTC en 5m"

# optional — delta acumulado macro positivo en 4H
- module: "orderflow"
  indicator: "delta_accum_24bars"
  timeframe: "4h"
  operator: ">"
  value: 0
  description: "Delta acumulado 24 barras 4H positivo"
```

Thresholds recomendados para delta_current:

| Threshold | Equivalente en $ (~$80k BTC) | Perfil |
|---|---|---|
| 50 BTC | ~$4M | Moderado — señales frecuentes |
| 100 BTC | ~$8M | Estándar — buen balance |
| 150 BTC | ~$12M | Conservador — pocas señales de alta calidad |
| 200 BTC | ~$16M | Muy conservador — solo movimientos grandes |

#### CVD — Cumulative Volume Delta

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| cvd | 5m/15m/1h/4h | float | CVD absoluto del período |
| cvd_divergence | 5m/15m/1h/4h | string | "BULLISH" / "BEARISH" / None |
| cvd_change | 5m/15m/1h | float | Cambio de CVD en la última barra |

```yaml
# optional — divergencia CVD alcista (presión compradora oculta)
- module: "orderflow"
  indicator: "cvd_divergence"
  timeframe: "5m"
  operator: "=="
  value: "BULLISH"
  description: "CVD divergencia alcista en 5m"
```

**¿Qué es una divergencia CVD?**
El precio baja pero el CVD sube = los compradores están acumulando silenciosamente.
El precio sube pero el CVD baja = los vendedores están distribuyendo.

#### Absorption — Detección de absorción pasiva

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| absorption_sell_count | 5m/15m/1h/4h | int | Nº de barras con absorción vendedora en ventana |
| absorption_buy_count | 5m/15m/1h/4h | int | Nº de barras con absorción compradora |
| absorption_sell_cluster | 4h | bool | True si ≥2 barras con absorción vendedora |
| absorption_buy_cluster | 4h | bool | True si ≥2 barras con absorción compradora |

```yaml
# required — absorción vendedora (vendedores absorbidos por pasivos → señal ALCISTA)
- module: "orderflow"
  indicator: "absorption_sell_count"
  timeframe: "5m"
  operator: ">="
  value: 2
  description: "Absorción vendedora ≥2 barras en 5m → señal alcista"

# optional — cluster de absorción en 4H (contexto macro)
- module: "orderflow"
  indicator: "absorption_sell_cluster"
  timeframe: "4h"
  operator: "=="
  value: true
  description: "Cluster de absorción vendedora en 4H"
```

**NOTA IMPORTANTE sobre la lógica de absorción:**
- `absorption_SELL_count >= 2` es señal **LONG** (vendedores fueron absorbidos → alcista)
- `absorption_BUY_count >= 2` es señal **SHORT** (compradores fueron absorbidos → bajista)
Esto confunde al principio — recordar que "absorción vendedora" = vendedores fallaron.

#### Aggressive Orders — Órdenes agresivas (whales)

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| aggressive_whale_dominance | — (rolling) | string | "BUY" / "SELL" / "NEUTRAL" |
| aggressive_burst_detected | — (realtime) | bool | Burst de órdenes agresivas detectado |
| aggressive_burst_direction | — (realtime) | string | "BUY" / "SELL" / None |
| aggressive_rolling_5m | — (rolling) | float | BTC agresivos acumulados en 5 min |

```yaml
# optional — whales comprando agresivamente
- module: "orderflow"
  indicator: "aggressive_whale_dominance"
  operator: "=="
  value: "BUY"
  description: "Whales dominan el tape comprando"

# required — burst de agresivos
- module: "orderflow"
  indicator: "aggressive_burst_detected"
  operator: "=="
  value: true
  description: "Burst de órdenes agresivas detectado"
```

#### Sweep — Barrido de liquidez

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| sweep_detected | — (realtime) | bool | Sweep activo |
| sweep_direction | — (realtime) | string | "BUY" / "SELL" / None |
| sweep_count | 5m | int | Número de sweeps en la ventana |

```yaml
# required — sweep de liquidez bajista → entrada LONG (reversa post-sweep)
# Lógica: sweep "SELL" = barrieron stops de longs → ahora los longs van a entrar
- module: "orderflow"
  indicator: "sweep_direction"
  operator: "=="
  value: "SELL"
  description: "Sweep bajista detectado → reversa alcista esperada"

# required — SIEMPRE combinar sweep_direction con sweep_detected activo
- module: "orderflow"
  indicator: "sweep_detected"
  operator: "=="
  value: true
  description: "Sweep activo (confirmación)"
```

**IMPORTANTE:** `sweep_direction` puede tener valor residual de un sweep anterior.
SIEMPRE combinar con `sweep_detected == true` para confirmar que hay un sweep activo.

#### Level Rejection — Rechazo de precio en niveles clave

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| level_rejection_long | — (realtime) | bool | Nivel actuó como soporte (rebote alcista) |
| level_rejection_short | — (realtime) | bool | Nivel actuó como resistencia (rechazo bajista) |
| level_rejection_type | — (realtime) | string | "VPOC" / "VAH" / "VAL" / "NAKED_VPOC" / "VWAP" |

```yaml
# required — rechazo de nivel clave confirmado con volumen
- module: "orderflow"
  indicator: "level_rejection_long"
  operator: "=="
  value: true
  description: "Rechazo alcista en nivel clave (VPOC/VAH/VAL/VWAP)"
```

El indicador se activa cuando: precio toca un nivel de referencia + delta revierte
en la dirección esperada dentro de 45 segundos. Se mantiene activo 120 segundos.

#### OI Signals — Open Interest

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| oi_longs_entering | 1h/4h | bool | Nuevas posiciones long entrando (OI↑ + delta positivo) |
| oi_shorts_entering | 1h/4h | bool | Nuevas posiciones short entrando (OI↑ + delta negativo) |
| oi_squeeze | 1h/4h | bool | OI comprimido (potencial breakout) |
| oi_alignment | 4h | bool | OI alineado con la dirección del delta |

```yaml
# optional — dinero nuevo entrando en longs (1H, no 5m — OI pollea cada 60s)
- module: "orderflow"
  indicator: "oi_longs_entering"
  timeframe: "1h"
  operator: "=="
  value: true
  description: "Nuevas posiciones LONG entrando (OI + delta positivo)"
```

**⚠️ NO usar oi_longs_entering con timeframe 5m.** El OI se pollea via REST cada 60
segundos — en barras de 5 min es común que oi_change=0 entre cierres. Usar 1h mínimo.

#### Trapped Traders — Traders atrapados

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| trapped_longs_active | 5m/15m/1h/4h | bool | Hay longs atrapados (compraron caro, precio bajo) |
| trapped_shorts_active | 5m/15m/1h/4h | bool | Hay shorts atrapados (vendieron barato, precio alto) |

```yaml
# optional — shorts atrapados → fuel alcista (tienen que comprar para cerrar)
- module: "orderflow"
  indicator: "trapped_shorts_active"
  timeframe: "4h"
  operator: "=="
  value: true
  description: "Shorts atrapados en 4H → presión compradora potencial"
```

#### Liquidaciones

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| liq_above_avg | 5m | bool | Liquidaciones por encima del promedio |
| liq_dominant | 5m | string | "LONG" (longs liquidados) / "SHORT" (shorts liquidados) |
| liq_cascade_active | — | bool | Cascada de liquidaciones en curso |

```yaml
# optional — liquidaciones elevadas (contexto de volatilidad)
- module: "orderflow"
  indicator: "liq_above_avg"
  timeframe: "5m"
  operator: "=="
  value: true
  description: "Liquidaciones por encima del promedio"
```

#### Imbalance — Footprint imbalance

| Indicador | Timeframe | Tipo | Descripción |
|---|---|---|---|
| imbalance_stacked_buy | 5m/15m | bool | Imbalance apilado de compradores |
| imbalance_stacked_sell | 5m/15m | bool | Imbalance apilado de vendedores |
| imbalance_dominant | 5m/15m | string | "BUYERS" / "SELLERS" / "NEUTRAL" |

```yaml
# optional — imbalance stacked (presión compradora sostenida en footprint)
- module: "orderflow"
  indicator: "imbalance_stacked_buy"
  timeframe: "5m"
  operator: "=="
  value: true
  description: "Imbalance stacked compradores en 5m"
```

### 6.2 — Módulo "depth" (Profundidad / DOM)

**⚠️ Estos indicadores solo están disponibles en backtest modo "full" (requiere datos
del DepthHFRecorder). En modo fast/precise, retornan None y se tratan como permisivos
(la condición se ignora, no bloquea la señal).**

#### DOM — Desequilibrio del libro de órdenes

| Indicador | Tipo | Descripción |
|---|---|---|
| dom_imbalance_pct | float | Desequilibrio bid/ask en %. Rango: -100 a +100 |
| dom_pressure | string | "STRONG_BID" / "BID" / "ASK" / "STRONG_ASK" / "NEUTRAL" |
| dom_ratio | float | bid_total / ask_total |

```yaml
# required — DOM con fuerte desequilibrio alcista
- module: "depth"
  indicator: "dom_imbalance_pct"
  operator: ">"
  value: 40
  description: "DOM imbalance extremo alcista (>40%)"

# Para SHORT:
- module: "depth"
  indicator: "dom_imbalance_pct"
  operator: "<"
  value: -40
  description: "DOM imbalance extremo bajista (<-40%)"
```

Escala de dom_imbalance_pct:

| Valor | Significado |
|---|---|
| > +30 | STRONG_BID — compradores dominan fuertemente |
| +10 a +30 | BID — compradores dominan |
| -10 a +10 | NEUTRAL |
| -30 a -10 | ASK — vendedores dominan |
| < -30 | STRONG_ASK — vendedores dominan fuertemente |

#### Walls — Muros de liquidez

| Indicador | Tipo | Descripción |
|---|---|---|
| nearest_bid_wall | float o null | Precio del muro de compra más cercano |
| nearest_ask_wall | float o null | Precio del muro de venta más cercano |

```yaml
# optional — hay un muro de compra cerca (soporte visible)
- module: "depth"
  indicator: "nearest_bid_wall"
  operator: "!="
  value: null
  description: "Muro de bid cercano (soporte)"
```

#### Stacking / Pulling — Acumulación y retiro de liquidez

| Indicador | Tipo | Descripción |
|---|---|---|
| stacking_direction_signal | string | "BULLISH" / "BEARISH" / "NEUTRAL" |
| pulling_direction_signal | string | "BULLISH" / "BEARISH" / "NEUTRAL" |

```yaml
# optional — stacking alcista (acumulando órdenes en bid = construyendo soporte)
- module: "depth"
  indicator: "stacking_direction_signal"
  operator: "=="
  value: "BULLISH"
  description: "Stacking alcista — construyendo soporte en bid"

# optional — pulling alcista (retirando órdenes del ask = despejando resistencia)
- module: "depth"
  indicator: "pulling_direction_signal"
  operator: "=="
  value: "BULLISH"
  description: "Pulling alcista — despejando resistencia en ask"
```

#### Pay Movement — Urgencia institucional

| Indicador | Tipo | Descripción |
|---|---|---|
| pay_up_detected | bool | Alguien cruzó el spread al ask (urgencia compradora) |
| pay_down_detected | bool | Alguien cruzó el spread al bid (urgencia vendedora) |

#### Otros indicadores depth

| Indicador | Tipo | Descripción |
|---|---|---|
| sat_on_bid | bool | Presencia pasiva sostenida en bid |
| sat_on_offer | bool | Presencia pasiva sostenida en ask |
| spoofing_detected | bool | Spoofing detectado (DOM no confiable) |
| spoofing_direction | string | Dirección del spoofing |
| exhaustion_signal | string | "ABOVE" / "BELOW" / "BOTH" / "NONE" |
| flipping_detected | bool | Muro cambió de lado (bid↔ask) |
| flipping_direction | string | Dirección del flip |

```yaml
# opcional — filtro negativo: solo operar si NO hay spoofing
- module: "depth"
  indicator: "spoofing_detected"
  operator: "=="
  value: false
  description: "Sin spoofing detectado (DOM confiable)"
```

### 6.3 — Módulo "general"

| Indicador | Tipo | Descripción |
|---|---|---|
| price_above_vwap_session | bool | Precio actual está sobre el VWAP de sesión |
| vwap_session | float | Precio del VWAP de sesión |
| price_vs_vwap_session_pct | float | Distancia al VWAP en % |

```yaml
# opcional — precio sobre VWAP (contexto alcista fino)
- module: "general"
  indicator: "price_above_vwap_session"
  operator: "=="
  value: true
  description: "Precio sobre VWAP de sesión"
```

---

## 7. Market Mode — Filtro Macro de Contexto

El Motor de Señales evalúa `context.allows_direction("LONG")` que requiere únicamente:
- Market Mode está en `allowed_market_modes` de la estrategia

**Si el Market Mode no permite la dirección, NINGUNA estrategia genera señal.**
No hay Scorecard ni Caso Contrario — el filtro macro es solo el Market Mode.

El Market Mode se recalcula al cierre de cada vela 4H y se cachea hasta el siguiente cierre.

### Cómo funciona el MarketModeClassifier (referencia)

| Modo | Condición |
|---|---|
| TRANSITION | OI squeeze activo en 4H O divergencia CVD en 4H |
| TRENDING_BULLISH | Patrón HH+HL en últimas 3 barras de 4H Y 2+ cierres sobre VWAP |
| TRENDING_BEARISH | Patrón LH+LL en últimas 3 barras de 4H Y 2+ cierres bajo VWAP |
| RANGE | Precio dentro del Value Area (VAL ≤ precio ≤ VAH) |

---

## 8. Sistema de Convergencia — Position Sizing

### Convergence Score

El `convergence_score` es **binario**: vale `1` solo si se cumplen TODAS las required,
las opcionales llegan a `min_required` y el market mode permite la dirección; si no, `0`
(`trigger_evaluator.py`: `1 if all_required_met and optional_check_passed and mode_allows else 0`).
Es un flag de logging, **no** el driver del sizing. Lo que dimensiona la posición es
`extra_optionals = max(0, opcionales_cumplidas − min_required)` (ver abajo).

### Position Size basado en convergencia

```yaml
position_size:
  base_pct: 1.0           # Tamaño base como % del capital
  per_extra_optional: 0.25 # +% por cada opcional extra cumplida sobre el mínimo
  max_pct: 2.5            # Tope máximo
```

**Cómo se calcula:**
```
extras = opcionales_cumplidas - min_required
size = base_pct + (extras × per_extra_optional)
size = min(size, max_pct)
```

**Ejemplo:** `base_pct=1.0`, `min_required=2`, se cumplen 4 opcionales:
```
extras = 4 - 2 = 2
size = 1.0 + (2 × 0.25) = 1.5%
```

Con $500 de capital y leverage 5x:
| Opcionales cumplidas | extras | % capital | Capital usado | Exposición (5x) |
|---|---|---|---|---|
| min_required (2) | 0 | 1.0% | $5.00 | $25.00 |
| min_required + 1 (3) | 1 | 1.25% | $6.25 | $31.25 |
| min_required + 2 (4) | 2 | 1.50% | $7.50 | $37.50 |
| min_required + 3 (5) | 3 | 1.75% | $8.75 | $43.75 |
| max (cap 2.5%) | — | 2.5% | $12.50 | $62.50 |

**Recomendación:** Mantener `base_pct=1.0` y `max_pct=2.5` durante la fase de
validación (Pasos 6-9). Escalar después de 50+ trades en paper trading con WR > 55%.

---

## 9. Stop Loss

```yaml
stop_loss:
  type: "fixed_pct"        # Tipo de SL
  value: 0.5               # Valor según el tipo
```

### Tipos de Stop Loss

#### fixed_pct — Porcentaje fijo desde el precio de entrada
```yaml
stop_loss:
  type: "fixed_pct"
  value: 0.5               # 0.5% desde el entry price
```
- LONG: SL = entry_price × (1 - 0.005)
- SHORT: SL = entry_price × (1 + 0.005)
- Es el más simple y confiable. **Recomendado para empezar.**

| Value | Movimiento en BTC ~$80k | Uso |
|---|---|---|
| 0.3 | ~$240 | Scalping ultra-tight |
| 0.5 | ~$400 | Scalping estándar |
| 0.7 | ~$560 | Scalping amplio |
| 1.0 | ~$800 | Intradía |

#### below_indicator — Debajo de un indicador (ej: muro de liquidez)
```yaml
stop_loss:
  type: "below_indicator"
  module: "depth"
  indicator: "nearest_bid_wall"
  value: 0.1               # No usado directamente — ver offset_pct
  offset_pct: 0.1           # 0.1% debajo del muro
```
- LONG: SL = nearest_bid_wall × (1 - 0.001)
- Requiere que el indicador esté disponible (depth module activo)
- **Si el indicador retorna None (backtest fast/precise), usa un fallback de
  (value + offset_pct)% fijo.** Verificar que el fallback produce un SL razonable.
- **Recomendación:** Usar `fixed_pct` en backtest, `below_indicator` solo en live
  donde el depth module está activo.

> ⚠️ **`type: "percentage"` NO está soportado.** Ningún motor lo maneja
> (`backend/signals/trigger_evaluator.py` y `backend_nautilus/signals/trigger_evaluator.py`
> solo reconocen los tipos listados abajo). Si lo usás, `_calculate_stop_loss` cae al
> `return None` final → **la posición corre SIN stop loss**. Usá `fixed_pct`.
>
> **Tipos de `stop_loss.type` válidos:** `fixed_pct` (alias: `pct_from_entry`, `pct`),
> `below_indicator`, `atr_multiple`. Cualquier otro valor produce SL = `None`.

---

## 10. Take Profit

```yaml
take_profit:                # TP1 — primer objetivo
  type: "rr_ratio"
  value: 1.5

take_profit_2:              # TP2 — segundo objetivo (opcional)
  type: "rr_ratio"
  value: 2.5
```

### Tipos de Take Profit

#### rr_ratio — Ratio riesgo/recompensa (RECOMENDADO)
```yaml
take_profit:
  type: "rr_ratio"
  value: 1.5               # 1.5 veces el riesgo del SL
```
- Si SL = 0.5% → TP1 = 0.75% (0.5 × 1.5)
- Si SL = 0.7% → TP1 = 1.05% (0.7 × 1.5)
- **Ventaja:** El R:R se mantiene constante cuando cambiás el SL
- **Desventaja:** El TP escala con el SL (si SL es grande, TP es muy lejano)

| rr_ratio | Significado | Perfil |
|---|---|---|
| 1.0 | Ganás lo mismo que arriesgás | Requiere WR > 55% para ser rentable |
| 1.5 | Ganás 1.5x lo que arriesgás | Requiere WR > 45% |
| 2.0 | Ganás 2x lo que arriesgás | Requiere WR > 40% |
| 3.0 | Ganás 3x lo que arriesgás | Requiere WR > 30% (pero pocas veces se alcanza) |

#### fixed_pct — Porcentaje fijo independiente del SL
```yaml
take_profit:
  type: "fixed_pct"
  value: 0.65              # 0.65% desde el entry price
```
- LONG: TP = entry_price × (1 + 0.0065)
- No escala con el SL — útil cuando sabés que el movimiento típico es de X%
- **Usar con cuidado:** si SL 0.3% y TP 0.65%, el R:R es 2.17. Si SL 0.8% y TP 0.65%,
  el R:R es 0.81 (peor que 1:1).

### TP1 vs TP2 — Cierre parcial

Cuando el precio alcanza TP1:
1. Se cierra el `tp1_close_pct` de la posición (default 50%)
2. El trailing stop se puede activar para proteger el remanente
3. Si el precio sigue a favor y alcanza TP2, se cierra el remanente

Si no definís take_profit_2, el TP2 no existe y el remanente post-TP1 depende
del trailing, max_hold, o exit_conditions.

---

## 11. Condiciones de Salida (exit_conditions)

```yaml
exit_conditions:
  - module: "orderflow"
    indicator: "delta"
    timeframe: "5m"
    operator: "<"
    value: 0
    description: "Delta 5m se vuelve negativo"
```

Las exit_conditions son COMPLEMENTARIAS al ExitManager. El flujo es:
1. ExitManager evalúa SL/TP/trailing/context/max_hold
2. Si ExitManager no cierra → el motor evalúa exit_conditions del YAML
3. Si alguna exit_condition se cumple → cierra la posición

Comportamiento según `evaluation.mode` (S23/T21):
- `bar_close` (o ausente): se evalúan al cierre de vela 5m, sin cambios.
- `interval` / `on_change`: se evalúan en cada paso de la grilla de la
  estrategia (misma grilla que `max_hold_seconds`; también con el timer de
  silencio en live), después del time stop y del trailing cruzado y antes de
  mover el stop, con una sola acción por paso. Mantienen las reglas actuales de
  frescura de fuentes REST y de cobertura de depth (una clave depth retenida se
  omite). En live, el cierre por `exit_conditions` deja el stop en el venue
  hasta que el cierre sea aceptado y no manda un segundo cierre.
  `context_invalidation` y `tape_exhaustion` siguen al cierre de vela 5m.

### Cuándo usar exit_conditions

- Para cerrar cuando un indicador específico se revierte
- Como "red de seguridad" adicional al ExitManager
- Para lógica de salida que no se puede expresar con SL/TP/trailing

### Cuándo NO usar exit_conditions

- **NO usar indicadores que se revierten en segundos** (delta_current, burst_detected,
  sat_on_bid). Estos causan cierres inmediatos que sabotean la estrategia
  (el 75% de exit_condition que vimos en la validación v3 era por esto).
- **NO usar indicadores que simplemente "dejan de ser true"** cuando el evento pasa
  (sweep_detected == false → el sweep duró 5 segundos, claro que ya no está activo).

**Regla:** Las exit_conditions deben detectar un CAMBIO ESTRUCTURAL, no la
desaparición natural del evento que generó la entrada.

Buenas exit_conditions:
```yaml
# Buena: el momentum se invirtió en timeframe mayor (cambio estructural)
- module: "orderflow"
  indicator: "cvd_divergence"
  timeframe: "15m"
  operator: "=="
  value: "BEARISH"
  description: "CVD divergencia bajista en 15m (cambio de momentum)"

# Buena: cascada de liquidaciones (evento de estrés)
- module: "orderflow"
  indicator: "liq_cascade_active"
  operator: "=="
  value: true
  description: "Cascada de liquidaciones activa"
```

Malas exit_conditions:
```yaml
# Mala: delta current fluctúa con cada trade — siempre se va a cumplir
- module: "orderflow"
  indicator: "delta_current"
  timeframe: "5m"
  operator: "<"
  value: 0
  description: "Delta corriente negativo"   # ❌ Cierra en minutos siempre

# Mala: sat_on_bid es estado instantáneo — no indica cambio real
- module: "depth"
  indicator: "sat_on_bid"
  operator: "=="
  value: false
  description: "Sat on bid desaparece"   # ❌ Cierra cuando el pasivo se mueve
```

**Recomendación para empezar:** Dejar exit_conditions VACÍO y confiar en el ExitManager
(SL + TP + trailing + context_invalidation + max_hold). Agregar exit_conditions solo
después de analizar los trades y ver que necesitás una salida específica.

```yaml
exit_conditions: []     # Vacío — ExitManager se encarga de todo
```

---

## 12. Configuración de Salidas Avanzada (exit_config)

```yaml
exit_config:
  trailing:
    enabled: true
    type: "structure"
    activation_rr: 1.0
    use_vpoc: true
    use_swing: true
    offset_pct: 0.05
  tp1_close_pct: 50
  context_invalidation: true
  max_hold_seconds: 1800
  exit_on_exhaustion: false
```

### trailing — Stop Loss móvil

```yaml
trailing:
  enabled: true              # Activar trailing stop
  type: "structure"          # Tipo de trailing
  activation_rr: 1.0         # Activar al alcanzar 1.0 × riesgo en ganancia
  use_vpoc: true             # Usar VPOC como nivel de trailing (solo structure)
  use_swing: true            # NO IMPLEMENTADO — se parsea pero nunca se consume (exit_manager: "swing detection no implementada"); es un no-op
  offset_pct: 0.05           # 0.05% de offset debajo del nivel de estructura
```

**type options:**

| Tipo | Cómo funciona |
|---|---|
| structure | Usa VPOC footprint y VWAP como niveles de trailing SL. El SL se mueve al nivel de estructura más reciente que esté entre el entry y el precio actual. Más inteligente pero requiere datos. |
| percentage | SL fijo a X% debajo del máximo alcanzado (LONG) o arriba del mínimo (SHORT). Simple y confiable. |
| breakeven | Mueve el SL al precio de entrada cuando hay ganancia. No avanza más allá. Conservador. |

**activation_rr:** El trailing NO se activa inmediatamente. Espera a que el trade
alcance X veces el riesgo en ganancia. Con activation_rr: 1.0 y SL 0.5%, el trailing
se activa cuando el trade tiene +0.5% de ganancia (1.0 × 0.5%).

Comportamiento del trailing según `evaluation.mode` (S23/T21):
- `bar_close` (o ausente): se recalcula al cierre de vela 5m. Con brackets
  nativos en live el nivel se sigue aplicando solo en el cierre de vela (el stop
  del venue conserva su último trigger aceptado); comportamiento actual sin
  cambios.
- `interval` / `on_change`: el watermark sigue cada trade procesado y el nivel
  se recalcula en cada paso de la grilla de la estrategia (y con el timer de
  silencio en live). El stop en el venue solo se mueve a favor, por ≥ 1 tick y
  como máximo una vez por segundo de tiempo de exchange, con la misma regla en
  Replay, paper y testnet. Si el nuevo nivel ya quedó cruzado por el último
  precio, cierra como `trailing_stop` manteniendo el stop viejo en el venue
  hasta que el cierre sea aceptado. En live se envía primero el nuevo stop y se
  cancela el viejo tras su aceptación (S12); un rechazo deja el viejo stop vivo
  y reintenta con el backoff existente. Un trailing llenado en el venue se
  registra como `trailing_stop` en todos los carriles, y tras la muerte del
  proceso el venue conserva el último nivel de trailing aceptado.

### tp1_close_pct — Porcentaje de cierre en TP1

```yaml
tp1_close_pct: 50            # Cerrar 50% de la posición en TP1
```
Rango: 0-100. Con 50%, la mitad de la posición se cierra en TP1 como ganancia
asegurada, y la otra mitad sigue corriendo con trailing hasta TP2 o SL.

| Valor | Efecto |
|---|---|
| 30 | Cierra poco en TP1, deja correr más → más upside pero más riesgo |
| 50 | Balance estándar — **recomendado** |
| 70 | Asegura más ganancia rápido, poco upside restante |
| 100 | Cierra todo en TP1, TP2 nunca se alcanza |

### context_invalidation — Salir si el Market Mode cambia

```yaml
context_invalidation: true    # SIEMPRE dejarlo en true
```
Si el Market Mode cambia a uno que no está en `allowed_market_modes` mientras tenés
una posición abierta, la cierra. Es la red de seguridad macro — si el mercado
cambió de régimen, no querés seguir en el trade.

### max_hold_seconds — Tiempo máximo de holding

```yaml
max_hold_seconds: 1800        # 30 minutos máximo
```
Si el trade no llegó a SL ni a TP en este tiempo, se cierra al precio actual.
Evita quedar atrapado en trades que no van a ningún lado.

Comportamiento según `evaluation.mode` (S22/T19):
- `bar_close` (o ausente): se evalúa solo en `on_bar(5m)`, sin cambios.
- `interval`: se evalúa en cada paso de la grilla `interval_seconds` (tiempo de
  exchange de trades), incluso cuando la evaluación de entradas está bloqueada
  (posición abierta, guard, cooldown o límite diario). En live con mercado
  silencioso lo dispara el timer de T17 a tiempo de exchange.
- `on_change`: se evalúa en una rejilla de 500 ms de tiempo de exchange de
  trades (primer trade de cada celda), independiente de la cantidad de
  cotizaciones/snapshots; en live silencioso lo dispara el timer de T17. Nunca
  duplica el cierre.

En los modos intrabar el cierre de `max_hold_seconds` usa el mismo camino nativo
market reduce-only que hoy (cancela targets y stop, `exit_reason: max_hold_time`),
el reloj arranca en el fill de entrada y también cubre el remanente después de
un TP1 parcial. En cambio, los cierres por trailing cruzado y por
`exit_conditions` YAML en la cadencia dejan el stop en el venue hasta que el
cierre sea aceptado y no mandan un segundo cierre. `context_invalidation` y
`tape_exhaustion` siguen ancladas al cierre de vela 5m.

| Valor | Equivalencia | Uso |
|---|---|---|
| 900 | 15 min | Scalping ultra-rápido (5m) |
| 1800 | 30 min | Scalping estándar (5m) |
| 2400 | 40 min | Scalping amplio |
| 3600 | 1 hora | Intradía corto (15m) |
| 7200 | 2 horas | Intradía largo (1h) |
| 0 | Sin límite | NO recomendado — trades pueden quedar abiertos indefinidamente |

### exit_on_exhaustion — Salir en agotamiento del tape

```yaml
exit_on_exhaustion: false     # Solo activar si Módulo 3.2 (depth) está activo
```
Cierra la posición si el Módulo 3.2 detecta agotamiento de momentum en la dirección
del trade. Solo funciona en live o backtest modo full.

---

## 13. Position Sizing Manual

```yaml
position_size:
  base_pct: 1.0           # Tamaño base como % del capital
  per_extra_optional: 0.25 # +% por cada opcional extra sobre el mínimo
  max_pct: 2.5            # Tope máximo
```

El tamaño se calcula en base a la convergencia alcanzada:
```
extras = opcionales_cumplidas - min_required
size = base_pct + (extras × per_extra_optional)
size = min(size, max_pct)
```

Cada valor es el PORCENTAJE DEL CAPITAL que se asigna a la posición.
Con leverage 5x, la exposición real es 5× ese porcentaje.

**SIEMPRE incluir esta sección.** Si no está, usa defaults conservadores.

---

## 14. Tags

```yaml
tags:
  - momentum
  - orderflow
  - scalping
  - level2
```

Etiquetas informativas para filtrar y agrupar estrategias. No afectan la lógica.
Útiles en el frontend para buscar y categorizar.

---

## 15. Ejemplo Completo Comentado

```yaml
# ═══════════════════════════════════════════════════════════════
# IDENTIDAD
# ═══════════════════════════════════════════════════════════════
name: "sweep_continuation_short"        # Nombre único
version: "2.0"                          # Versión post-optimización
description: >                          # Descripción multi-línea
  Short post-sweep alcista con burst agresivo confirmando
  continuación bajista. Opera la reversa después de un barrido
  de liquidez de shorts.
direction: "SHORT"                      # Apuesta bajista
enabled: true                           # Activa

# ═══════════════════════════════════════════════════════════════
# CONFIGURACIÓN OPERATIVA
# ═══════════════════════════════════════════════════════════════
primary_timeframe: "5m"                 # Scalping en velas de 5 minutos
cooldown_seconds: 300                   # 5 min entre señales
max_daily_trades: 10                    # Máximo 10 trades por día

# ═══════════════════════════════════════════════════════════════
# CONTEXTO DE MERCADO
# Solo opera en tendencia bajista (el sweep alcista es la trampa
# que precede la continuación bajista)
# ═══════════════════════════════════════════════════════════════
allowed_market_modes:
  - TRENDING_BEARISH

# ═══════════════════════════════════════════════════════════════
# CONDICIONES DE ENTRADA
# 
# Tesis: un sweep alcista (BUY) barre los stops de shorts.
# Después del sweep, si hay un burst de agresivos vendedores,
# el mercado va a continuar bajando. El sweep fue una trampa.
# ═══════════════════════════════════════════════════════════════
required_conditions:   # canónico (`entry_conditions` solo se acepta como fallback backward-compat, ver strategy_loader.py)

  # ── REQUIRED: Sweep alcista detectado ────────────────────────
  # sweep_direction == "BUY" = barrieron hacia arriba (trampa alcista)
  # Para SHORT, queremos que el sweep haya sido alcista (BUY)
  - module: "orderflow"
    indicator: "sweep_direction"
    operator: "=="
    value: "BUY"
    description: "Sweep alcista detectado (trampa para shorts)"

  # ── REQUIRED: Confirmación sweep activo ──────────────────────
  - module: "orderflow"
    indicator: "sweep_detected"
    operator: "=="
    value: true
    description: "Sweep activo confirmado"

  # ── REQUIRED: Burst agresivo vendedor ────────────────────────
  # Después del sweep, los vendedores agresivos confirman la dirección real
  - module: "orderflow"
    indicator: "aggressive_burst_detected"
    operator: "=="
    value: true
    description: "Burst de órdenes agresivas detectado"

optional_conditions:
  min_required: 1
  conditions:
  # ── OPCIONAL: Delta corriente bajista ────────────────────────
  - module: "orderflow"
    indicator: "delta_current"
    timeframe: "5m"
    operator: "<"
    value: -50
    description: "Delta corriente bajista en 5m"

  # ── OPCIONAL: Sesgo macro bajista ────────────────────────────
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: "<"
    value: 0
    description: "Delta acumulado 24 barras 4H negativo (sesgo bajista)"

# ═══════════════════════════════════════════════════════════════
# CONDICIONES DE SALIDA (complementarias al ExitManager)
# Vacías — dejamos que ExitManager maneje todo
# ═══════════════════════════════════════════════════════════════
exit_conditions: []

# ═══════════════════════════════════════════════════════════════
# GESTIÓN DE RIESGO
# SL 0.5%, TP1 a 1.5R (0.75%), TP2 a 2.5R (1.25%)
# ═══════════════════════════════════════════════════════════════
stop_loss:
  type: "fixed_pct"
  value: 0.5                            # 0.5% = ~$400 en BTC $80k

take_profit:
  type: "rr_ratio"
  value: 1.5                            # TP1 = 1.5 × SL = 0.75%

take_profit_2:
  type: "rr_ratio"
  value: 2.5                            # TP2 = 2.5 × SL = 1.25%

# ═══════════════════════════════════════════════════════════════
# SALIDAS AVANZADAS (ExitManager)
# ═══════════════════════════════════════════════════════════════
exit_config:
  trailing:
    enabled: true                       # Trailing stop activado
    type: "structure"                   # Usa VPOC/VWAP como niveles
    activation_rr: 1.0                  # Se activa al alcanzar 1R de ganancia
    use_vpoc: true
    use_swing: true                     # NO IMPLEMENTADO (no-op) — swing detection sin implementar; solo VPOC/VWAP están activos
    offset_pct: 0.05                    # 0.05% de margen bajo el nivel
  tp1_close_pct: 50                     # Cerrar 50% en TP1
  context_invalidation: true            # Salir si Market Mode cambia a no permitido
  max_hold_seconds: 3600                # Máximo 1 hora
  exit_on_exhaustion: false             # No usar (requiere depth module)

# ═══════════════════════════════════════════════════════════════
# POSITION SIZING (basado en convergencia — fase de validación)
# ═══════════════════════════════════════════════════════════════
position_size:
  base_pct: 1.0           # Tamaño base 1% del capital
  per_extra_optional: 0.25 # +0.25% por cada opcional extra sobre el mínimo
  max_pct: 2.5            # Tope 2.5%

# ═══════════════════════════════════════════════════════════════
# TAGS
# ═══════════════════════════════════════════════════════════════
tags:
  - sweep
  - continuation
  - orderflow
  - scalping
```

---

## 16. Errores Comunes y Cómo Depurarlos

### Error: "Indicador X no existe en el registry"
El nombre del indicador no coincide con lo que publica el módulo.
Verificar en `TRIGGER_WEIGHTS_DESIGN.md` o correr el backend y ver el endpoint
`GET /api/indicators/snapshot` para ver los nombres reales.

### Error: 0 trades en 69 días
Posibles causas:
1. **Market Mode incompatible** → `allowed_market_modes` no incluye el modo dominante del período
2. **Indicadores retornan None** en backtest (especialmente depth en fast/precise)
3. **Thresholds muy altos en required_conditions** → nunca se cumplen todas simultáneamente
4. **min_required de opcionales muy alto** → se exige más opcionales de las que existen
5. **Cooldown muy largo** → estrategia bloqueada entre señales

Depuración: Correr backtest con logging verbose y buscar las líneas "signal=HOLD — required".

### Error: 100% exit_condition
Las exit_conditions del YAML cierran los trades inmediatamente.
Solución: Vaciar exit_conditions y confiar en el ExitManager.

### Error: PF < 1.0 con WR > 45%
Los trades ganadores ganan poco (RR real < 1.0). El SL puede estar demasiado
amplio respecto al TP, o el trailing cierra prematuramente.

### Error: type mismatch (operator ">" con value "BULLISH")
Estás usando un operador numérico (>) con un indicador de tipo string.
Verificar el tipo de dato del indicador en la sección 6.

### Error: direction LONG con sweep_direction == "SELL"... ¿?
Recordar: sweep_direction indica QUÉ DIRECCIÓN FUE BARRIDA, no hacia dónde vas.
- sweep "SELL" = barrieron hacia abajo = stops de longs → después va a SUBIR → LONG
- sweep "BUY" = barrieron hacia arriba = stops de shorts → después va a BAJAR → SHORT

---

*Manual de referencia YAML v2.0 — RTB-Flow Strategy Generator*
*Última actualización: 2026-04-03 — Sistema de Convergencia Directa (sin Scorecard/Pesos/CS)*
