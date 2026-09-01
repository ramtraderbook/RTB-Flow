# Design Spike — Book-aware fills contra el order book L2 reconstruido (Fase 3b / P1.3 / `nautilus_l2_fill`)

> **IMPLEMENTATION UPDATE:** este spike conserva su rationale histórico, pero el carril `nautilus_l2_fill` ya existe como replay **EXPERIMENTAL, backtest-only, sensitivity-only y non-promotable**. La autoridad de entrada es operator-owned y exige `self_approved=false`; el flujo canónico es adquisición autorizada -> snapshot inmutable -> ReplayBundle v3 -> persistencia CLI/API atómica -> verificador `--repeat 2`. `captured_market` prueba inputs capturados, no queue/FIFO fidelity, paper/live parity, edge, PnL certification ni mainnet readiness. El **bucketed depth actor tier** y este carril son independientes: queda pendiente la **calibrated book/queue/fill fidelity** y **neither grants promotion**.

> **Runtime boundary:** raw L2/aggTrade mantienen su identidad en el bundle; `fixture` nunca certifica captura. Un gap hace CLEAR y solo un checkpoint posterior permite reseed; cada segmento usa motor fresco y censura exposición de frontera. El validador, hash, tamper o fallo de persistencia es fail-closed, sin fallback a `nautilus_trade_fill`/compat.

> **Tipo de documento:** DESIGN SPIKE histórico/superseded. Es arquitectura de referencia, **cero código**.
> No prescribe el estado operativo actual: el replay authority-bound ya está shippeado.
> Sus alternativas y precondiciones restantes describen solo la fidelidad calibrada de
> libro/cola/fill que falta, no la existencia ni la habilitación del carril.
>
> **Estado del feature:** `nautilus_l2_fill` = ✅ EXPERIMENTAL para replay L2 explícito de backtest; no es credencial de promoción ni habilita paper/testnet/live/mainnet.
> Ver `docs/NAUTILUS_STATUS.md` §4.1–§4.2 y §5.
>
> **Fecha del spike:** 2026-07. **Rama de trabajo:** `nautilus-l2-fills-design-spike` (worktree desde master).

---

## 1. Objetivo y alcance

**P1.3** (a.k.a. `nautilus_l2_fill`, "escalón 3" de la escalera de fidelidad de
`docs/NAUTILUS_STATUS.md` §4.1) es el modo de ejecución en el que una orden se llena
**caminando el order book L2 real** — consume liquididad nivel por nivel desde la mejor
punta hacia afuera, produce fills parciales, un precio promedio ponderado por volumen
(VWAP de ejecución) y **slippage real derivado del libro**, en vez de asumir un precio
de fill a nivel trade/vela. La fuente del libro es el **reconstructor L2 determinístico**
(`backend/recorder/depth_l2_reconstructor.py`, ya construido y mergeado), alimentado por
los diffs+checkpoints crudos del `DepthL2RawRecorder`.

El resto de este documento es análisis **histórico/superseded** del diseño previo al
ship del carril. Las precondiciones que conserva aplican únicamente a la calibración
posterior de fidelidad de libro/cola/fill, no a la disponibilidad de `nautilus_l2_fill`.

**Non-goals (fuera de alcance de este spike y de la v1 del feature):**

- **Queue-position real** por orden. Es **imposible** sobre el stream público de Binance
  (no expone order IDs). El techo duro está en §6 — la v1 lo modela conservador, no lo
  finge.
- **Portar el resto del Módulo 3.2** (pulling/spoofing/flipping/pay_movement y otros pendientes; layering ya fue portado después de este spike).
  El fill-model L2 y el port de esos detectores comparten la misma dependencia (L2 crudo
  acumulado) pero son trabajos separados. Ver `docs/BACKTEST_INDICATOR_TIERS.md`.
- **Rediseñar la ejecución nativa** ya existente (`nautilus_trade_fill`) ni tocar el
  Cribado/cache. P1.3 es un modo **aparte**, opt-in, que convive.
- **Latency modeling completo** como parte de v1 (ver §8 — ya existe un `LatencyModel`
  opt-in con default cero, pero atarlo al feed L2 se decide aparte).

---

## 2. Estado actual (verificado contra el repo)

Todo lo de abajo está leído del código, no asumido.

### 2.1 Hoy los fills NO son book-aware

Los tres modos de ejecución están declarados en
`backend_nautilus/backtest/config.py:6-10`:

```
ExecutionMode = Literal["compat_fixed_slippage", "nautilus_trade_fill", "nautilus_l2_fill"]
```

- **Default:** `execution_mode: ExecutionMode = "nautilus_trade_fill"` (`config.py:30`).
- **`compat_fixed_slippage`** — `TradeSimulator` con slippage fijo (`slippage_pct: float = 0.01`,
  `config.py:53`). Bridge de regresión legacy/baseline.
- **`nautilus_trade_fill`** — fills nativos del `SimulatedExchange` a nivel trade/vela +
  event ledger real. Es el default canónico. **No camina el libro**: la liquidez que
  dispara la señal se asume disponible al precio de la señal/vela.
- **`nautilus_l2_fill`** — **HISTÓRICO/SUPERSEDED: estado pre-ship**. Levanta `NotImplementedError` explícito en
  `backend_nautilus/signals/yaml_signal_strategy.py:358-365`:

  > `"nautilus_l2_fill requires L2 depth actors and fill extraction that have not been built.
  > This is intentional — silent fallback to compat would violate fidelity."`

  El API lo lista como modo válido (`backend_nautilus/api/backtest_routes.py:78`,
  `_EXECUTION_MODES`) pero cualquier run que lo pida revienta con el `NotImplementedError`
  — nunca cae silenciosamente a otro modo (respeta la regla de fidelidad).

