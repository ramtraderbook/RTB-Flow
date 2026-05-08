# ADR: Niveles Pasivos del DOM — PassiveLevelTracker

**Fecha:** 2026-05
**Estado:** Accepted
**Contexto:** `backend/indicators/depth/passive_level_tracker.py`, `frontend/src/components/PassiveLevelsTable.jsx`

---

## Contexto

El `WallDetector` existente detecta walls usando umbral absoluto (`qty >= 5 BTC`) combinado con
sigma estático (`avg + 2σ` sobre toda la ventana mezclando bids y asks). Este enfoque tiene dos
limitaciones operativas:

1. **Contamina el umbral con los propios outliers.** El promedio y sigma del libro se calculan
   incluyendo los walls; en un libro con muchos walls, la media sube y los walls marginales quedan
   fuera del umbral.

2. **No filtra spoofing.** Un nivel de 50 BTC que aparece y desaparece en 5 segundos se reporta
   como wall igual que uno que lleva 4 horas activo. Operativamente son muy distintos.

La necesidad era un detector de muros pasivos **estadísticamente robusto** y con **filtro
anti-spoofing temporal**, publicando indicadores consumibles en estrategias YAML.

---

## Decisión

Implementar `PassiveLevelTracker` como componente complementario al `WallDetector` (no reemplazo).

Algoritmo central: **z-score MAD dinámico por lado**, con tracking de persistencia por bucket y
filtro de 30 segundos antes de publicar.

---

## Alternativas consideradas

### A1 — Percentil histórico sobre series temporales de profundidad

Calcular el percentil P90/P95 de `qty` para cada nivel de precio sobre la serie temporal de
snapshots SQLite (30s/14d), y marcar como "pasivo" todo nivel que supere ese percentil hoy.

**Ventajas:** no depende del estado actual del libro; detecta niveles que históricamente tienen
acumulación anormal.

**Desventajas:**
- Requiere lectura periódica de SQLite en el ciclo de indicadores (latencia añadida).
- No reacciona a muros nuevos que aparecen hoy sin historia previa.
- Complejidad de mantenimiento: la serie histórica cambia con cada snapshot.

**Decisión:** descartado. El MAD dinámico detecta muros intraday sin dependencia de historia.

### A2 — Umbral fijo en BTC (p.ej. qty >= 10 BTC)

Un nivel es "pasivo" si tiene qty >= 10 BTC, sin cálculo estadístico.

**Ventajas:** simple de implementar y de entender.

**Desventajas:**
- El mismo umbral absoluto en un libro con liquidez baja (bear market) vs alta (bull market)
  produce falsos positivos o falsos negativos sistemáticos.
- No adapta al contexto del libro actual.

**Decisión:** descartado. El umbral absoluto ya lo cubre `WallDetector` con `WALL_THRESHOLD_ABS`.

### A3 — deque(maxlen=200) FIFO para cap de buckets

Usar `deque(maxlen=200)` como especifica literalmente el spec FR-13, eliminando el bucket más
antiguo cuando se supera el cap.

**Ventajas:** simple de implementar con estructura estándar de Python.

**Desventajas:**
- FIFO elimina el bucket más antiguo — que puede ser el muro más longevo y más importante.
- Un muro de 8 horas con z=7 podría ser eviccionado por un muro nuevo con z=2.1.
- Viola el objetivo operativo: preservar los muros más relevantes.

**Decisión:** descartado. Se usa `dict + evict-by-z`: evicción del bucket con z-score más bajo.

---

## Decisiones secundarias

### DS-1 — MAD en lugar de mean+std

**Problema:** `walls.py` usa `mean + 2σ` y el sigma se contamina con los propios outliers que
queremos detectar. Con un wall de 50 BTC en un libro de mediana 1 BTC, la media sube a ~5 BTC y
el sigma a ~8 BTC → umbral = 21 BTC → el wall de 50 BTC pasa, pero el de 12 BTC que antes era
anómalo ya no pasa.

**Decisión:** usar MAD (Median Absolute Deviation). La mediana es robusta a outliers; el MAD
es la mediana de las desviaciones absolutas → también robusto. Se multiplica por 1.4826 para
obtener equivalencia con std bajo distribución normal.

