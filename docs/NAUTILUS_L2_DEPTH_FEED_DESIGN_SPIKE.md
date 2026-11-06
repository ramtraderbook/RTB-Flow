# Design Spike — Feed de L2 crudo → motor Nautilus (para portar los detectores depth pendientes del Módulo 3.2)

> **ACTUALIZACIÓN DE IMPLEMENTACIÓN:** `RawL2Snapshot`, sus loaders y Layering están implementados; Pulling/Spoofing/Flipping/LTHT también están registrados para fresh Replay Nautilus con trust tier **SCREENING-only**, cobertura `partial` y sin promoción. Los cuatro nuevos tienen rechazo live incondicional (exit 2); el override sigue siendo sólo de Layering. Ver [alcance y evidencia actuales](NAUTILUS_RAW_DEPTH_REPLAY.md). Las listas/estimaciones de §1–§8 son el **baseline histórico de 2026-07**, no un backlog vigente ni una orden de volver a portar esos actores. Siguen pendientes absorption_passive/pay_movement/refreshing_* y lthttf_*. El carril P1.3 ya existe como sensibilidad EXPERIMENTAL; la fidelidad calibrada book/queue/fill sigue pendiente y es independiente. No se demostró arranque nativo de TradingNode, paridad empírica live ni PnL para estos nuevos detectores.

> **Tipo de documento:** DESIGN SPIKE. Documento de arquitectura, **cero código**.
> No modifica `backend/`, `backend_nautilus/` ni `frontend/`. Define CÓMO se construye
> el feed de L2 crudo hacia el motor canónico y CÓMO se re-autoran los detectores que hoy
> son deuda técnica, para que un implementador futuro lo levante sin ambigüedad.
>
> **Estado original al escribir el spike:** feed L2 crudo para indicadores = ⏳ PENDING. Los detectores
> `pulling`/`spoofing`/`layering`/`flipping`/`ltht`/`pay_movement`/`absorption_passive` y las
> keys `refreshing_*` NO están portados a Nautilus (deuda de largo plazo,
> `docs/BACKTEST_INDICATOR_TIERS.md`).
>
> **Relación con P1.3 (`nautilus_l2_fill`):** este spike y P1.3 **comparten la fuente de datos**
> (el reconstructor L2) pero son features SEPARADAS. Este feed alimenta **INDICADORES** (data
> custom → `on_data` de actores); P1.3 alimenta **FILLS** (`SimulatedExchange` + `BookType.L2_MBP`).
> El feed de indicadores es **más liviano** — no toca el matching engine. Ver §1.2 y
> `docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md`.
>
> **Fecha del spike:** 2026-07.

---

## 1. Objetivo y alcance

### 1.1 El problema

El Módulo 3.2 Depth se portó a Nautilus **parcialmente**: DOM, WALLS, STACKING y EXHAUSTION
corren como actores SCREENING-only consumiendo `BucketedDepthSnapshot` (agregados por bucket de
$100, 1 snapshot/segundo). Todo el resto del módulo quedó como **deuda técnica** porque necesita
**resolución por precio exacto** que el bucket de $100 no puede dar:

- `pulling`, `spoofing`, `layering`, `flipping`, `ltht`, `pay_movement`, `absorption_passive` — **no
  publican nada** en el motor canónico (verificado: no hay ninguna referencia a esos detectores en
  `backend_nautilus/`; solo `passive_absorption_*` aparece nombrado como gap explícito no soportado
  en `backend_nautilus/backtest/coverage_matrix.py:74`).
- `refreshing_*` (`refreshing_levels`/`refreshing_active`/`refreshing_side`) — existe el
  `StackingActor` pero publica esas tres keys hard-codeadas a `None` (ADR-0011).

La razón raíz es única y compartida: **el motor Nautilus no consume L2 crudo en ningún lado.** Un
grep de `OrderBookDelta` / `L2_MBP` / `DepthL2Reconstructor` en todo `backend_nautilus/` da cero
(solo pega en `data/depth_data.py`, que es el `BucketedDepthSnapshot`, y en dos tests). El
reconstructor L2 por-precio (`backend/recorder/depth_l2_reconstructor.py`) **ya existe y funciona**,
pero **no está enchufado al motor canónico**.