**Consecuencia de fidelidad:** para estrategias de microestructura (scalping de spread
apretado, tamaño que mueve el libro, depth) el fill ES el edge, y hoy no lo modelamos
fielmente. Por eso todo el Módulo 3.2 Depth está gateado **SCREENING-only** (ver §2.3).

### 2.2 El reconstructor L2 existe — es la fuente de datos

`backend/recorder/depth_l2_reconstructor.py` (`DepthL2Reconstructor`) reconstruye el book
en cualquier timestamp a partir de los Parquet de diff+checkpoint. API pública verificada:

| Método / propiedad | Contrato |
|---|---|
| `load(start_ts_ms, end_ts_ms)` | Carga a memoria el rango (con lookback para la semilla). Degrada a vacío si no hay archivos — **nunca lanza excepción** (esta garantía es de `load()`, no del resto de la API). |
| `reconstruct_book_at(target_ts_ms) -> dict` | Snapshot puntual. Retorna `{"bids": {price:qty}, "asks": {price:qty}, "ts", "gap": bool, "checkpoint_ts"}`. `bids` ordenado desc, `asks` asc. Book vacío si no hay checkpoint semilla (`checkpoint_ts=-1`). |
| `iter_reconstructed_grid(start, end, sample_interval_ms, bucket_size) -> list[dict]` | Grilla temporal walk-forward, bucketizada por lado. Cada columna `{"ts","mid","buckets","gap"}`. **Sí puede lanzar `ValueError`** si `sample_interval_ms <= 0` — no hereda el "nunca lanza excepción" de `load()`. |
| `last_data_ts -> int` | Timestamp (ms) del último dato en disco cargado; `-1` si no hay. Evita servir columnas reconstruidas más allá del último dato real ("frozen tail"). |
| `checkpoint_count` / `diff_count` | Diagnóstico de cobertura (`>0` ⇒ hay datos reconstruibles). |

**Garantías (del docstring, verificadas):**

- **Puro y determinístico**: mismas entradas → misma salida, bit a bit. No usa wall-clock
  en la lógica (solo el campo `timestamp` grabado). Cumple la regla de sim-time de `CLAUDE.md`.
- **Detección de gap**: respeta la regla de secuencia Binance `diff.pu == prev_diff.u`. Un
  quiebre (`pu != prev.u`, con `pu != -1`) marca `gap: True` en el resultado — el estado del
  book es poco confiable hasta el próximo checkpoint. El seed de `prev_u` desde el
  `checkpoint.last_u` (FIX C1) evita el falso-negativo del primer diff post-checkpoint.
- **Semántica Binance @depth al pie de la letra**: qty absoluta por nivel; `qty==0` elimina;
  checkpoint con `last_u` = `final_update_id` del último diff plegado (evita doble-conteo
  same-ms).

**Límites conocidos (del propio código):**

- **Sin queue position** — reconstruye el libro agregado por precio, no la fila de órdenes
  en cada nivel. Es una limitación del dato de origen, no del reconstructor (ver §6).
- **No provee tick size** — devuelve niveles de precio crudos; el tick ($0,10 para
  BTCUSDT UM) es metadata del instrumento, no del reconstructor (ver §5).
- **Vive en el árbol `backend/` (legacy)** aunque es un módulo puro (solo pandas). El
  consumidor L2 en `backend_nautilus/` lo importa cross-tree o lo mueve/adapta — decisión
  abierta (§8).

### 2.3 El recorder L2 crudo — recién mergeado, acumulando

`backend/recorder/depth_l2_raw_recorder.py` (`DepthL2RawRecorder`) graba dos streams a
Parquet nested por día:

```
data/{symbol}/depth_l2_raw/diff/YYYY-MM-DD.parquet         # U/u/pu reales + niveles
data/{symbol}/depth_l2_raw/checkpoint/YYYY-MM-DD.parquet   # snapshot completo + last_u
```

Hechos verificados relevantes para P1.3:

- **NO se inicia automáticamente** con el backend — requiere `start()` explícito vía API/CLI
  (docstring + `start()`). Consecuencia: la acumulación de data **hay que activarla a
  propósito**; hoy puede haber cero días grabados.
- **Queue-position explícitamente fuera de alcance** del recorder (docstring líneas 22-23):
  "este recorder NO modela ni persiste identificadores de orden individuales".
- **Backpressure = drop-oldest** (`_append_bounded`, hard cap por deque `maxlen`). Bajo
  disco lleno / executor atascado descarta las filas **más viejas** con warning
  rate-limited. Para un stream cuyo valor es la **continuidad de U/u/pu**, un drop rompe la
  reconstrucción hasta el próximo checkpoint → se materializa como `gap`.
- **Gap-marker row DIFERIDO y atado a P1.3** (comentario en `_append_bounded`, R2): persistir
  un row "gap marker" para detección determinística de huecos al reconstruir **queda para
  P1.3**. Hoy un drop se detecta indirectamente por el quiebre de secuencia, no por un
  marcador explícito.

### 2.4 Qué maquinaria Nautilus ya existe vs. qué se usa

`docs/NAUTILUS_STATUS.md` §4.1 lo dice textual: **"Nautilus YA trae la maquinaria del
escalón 3"** — `SimulatedExchange` + `BookType.L2_MBP` + `OrderBookDepth10`/`OrderBookDelta`.
Por eso P1.3 **no es construir un motor de fills**, es *enchufar* nuestra data L2 al motor
que ya existe y **validarlo**.

Lo que hoy se usa (verificado en `scripts/run_backtest_nautilus.py:1782-1799`; `engine_runner.py:1606`
solo lo referencia en un comentario, no es donde vive la llamada):