**Consecuencia positiva:** z-scores estables independientemente de cuántos walls haya en el libro.
**Consecuencia negativa:** MAD puede ser 0 cuando más del 50% de los buckets tienen la misma qty.
Mitigado con `epsilon = 0.01 BTC` como mínimo del denominador.

### DS-2 — Z-score calculado por lado (bid vs ask independientes)

**Problema:** el libro bid y el ask pueden tener estructuras de liquidez muy distintas. En un
mercado alcista, el lado bid tiene sistemáticamente más liquidez; mezclar ambos lados haría que
los asks parezcan más anómalos de lo que son.

**Decisión:** calcular z-score usando solo la distribución del mismo lado. Bid contra bid,
ask contra ask.

**Consecuencia positiva:** z-scores comparables entre sides; un z=3 bid significa lo mismo que
un z=3 ask.
**Consecuencia negativa:** con pocos buckets por lado (p.ej. TIGHT preset con ventana estrecha),
la estimación de MAD puede ser inestable. Aceptable en la práctica.

### DS-3 — round() en lugar de floor() para bucketing

**Problema:** el spec FR-5 dice "floor-bucketed to the nearest multiple" pero el design D3
especifica explícitamente `round()`.

**Análisis:** `floor(96_380 / 250) * 250 = 96_250` vs `round(96_380 / 250) * 250 = 96_500`.
Con `floor`, todos los precios de un rango [96_250, 96_500) van al bucket 96_250.
Con `round`, los precios de [96_375, 96_625) van al bucket 96_500 y los de [96_125, 96_375)
van al 96_250. `round()` agrupa alrededor del centro del bucket, que es semánticamente más
correcto ("el precio más representativo del grupo").

**Decisión:** `round()`. La diferencia es invisible en BTCUSDT donde el precio se mueve en
múltiplos de ~$0,10 sobre buckets de $100-$500. La query SQLite de restauración también usa
`ROUND()` — consistencia total.

**Erratum en spec:** FR-5 dice "floor-bucketed"; la implementación usa `round()`.

### DS-4 — opacity 0.55 en stale vs 0.40 del spec

**Problema:** spec FR-11 especifica `opacity: 0.4`. El design eligió 0.55.

**Análisis:** con opacity 0.40, en el tema dark de trading la tabla es difícilmente legible.
El objetivo es mostrar "datos viejos" pero seguir permitiendo leer precios y z-scores.

**Decisión:** 0.55 (design prevalece sobre spec). La señal visual de "reconectando" es
suficientemente clara con el label "Reconectando…" — no necesita un reducción tan agresiva.

**Erratum en spec:** FR-11 dice `opacity: 0.4`; implementación usa 0.55.

### DS-5 — Bandas de color Opción A (3 bandas vs 4)

**Problema:** spec FR-9 define 4 bandas (sin highlight para 2-3σ, amber 3-4σ, naranja 4-5σ,
rojo ≥5σ). El design propuso Opción A: 3 bandas (amber 2-3σ, naranja 3-4σ, rojo ≥4σ).

**Análisis:** con la Opción A original del spec, todos los niveles de 2-3σ (la mayoría de los
candidatos pasivos) no tienen highlight. Visualmente la tabla parece vacía aunque haya 10 muros.
La Opción A del design muestra color desde z=2.0 — cualquier candidato pasivo tiene indicación
visual.

**Decisión:** Opción A del design confirmada por el usuario.

**Erratum en spec:** FR-9 define bandas empezando en 3σ; implementación empieza en 2σ.

### DS-6 — dict + evict-by-z en lugar de deque(maxlen=200)

Ver Alternativa A3. `MAX_BUCKETS_PER_SIDE = 200` se implementa con `dict` + sorted eviction.
El costo de `sorted()` sobre 200 elementos es negligible (<1ms) vs el beneficio de preservar
los muros más importantes.

### DS-7 — Restauración SQLite 14 días / 30s, no Parquet

La DB `depth_history.db` está indexada, ya activa, y es liviana (30-40 MB). Los archivos
Parquet del `DepthHFRecorder` son para backtest con resolución 1s — leerlos en startup sería
más costoso y complejo. La granularidad de 30s es más que suficiente para reconstruir
`first_seen` con precisión de ±30s.

### DS-8 — No `BaseIndicatorModule` para el tracker