**La conclusión de este spike:** lo que destraba estos 8 detectores NO es "más data" (con el
`DepthL2RawRecorder` ya grabando, la fuente por-precio existe hacia adelante). Lo que falta es la
**pieza de ingeniería que conecta el L2 crudo al motor Nautilus** — un feed. Ese feed es la
dependencia compartida por los 8 detectores. Diseñarlo bien una vez es lo que evita pagar el costo
(y el riesgo de fidelidad) ocho veces.

### 1.2 Alcance

**In scope (este spike):**

- Diseño del **feed de L2 crudo → actores Nautilus**: cómo el reconstructor entrega el book
  por-precio al motor en replay (backtest) Y cómo el mismo contrato se alimenta en live desde el WS
  `@depth@100ms`.
- Re-autoría del **clasificador compartido** `book_tracker._classify` (el motor per-precio del que
  dependen `pulling`/`refreshing_*`/`pay_movement`) sobre sim-time.
- Secuencia de port detector-por-detector (§8), del más liviano al más pesado, con el inventario
  verificado (§5).
- Plan de fidelidad backtest↔live (§6) y de validación (§7).

**Non-goals (fuera de alcance de este spike y de la v1 del feature):**

- **P1.3 / `nautilus_l2_fill` (fills book-aware).** Comparte la fuente (reconstructor) pero es una
  feature aparte, más pesada (toca el `SimulatedExchange` con `book_type=L2_MBP`, el event ledger y
  los fidelity gates de ejecución). Este feed de indicadores **NO** necesita nada de eso. Ver
  `docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md`. **Diseñar este feed de modo que P1.3 pueda reusar la
  capa de traducción** es deseable (§4.4), pero P1.3 en sí no se construye acá.
- **Promover los detectores a VALIDATED/paper/real.** Aún portados, quedan **SCREENING-only** hasta
  que exista P1.3 validado (`docs/BACKTEST_INDICATOR_TIERS.md`). Este spike NO mueve ese techo.
- **Backtestear estrategias de depth sobre histórico Ene–Jun.** El L2 crudo solo existe desde que el
  recorder arrancó (2026-07-09 en adelante); el L2 de Ene–Jun es **irrecuperable** (Binance no sirve
  diffs L2 históricos). El screening de estos detectores solo corre sobre ventanas con L2 grabado.
- **Rediseñar el feed bucketed existente** ni tocar los 4 actores ya portados (DOM/WALLS/STACKING/
  EXHAUSTION) más allá de sumarle a STACKING el `refreshing_*` re-autorado.

---

## 2. Estado actual (verificado contra el repo)

Todo lo de abajo está leído del código, no asumido.

### 2.1 Qué está portado y qué no

**Portados (SCREENING-only), consumen `BucketedDepthSnapshot`:**
`backend_nautilus/indicators/depth/` → `depth_actor.py` (DOM), `wall_actor.py` (WALLS),
`stacking_actor.py` (STACKING), `exhaustion_actor.py` (EXHAUSTION). Cada uno se suscribe con
`self.subscribe_data(DataType(BucketedDepthSnapshot), ...)` y filtra en `on_data`
(ej. `stacking_actor.py:183,189`).

**Deuda técnica (NO portados), solo en `backend/indicators/depth/`:**
`pulling.py`, `spoofing.py`, `layering.py`, `flipping.py`, `ltht.py`, `pay_movement.py`,
`absorption_passive.py`, más el `_detect_refreshing` de `stacking.py`. Inventario completo en §5.
Matriz de tiers: `docs/BACKTEST_INDICATOR_TIERS.md:176-187` (pendientes) y `:343` (Tier 3).

### 2.2 La fuente de datos ya existe — el reconstructor L2