- El venue se agrega como `engine.add_venue(venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
  account_type=AccountType.MARGIN, ...)` — **sin `book_type=L2_MBP`** (default L1). No hay
  feed de `OrderBookDelta`/`OrderBookDepth10` al exchange.
- La data que hoy entra es `TradeTick` (aggTrades, `engine_runner.py:1684-1703`) y el
  `BucketedDepthSnapshot` **custom data** ($100-bucketed, NO L2 crudo —
  `backend_nautilus/data/depth_data.py`, `catalog_helpers.py:196`) que consumen los actores
  de depth SCREENING. Ese bucketed snapshot **no sirve para fills** (finding Engram #2300).
- Ya existe soporte de latencia opt-in (default cero) aplicado solo al venue de replay, nunca
  al Cribado: `backend_nautilus/backtest/latency.py` define el helper `latency_nanos_from_ms`
  (traduce ms → nanos por hop); el `LatencyModel` en sí es la clase de
  `nautilus_trader.backtest.models`, instanciada en `run_backtest_nautilus.py` con esos nanos
  (`venue_kwargs["latency_model"] = LatencyModel(**latency_nanos)`). `latency.py` NO define
  `LatencyModel`, solo el helper de conversión. Relevante para §8.

### 2.5 Trust tier depth: SCREENING-only

`docs/BACKTEST_INDICATOR_TIERS.md`: **todo el Módulo 3.2 es SCREENING-only**. DOM/WALLS/
STACKING/EXHAUSTION están portados y son usables en Cribado ("¿genera señales?"), pero
**NO** promocionables a VALIDATED/paper/testnet/real **hasta que exista P1.3 (fills
book-aware)**. La fila `queue-position` de esa matriz está marcada 🔴 **IMPOSIBLE**. P1.3 no promueve: tanto el carril como el tier de actores depth quedan fuera de promoción hasta la calibrated book/queue/fill fidelity.

---

## 3. Precondiciones / gates para EMPEZAR a implementar

De `docs/NAUTILUS_STATUS.md` §4.2 — la secuencia manda, estamos en el paso 1 de 4 y P1.3 es
el paso 4:

> 1. Screening de depth (walls/stacking) — **← acá estamos hoy**.
> 2. Encontrar una estrategia de depth que muestre **edge real** en screening.
> 3. Validar el finalista en **paper/testnet** (fills reales — sin P1.3).
> 4. **P1.3** — solo si depth se vuelve un pilar Y el paper te frena la iteración.

**El gatillo — construir P1.3 SOLO cuando los tres se cumplan a la vez:**

1. walls/stacking (u otro depth) produce una estrategia que screening confirma con **edge**, Y
2. el `DepthL2RawRecorder` tiene **semanas de data L2 cruda** acumulada (hoy: recién
   mergeado, potencialmente cero días — hay que **activarlo** primero, ver §2.3), Y
3. estás **quemando demasiado tiempo en paper** validando finalistas de depth.

Hasta entonces, **testnet/real cubre la fidelidad de fills** de los finalistas de depth
(paper NO — corre sobre `SimulatedExchange` L1, ver la jerarquía de verdad de referencia en
§7.0), y construir P1.3 sería fabricar fills de precisión para estrategias que todavía no
existen — sin data real contra la cual validarlos.

**Ownership / collision note:** P1.3 pertenece a **Phase 5** del roadmap y a los **agentes
del motor Nautilus** (`backend_nautilus/`). Toca el path de ejecución nativo
(`SimulatedExchange`, event ledger, fidelity gates). `native-intrabar-bracket-exits` tocó ese
mismo territorio y **ya está mergeado** (`native_bracket_exits: bool = True` es el default de
**backtest** en `backend_nautilus/backtest/config.py:43`; en live sigue pineado `False` hasta
validación del owner). Su openspec change vive en
`openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` (**archivado** al momento de este
spike) — es infraestructura ya en el default que un implementador de P1.3 debe **reusar**
(§4.3, §4.4), no
negociar. El riesgo de colisión real es más genérico: cualquier otro trabajo concurrente sobre
el path de ejecución nativo Nautilus / Phase 5 en el momento en que P1.3 se levante (ver §7 y
§4.4 para el arnés de paridad/determinismo a reusar).

---

## 4. Diseño propuesto del fill-model

### 4.1 Principio: caminar el libro

Dada una orden de tamaño `Q` en un lado, al timestamp de decisión `T`:

1. Reconstruir el book en `T`: `book = reconstructor.reconstruct_book_at(T)`.
2. Tomar los niveles del lado contrario (una compra consume `asks`, una venta consume
   `bids`), **ordenados desde la mejor punta hacia afuera** (asks asc, bids desc — el
   reconstructor ya los devuelve ordenados).
3. Consumir liquidez nivel por nivel: en cada nivel `(price_i, qty_i)` se llena
   `min(qty_restante, qty_i)`; se acumula `filled += min(...)`, `notional += min(...)*price_i`.
   Continuar hasta `filled == Q` o hasta agotar los niveles disponibles.
4. Producir:
   - **Fills parciales** por nivel (o un fill agregado con desglose, según lo que el
     `SimulatedExchange` exponga — ver §4.2).
   - **VWAP de ejecución** = `notional / filled`.
   - **Slippage real** = `VWAP_ejecución - mejor_punta` (firmado según lado).
   - **Estado de fill incompleto** si `filled < Q` (el libro reconstruido no tenía
     liquidez suficiente en los niveles cargados) — **nunca** rellenar el faltante a un
     precio inventado; reportar parcial honesto (mismo espíritu que el `None` explícito de
     los indicadores no computables).
5. Marcar el fill como **no confiable** (o rechazarlo / degradarlo) si el snapshot trae
   `gap: True` — el book en ese instante es sospechoso. Política exacta = decisión abierta (§8).
   **Ojo:** este paso está escrito para la forma `reconstruct_book_at(T)["gap"]` de la
   Opción II (§4.2), donde hay un snapshot puntual con flag `gap` explícito por fill. Bajo la
   Opción I (recomendada), el `SimulatedExchange` consume un stream de `OrderBookDelta` — no
   hay un `reconstruct_book_at(T)` por fill, y el motor nativo no tiene noción de "gap". Cómo
   se traslada esta detección de gap al mundo Opción I es una decisión abierta propia (§4.2, §8).

### 4.2 Dos caminos de integración con Nautilus (decisión de diseño)

El objetivo es **no reinventar el matching engine**. Hay dos formas de enchufar la data L2, a
evaluar en implementación:

**Opción I — Alimentar el `SimulatedExchange` nativo con un book L2 (preferida si es viable).**
Configurar el venue con `book_type=BookType.L2_MBP` y emitir un stream de `OrderBookDelta`
(o snapshots `OrderBookDepth10`) derivado del reconstructor, de modo que el matching engine
nativo de Nautilus camine el libro por nosotros. Ventaja enorme: **mismo path de ejecución y
mismo event ledger** que `nautilus_trade_fill` → los fills salen de eventos `OrderFilled`
reales, se reusan las métricas y gates existentes, y se hereda el modelo de latencia
(`latency.py`) y las órdenes bracket nativas de `native-intrabar-bracket-exits`. Riesgo:
traducir fielmente diffs Binance (@depth@100ms, qty absoluta) a la semántica
`OrderBookDelta` de Nautilus, y validar que el matching nativo coincida con nuestro walk
manual.

**Decisión abierta propia de la Opción I — plomería del flag de gap.** El reconstructor expone
`gap: True` por snapshot puntual (`reconstruct_book_at(T)`), pero bajo Opción I no hay un
snapshot puntual por fill: el `SimulatedExchange` consume un stream continuo de
`OrderBookDelta` y no tiene concepto de "gap". Si esta traducción no se diseña explícitamente,
el mecanismo de honestidad del propio spike (§4.1 paso 5, §5) se pierde al seguir la
recomendación de la Opción I. La capa de FEED (la que traduce diffs → `OrderBookDelta`) debe:
detectar los quiebres de secuencia (misma regla `pu != prev.u`) al momento de traducir, re-
sembrar desde el checkpoint siguiente cuando ocurre un quiebre, y suprimir o etiquetar los
fills que caen en la ventana de gap (vía side-channel — ej. anotación en el evento u otro
canal fuera del `OrderBookDelta` nativo, ya que ese tipo no tiene campo `gap`). Diseño exacto
= decisión abierta (§8).

**Opción II — Fill-model custom que consulta el reconstructor.** Un componente propio que,
al momento de una orden, llama `reconstruct_book_at(T)`, camina el libro (§4.1) y emite el
fill resultante al ledger. Más control sobre la semántica exacta, pero **reimplementa** parte
del matching y **debe replicar** el contrato de eventos/ledger para no romper métricas ni
paridad. Mayor superficie de bug de fidelidad.

**Recomendación del spike:** intentar la **Opción I** primero (reusa el motor probado y el
ledger canónico; es lo que la frase "enchufar nuestra data al motor que ya existe" de
`NAUTILUS_STATUS.md` §4.1 sugiere). Caer a la Opción II solo si la traducción diff→delta
resulta impracticable. En ambos casos, `nautilus_l2_fill` reemplaza el `NotImplementedError`
de `yaml_signal_strategy.py:358` por el routing real, **sin fallback silencioso**.

### 4.3 Convivencia con lo existente

- **Modo opt-in.** `nautilus_l2_fill` se elige explícito (CLI `--execution-mode`, API
  `_EXECUTION_MODES`). El default sigue siendo `nautilus_trade_fill`. Cero impacto en el
  Cribado (`nautilus_cache_evaluator` / `build_cache_nautilus`), igual que el carve-out ya
  mergeado de `native-intrabar-bracket-exits`.
- **Bracket exits nativos (ya mergeados, para reusar).** Si se va por la Opción I, las órdenes
  SL stop-market + TP limit reduce-only OCO de `native-intrabar-bracket-exits`
  (`native_bracket_exits: bool = True`, default de backtest) matchean contra el mismo book L2 —
  la resolución intrabar por orden de tick se vuelve además book-aware, gratis. Ese change
  explícitamente dejó "Module 3.2 depth / L2 queue-position fills (`nautilus_l2_fill` stays
  separate)" como non-goal
  (`openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/proposal.md`) — así que **este spike
  es su continuación natural sobre infraestructura terminada, no un duplicado ni una
  coordinación con trabajo en vuelo**.
