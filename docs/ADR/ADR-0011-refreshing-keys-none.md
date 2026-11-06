# ADR-0011 — `refreshing_*` se publica como `None` en el StackingActor (no hay verdad reproducible que portar)

**Estado:** Accepted
**Fecha:** 2026-07 (deuda de indicadores, Módulo 3.2 STACKING)
**Contexto:** `backend_nautilus/indicators/depth/stacking_actor.py`, `backend/indicators/depth/stacking.py`, `backend/indicators/depth/book_tracker.py`, `backend_nautilus/data/depth_data.py`
**Change:** deuda de largo plazo del port de `StackingDetector` (originada en `nautilus-depth-walls-stacking-screening`)
**Trust tier:** SCREENING-only (Cribado — nunca VALIDATED/paper/real hasta fills book-aware "P1.3")

> **Actualización de estado (2026-11-06):** el reloj de `StackingDetector` Legacy
> ya deriva de `BookChange.timestamp` (`_last_event_ts_s`); las menciones a
> `time.time()` debajo describen el problema histórico, no el código vigente.
> El feed raw L2 ya existe. La [integración estricta](../NAUTILUS_REFRESHING_INTEGRATION.md)
> agrega RefreshingActor para Replay y una API privada de observación con el mismo
> actor; tests sintéticos comparan ambos. El builder transfiere sólo las tres claves
> cuando selecciona RefreshingActor; stacking/SAT y el fallback bucketed siguen.
> La adquisición/validación live real continúa pendiente; no se habilita trading
> ni promoción. No se cambia Legacy ni se certifica su semántica histórica.
> Se conserva el razonamiento histórico y la decisión de este ADR.

---

## Contexto

El `StackingActor` (port Nautilus del `StackingDetector` legacy) publica 14 keys: 11 recuperables
desde `BucketedDepthSnapshot` + 3 que se hard-codean a `None` vía `_UNRECOVERABLE_KEYS`
(`stacking_actor.py` ~L88-92): `refreshing_levels`, `refreshing_active`, `refreshing_side`.

`refreshing_*` en el legacy detecta un nivel que **se refill después de ser tomado**. La cadena
legacy (`stacking.py::_detect_refreshing`, ~L72-88) exige, **POR PRECIO EXACTO**:

1. Eventos `EXECUTION`/`REMOVED_LEVEL` en ese precio (`_execution_timestamps[ch.price]`, ~L50-51).
2. Un refill `STACKING`/`NEW_LEVEL` en el **mismo precio** dentro de 5s (~L52-66).
3. `>= 3` de esos ciclos en 60s (`REFRESHING_MIN_COUNT=3`, `REFRESHING_WINDOW=60.0`, ~L14-15).

La clasificación `EXECUTION` (vs `PULLING`/`REMOVED_LEVEL`) sale de `book_tracker.py::_classify`
(~L97-110): separa una ejecución de una cancelación **correlacionando el volumen de trades contra el
delta, precio por precio** — `trade_vol >= abs(delta) * 0.8`, donde `trade_vol` viene de
`_aggregate_trades_by_price()` (~L66-71, redondeo a 0,1 USD). Es un test **sub-nivel**: necesita saber
en qué rung exacto se ejecutó el volumen.

**La fuente del actor no tiene esa resolución.** El único feed del `StackingActor` es
`BucketedDepthSnapshot` (`stacking_actor.py:183`), que transporta **agregados por bucket de $100 a 1
snapshot/segundo** — no rungs por precio (`depth_data.py:5-7, 36-61`; grabado por
`depth_hf_recorder.py` desde `DOMProcessor`, `GROUP_SIZE=100`). Un bucket de $100 abarca ~1000 ticks de
precio; su delta NETO no puede resolver qué sub-nivel se ejecutó vs cuál se canceló. Sin esa resolución,
`_detect_refreshing` no tiene entrada válida y `_classify` es literalmente **indefinido** contra un
bucket.

**Además, la "verdad" legacy no es reproducible por construcción — no es algo que se pueda "portar":**

- `stacking.py:46` timestampa con `time.time()` (**wall-clock**) — violación directa de la regla de
  fidelidad CORE (una sola fuente de tiempo = sim-time del exchange). Dos corridas idénticas divergen.
- `_detect_refreshing` **hard-codea `side="bid"`** (~L78-84): el refreshing del lado ask **nunca** se
  detecta. El indicador legacy es asimétrico por un bug, no por diseño.

Por eso "portar" es el verbo equivocado: no existe una salida legacy determinística y correcta a la que
igualarse bit-exact. Una versión honesta tendría que **re-autorarse** sobre sim-time y simétrica, no
copiarse.