`backend/recorder/depth_l2_reconstructor.py` (`DepthL2Reconstructor`) reconstruye el book por-precio
en cualquier timestamp desde los Parquet de diff+checkpoint del `DepthL2RawRecorder`. API pública
relevante (verificada, ver también el spike de P1.3 §2.2):

| Método / propiedad | Contrato |
|---|---|
| `load(start_ts_ms, end_ts_ms)` | Carga el rango a memoria. Degrada a vacío sin excepción. **Validado solo para ventanas ≤20 min** (`FIX W2`, `depth_l2_reconstructor.py:385` — materializa ~864k diff rows/día como dicts). |
| `reconstruct_book_at(target_ts_ms) -> dict` | Snapshot puntual `{bids, asks, ts, gap, checkpoint_ts}`. `bids` desc, `asks` asc. |
| `iter_reconstructed_grid(start, end, sample_interval_ms, bucket_size)` | Grilla walk-forward. |
| `last_data_ts`, `checkpoint_count`, `diff_count` | Diagnóstico de cobertura. |

**Garantías (del docstring, verificadas):** puro y determinístico bit-a-bit, sim-time puro (no
wall-clock en la lógica), detección de `gap` por regla de secuencia Binance `diff.pu == prev.u`.

**Límite crítico para este feed:** el `load()` actual **no escala a multi-día/multi-semana en una
sola pasada** (§8.6 del spike de P1.3). El feed de indicadores necesita una estrategia de carga
**chunked por día con re-seed en los bordes** — análoga al warmup del cache de Cribado. Ver §4.2.

### 2.3 El recorder L2 crudo — grabando hacia adelante

`backend/recorder/depth_l2_raw_recorder.py` graba `diff/YYYY-MM-DD` + `checkpoint/YYYY-MM-DD` por
día. Estado a la fecha del spike (auditado en disco): **~10 días continuos 2026-07-09 → 07-18, 4,4
GB, secuencia prístina** (0 gaps `pu==u` medidos sobre 07-16, 846k diffs, dt mediana 102ms). El
recorder **NO arranca solo** con el backend (requiere `start()` explícito) pero el supervisor ya lo
auto-inicia (memoria/runbook). La acumulación es forward-only e incremental.

### 2.4 El clasificador compartido `book_tracker.py` (el corazón del port)

`backend/indicators/depth/book_tracker.py` es el motor per-precio del que dependen varios detectores.
Interfaz: `add_trade(trade)` bufferea aggTrades; `process_depth(depth)` diffea dos snapshots
consecutivos y emite `list[BookChange]`; `register_listener(cb)` fanea a los detectores.

**Eventos por precio exacto** (`_classify`, `:102-115`), correlacionando trade-volume contra el
delta del book **por precio** (`trade_vol >= abs(delta) * 0.8`, `_aggregate_trades_by_price` redondea
a $0,1):
- `NEW_LEVEL` — nivel aparece (`before==0 and after>0`)
- `EXECUTION` vs `REMOVED_LEVEL` — nivel desaparece: EXECUTION si `trade_vol >= before*0.8`
- `EXECUTION` vs `PULLING` — baja parcial (`delta<0`): EXECUTION si `trade_vol >= abs(delta)*0.8`
- `STACKING` — sube (`delta>0`)

**Esto es exactamente lo que el bucket de $100 no puede hacer:** el delta NETO de un bucket abarca
~1000 ticks y no resuelve qué sub-nivel se ejecutó vs cuál se canceló (ADR-0011).

**Fugas de wall-clock (a arreglar en el port)** — `book_tracker.py:47,58,81` usan `time.time()` como
fallback del timestamp; el `ts` de `:81` fluye al `BookChange.timestamp` que consumen TODOS los
detectores downstream. En el port, el timestamp debe venir SIEMPRE del snapshot (sim-time), sin
fallback a wall-clock.

---

## 3. Precondiciones / gates para empezar

Este trabajo se puede empezar HOY — sus precondiciones ya están cumplidas, a diferencia de P1.3:

1. **Fuente por-precio existe** — el `DepthL2RawRecorder` graba y el `DepthL2Reconstructor` reconstruye
   (§2.2, §2.3). ✅
