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