- **Feed de depth para fills ≠ feed de depth para indicadores.** Los actores SCREENING
  consumen `BucketedDepthSnapshot` ($100). El fill-model L2 consume el **libro crudo
  reconstruido**. Son dos feeds distintos con dos fuentes distintas; no se mezclan.

### 4.4 Reusar el arnés existente

- **Event ledger** (`backend_nautilus/backtest/event_ledger.py`, `metrics.py`) — las métricas
  ya salen de `OrderFilled/PositionOpened/PositionClosed`. Opción I lo hereda gratis.
- **Fidelity gates** (`scripts/run_fidelity_gates.py`, §6 de STATUS) — P1.3 debe pasar
  determinism ×3 y no introducir wall-clock leaks. El reconstructor ya es sim-time puro, lo
  que ayuda.
- **Actor planner / depth feed gating** (`engine_runner.py:feed_depth_for_day_if_active`) — el
  patrón de "solo alimentar depth cuando el plan lo requiere" es el molde para gatear el feed
  L2 solo cuando `execution_mode == nautilus_l2_fill`.

---

## 5. Contrato de datos

Lo que el fill-model necesita, y de dónde sale:

| Dato | Fuente | Notas |
|---|---|---|
| Snapshot del book al `T` de fill | `reconstructor.reconstruct_book_at(T)` → `{bids, asks, ts, gap, checkpoint_ts}` | `bids`/`asks` = dict `price→qty` agregado por precio, ya ordenado. |
| Qty por nivel | Idem (values del dict) | Cantidad **agregada** en ese precio, no por-orden. |
| Flag de confiabilidad | Campo `gap` del snapshot | `True` ⇒ book sospechoso en ese instante (secuencia rota / drop del recorder). |
| Frontera de datos | `reconstructor.last_data_ts` | Si `T > last_data_ts` ⇒ no hay dato real; **no** servir un book congelado. |
| Cobertura del rango | `checkpoint_count` / `diff_count` tras `load()` | `0` ⇒ el rango no tiene data L2 grabada → P1.3 no puede correr ahí. |
| **Tick size** | **Metadata del instrumento** (definición Nautilus del `Instrument` BTCUSDT UM, $0,10) | **NO** lo da el reconstructor. Necesario para cuantizar precios/slippage. |