`PassiveLevelTracker` sigue el patrón de `WallDetector`: es un componente que escucha
`BookTracker` directamente. Sus indicadores los publica `DepthModule` vía `_publish_indicators`.
No hereda `BaseIndicatorModule` porque no es un módulo independiente — es un sub-componente
del módulo Depth.

---

## Consecuencias

**Positivas:**
- Indicadores de muros pasivos disponibles en YAMLs de estrategia (scalping/intradía).
- Filtro anti-spoofing temporal confiable (30s continuo).
- Z-score estable bajo condiciones extremas de mercado (MAD robusto).
- Restauración histórica permite que muros longevos estén disponibles inmediatamente tras restart.
- Complementa (no reemplaza) al `WallDetector` — distintos casos de uso.

**Negativas:**
- Preset global compartido entre todos los clientes conectados.
- Solo modo live (no disponible en backtests).
- Cap de 200 por lado: en mercados muy fragmentados puede perderse contexto.
- Deuda técnica: `datetime.utcnow()` en `depth_recorder.py` (preexistente, fuera de scope).

---

## Evolución v2 — Tracked Walls

**Fecha:** 2026-05
**Motivación:** Los walls "parpadeaban" en la tabla cuando su qty fluctuaba, aunque el nivel
siguiera siendo operativamente relevante. Las órdenes individuales dentro de un nivel de
precio entran y salen en milisegundos; eso no significa que el muro haya desaparecido.

### Decisión

Introducir estado **TRACKED** en `BucketInfo`. Un bucket pasa a TRACKED cuando por primera vez
cumple `zscore >= Z_THRESHOLD` durante `MIN_PERSISTENCE_S` segundos. Una vez TRACKED, permanece
elegible (visible en la tabla y computado en indicadores) aunque su z-score caiga
momentáneamente por debajo del umbral.

El estado TRACKED se pierde solo bajo condiciones de desgaste sostenido:
- `qty = 0` por más de `TRACKED_MAX_ABSENCE_S = 90s` (Opción B — antes 300s)
- `qty < 20% del peak_qty` por más de `TRACKED_MAX_REDUCED_S = 180s` (3 minutos)

### Alternativas descartadas

**Aumentar `WALL_REAPPEAR_WINDOW` (de 3s a 30-60s):** conservaría el `first_seen` por más tiempo,
pero no resuelve el problema de fondo. El z-score sigue oscilando y el wall sigue apareciendo/
desapareciendo de la tabla. Solo retrasa el problema.

**Media móvil exponencial (EMA) de qty para suavizar z-scores:** suavizaría las fluctuaciones
pero añadiría latencia real a la detección — un wall nuevo tardaría más en aparecer. Además
complica el algoritmo y hace el z-score menos interpretable (ya no refleja el estado actual
del libro, sino un promedio histórico).

**Umbral de hysteresis (entrar a z>=2, salir a z<1.5):** más simple que TRACKED, pero no
resuelve la eliminación por desgaste sostenido (necesitás igualmente los timers de ausencia
y reducción de peak).

### Nuevos campos en payload WS

Los campos `peak_qty`, `pct_remaining`, `trend`, y `tracked` se agregan al payload de cada
nivel. Se mantiene `max_qty` como alias retrocompatible de `peak_qty`.

### Consecuencias

**Positivas:**
- Eliminación del parpadeo: los muros importantes son estables en la tabla.
- Semántica operativa correcta: "este nivel estuvo confirmado, te aviso cuando realmente desaparezca".
- `peak_qty` y `pct_remaining` dan contexto de cuánto del muro original queda activo.
- `trend` (+1/0/-1) permite ver si el muro está siendo reforzado o consumido.

**Negativas:**
- Un wall puede permanecer en tabla hasta 90 segundos después de ser consumido totalmente
  (si qty va a 0 exactamente). Aceptable — es tiempo máximo, en la práctica la ejecución
  o cancelación es visible mucho antes via pct_remaining.
- `peak_qty` solo crece — si el tracker se reinicia, peak_qty empieza desde la qty actual
  (no desde el máximo histórico real). Sin persistencia SQLite del peak.

---

## Evolución v3 — Recalibración de presets basada en diagnóstico empírico

### Contexto