La gobernanza de esta decisión vivía sólo en un design **archivado**
(`openspec/changes/archive/2026-07-07-nautilus-depth-walls-stacking-screening/design.md:198-202`,
"D3/D4"/"ADR-4") — que NO es una entrada numerada de `docs/ADR/`. Este ADR le da un domicilio estable.

---

## Decisión

**Mantener `refreshing_levels`/`refreshing_active`/`refreshing_side` en `None`** (vía
`_UNRECOVERABLE_KEYS`), con un warning de cobertura una sola vez por corrida. Nunca fabricar un valor.
Una estrategia YAML que referencia estas keys queda con la condición **no cumplida**, no con un dato
inventado — mismo contrato absent-data que el resto del Módulo 3.2 (`dom_best_bid`, OI under-seeded, etc.).

### Por qué se RECHAZA agregar una suscripción `TradeTick`

Suscribir el actor a `TradeTick` (el reflejo mecánico de "el legacy usa el stream de trades") **no
desbloquea `refreshing_*` — sólo produciría una fabricación**:

- Un `TradeTick` te dice que **hubo trading en algún lugar de la banda de $100**, no en qué rung. El test
  de `_classify` (`trade_vol >= abs(delta) * 0.8`) es **por precio exacto**; contra un delta de bucket es
  indefinido. Cualquier resultado sería una **heurística inventada a nivel bucket**, publicada bajo los
  nombres de las keys legacy — es decir, fabricación disfrazada de la métrica real.
- Es una **capability nueva** (correlación trade↔book), no una degradación de granularidad de la fuente
  actual. No pertenece a este slice — pertenece al futuro slice de L2 crudo.

Y aunque la granularidad alcanzara, la asimetría bid-only + el `time.time()` del legacy significan que no
hay un target reproducible al que converger. La respuesta correcta no es "aproximar el legacy", es
"re-autorar sobre L2 crudo + sim-time cuando exista la fuente".

---

## Consecuencias

- `refreshing_*` es `None` en backtest **y en live** hoy. **LIVE consume el mismo feed bucketed**, así que
  backtest y live están igualmente ciegos — no hay divergencia de fidelidad entre ellos por estas keys
  (ambos publican `None`), pero tampoco hay señal de refreshing disponible en ninguno de los dos paths.
- Ninguna estrategia promovible puede depender de `refreshing_*` — es SCREENING-only y además `None`.
- El warning de cobertura hace visible la ausencia (nunca un stub silencioso).

### Condición de desbloqueo (precisa)

`refreshing_*` deja de estar bloqueado sólo cuando existe un **replay/feed de L2 crudo por precio** — el
que ya empieza a grabar `DepthL2RawRecorder` (diffs `@depth@100ms` + checkpoints) y que el roadmap ubica
en `nautilus_l2_fill` / "P1.3" / **Phase 5** (`docs/NAUTILUS_STATUS.md` §4.1-4.2, PENDING). Con esa fuente:

1. Una implementación honesta debe **re-autorarse sobre sim-time** (nunca `time.time()`) y ser **simétrica
   bid/ask** (arreglando los dos bugs legacy) — no un port bit-exact.
2. Debe moverse **AMBOS paths (backtest Y live) a L2 crudo a la vez**. Si sólo uno migra, backtest y live
   dejan de compartir feed y se rompe la fidelidad INVIOLABLE — hoy son fieles justamente porque ambos son
   ciegos por igual.

Hasta entonces, `None` es la respuesta correcta y honesta.

---

## Referencias

- `backend_nautilus/indicators/depth/stacking_actor.py` — `_UNRECOVERABLE_KEYS` (apunta acá)
- `backend/indicators/depth/stacking.py::_detect_refreshing` — cadena legacy (con los dos bugs)
- `backend/indicators/depth/book_tracker.py::_classify` — test EXECUTION por precio exacto
- `backend_nautilus/data/depth_data.py` — `BucketedDepthSnapshot` (buckets $100, 1/s)
- `docs/BACKTEST_INDICATOR_TIERS.md` — sección Módulo 3.2 STACKING (apunta acá)
- `docs/NAUTILUS_STATUS.md` §4.1-4.2 — `nautilus_l2_fill`/"P1.3"/Phase 5 (condición de desbloqueo)
- `openspec/changes/archive/2026-07-07-nautilus-depth-walls-stacking-screening/design.md:198-202` — origen archivado ("D3/D4"/"ADR-4")
- ADR-0006 — desviación SCREENING hermana (throttle del mismo actor)