**Garantías del reconstructor (repetidas acá como contrato):** determinístico bit-a-bit,
sim-time puro, `gap` explícito, degrada a vacío sin excepción (esto último es de `load()`,
`iter_reconstructed_grid` sí puede lanzar `ValueError` — ver §2.2). **Límites:** sin
queue-position, sin tick size, agregación por precio (no por-orden), cross-tree (`backend/`).

**Precondición de validez (distinta del flag de confiabilidad `gap`):** un fill a `T` solo es
reconstruible si hubo checkpoint semilla — `reconstruct_book_at(T)` retorna `checkpoint_ts=-1`
(con `gap: False`, book vacío) cuando no hay semilla, así que "no hay data" **NO** se
distingue por el flag `gap`. El fill-model debe exigir `checkpoint_ts != -1` (y, a nivel rango,
`checkpoint_count > 0` / `diff_count > 0` tras `load()`) como precondición de validez, **antes**
de mirar `gap` como señal de confiabilidad del book ya reconstruido — son dos chequeos
distintos, no uno solo.

**Sobre `CHECKPOINT_LOOKBACK_MS` (10 min) — corrección de alcance:** esta constante acota
cuánto hacia atrás de `start_ts_ms` busca `load()` el checkpoint-semilla al leer los Parquet
(y descarta como STALE un checkpoint más viejo que eso — FIX W1/W2). **No** es una regla de
frescura por-T: una vez cargada una semilla válida (aunque el checkpoint esté horas antes de
`T`, mientras los diffs intermedios estén completos), `reconstruct_book_at(T)` la usa sin
exigir un checkpoint "reciente respecto de T". La honestidad del book depende de la
completitud de los diffs (detectada vía `gap`), no de la antigüedad del checkpoint semilla en
sí. Si el recorder tuvo un drop (backpressure) o el stream se cayó, el book en esa ventana
llega con `gap: True` — y el fill-model debe tratarlo como tal, no promediar sobre un libro
roto.

**Decisión abierta de escala (ver §8.6):** el contrato de arriba está validado por diseño para
ventanas ≤20 min (`FIX W2`). Un backtest P1.3 multi-semana necesita una estrategia de carga
chunked/por-día (no `load()` de todo el rango de una sola vez) — sin resolver todavía.

---

## 6. El techo duro: queue position

**Binance perp público no expone order IDs.** Consecuencia directa (confirmada en
`NAUTILUS_STATUS.md` §4.2 "Techo conocido" y en la matriz 🔴 IMPOSIBLE de
`BACKTEST_INDICATOR_TIERS.md`): **la posición real en la fila de un nivel es imposible de
reconstruir**. Sabemos cuánta cantidad hay a un precio, pero **no** cuántas órdenes hay
delante de una hipotética orden nuestra ni cuándo se ejecutarían.

**A quién afecta:**

- **Órdenes taker / market** — poco afectadas: cruzan el spread y consumen liquidez del lado
  contrario; el walk del §4.1 las modela bien (slippage real por caminar niveles). Este es el
  caso central de la mayoría de las entradas/exits del sistema.
- **Órdenes maker / limit passive** — **acá pega el techo**. Un fill maker depende de cuánta
  cantidad se ejecutó *delante* de la nuestra en ese nivel antes de que llegue nuestro turno.
  Sin order IDs no hay verdad; cualquier número es un modelo.

**Cómo modelarlo conservador (no fingir precisión):**

- **Asunción pesimista de fila (default v1):** asumir que nuestra orden limit está **al final
  de la fila** del nivel — se llena solo cuando el volumen agresivo consumido en ese precio
  (medible desde el stream de aggTrades) **supera toda la cantidad que había delante** (la qty
  del nivel al momento de postear). Esto **subestima** los fills maker, que es el sesgo seguro:
  preferimos declarar "no se llenó" a fabricar un fill optimista que en real no ocurre.
- **Alternativa documentada, no default:** un FIFO probabilístico (estilo hftbacktest, §9)
  estima una posición esperada en la fila. Es más realista pero introduce un parámetro no
  verificable contra la verdad — queda como mejora futura, **nunca** como base sin validación.
- **Regla de honestidad:** en el reporte, marcar los fills maker como **modelo pesimista**, no
  como verdad. Una estrategia cuyo edge dependa de fills maker precisos **no** se promueve a
  real basándose solo en P1.3 — se valida contra la jerarquía de verdad de terreno de §7.0.
  **Corrección de precisión:** en **paper** el fill maker sigue siendo **simulado**
  (`SimulatedExchange`/Sandbox, ver §7.0) — NO es real ahí. El fill maker real recién aparece
  en **testnet** (motor de matching real de Binance, aunque con libro delgado/no
  representativo) y en **real** con capital pequeño.