Tras la v2 (Tracked Walls), el usuario observó que los 3 presets (TIGHT/MEDIUM/WIDE)
mostraban exactamente los mismos walls, sin variación funcional. Investigamos:

1. **REST snapshot** `GET /fapi/v1/depth?symbol=BTCUSDT&limit=1000`: en la
   diagnóstico real (precio mid $79.760), los 1.000 niveles entregados cubrieron
   solo **±0,17%** del precio (de $79.624 a $79.889) — la liquidez de BTCUSDT
   está extremadamente concentrada cerca del precio.
2. **WS `@depth@100ms`**: el stream diferencial acumula niveles más profundos
   con el tiempo. Tras varias horas de operación, el book interno cubre rangos
   de ±3-5% (visible en el panel DOM, donde se ven walls reales a $81.500,
   $82.000, $77.500 cuando el precio está en $79.500-$80.000).

Los presets v2 (±2,5% / ±5% / ±10%) eran todos idénticos en cobertura útil
porque el book real raramente excede ±5%.

### Decisión

Reconfigurar los presets para que cada uno represente un **trade-off diferente
de granularidad vs. ámbito**:

| Preset  | Bucket | Ventana | Para qué                                          |
|---------|--------|---------|---------------------------------------------------|
| TIGHT   | $50    | ±1%     | Micro-walls cerca del precio (alta resolución)    |
| MEDIUM  | $100   | ±3%     | Walls intradía — zona operativa típica (default)  |
| WIDE    | $250   | ±5%     | Zonas de liquidez profundas (walls institucionales) |

Esto da diferenciación visual real: TIGHT zoomea cerca del precio con alta
granularidad; WIDE captura walls a varios % del precio agrupados en zonas.

### Bug colateral arreglado

Durante el cambio se detectó que `_enforce_cap()` (que limita a `MAX_BUCKETS_PER_SIDE = 200`)
se ejecutaba **antes** de `_compute_zscores()`, por lo que la evicción "por z mínimo"
ordenaba con z=0 en todos los buckets — efectivamente FIFO, no by-z. El cap se movió
a ejecutarse **después** de `_compute_zscores`, y ahora también protege explícitamente
los buckets TRACKED del cap.

### Consecuencias

**Positivas:**
- Cada preset muestra datos visualmente distintos.
- WIDE ahora captura walls institucionales lejos del precio (ej: walls a +3% / -2,5%).
- El cap fix preserva walls importantes en escenarios de alta densidad de buckets.

**Negativas:**
- Tras restart, los presets que cambien tienen que reconstruir el book interno —
  los walls profundos solo aparecen tras minutos de acumulación vía WS diff.

---

## Evolución v4 — Peak decay, preset reset y tooltips educativos

**Fecha:** 2026-05

### Contexto

Tres problemas detectados en uso real:

1. **Peaks fantasma:** walls cuyo peak se midió hace horas mantienen ese valor como referencia.
   Cuando la ballena retiró su orden, el peak sigue alto y el `%` aparece artificialmente bajo
   aunque el nivel hoy sea completamente distinto. Distorsiona el análisis.

2. **Bug de cambio de preset:** al cambiar preset, `set_preset()` solo purgaba buckets fuera
   de la nueva ventana. Los buckets con `bucket_size` del preset anterior permanecían con keys
   de precio que no reciben updates correctos con el nuevo `bucket_size`, creando duplicados
   silenciosos.

3. **Tooltips faltantes:** 5 columnas no tenían explicación accesible (Peak, %, z↕, Persist.
   y la nueva Peak Age).

### Decisiones

#### DS-4-1 — Peak decay suave a las 4h

**Problema:** `peak_qty` solo crece. Sin mecanismo de decay, un peak viejo distorsiona
`pct_remaining` indefinidamente.

**Decisión:**
- Nuevo campo `peak_seen_at` en `BucketInfo`: timestamp del ÚLTIMO ciclo en que `qty > peak_qty`.
- `PEAK_DECAY_AFTER_S = 14400` (4 horas).
- Nuevo método `_apply_peak_decay(now)`, llamado después de `_compute_zscores` y antes de
  `_enforce_cap` en cada ciclo de `on_book_changes`.