2. **Data suficiente para construir + verificar el pipeline** — 10 días continuos de secuencia prístina
   son sustrato de sobra para levantar el feed, re-autorar un detector piloto y verificar fidelidad
   backtest↔live sobre ventanas recientes. ✅ (No hace falta esperar "semanas" como P1.3 — acá no
   validamos slippage contra fills reales, construimos indicadores.)
3. **El techo SCREENING-only está entendido y aceptado** — el owner sabe que estos detectores no se
   promueven a paper/real hasta P1.3 (§1.2). ✅

**Lo que NO se debe hacer sin diseño (por eso este spike):** portar un detector tocando solo el carril
backtest. Ver la regla de simultaneidad de §6.1 — es la trampa de fidelidad #1.

---

## 4. Diseño del feed

### 4.1 Principio: un data-type custom por-precio, simétrico a como se alimenta el bucketed

El patrón ya probado en el motor es `BucketedDepthSnapshot` (`backend_nautilus/data/depth_data.py`):
un `Data` custom de Nautilus que los actores consumen por `on_data`, alimentado en replay desde el
catálogo por-día y gateado (`feed_depth_for_day_if_active`) solo cuando el plan lo requiere.

**Propuesta:** un data-type análogo **`RawL2Snapshot`** (nombre tentativo) que transporte el book
por-precio reconstruido (bids/asks como listas ordenadas de `(price, qty)`, el `ts` sim-time, y el
flag `gap`). Los detectores re-autorados se suscriben a él por `on_data`, igual que hoy se suscriben
al bucketed. **No se toca el venue** (`add_venue` sigue L1, sin `book_type=L2_MBP`) — eso es P1.3, no
esto.

Punto clave de honestidad: el `RawL2Snapshot` debe cargar el flag `gap` **y** distinguir "no hay
data" (sin checkpoint semilla, `checkpoint_ts=-1`) de "book reconstruido pero sospechoso"
(`gap: True`). Un detector que recibe un snapshot con `gap` debe degradar/pausar, nunca computar sobre
un libro roto (mismo espíritu que el `None` explícito de los indicadores no computables).

### 4.2 Carga chunked (el problema de escala, a resolver acá)

El `load()` del reconstructor está validado para ≤20 min (§2.2). Un backtest de screening de varios
días necesita **carga chunked por día con re-seed en los bordes** (el book al inicio de cada día se
siembra del último checkpoint del día anterior o del lookback), análogo al warmup cross-day del cache
de Cribado. **Diseño exacto = decisión abierta (§9)** — pero es un requisito duro: sin esto, el feed
no corre ni sobre los 10 días que ya tenemos en una sola pasada.

### 4.3 Simetría backtest ↔ live (INVIOLABLE)

El mismo `RawL2Snapshot` se alimenta en los dos carriles:
- **Backtest (replay):** desde el reconstructor sobre los Parquet de diff+checkpoint.
- **Live:** desde el WS `@depth@100ms` (el mismo stream que graba el recorder), reconstruyendo el book
  incrementalmente en memoria.

Ambos deben producir un `RawL2Snapshot` con **idéntico contrato y semántica** para que los detectores
corran el MISMO code path en los dos mundos. Ver §6.1.

### 4.4 Reuso por P1.3 (deseable, no obligatorio en v1)

La capa de traducción "diffs por-precio → estructura consumible por Nautilus" que construye este feed
es **parte de** lo que P1.3 Opción I necesita (traducir diffs → `OrderBookDelta` para el
`SimulatedExchange`). Diseñar el feed con una frontera limpia entre (a) reconstrucción/carga chunked y
(b) materialización al tipo Nautilus permite que P1.3 reuse (a) y solo cambie (b). No es requisito de
la v1 de este feed, pero es la decisión de arquitectura que evita duplicar el reconstructor-loader dos
veces.

---

## 5. Inventario de detectores pendientes (verificado contra código)

Ordenados de MENOR a MAYOR esfuerzo de re-autoría. Todas las keys son **globales, sin sufijo `_{tf}`**
(el TF está horneado en el nombre, ej. `_5m`/`_30m`). Ninguno está portado en `backend_nautilus/`.