---

## 7. Plan de validación de fidelidad (la sección más importante)

Construir P1.3 sin validarlo es **peor** que no tenerlo: da falsa confianza en un número que
parece "execution-grade" pero podría estar inventado. La regla de `CLAUDE.md` es tajante:
**la fidelidad se audita abriendo TRADES reales, no solo gates**. Un gate que compara dos
salidas del MISMO code path (snapshot-vs-snapshot) es ciego a los bugs de ese path.

### 7.0 Jerarquía de verdad de terreno (ground truth) — leer ANTES de diseñar el resto de §7

`CLAUDE.md` es tajante: **un gate que compara dos salidas del MISMO code path
(snapshot-vs-snapshot) es ciego a los bugs de ese path.** Este spike casi cae en esa trampa: la
primera redacción de esta sección llamaba "fills reales" a los fills de **paper**. Verificado
contra
`backend_nautilus/live/sandbox_factory.py` + `backend_nautilus/live/config.py`: el modo paper
rutea órdenes vía `SandboxLiveExecClientFactory` → `SandboxExecutionClient`, que envuelve
internamente un **`SimulatedExchange`** — el mismo tipo de motor de simulación L1 (no
book-aware) que hoy da los fills de `nautilus_trade_fill`. Es decir: **paper es OTRA
simulación**, de fidelidad *menor* que el propio modelo L2 bajo prueba (paper no camina el
libro; P1.3 sí). Comparar P1.3 (SimulatedExchange + L2 reconstruido) contra paper
(SimulatedExchange + ticks live, sin L2) es **modelo contra modelo** — exactamente la ceguera
"dos salidas del mismo code path" que este spike invoca a `CLAUDE.md` para rechazar.

**Jerarquía de verdad de terreno, explícita:**

1. **Paper (`SimulatedExchange` vía Sandbox)** = fills **simulados**. Usable **solo** para
   paridad de señal/estructura (trade-count, secuencia de dirección, `exit_reason`) — **NUNCA**
   como verdad de terreno de slippage. No comparar slippage a nivel tick contra paper.
2. **Testnet** = motor de matching **real** de Binance (fills reales), pero con un order book
   **delgado / no representativo** de producción → sirve para validar la mecánica de
   walk-the-book (que el modelo camina niveles, produce parciales, etc.) con la salvedad de que
   su liquidez ≠ producción; el slippage a nivel tick contra testnet dice poco sobre fills de
   tamaño productivo.
3. **Fills con capital real, tamaño chico** = la **única** verdad de terreno real de slippage
   — y hoy está **⛔ gateado** (B5: sin capital real hasta evidencia sostenida en testnet +
   habilitación manual, ver `LiveConfig.mainnet_*` / `docs/NAUTILUS_STATUS.md`). En consecuencia,
   la validación completa de slippage de P1.3 queda ella misma detrás del gate B5.

Esto **no bloquea el spike** — lo que hace es precisar qué significa "P1.3 validado": no basta
con matchear paper. El §7.2 de abajo separa qué mundo (paper/testnet/real) sirve para qué
criterio (§7.3), en vez de tratarlos como una sola fuente de verdad.

### 7.1 Gate previo, determinístico (solo Opción I) — antes de ir a trade-by-trade

Antes de correr la prueba trade-by-trade (§7.2, cara/costosa, con ruido de mercado real), un
gate barato y **determinístico** para la capa de traducción de la Opción I: consumir el stream
traducido de `OrderBookDelta` en el motor de matching de Nautilus y comparar el estado del book
resultante, para T muestreados, contra `reconstruct_book_at(T)`. Ambas salidas deben coincidir
exactamente (mismos niveles bid/ask, mismas qty). Esto caza bugs de traducción diff→delta
(el riesgo explícito de la Opción I en §4.2) de forma determinística y barata, sin esperar al
ruido de nivel trade.

**Distinción importante:** este SÍ es un gate legítimo "mismo code path" (compara dos vistas
del MISMO book reconstruido — una vía el reconstructor directo, otra vía el motor Nautilus
consumiendo la traducción) — pero es válido **únicamente** para verificar que la capa de
traducción no introduce bugs, **no** para validar la fidelidad de los fills (eso exige datos
externos al code path, ver §7.0/§7.3). No confundir uno con el otro: pasar este gate NO implica
que el modelo de fills esté validado.

### 7.2 La prueba principal: trade-by-trade contra la fuente de verdad correcta

1. **Correr la MISMA estrategia de depth** en dos o más mundos sobre el MISMO rango temporal:
   - **Mundo A — P1.3 backtest:** Replay Nautilus con `execution_mode=nautilus_l2_fill` sobre
     el book reconstruido de ese rango.
   - **Mundo B — paper (paridad estructural, NO slippage):** los fills **simulados** de paper
     (`SandboxExecutionClient`/`SimulatedExchange`) corriendo esa misma estrategia en vivo sobre
     ese período (el `LiveTradeRecorder` / `test_paper_parity` de la Phase 4 ya graba data live
     → replay; ese es el molde de captura). Usar SOLO para trade-count, secuencia de dirección
     y `exit_reason` (§7.0).
   - **Mundo C — testnet (mecánica de walk-the-book + slippage indicativo):** fills reales del
     matching engine de testnet sobre el mismo período, con la salvedad de liquidez no
     representativa (§7.0).
   - **Mundo D — real, tamaño chico (verdad de terreno de slippage):** solo disponible una vez
     destrabado B5; es la única comparación que valida slippage con autoridad.
   - **Precondición operativa:** el `DepthL2RawRecorder` debe estar **corriendo** (no arranca
     solo — §2.3) durante la ventana exacta usada como cualquiera de estos mundos de referencia;
     si no grabó esa ventana, P1.3 no tiene book reconstruible para compararla (§5).