- Decay: `peak_qty = max(qty * 1.5, qty)` — mantiene buffer del 50% sobre la qty actual.
  Suave y reversible: si el nivel vuelve a subir, `peak_qty` crece de nuevo.

**Alternativas descartadas:**
- *Rolling window del peak (últimas N horas):* más preciso pero requiere buffer circular
  de qtys históricas por bucket — complejidad innecesaria y memoria adicional.
- *Resetear first_seen al "morir" el wall:* pierde la información histórica de persistencia
  — un wall que lleva 6h activo con fluctuaciones no debería perder su historia.

#### DS-4-2 — Preset reset: clear completo en lugar de purge-out-of-window

**Problema:** al cambiar de MEDIUM ($100/bucket) a WIDE ($250/bucket), el bucket en precio
$100.000 del preset anterior y el bucket en $100.000 del nuevo preset son la misma key numérica
pero representan agregaciones distintas. La mezcla produce valores incorrectos.

**Decisión:** `set_preset()` hace `clear()` completo de `_bid_buckets`, `_ask_buckets` y
`_recently_removed`. El frontend ya hace fetch REST inmediato al cambiar preset, por lo que
el gap es imperceptible (< 200ms hasta la respuesta del backend).

**Alternativa descartada:** migrar buckets usando el nuevo bucketing — demasiado complejo
sin ganancia operativa real (los primeros segundos después del cambio tienen pocos buckets
de todas formas).

#### DS-4-3 — Columna Peak Age

Nueva columna entre Peak y % para mostrar `peak_age_seconds` serializado por el backend.
Color semántico alineado con el umbral `PEAK_DECAY_AFTER_S`:
- < 30m: gris (fresco) — < 30m
- 30m–2h: gris claro — estable
- 2h–4h: amber — envejeciendo, próximo al decay
- >= 4h: naranja — en decay activo

#### DS-4-4 — Tooltips con createPortal

Patrón copiado de `TradeActivityTable.jsx` (`ColumnTooltip` con `createPortal` a
`document.body`) para evitar clipping por `overflow: hidden` del contenedor de la tabla.
5 tooltips con umbrales derivados del código real del backend (no hardcodeados en el frontend).

### Consecuencias

**Positivas:**
- Eliminación de peaks fantasma que distorsionaban el `%` y sugerían falsamente que un
  wall estaba "casi consumido".
- Bug de cambio de preset resuelto — el comportamiento ahora es predecible y sin estado corrupto.
- Tooltips educativos disponibles on-hover sin salir de la UI.

**Negativas:**
- El decay de 4h es un heurístico. En condiciones especiales (mercado parado por un evento macro,
  wall real que no se toca en días), el peak decaerá aunque el nivel siga siendo relevante.
  Aceptable: el campo `Peak Age` permite al trader ver cuándo ocurrió el último peak y evaluar.

---

## Evolución v5 — Z-score por bandas de distancia

### Contexto

Tras la recalibración v4 con WIDE ±10%, el usuario observó que la tabla seguía
mostrando solo 3-4 walls cerca del precio aunque el book interno había
acumulado liquidez profunda. Diagnóstico:

> "Recién caigo en cuenta que casi siempre los niveles más pesados o con mayor
> cantidad de órdenes serán los niveles próximos al precio. [...] estos niveles
> próximos al precio afectan el cálculo del Z-score y por esta razón se descartan
> los demás niveles importantes."

El usuario tenía razón. Análisis matemático con población típica BTCUSDT:

- Cerca del precio (0-1%): 15 buckets con 30-100 BTC (market making denso)
- Zona profunda (2-3%): 5 buckets con 5-50 BTC (incluyendo walls institucionales)

Mediana global ≈ 30-50 BTC, MAD ≈ 15. Un wall de 50 BTC a 2,5% del precio:
z = (50 - 30) / 22 = 0,9 → no qualifica (z < 2). El wall era "promedio en lo
global" pero **destacado en su zona** — la métrica perdía esa información.

### Decisión

Reemplazar `_compute_zscores` global por `_compute_side_zscores` con **bandas
de distancia** definidas por preset. Cada banda computa median + MAD sobre su
propia población.

```python
PRESET_BANDS = {
    "TIGHT":  [1.0],
    "MEDIUM": [1.0, 3.0],
    "WIDE":   [1.0, 3.0, 10.0],
}
MIN_BAND_POPULATION = 2  # fallback a stats globales si banda esparsa
```