| # | Detector | Esfuerzo | Dep. `_classify` | Correlación trades | Wall-clock en lógica | Asimétrico |
|---|----------|----------|:---:|:---:|---|:---:|
| 1 | `layering.py` | **SMALL** | No | No | `:41` (ventana dinámica) | No |
| 2 | `flipping.py` | SMALL/MED | No (walls) | No | `:37` (pervasivo) | No |
| 3 | `ltht.py` | SMALL/MED | No (walls) | No | `:39` (define la clasificación) | No |
| 4 | `pulling.py` | MEDIUM | **Sí** | Sí (vía `_classify`) | Ninguno (ya sim-time, `:46`) | No |
| 5 | `spoofing.py` | MEDIUM | No (walls) | No | `:55` (pervasivo) | No |
| 6 | `stacking._detect_refreshing` | MEDIUM | **Sí** (EXECUTION) | Sí (vía `_classify`) | Chain sim-time, pero **hard-codea `side="bid"`** `:111-117` | **Sí (bid-only)** |
| 7 | `pay_movement.py` | MED/LARGE | **Sí** | Sí (vía `_classify`) | `:40` (ventana 200ms) | No |
| 8 | `absorption_passive.py` | **LARGE** | No (motor propio) | **Sí (propio, por-precio)** | `:48` | No |

**Notas por grupo:**

- **Standalone (1, 2, 3, 5):** solo necesitan snapshots de book/walls por-precio + reemplazar
  `time.time()` por sim-time. `layering` es el más limpio (ignora `changes`, pura forma del book).
  `flipping`/`ltht`/`spoofing` dependen de un WallDetector-equivalente que dé **precios exactos** (hoy
  el WallActor portado trabaja sobre buckets — ver decisión abierta §9.4).
- **Dependientes del clasificador (4, 6, 7):** bloqueados detrás del `book_tracker._classify`
  re-autorado sobre L2 crudo. `pulling` ya está limpio de wall-clock (solo espera la fuente).
  `refreshing_*` además debe **arreglar el bug bid-only** (re-autorar simétrico, ADR-0011). `pay_movement`
  tiene una ventana de pairing de **200ms** que en replay es especialmente hostil a wall-clock — debe
  moverse a sim-time.
- **El más pesado (8):** `absorption_passive` carga su **propio** motor de correlación trade↔precio
  (`trades_by_price`, no delegable a `_classify`), exige qty-constante-pese-a-fills por precio exacto, y
  tiene una **colisión de keys** (`sat_on_bid`/`sat_on_offer`) con el StackingActor ya portado que hay
  que reconciliar (`stacking_actor.py:299-304`, `actor_planner.py:117-127`).

---

## 6. Fidelidad (la sección que no se negocia)

### 6.1 Regla de simultaneidad backtest ↔ live (ADR-0011, INVIOLABLE)

**Hay que mover AMBOS carriles a L2 crudo a la vez, por detector.** Hoy backtest y live son fieles
*porque los dos son ciegos por igual* (ambos comen el bucketed y publican lo mismo, incluso `None`
para `refreshing_*`). Si se porta un detector a L2 crudo solo en backtest, backtest y live dejan de
compartir feed → se rompe la fidelidad INVIOLABLE del proyecto y el "edge" del backtest se vuelve
ilusorio. Por eso el port de cada detector incluye **su carril live** en el mismo slice, no como
follow-up.

### 6.2 Sim-time, no wall-clock

Toda la lógica que afecte valores publicados debe timestampar con el `ts` del snapshot (sim-time en
backtest ≡ wall-clock en live durante operación normal), vía el helper estándar
`BaseIndicatorModule._now_ms()`. El inventario (§5) lista cada `time.time()` a exterminar. El
`book_tracker` re-autorado NO debe tener fallback a wall-clock (§2.4).

### 6.3 Re-autorar, no portar bit-exact