2. **Comparar trade por trade**, no en agregado: para cada trade emparejado, `entry_price` y
   `exit_price` simulados vs. la fuente de verdad correspondiente a ese criterio (§7.0/§7.3). El
   agregado (PnL total, win-rate) puede cuadrar por compensación de errores — **el
   emparejamiento por-trade es lo que caza el bug**.
3. **Abrir los trades divergentes** y entender POR QUÉ divergen (slippage mal modelado, gap no
   detectado, queue-position, latencia). No basta con que el gate pase.

### 7.3 Criterios de aceptación (concretos)

> Los umbrales de abajo son **propuestas de arranque** — el owner los calibra con la primera
> tanda de data real. Se documentan acá para que el implementador tenga un blanco, no como
> ley inmutable. **Fuente de verdad por criterio, según §7.0** — el slippage NUNCA se valida
> contra paper.

- **Slippage de fill (taker):** desviación mediana de `entry_price`/`exit_price` simulado vs.
  **testnet o real** (nunca paper) **≤ 1 tick** ($0,10) y p95 **≤ ~3 ticks**, sobre trades sin
  `gap`. Contra testnet, tratar el resultado como **indicativo** (libro delgado); la validación
  con autoridad final es contra fills reales de tamaño chico (B5). Divergencias mayores ⇒ el
  walk del libro no matchea la realidad → bug o data insuficiente.
- **Dirección/estructura:** paridad estructural **exacta** (trade-count, secuencia de
  dirección, `exit_reason`) — mismo hard-block que los fidelity gates existentes (§6 de STATUS).
- **Fills sobre `gap`:** cuantificar qué fracción de fills cae en snapshots con `gap: True`. Si
  es material, la data L2 acumulada es insuficiente y **P1.3 no está listo para ese rango** —
  reportar `untested`, no pasar en silencio (mismo patrón que `missing_data` de los gates).
- **Fills maker:** **no** se le exige matcheo de precisión (§6). Se audita que el modelo
  pesimista **no** produzca más fills que la realidad (sesgo conservador verificado).
- **Determinismo:** dos runs idénticos de P1.3 → métricas **bit-idénticas** (determinism ×3,
  reusando el arnés de `test_backtest_determinism.py` / fidelity gates). El reconstructor ya es
  determinístico, así que un no-determinismo delataría un bug en el fill-model, no en la data.

### 7.4 El gate de promoción que P1.3 desbloquea

Hoy: depth = **SCREENING-only** (tope duro en `BACKTEST_INDICATOR_TIERS.md`). Con P1.3
validado según §7.0–§7.3, el ladder de `docs/STRATEGY_PROMOTION_WORKFLOW.md` se extiende para
depth:

```
SCREENING (Cribado, hoy) → VALIDATED (Replay Nautilus con nautilus_l2_fill, post-validación §7)
                         → paper → testnet → real
```

**Regla:** una estrategia de depth NO cruza de SCREENING a VALIDATED hasta que P1.3 pase la
auditoría trade-by-trade contra la jerarquía de verdad de terreno correcta (§7.0) para esa
clase de estrategia. P1.3 sin validar **no** promueve nada — es el gate, no un atajo.

---

## 8. Riesgos y decisiones abiertas

**Riesgos:**