### Por qué fallback a global y no a banda vecina

Bandas con <2 buckets son raras (solo en arranque o presets con liquidez muy
asimétrica). Implementaciones consideradas:

1. **Z=0 fijo si banda esparsa** (descartado): pierde detección de walls
   solitarios genuinos en zonas profundas.
2. **Mergear con banda vecina** (descartado): complica el algoritmo y
   contamina la zona con datos de otra distancia.
3. **Fallback a stats globales del lado** (elegido): comparación honesta de
   "este bucket vs la población típica del side", preservando detección de
   walls aislados.

### Consecuencias

**Positivas:**
- Walls institucionales en zonas profundas ahora aparecen
- Cada banda tiene threshold dinámico que se ajusta a su propia densidad
- Sin umbrales hardcoded en BTC

**Negativas:**
- Walls dentro de una banda densa con qty similar entre sí no destacan (correcto:
  no son anómalos en su contexto, no deberían aparecer como walls)
- Población mínima por banda (2 buckets) puede no cumplirse al arranque del
  tracker — fallback global lo cubre

### Tests

`TestBandedZscore` con 7 tests cubre: indexación de bandas por preset,
detección de wall lejano gracias al banding, fallback global para banda
esparsa, independencia de bandas (wall en banda 0 no contamina banda 1),
consistencia de PRESET_BANDS vs PRESETS.

---

## Evolución v6 — Outer-pool fallback (Opción C)

### Contexto

Tras desplegar v5 (banded z-score), el usuario reportó que la tabla seguía mostrando
solo 2-3 walls cerca del precio durante observación de 20+ minutos. Análisis:

- v5 calcula z-score por banda — correcto cuando la banda tiene población suficiente
- Bandas esparsas caían a fallback global, lo cual incluía band 0 (zona densa de market
  making) → mismo problema que v5 quería resolver

Walls solitarios genuinos en band 2 (3-10% del precio en WIDE) no qualificaban porque
la mediana global era dominada por los monstruos de band 0.

### Decisión

Fallback de tres niveles para bandas esparsas:

```python
if len(band_buckets) >= MIN_BAND_POPULATION:
    # Stats propias (banda densa)
elif outer_pool_stats is not None and band_idx >= 1:
    # WIDE: pool de bandas 1+ (excluye band 0 monsters)
else:
    # Fallback final: stats globales del lado
```

`outer_pool_stats` se pre-computa cuando el preset tiene >=3 bandas (solo WIDE) y
contiene buckets activos en bandas 1+ (excluye band 0). Si el pool es esparso (<2
buckets), no se construye y se cae a global.

### Alternativas descartadas

**Lower Z_THRESHOLD a 1.5** (descartado): introduce ruido en TODAS las bandas, no solo
en las esparsas. El usuario quería el filtro estricto, no relajarlo globalmente.

**Override por qty absoluta (ej: ≥30 BTC siempre qualifica)** (descartado): reintroduce
hardcoded BTC threshold que el sistema explícitamente busca evitar.

**Fallback a banda vecina (band 1 para band 2 sparse)** (considerado pero más complejo):
funcionalmente similar al outer pool si solo hay 2 bandas no-0, pero con caso edge si la
banda vecina también es esparsa. El outer pool generaliza mejor.

### Consecuencias

**Positivas:**
- Walls aislados en bandas profundas de WIDE ahora qualifican consistentemente
- Sin reintroducir thresholds en BTC
- Comportamiento de MEDIUM/TIGHT inalterado (no aplicable)

**Negativas:**
- Outer pool depende de que band 1 tenga liquidez típica (no extremadamente sparse).
  Si band 1 está totalmente vacía y solo hay 1 wall en band 2, el outer pool tiene 1
  elemento → fallback a global → comportamiento v5.
- Mayor complejidad: 3 caminos de fallback en lugar de 2.

### Tests

`TestOuterPoolFallback` con 5 tests cubre: WIDE band 2 esparsa qualifica via outer pool,
fallback final a global cuando outer pool insuficiente, MEDIUM mantiene fallback global,
banda densa usa stats propias (no pool), outer pool excluye band 0 explícitamente
(monstruo en band 0 no afecta wall en band 2).