Para `refreshing_*` (y donde aplique), la "verdad" legacy **no es reproducible por construcción**
(ADR-0011): usa `time.time()` y es bid-only por un bug. No existe un target determinístico al que
igualarse. La versión honesta se **re-autora** sobre sim-time y simétrica — no se copia. Esto significa
que el gate de paridad NO es "backtest Nautilus == legacy bit-exact", sino "backtest Nautilus == live
Nautilus bit-exact" (mismo code path nuevo) + sanidad contra el comportamiento cualitativo esperado.

### 6.4 Determinismo

Cada detector portado debe pasar `test_backtest_determinism.py` (dos runs idénticos → métricas
bit-idénticas). El reconstructor ya es determinístico, así que un no-determinismo delataría un leak en
el detector o en la capa de feed, no en la data.

---

## 7. Plan de validación

Por detector, en orden:

1. **Gate de traducción (barato, determinístico):** verificar que el `RawL2Snapshot` materializado
   desde el reconstructor reproduce exactamente `reconstruct_book_at(T)` para T muestreados (mismos
   niveles/qty). Caza bugs de la capa de feed sin ruido de mercado. (Es un gate legítimo mismo-code-path
   SOLO para la capa de traducción — no valida el detector en sí.)
2. **Paridad backtest ↔ live:** correr el detector en replay sobre una ventana con L2 grabado y en
   vivo sobre esa misma ventana (molde: `LiveTradeRecorder` / `test_paper_parity` de la Phase 4), y
   verificar que publican los **mismos valores** (§6.1). Este es el gate de fidelidad que importa.
3. **Cobertura de `gap`:** cuantificar qué fracción de snapshots llega con `gap: True`. Si es material,
   la ventana no es apta y se reporta `untested`, no se pasa en silencio.
4. **Determinismo ×3** (§6.4).
5. **Sanidad cualitativa:** abrir eventos concretos (un pulling, un spoof, un refreshing) y confirmar
   que el detector los marca donde el ojo humano los ve en la data — no basta con que el gate pase.

---

## 8. Secuencia de implementación propuesta

El orden minimiza riesgo y maximiza reuso. **Cada paso incluye su carril live (§6.1) y sus gates (§7).**

1. **Feed + carga chunked (§4.1, §4.2).** Construir `RawL2Snapshot`, el loader chunked por-día con
   re-seed, el gating por-día en replay (molde `feed_depth_for_day_if_active`) y la reconstrucción
   incremental en live desde el WS. **Sin esto no hay nada** — es la pieza compartida. Gate: §7.1.
2. **Piloto standalone: `layering.py` (SMALL).** El más limpio (sin `_classify`, sin walls, pura forma
   del book). Valida el pipeline end-to-end (feed → actor → registry → paridad backtest/live) con el
   detector de menor superficie de bug. Gate: §7.2.
3. **`book_tracker._classify` re-autorado (§2.4).** El clasificador per-precio sobre sim-time, sin
   wall-clock. Es la segunda pieza compartida (desbloquea 4, 6, 7). Gate propio de clasificación
   (EXECUTION vs PULLING por precio) contra casos sintéticos.
4. **Batch dependiente del clasificador: `pulling` (4) → `refreshing_*` (6) → `pay_movement` (7).**
   `pulling` primero (ya limpio de wall-clock). `refreshing_*` incluye el fix de simetría bid/ask y se
   enchufa al StackingActor ya portado. `pay_movement` último del batch (ventana 200ms → sim-time).
5. **Resto standalone: `flipping` (2) → `ltht` (3) → `spoofing` (5).** Dependen de walls por-precio —
   requieren primero decidir la fuente de walls exactos (§9.4).
6. **El pesado: `absorption_passive` (8).** Motor de correlación propio + reconciliación de la colisión
   de keys `sat_on_bid`/`sat_on_offer` con el StackingActor. Se deja al final a propósito.

Cada paso es un slice independiente, mergeable y con gate propio. No hace falta hacerlos todos — el
owner corta donde el valor de screening deje de justificar el esfuerzo.

---

## 9. Riesgos y decisiones abiertas

**Riesgos:**