- **Falsa confianza (el riesgo #1).** Un `nautilus_l2_fill` que corre y tira un PnL con pinta
  de "execution-grade" pero no fue auditado contra fills reales es **más peligroso** que el
  `NotImplementedError` actual. Mitigación: la §7 es bloqueante — sin ella, P1.3 se queda en
  SCREENING igual que hoy.
- **Data insuficiente / con gaps.** Si el recorder no acumuló semanas continuas (o tuvo drops
  por backpressure), el book reconstruido llega con `gap` frecuente y el fill-model valida
  contra nada. Precondición §3.2 + honestidad de `gap` §5.
- **Colisión en el path de ejecución nativo Nautilus.** `native-intrabar-bracket-exits` ya
  está mergeado (no es riesgo de drift con trabajo en vuelo), pero P1.3 sigue
  tocando el mismo path nativo (`SimulatedExchange`, event ledger). El riesgo real es con
  cualquier OTRO trabajo concurrente sobre ese path / Phase 5 cuando P1.3 se levante —
  coordinar ownership (§3) y reusar el arnés existente (§4.4) en vez de forkearlo.
- **Cross-tree (`backend/` → `backend_nautilus/`).** El reconstructor vive en el árbol legacy.
  Importarlo desde el motor canónico o moverlo/adaptarlo es una decisión abierta con
  implicancias de dependencia.

**Decisiones abiertas:**

1. **Opción I (feed `OrderBookDelta` al `SimulatedExchange`) vs. Opción II (fill-model custom)**
   — §4.2. Recomendación: I primero.
2. **Política ante `gap: True`** — ¿rechazar el fill, degradarlo a `nautilus_trade_fill`, o
   marcarlo y seguir? (§4.1 paso 5). Bajo Opción I esto es un decisión de dos niveles: (a) cómo
   la capa de FEED detecta el quiebre de secuencia y re-siembra desde el checkpoint sin el
   snapshot puntual `gap` del reconstructor (§4.2), y (b) qué hace el fill-model con esa señal
   una vez traducida.
3. **Latencia.** Ya existe soporte opt-in, default cero (`latency_nanos_from_ms` en
   `backend_nautilus/backtest/latency.py`; el `LatencyModel` en sí es de
   `nautilus_trader.backtest.models`, ver §2.4). **No** es un módulo ausente — la decisión
   abierta es si P1.3 v1 **ata** un preset de latencia feed/order al modo L2 (la liquidez que
   dispara la señal puede no estar cuando la orden llega) o lo deja opt-in separado como hoy.
   **Propuesta:** v1 deja la latencia opt-in e independiente; se calibra recién cuando la
   validación §7 muestre el sesgo real.
4. **Queue-position maker** — modelo pesimista v1 (§6) vs. FIFO probabilístico futuro.
5. **Ubicación del reconstructor** — dejarlo en `backend/` e importar, o portarlo a
   `backend_nautilus/data/`.
6. **Escala de carga del reconstructor para backtests multi-semana.** `_read_parquet_safe` /
   `load()` están acotados y validados para ventanas **≤20 min** (`FIX W2`, ~864k filas de diff
   por día — ver docstring de `_read_parquet_safe`); `load()` materializa todos los diffs del
   rango como dicts Python en memoria. Un backtest P1.3 de varias **semanas** implica decenas
   de millones de filas — cargar todo el rango de una sola vez con el `load()` actual no está
   validado (ni probablemente es viable en memoria/tiempo). Además, bajo Opción I, traducir un
   stream @depth@100ms full-depth a `OrderBookDelta` a ese volumen es su propio problema de
   throughput. **Sin resolver** — el spike NO asume que esto ya escala; requiere diseño propio
   (carga chunked/por-día con re-seed en los bordes, análogo al patrón de warmup del cache de
   Cribado) antes de una implementación multi-semana. Ver también §5.
7. **Gate determinístico intermedio para Opción I — ya especificado en §7.1.** Antes de la
   prueba end-to-end trade-by-trade (§7.2), un test de propiedad barato: consumir el stream
   traducido de `OrderBookDelta` en el motor Nautilus y comparar el estado del book resultante
   contra `reconstruct_book_at(T)` para T muestreados — cazaría bugs de traducción diff→delta
   de forma determinística, antes del ruido a nivel trade. Es un gate legítimo mismo-código-path
   **solo para la capa de traducción**, no un sustituto de la validación de fidelidad de fills
   (§7.2) — no confundir ambos.

**Explícitamente diferido:** queue-position real (imposible), port del resto del Módulo 3.2,
gap-marker rows en el recorder (hoy diferido y atado a P1.3 — `_append_bounded` R2), latency
tuning fino.

---

## 9. Referencias

**Referencia profesional externa:**

- **hftbacktest** (~4.2k estrellas en GitHub) — el ejemplo de la industria que hace
  **exactamente** reconstrucción full L2/L3 del book + **queue-position** + **modelo de
  latencia**. Confirma que fills book-aware con posición-en-fila son *estándar* en backtesting
  HFT serio, no una exquisitez. `NAUTILUS_STATUS.md` §2 ya lo fija como "referencia futura para
  modelado L2/queue": adoptamos Nautilus como backbone (kernel + paridad live) y **estudiamos
  el fill model de hftbacktest en Phase 5**, sin reescribir desde cero. Su queue-position es el
  norte del §6, con la salvedad de que sobre stream público de Binance el techo es real (sin
  order IDs, ni hftbacktest lo resuelve — necesita data L3/order-by-order que Binance no vende).

**Archivos internos citados en este spike:**

- `docs/NAUTILUS_STATUS.md` — §4.1 escalera de fidelidad, §4.2 precondiciones + techo
  queue-position, §5 Phase 5, §6 fidelity gates.
- `docs/BACKTEST_INDICATOR_TIERS.md` — matriz Módulo 3.2, trust tier SCREENING-only, fila
  queue-position 🔴 IMPOSIBLE.
- `docs/STRATEGY_PROMOTION_WORKFLOW.md` — ladder SCREENING → VALIDATED → paper → testnet → real.
- `backend/recorder/depth_l2_reconstructor.py` — `DepthL2Reconstructor` (fuente del book).
- `backend/recorder/depth_l2_raw_recorder.py` — `DepthL2RawRecorder` (schema diff/checkpoint).
- `backend_nautilus/backtest/config.py` — `ExecutionMode`, default `nautilus_trade_fill`.
- `backend_nautilus/signals/yaml_signal_strategy.py:358` — `NotImplementedError` de
  `nautilus_l2_fill`.
- `scripts/run_backtest_nautilus.py:1782-1799` — `engine.add_venue(...)` real (sin
  `book_type=L2_MBP`), feed `TradeTick`. `backend_nautilus/backtest/engine_runner.py:1606` solo
  referencia ese `add_venue` en un comentario; el feed depth gateado
  (`feed_depth_for_day_if_active`) sí vive en `engine_runner.py`.
- `backend_nautilus/backtest/latency.py` — helper `latency_nanos_from_ms` (opt-in, default
  cero); el `LatencyModel` en sí es de `nautilus_trader.backtest.models`.
- `backend_nautilus/backtest/event_ledger.py` / `metrics.py` — ledger/métricas a reusar.
- `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` — **mergeado y archivado** (
  `native_bracket_exits: bool = True` es el default de backtest en
  `backend_nautilus/backtest/config.py:43`; en live sigue `False`). Su non-goal
  "`nautilus_l2_fill` stays separate" (`proposal.md:67`) es el punto de contacto que este
  spike continúa.
  Su non-goal "`nautilus_l2_fill` stays separate" es el punto de contacto que este spike
  continúa — es infraestructura terminada para **reusar**, no trabajo en vuelo con el que
  coordinar colisión.
- `CLAUDE.md` — sección Fidelity + regla "auditar abriendo TRADES reales, no solo gates".