- **Romper fidelidad backtest↔live (riesgo #1).** Mitigación: regla de simultaneidad §6.1 — carril live
  en el mismo slice, gate de paridad §7.2 bloqueante.
- **Falsa señal sobre `gap`.** Un book reconstruido con secuencia rota computado como si fuera bueno
  produce indicadores basura. Mitigación: honestidad de `gap` §4.1 + cobertura §7.3.
- **Escala de carga.** El `load()` ≤20 min no sirve para screening multi-día sin el loader chunked
  (§4.2). Riesgo de RAM/tiempo si se subestima.
- **Techo SCREENING-only invisible.** Estos detectores pueden generar señales convincentes que NO se
  pueden promover hasta P1.3. Riesgo de que alguien rankee/promueva una estrategia de depth sin
  entender el gate. Mitigación: dejar el tier SCREENING-only explícito en cada key portada.

**Decisiones abiertas:**

1. **Contrato exacto de `RawL2Snapshot`** — ¿lista de `(price, qty)` completa, o profundidad acotada
   (top-N niveles)? El full-depth @100ms es caro; un cap de niveles ahorra pero puede cegar detectores
   que miran lejos de la punta. Depende del detector.
2. **Loader chunked** (§4.2) — diseño del re-seed en bordes de día, análogo al warmup del cache.
3. **Ubicación del reconstructor** — vive en `backend/` (legacy). ¿Importar cross-tree desde
   `backend_nautilus/` o portarlo/adaptarlo? (Mismo dilema que P1.3 §8.5.)
4. **Fuente de walls por-precio** — `flipping`/`ltht`/`spoofing` necesitan walls a precio exacto, pero
   el `WallActor` portado trabaja sobre buckets. ¿Se re-autora WALLS sobre L2 crudo primero, o esos tres
   detectores esperan a eso? Afecta el orden del paso 5.
5. **Reuso por P1.3** (§4.4) — ¿se diseña la frontera reconstrucción/materialización desde v1 para que
   P1.3 la herede, o se difiere y se acepta refactor futuro?
6. **`absorption_passive` colisión de keys** — reconciliar `sat_on_bid`/`sat_on_offer` con el
   StackingActor (¿quién es el dueño canónico de esas keys en Nautilus?).

**Explícitamente diferido:** P1.3 (fills), promoción a VALIDATED/paper/real, backtest histórico Ene–Jun
(L2 irrecuperable).

---

## 10. Referencias

**Archivos internos citados (verificados):**

- `backend/recorder/depth_l2_reconstructor.py` — `DepthL2Reconstructor` (fuente del book; `load()` ≤20 min, `:385`).
- `backend/recorder/depth_l2_raw_recorder.py` — `DepthL2RawRecorder` (schema diff/checkpoint).
- `backend/indicators/depth/book_tracker.py` — clasificador per-precio `_classify` (`:102-115`); wall-clock `:47,58,81`.
- `backend/indicators/depth/{pulling,spoofing,layering,flipping,ltht,pay_movement,absorption_passive,stacking}.py` — detectores pendientes (§5).
- `backend_nautilus/indicators/depth/` — 4 actores portados (DOM/WALLS/STACKING/EXHAUSTION), consumen `BucketedDepthSnapshot`.
- `backend_nautilus/data/depth_data.py` — `BucketedDepthSnapshot` (molde del data-type custom + su feed).
- `backend_nautilus/backtest/coverage_matrix.py:74` — `passive_absorption_*` marcado unsupported.
- `docs/ADR/ADR-0011-refreshing-keys-none.md` — condición de desbloqueo + regla de simultaneidad + bugs legacy.
- `docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md` — feature hermana (fills); comparte fuente, no alcance.
- `docs/BACKTEST_INDICATOR_TIERS.md:176-187,343` — matriz Módulo 3.2, pendientes.
- `docs/NAUTILUS_STATUS.md` §4.1-4.2 — escalera de fidelidad, Phase 5.
- `CLAUDE.md` — Fidelity backtester↔live (CORE), regla de sim-time.
