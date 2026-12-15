# Setup Probability Engine (SPE) — guía completa

> Este documento reemplaza a la versión anterior (operativa/breve) por una guía **exhaustiva**, pensada para que Ramiro —trader, no estadístico— entienda a fondo qué hace el SPE, cómo calcula cada número, cómo leer la interfaz y cómo usarlo (y no usarlo) en la práctica. Todo lo que se describe acá está verificado contra el código (`backend/probability/`, `backend/api/research_routes.py`) y contra Probability Books reales del repo (`data/probability_books/`) — cada número de ejemplo de este documento es un número real, no inventado.

**Índice**

1. [Qué es el SPE (y qué NO es)](#1-qué-es-el-spe-y-qué-no-es)
2. [Marco conceptual — Auction Market Theory en breve](#2-marco-conceptual--auction-market-theory-en-breve)
3. [Los datos: de dónde sale cada número](#3-los-datos-de-dónde-sale-cada-número)
4. [Defaults de sesión y calendario](#4-defaults-de-sesión-y-calendario)
5. [Los seis estudios (A–F) en profundidad](#5-los-seis-estudios-af-en-profundidad)
6. [Probabilidad dinámica / secuencial (celdas condicionales)](#6-probabilidad-dinámica--secuencial-celdas-condicionales)
7. [Cómo se calcula P̂ / N / CI — la estadística explicada sin fórmulas oscuras](#7-cómo-se-calcula-p--n--ci--la-estadística-explicada-sin-fórmulas-oscuras)
8. [Cómo leer la interfaz, panel por panel](#8-cómo-leer-la-interfaz-panel-por-panel)
9. [Cómo usar el SPE en la práctica (y cómo NO malinterpretarlo)](#9-cómo-usar-el-spe-en-la-práctica-y-cómo-no-malinterpretarlo)
10. [Cómo agregar un study nuevo](#10-cómo-agregar-un-study-nuevo)
11. [Operación: CLI, refresh diario, API](#11-operación-cli-refresh-diario-api)
12. [El 80% de Dalton — por qué se MIDE y no se asume](#12-el-80-de-dalton--por-qué-se-mide-y-no-se-asume)
13. [Glosario](#13-glosario)
14. [Referencias](#14-referencias)

---

## 1. Qué es el SPE (y qué NO es)

El **Setup Probability Engine** responde una pregunta muy concreta, del tipo que cualquier trader que lee auction market / Value Area se hace todos los días:

> *"Si BTCUSDT abre HOY por ENCIMA de la Value Area de ayer, ¿qué pasó históricamente? ¿Con qué frecuencia rompió los dos extremos de la VA de ayer? ¿Con qué frecuencia 'caminó' la VA de punta a punta? ¿Con cuántos días de historia se midió eso, y qué tan ancho es el margen de error?"*

Para responder eso, el SPE:

1. **Mina** años de historia de BTCUSDT (klines de Binance Data Vision) día por día.
2. **Clasifica** cada apertura de día en un "contexto" (p. ej. "abrió por encima de la VA de ayer").
3. **Etiqueta** qué pasó ese día (¿rompió un extremo? ¿los dos? ¿caminó de punta a punta?).
4. **Agrega** todos los días con el mismo contexto en una **celda**: P̂ (frecuencia medida), N (cuántos días), e intervalo de confianza (qué tan confiable es esa frecuencia dado N).
5. Persiste el resultado en un **Probability Book** — un archivo JSON versionado, determinista, reconstruible bit a bit.
6. En vivo, clasifica la apertura de HOY contra esas mismas reglas y te muestra qué celdas del book aplican ahora mismo (**Scenario Board**).

### SPE ES:

- **Investigación de solo lectura.** Todo el output está pensado para que Ramiro lo lea y diseñe mejor sus YAMLs de estrategia con más contexto.
- **Probabilidad empírica medida sobre datos propios de BTCUSDT** — P̂ es una frecuencia observada (`aciertos / eventos`), nunca un edge en vivo ni un backtest de PnL.
- **Determinista**: mismo rango + misma config + mismo seed → book byte-idéntico. Reconstruir un book no cambia sus números.
- **Honesto ante datos insuficientes**: por default, una celda con menos de `min_n=50` días de muestra publica `INSUFFICIENT_DATA` — nunca un número inventado.

### SPE NO ES:

- **NO se conecta al Motor de Señales, a los bots, ni a la cadena AI→señales — NUNCA.** Ningún módulo de `backend/probability/` ni `backend/api/research_routes.py` importa nada de `signals/` o `backend_nautilus/signals/`; es una regla de arquitectura verificada por un test dedicado (`backend/tests/test_research_routes_import_guard.py`) que corre en un subproceso limpio y confirma que este router ni siquiera arrastra `nautilus_trader` a memoria.
- **NO es el PnL/WR del Cribado.** P̂ mide la ocurrencia de un evento estructural (rompió/no rompió, tocó/no tocó) — nunca un resultado de trading simulado. No hay entrada, salida, sizing ni fees en ningún cálculo del SPE.
- **NO es edge de trading en vivo.** Es frecuencia histórica. Que algo haya pasado el 65% de las veces en 6 años de historia no garantiza que pase mañana.
- **NO es consejo financiero.** Cada respuesta de la API `/api/research/*` trae un campo `disclaimer` recordando exactamente esto — no es un detalle cosmético, es una barrera de honestidad activa en cada request.

> Regla de oro del proyecto (`CLAUDE.md`): *"Módulo AI nunca se conecta al Motor de Señales"*. El SPE hereda la misma regla — es investigación de solo lectura, igual que el AI Analysis Engine, y ambos viven fuera de la cadena de ejecución.

### Edge Scan (investigación complementaria sobre condiciones del registry)

El SPE no puede condicionar sobre las claves del registry que usa el LLM Generator/YAML (sus estudios A–I son estructurales a nivel de sesión diaria). Para medir qué condiciones de order flow tienen de verdad retorno forward mejor que el azar y neto de costos, existe `scripts/research/edge_scan.py` — ver **[docs/EDGE_SCAN.md](EDGE_SCAN.md)**. Lee el cache Cribado Nautilus 5m en modo read-only (sin construirlo ni modificarlo), congela umbrales en la ventana de diseño, evalúa una ventana holdout separada con regla de superviviente y BH FDR, y reporta CSV + resumen Markdown bajo `results/edge_scan/`. Es **evidencia de investigación, no aprobación de estrategia**; no se conecta al Motor de Señales ni a los bots, y sus retornos son close-to-close 5m sin fills intrabar (límites detallados en `docs/EDGE_SCAN.md`).

---

## 2. Marco conceptual — Auction Market Theory en breve

El SPE está inspirado en la teoría del **mercado como subasta continua** (auction market theory — Dalton, Steidlmayer y otros autores clásicos de Market Profile), aplicada a BTCUSDT 24/7. La idea central, en criollo:

1. **El precio de ayer deja "memoria"**: dónde se hizo la mayoría del volumen (Value Area, VAH/VAL/VPOC), cuál fue el rango overnight, si hubo un gap al abrir.
2. **La apertura de hoy se clasifica contra esa memoria** — no es una predicción, es una clasificación objetiva: ¿abrió arriba, abajo o adentro de la VA de ayer?
3. **Cada clasificación define un escenario con outcomes posibles** — no "el precio va a subir", sino "dado este contexto de apertura, ¿con qué frecuencia rompió tal nivel, con qué frecuencia caminó hasta el otro extremo?".
4. **La confirmación llega después, no antes.** El SPE no dice "va a pasar" — dice "en este contexto, esto pasó X% de las veces medido sobre N días, con este margen de error". La decisión de operar (o no) sigue siendo 100% discrecional.

Esta es la filosofía completa del engine, resumida en una frase: **no predecir, definir escenarios y medir — nunca asumir**.

**Un ejemplo concreto de por qué esto importa**: la "regla del 80%" de Dalton (si el precio abre fuera de la Value Area y vuelve a entrar, el 80% de las veces continúa cruzando toda la VA) es folklore muy citado en trading. El SPE **nunca la asume como verdad universal** — la mide directamente sobre BTCUSDT. El resultado medido para el outcome más parecido (`walks_va_end_to_end`, "caminó la VA de punta a punta" — Study B) es **~14%–20%** según el contexto de apertura, muy lejos del 80% de libro. Ver la sección 12 para el detalle completo — es el ejemplo más claro de por qué este engine mide en vez de asumir.

---

## 3. Los datos: de dónde sale cada número

### 3.1 Fuente primaria: `klines_1m` (Batch 8)

Desde el pivot de Batch 8, la fuente de datos **primaria y default** de TODA la mina es `klines_1m` de Binance Data Vision — el mismo dato que usa un autor de Market Profile clásico (OHLC de high/low/open/close, no order-flow tick a tick). Esto da:

- **Años de historia** (los books de referencia de este documento cubren `2020-01-01` a `2026-07-17`, ~2.390 días).
- **Refresh diario barato** (segundos, no los 20-30 minutos que toma extender el cache de order-flow tick-exact).
- **N grande** — lo que hace que la mayoría de las celdas alcance `OK` con margen de error razonable.

`runner.build_book(source=...)` acepta tres modos:

| `source` | Qué usa | VAH/VAL/VPOC | Confirmación `volume_z`/`delta_z` |
|----------|---------|---------------|-------------------------------------|
| **`"klines"` (DEFAULT)** | `klines_1m` para TODO | Aproximación por binning de precio típico (split 50/50 compra/venta — sin order-flow real), etiquetada honestamente en las notas del book | No disponible (ausente, nunca fabricado) |
| **`"klines+flow"`** | `klines_1m` como espina + enriquecimiento opcional con order-flow tick-exact en los días que también estén en el cache Cribado | Tick-exact en días cacheados; aproximado en el resto | Solo en los días cacheados |
| **`"cache"`** | Solo Cribado (modo legacy) | Tick-exact; sin cache → `INSUFFICIENT_DATA` | Disponible cuando el día está cacheado |

Todos los estudios (A–F) minan un book **completo y válido usando solo klines** — sin excepción, sin requerir el cache tick de Cribado.

### 3.2 Sin look-ahead (nunca "trampa" mirando el futuro)

Cada feature que el SPE usa para clasificar el contexto de apertura de un día se congela **estrictamente en el momento del evento** (`freeze_features_at`, en `backend/probability/events/detector.py`): si algún dato tuviera timestamp posterior al momento de apertura, el código **falla con excepción** en vez de usarlo silenciosamente. La Value Area de "ayer" (D-1) se resuelve del **último snapshot finalizado de D-1** — el perfil de D-1 ya está cerrado cuando se usa, nunca se mezcla con datos de D que todavía se está formando.

### 3.3 Determinismo

Mismo rango de fechas + misma config de calendario + mismo seed → el mismo `book_id`, byte por byte. El `code_hash` (hash del código que calcula) y el `feature_hash` (hash de qué features usa) quedan grabados en cada book — si el código cambia, el hash cambia, y un rebuild nunca sobreescribe silenciosamente un book con contenido distinto.

### 3.4 Refresco: el book NO es en vivo

Esto es importante y se repite en varios lugares de este documento porque es la fuente #1 de confusión posible: **el Scenario Board (contexto de HOY) siempre es en vivo** — lee el registry en tiempo real del motor Legacy. **El book (las probabilidades históricas) se refresca una vez por día, al cierre UTC de ayer.** Cuando ves "P̂ = 65%" en una celda, ese número fue calculado con el cierre de ayer, no se recalcula tick a tick. Ver §11.2 para el runbook de refresh diario y §8.3 para el badge de "antigüedad" en la UI.

Entre que rueda el día UTC (00:00) y que termina el refresco diario (~02:00 UTC), el book más fresco puede quedar 1 día atrasado. En esa ventana el board **no se apaga**: muestra los escenarios igual, con un banner ámbar de advertencia del vintage (ver §8.1). El board se ancla siempre al book con la data **MÁS FRESCA en disco** (`source_date` == D-1), no al construido más recientemente — y solo se deja en blanco si ese book quedó más de 7 días atrasado o si no hay data en vivo.

---

## 4. Defaults de sesión y calendario

- **El día es UTC, límite a las 00:00.** No hay sesión de equities de EE.UU. hardcodeada — cripto es 24/7.
- Tres ventanas configurables, con estos defaults:

| Ventana | Default | Usada por |
|---|---|---|
| **Overnight** | últimas 8 horas (480 min) de D-1, terminando en el límite UTC del día | Study A |
| **Initial Balance (IB)** | primeros 60 minutos del día D | Study C |
| **Gap epsilon** | 5 bps (0,05%) mínimo de distancia respecto al cierre previo para contar como gap real | Study D |

Un override de calendario (p. ej. IB=30 min en vez de 60) queda plegado en el `code_hash`/`book_id` del book — un book con override nunca colisiona silenciosamente con el book default.

**Por qué el gap epsilon de 5 bps importa (y por qué NO es cosmético):** BTCUSDT nunca cierra. Sin un umbral mínimo, prácticamente cualquier diferencia de precio entre el cierre de ayer y la apertura de hoy contaría como "gap" — inflando artificialmente P(toca el gap) a casi 100% porque hasta el ruido de microestructura "se llena" casi de inmediato. 5 bps filtra el ruido y deja solo gaps genuinos. Consecuencia medida (ver §5.4): con este filtro, en la práctica Study D encuentra **casi ningún gap genuino** en BTCUSDT — un resultado honesto, no un bug.

---

## 5. Los seis estudios (A–F) en profundidad

Cada study sigue el mismo patrón: **clasifica** un contexto de apertura → **detecta** el evento sin mirar al futuro → **etiqueta** los outcomes → **agrega** en celdas P̂/N/CI. Todos los ejemplos de abajo son números reales, extraídos de books construidos sobre `2020-01-01_2026-07-17` (~2.390 días de historia).

### 5.1 Study A — Rango Overnight (ONH/ONL)

**Qué clasifica:** la apertura del día D contra el rango (máximo/mínimo) de las últimas 8 horas de D-1 (ventana configurable). Tres contextos posibles:

| Contexto | Significado |
|---|---|
| `ABOVE_ONH` | D abrió por encima del máximo overnight |
| `BELOW_ONL` | D abrió por debajo del mínimo overnight |
| `INSIDE_ON_RANGE` | D abrió dentro del rango overnight |

**Qué mide (outcomes):**

| Outcome key | Traducción humana |
|---|---|
| `break_at_least_one_on_extreme` | Rompió al menos uno de los dos extremos (ONH o ONL) después de abrir |
| `break_only_one_on_extreme` | Rompió UN SOLO extremo (no los dos) |
| `break_both_on_extremes` | Rompió AMBOS extremos el mismo día |
| `failed_onl_touch_onh` | Tocó primero el ONL y DESPUÉS también tocó el ONH (el par simétrico de "falló romper para un lado y terminó tocando el otro") |
| `failed_onh_touch_onl` | El caso simétrico inverso |

**Cómo se detecta (sin look-ahead):** el ONH/ONL se calcula solo con datos de D-1 hasta el límite del día; el "primer toque" de cada extremo después de abrir se camina en orden cronológico bar por bar (5m), nunca mirando hacia atrás desde el cierre.

**Ejemplo con números reales** (book `A`, contexto `INSIDE_ON_RANGE`, N=2.389 días):

| Outcome | P̂ | N | CI 95% (Wilson) | status |
|---|---|---|---|---|
| `break_at_least_one_on_extreme` | **93,6%** | 2.389 | [92,5% – 94,5%] | OK |
| `break_both_on_extremes` | **31,4%** | 2.389 | [29,6% – 33,3%] | OK |
| `break_only_one_on_extreme` | **62,1%** | 2.389 | [60,2% – 64,0%] | OK |
| `failed_onl_touch_onh` | 15,3% | 2.389 | [13,9% – 16,8%] | OK |
| `failed_onh_touch_onl` | 16,1% | 2.389 | [14,7% – 17,6%] | OK |

Lectura: cuando BTCUSDT abre dentro del rango overnight, el 93,6% de las veces termina rompiendo al menos un extremo overnight ese mismo día — un rango de 8h es, en general, "chico" frente al movimiento diario típico de BTC.

### 5.2 Study B — Value Area del día anterior (PRIMARIO)

Este es el **estudio de referencia** del SPE — el resto de los estudios siguen el mismo patrón `StudyDefinition`.

**Qué clasifica:** la apertura de D contra la Value Area finalizada de D-1 (VAH/VAL/VPOC). Cuatro contextos:

| Contexto | Significado |
|---|---|
| `ABOVE_PRIOR_VAH` | Abrió por encima del VAH (Value Area High) de ayer |
| `BELOW_PRIOR_VAL` | Abrió por debajo del VAL (Value Area Low) de ayer |
| `INSIDE_PRIOR_VA` | Abrió "en el centro" de la VA de ayer (dentro de la mitad interior alrededor del VPOC — el punto de control de la subasta) |
| `INSIDE_PRIOR_RANGE` | Abrió dentro de la VA pero en la banda exterior, cerca de un borde (no "balanceado" como `INSIDE_PRIOR_VA`) |

**Qué mide (outcomes):**

| Outcome key | Traducción humana |
|---|---|
| `break_only_one_va_extreme` | Rompió SOLO un extremo de la VA de ayer (VAH o VAL, no los dos) |
| `break_both` | Rompió AMBOS extremos ese día |
| `walks_va_end_to_end` | Rompió un extremo, y DESPUÉS el cierre del día quedó del otro lado del extremo opuesto — "caminó" la VA de punta a punta, no solo la tocó |

Además, Study B tiene un **estrato de confirmación opcional** por `volume_z`/`delta_z` (solo disponible cuando el rango está enriquecido con order-flow, `source="klines+flow"`) — reduce el conjunto de días a los que además tuvieron volumen/delta anormal al momento de abrir.

**Cómo se detecta:** el VAH/VAL/VPOC de ayer se resuelve del último snapshot finalizado de D-1 (nunca del perfil de HOY, todavía en formación). El primer toque de cada extremo se camina cronológicamente después de la apertura.

**Ejemplo con números reales** (book `B`, N total = 2.389 días clasificados):

| Contexto | N | `break_only_one_va_extreme` | `break_both` | `walks_va_end_to_end` |
|---|---|---|---|---|
| `ABOVE_PRIOR_VAH` | 538 | 66,7% [62,6–70,6%] | 33,3% [29,4–37,4%] | **14,1%** [11,4–17,3%] |
| `BELOW_PRIOR_VAL` | 370 | 63,8% [58,8–68,5%] | 36,2% [31,5–41,2%] | **20,3%** [16,5–24,7%] |
| `INSIDE_PRIOR_RANGE` | 653 | 55,6% [51,8–59,4%] | 40,1% [36,4–43,9%] | **17,6%** [14,9–20,7%] |
| `INSIDE_PRIOR_VA` | 828 | 55,4% [52,0–58,8%] | 38,2% [34,9–41,5%] | **16,7%** [14,3–19,4%] |

Lectura de la última columna (`walks_va_end_to_end`): abriendo por debajo del VAL de ayer, el precio "caminó" la VA de punta a punta el 20,3% de las veces — este es exactamente el número usado en la sección 12 para contrastar contra el folklore del 80% de Dalton.

Los descriptivos de excursión (`mfe_bps`/`mae_bps`) también se publican por celda — p. ej. para `ABOVE_PRIOR_VAH`, la excursión favorable media (MFE) fue de ~224 bps y la adversa media (MAE) de ~-233 bps (ver §7.4 para qué significan estos números).

### 5.3 Study C — Initial Balance (IB)

**Qué clasifica:** no clasifica un "contexto de apertura" como A/B/D — mide directamente la extensión del rango de Initial Balance (primeros 60 minutos del día, default) hacia la dirección que rompió primero.

**Qué mide (outcomes):**

| Outcome key | Traducción humana |
|---|---|
| `break_ib` | Rompió el rango del IB (para arriba o para abajo) después de que cerró la ventana del IB |
| `extend_0_5x` | Extendió 0,5× el rango del IB más allá de la ruptura |
| `extend_1_0x` | Extendió 1,0× el rango del IB |
| `extend_1_5x` | Extendió 1,5× el rango del IB |
| `extend_2_0x` | Extendió 2,0× el rango del IB |

Se estratifica por `direction` (`up`/`down` — cuál extremo del IB rompió primero).

**Ejemplo con números reales** (book `C`, N=2.390):

| Outcome | Sin estratificar | `direction=up` (N=1.150) | `direction=down` (N=1.234) |
|---|---|---|---|
| `break_ib` | **99,8%** | 100,0%¹ | 100,0%¹ |
| `extend_0_5x` | 84,7% | 84,6% | 85,3% |
| `extend_1_0x` | 69,2% | 69,2% | 69,5% |
| `extend_1_5x` | 57,3% | 57,7% | 57,3% |
| `extend_2_0x` | 47,8% | 47,6% | 48,3% |

¹ *`break_ib` estratificado por `direction` es prácticamente tautológico: si `direction` tiene un valor (`up`/`down`) es porque YA rompió — de ahí el 100%. El número honesto e informativo es la fila sin estratificar (99,8%): en un mercado 24/7 con la volatilidad típica de BTC, un rango de 60 minutos casi siempre termina rompiéndose ese mismo día. Lo realmente útil de este study son las filas de extensión.*

Lectura: dado que el IB rompió, la probabilidad de que el precio extienda **1× el rango del IB en esa misma dirección** es de ~69% — y cae a ~48% para 2× el rango.

### 5.4 Study D — Gap / half-gap (limitación honesta en cripto 24/7)

**Qué clasifica:** la apertura de D contra el cierre finalizado de D-1, con un umbral mínimo de 5 bps (§4) para contar como gap genuino (`GAP_UP`/`GAP_DOWN`). Los días `NO_GAP` (sin gap real) se excluyen honestamente de la población de eventos — **no** cuentan como "datos faltantes", cuentan como "no hubo evento" (una distinción que el código mantiene explícita, ver `classify_gap_skip_reason` en `events/detector.py`).

**Qué mide (outcomes):**

| Outcome key | Traducción humana |
|---|---|
| `touch_gap` | El precio "cerró" el gap completo (volvió al precio de cierre de ayer) |
| `touch_half_gap` | El precio cerró al menos la mitad del gap |

**Limitación honesta, medida directamente:** BTCUSDT nunca cierra — no hay una "apertura" con salto real como en acciones, así que con el umbral de 5 bps genuino, en la práctica la mayoría de los días son `NO_GAP`. Sobre el rango completo 2020–2026 (2.390 días), Study D encuentra **un único día** con gap medible (`GAP_DOWN`, N=1) — el resultado es `INSUFFICIENT_DATA` para ambos outcomes, honestamente:

```
GAP_DOWN::touch_gap        n=1   status=INSUFFICIENT_DATA
GAP_DOWN::touch_half_gap   n=1   status=INSUFFICIENT_DATA
```

Esto **no es un bug** — es el resultado esperado de aplicar el mismo concepto de "gap de sesión" (pensado para mercados que cierran) a un mercado que jamás cierra. Study D queda documentado como estructuralmente de baja utilidad en cripto salvo eventos extremos (flash crashes, halts de exchanges) hasta que se calibre un criterio de gap distinto — no se inventa un número para disimularlo.

### 5.5 Study E — Filtro dinámico de volatilidad-normalidad

**Qué clasifica:** no es un study independiente con su propio evento — es un **filtro/estrato adicional** (`vol_regime`) aplicado ENCIMA de los pipelines de Studies A, C y D. Compara la volatilidad realizada de la última sesión completa (D-1, rango medio por barra de 5m en bps) contra un baseline de las 14 sesiones anteriores (`D-2 .. D-15`), usando un z-score simple:

- `abnormal`: |z| > 1.0
- `normal`: |z| ≤ 1.0

**Cómo se detecta:** el baseline usa SOLO sesiones estrictamente anteriores a D-1 — nunca D-1 ni D. Requiere un mínimo de 5 sesiones previas con dato antes de clasificar (si no, `None`, nunca fabricado).

**Ejemplo con números reales** — Study E aplicado a Study C (extensión de IB, outcome `extend_1_0x`):

| Estrato | N | P̂ |
|---|---|---|
| Sin estratificar | 2.390 | 69,2% |
| `vol_regime=abnormal` | 888 | **67,1%** |
| `vol_regime=normal` | 1.496 | **70,5%** |

Lectura: en sesiones de volatilidad anómala, el IB extiende 1× el rango con algo MENOS frecuencia que en sesiones normales — una diferencia chica pero medible.

**Limitación Fase 1, documentada honestamente en el propio código:** la función `classify_volatility_regime()` es genérica y funciona igual de bien sobre A, C y D — de hecho ya está wireada sobre los tres (Component A, C y D dentro de `_mine_study_e`). No hay nada específico de Study A hardcodeado en la función; la sección "Component A/C/D" del runner es simplemente la aplicación concreta de ese filtro genérico.

### 5.6 Study F — Estacional (prueba de extensibilidad)

**Qué clasifica:** no usa el patrón de "contexto de apertura vs nivel de ayer" — lee `klines_1m` directamente (sin cache) y agrupa retornos por **mes** (01–12), **día de la semana** (lunes=0..domingo=6) y **hora UTC** (00–23), estratificado además por año.

**Qué mide:** un único outcome, `hit_rate_positive` — ¿el retorno del bucket (diario para mes/día-de-semana, horario para hora) fue positivo?

**Por qué existe:** Study F es la **prueba concreta de que el registry escala sin tocar el core del runner** — se registra exactamente igual que cualquier otro study (`StudyDefinition` + `studies/registry.py`), y lo único que el runner necesitó fue una entrada de dispatch nueva (una preocupación de "plomería de datos", no de lógica de estudio).

**Estado real medido** (book `F`, 2020–2026, 2.390 días):

- Los **24 buckets de hora** (agregando TODOS los días del rango, sin estratificar por año) alcanzan `OK` con N=2.390 cada uno — p. ej. la hora 21 UTC tiene `hit_rate_positive`=54,4%, la hora 02 UTC 48,5%.
- Los **12 buckets de mes** (agregando todos los años) también alcanzan `OK` con N≈198–217 cada uno.
- Pero la estratificación **por año dentro de cada mes** (`month::01::hit_rate_positive::year=2020`, etc.) queda en `INSUFFICIENT_DATA` — cada celda año-mes tiene solo ~28–31 muestras (los días de ese mes en ese año), por debajo de `min_n=50`.

Esto ilustra exactamente el punto de diseño: **el study se va llenando solo a medida que crece el histórico, sin cambiar una línea de código** — con más años de historia, eventualmente los buckets año-mes también cruzarían el umbral.

---

## 6. Probabilidad dinámica / secuencial (celdas condicionales)

Además de las celdas "base" (probabilidad al momento de abrir el día), el SPE mide una segunda capa: **cómo cambia la probabilidad a medida que el día avanza y ciertos niveles ya se tocaron**. Esta es la capa de "probabilidad dinámica" — el nombre que usa la UI para no confundirla con la celda base.

### La idea, en una frase

*P(tocar el extremo B) NO es la misma antes de que pase nada que DESPUÉS de que ya se tocó el extremo A.* Si ambos extremos rara vez se tocan el mismo día, tocar uno primero típicamente **reduce** la probabilidad de tocar el otro (ya "gastó" el movimiento del día en una dirección).

### Ejemplo real con números — Study A (ONH/ONL), contexto `INSIDE_ON_RANGE`

| Comparación | P̂ | N | CI 95% |
|---|---|---|---|
| **Sin condicionar** (todos los días, cualquier orden) — P(tocar ONH) | **65,0%** | 2.389 | [63,0% – 66,9%] |
| **Condicionado**: dado que HOY ya tocó primero el ONL — P(también tocar ONH) | **34,9%** | 1.049 | [32,1% – 37,8%] |

Es decir: si no sabés nada sobre el día, la probabilidad histórica de tocar el ONH ronda el 65%. Pero si HOY ya viste que el precio tocó primero el ONL (el otro extremo), la probabilidad de que TAMBIÉN toque el ONH cae a ~35% — el precio "gastó" el rango del día hacia abajo, y estadísticamente es menos común que también extienda para el otro lado el mismo día.

El par simétrico (`onh_first` → P(tocar ONL)) da un resultado equivalente: 60,0% sin condicionar → 32,5% dado que ya tocó primero el ONH.

### Cómo se calcula (mecánica)

- **Precondición**: cuál de los dos extremos "de la carrera" se tocó PRIMERO ese día (`onl_first`/`onh_first` para Study A; `vah_first`/`val_first` para Study B; `up_first`/`down_first` para Study C).
- **Un día solo entra en la celda condicional si la precondición REALMENTE ocurrió ese día** — un día sin ningún toque no cuenta ni a favor ni en contra (no es "faltante", simplemente no aplica).
- **La base honesta para comparar** ("sin condicionar") es la MISMA familia + el MISMO outcome, pero sobre TODOS los días válidos, sin filtrar por precondición — nunca se compara contra un outcome distinto ni contra una población distinta (esto era un bug corregido explícitamente en el diseño: comparar peras con manzanas habría sido engañoso).
- **Empates en el mismo bar de 5 minutos** (ambos extremos tocados en la misma vela) se excluyen honestamente — el orden es ambiguo y el sistema nunca lo adivina.

### Dónde aparece esto

- **Study A** (contexto `on`): ONL/ONH.
- **Study B** (contexto `va`): VAL/VAH.
- **Study C** (contexto `ib`): rompió el IB para arriba primero / para abajo primero, y luego P(extender 0,5×/1×/1,5×/2×) — ejemplo real: dado que el IB rompió primero para abajo, P(extender 2× ese rango) = 48,3% [N=1.234].
- **Study D/E/F** no tienen celdas condicionales propias en Fase 1.

En vivo, el Scenario Board detecta automáticamente si la precondición YA ocurrió hoy (mirando el máximo/mínimo del día en curso) y, si es así, muestra la sección **"Probabilidad dinámica"** con el shift base→condicionado (ver §8.1).

---

## 7. Cómo se calcula P̂ / N / CI — la estadística explicada sin fórmulas oscuras

Toda celda del SPE (base o condicional) siempre trae **P̂, N y CI juntos** — nunca un número solo. Esto no es opcional en el diseño: un P̂ sin saber cuántos días lo respaldan es, en la práctica, un número sin contexto.

### 7.1 P̂ — la frecuencia empírica

Es simplemente: **cuántas veces pasó / cuántas veces se evaluó**. Si en 538 días que abrieron por encima de la VA de ayer, 179 terminaron rompiendo ambos extremos, P̂ = 179/538 ≈ 33,3%. No hay ningún modelo, ninguna proyección, ningún supuesto de distribución — es conteo directo.

### 7.2 N — el tamaño de muestra

Cuántos días entraron en esa celda. Es tan importante como P̂ mismo: un P̂ de 90% con N=5 no significa lo mismo que un P̂ de 90% con N=2.000.

### 7.3 CI (intervalo de confianza) — por qué Wilson y no la fórmula "normal" simple

El SPE usa el **intervalo de Wilson (score interval)** al 95% de confianza, no la fórmula normal/Wald más simple que suele enseñarse primero.

**Por qué importa la diferencia:** la fórmula Wald (la típica `p̂ ± 1,96·√(p̂(1-p̂)/n)`) se comporta MAL exactamente en el régimen donde el SPE trabaja seguido — N chico (decenas a pocos cientos de días) y P̂ cerca de los extremos (muy alto o muy bajo, como el 93,6% de Study A o el 99,8% de Study C). En ese régimen, Wald puede dar un intervalo que se sale de [0,1] o que es artificialmente angosto, dando una falsa sensación de precisión. Wilson corrige ese sesgo — es más ancho (más honesto) justo cuando N es chico, y converge a un resultado casi idéntico a Wald cuando N es grande.

**Cómo interpretar el ancho del intervalo:**

- **CI angosto** (p. ej. Study A `INSIDE_ON_RANGE::break_at_least_one_on_extreme`: [92,5%–94,5%], N=2.389) → mucha muestra, el P̂ medido es representativo con bastante precisión.
- **CI ancho** (p. ej. una celda con N=60, cerca del mínimo) → el verdadero P̂ podría estar bastante lejos del número puntual mostrado. Cuanto más chico N, más ancho el CI — es matemáticamente inevitable, no un defecto del método.

Cada celda estampa `method: "wilson"` explícitamente para que quede claro qué fórmula se usó.

### 7.4 `min_n=50` → `INSUFFICIENT_DATA`

Por default, ninguna celda publica un P̂ con menos de 50 días de muestra. Por debajo de ese umbral, el status pasa a `INSUFFICIENT_DATA` y el P̂/CI se dejan explícitamente vacíos (`null`) — **nunca se fabrica un número para rellenar el hueco**. Este umbral es configurable (`--min-n` en el CLI), pero 50 es el default de producto.

### 7.5 Descriptivos: MFE / MAE / tiempo-a-toque

Además de P̂/N/CI, muchas celdas cargan tres descriptivos adicionales (media, desvío, p50, p90):

| Descriptivo | Qué mide | Unidad |
|---|---|---|
| `mfe_bps` | **Máxima excursión favorable** — cuánto llegó a moverse el precio a favor de la dirección "esperada" del contexto, desde la apertura, en el peor/mejor caso del día | basis points (1 bps = 0,01%) |
| `mae_bps` | **Máxima excursión adversa** — cuánto llegó a moverse el precio en contra | basis points |
| `time_to_touch_min` | Minutos desde la apertura (o desde la precondición, en celdas condicionales) hasta el primer toque del nivel medido | minutos |

Ejemplo real: en `ABOVE_PRIOR_VAH` (Study B), la excursión favorable media fue de ~224 bps (mediana ~139 bps, p90 ~517 bps) y la adversa media de ~-233 bps. Esto da una idea de **magnitud** del movimiento típico, no solo de si "pasó o no pasó" — pero **no es un simulacro de trade**: no hay entrada/salida/sizing, es la excursión de precio pura desde la apertura.

**Importante — esto es una aproximación estructural, no tick-exacta.** Los toques/excursiones se resuelven contra el high/low de barras de 5 minutos, no tick por tick. Es la misma honestidad de nivel que rige en todo el proyecto (`CLAUDE.md`: "Cribado NUNCA para PnL/WR") — el SPE reporta probabilidades de **estructura**, nunca un P&L de trade.

---

## 8. Cómo leer la interfaz, panel por panel

La página `/setup-probability` tiene tres pestañas (montadas simultáneamente, nunca se pierde estado al cambiar de tab): **Scenario Board**, **Study Explorer**, **Books/Build**.

### 8.1 Scenario Board — el contexto de HOY

Es el panel que ves primero. Tiene tres partes:

**1. La franja de contexto en vivo** (arriba de todo): muestra si el contexto está `LIVE` (verde) o `STALE` (badge amarillo — **solo** cuando el snapshot en vivo está viejo o el WS se está reconectando; en ese caso el board no muestra escenarios, porque la clasificación de HOY no se puede confiar).

> **Distinto del STALE: el "book viejo".** Si el book más fresco quedó levemente atrasado (su Value Area ancla es de hace 1–7 días — típico en la ventana diaria entre que rueda el día UTC y que corre el refresco ~02:00 UTC), el board **NO se apaga**: muestra los escenarios igual, con un **banner ámbar** avisando el vintage ("ancla de hace N días"). Solo si el book tiene más de 7 días de atraso (o no hay data en vivo) el board queda en blanco. El board se ancla siempre al book con la data más fresca en disco (`source_date` == D-1), no al construido más recientemente.

Cuando está LIVE, la franja muestra:

- **apertura**: el contexto de apertura clasificado hoy (`ABOVE_PRIOR_VAH`, `INSIDE_ON_RANGE`, etc.)
- **precio**: el precio actual — ojo, esto **no es el precio de apertura del día**, es el precio corriente en vivo (una diferencia deliberada respecto al miner offline, disclosada explícitamente en el campo `price_basis`)
- **VAH/VAL/VPOC prior**: la Value Area finalizada de ayer, la misma que ancla el book
- **ONH/ONL**: el rango overnight (con la salvedad de que en vivo se calcula sobre el día UTC completo anterior, un superset de la ventana de 8h configurable que usa el minado offline — disclosado explícitamente)
- **volume_z / delta_z**: los buckets de confirmación (`low`/`neutral`/`high`)
- **chips "HOY YA OCURRIÓ"**: aparecen cuando alguna precondición de la sección de probabilidad dinámica ya se disparó hoy

**2. Las tarjetas de escenario** (grid principal): una tarjeta por celda del book que matchea el contexto de HOY. Cada tarjeta muestra P̂ con su barra de CI, N, el intervalo, y un "medidor de confirmación" (punto verde "confirmado" cuando el estrato de volumen/delta en vivo coincide con el de la celda; punto neutro "pendiente de confirmación" cuando la celda es la versión no estratificada). Si la celda es `INSUFFICIENT_DATA`, en vez de un número se ve el badge explícito "Datos insuficientes".

**3. La sección "Probabilidad dinámica"** (aparece solo cuando corresponde): las celdas condicionales cuya precondición ya se disparó HOY, mostrando el shift "Sin condicionar: X% → Dado que [precondición]: Y%" — nunca se compara contra un outcome o población distintos (ver §6).

### 8.2 Study Explorer — explorar cualquier book

Filtrás por **familia**/**estudio**, y ves una tabla con TODAS las celdas del book más reciente de ese estudio, separadas en dos secciones claramente etiquetadas: **"Celdas base"** y **"Celdas condicionales — dinámico/secuencial"** (nunca mezcladas, para que una celda condicional no se confunda con la base de la que deriva). Cada fila tiene columnas N / P̂ / CI / status / un gráfico compacto de barra con el whisker del CI. Un botón "¿Qué es P̂/N/CI?" despliega el glosario in-panel.

Clickeando una fila se abre el **detalle de celda** (`CellDetail`), con el desglose completo — incluye gráficos de comparación entre outcomes de la misma familia y, para Study F, los buckets estacionales.

En la cabecera del book (`BookMeta`) vas a ver:

- **Notas del libro** (recuadro amarillo, "honestidad de datos"): p. ej. la advertencia de que el VP viene de klines aproximado, o cuántos días se saltearon por `INSUFFICIENT_DATA` de cobertura.
- **Value Area D-1 (ancla del board en vivo)**: el VAH/VAL/VPOC exacto que ese book usa como referencia para el live board.
- **calendar_config**: la ventana de minado exacta (ib_minutes, overnight_minutes, etc.).
- **Badge de antigüedad**: ver §8.3.

### 8.3 Books/Build — construir un book nuevo desde la UI

Formulario que lanza un job de build (equivalente al CLI, ver §11.1) como proceso en background, con feedback de progreso. Útil para reconstruir un book con un rango distinto, un `min_n` distinto, o para habilitar el enriquecimiento con order-flow (`source=klines+flow`).

### 8.4 Qué significa cada badge

| Badge | Dónde aparece | Significado |
|---|---|---|
| **OK** (verde) | celda | `n ≥ min_n` — P̂/CI confiables dentro de la muestra medida |
| **INSUFFICIENT_DATA** (gris — "no se puede saber", nunca rojo) | celda | `n < min_n` — nunca se muestra un P̂ fabricado |
| **DEGRADED** (ámbar) | celda | el rango minado tuvo demasiados días con datos faltantes reales (más del 20% del rango) — la celda se calculó igual, pero con esa salvedad |
| **STALE** (amarillo, franja de contexto) | Scenario Board | el snapshot en vivo está desactualizado o el WS se está reconectando — la clasificación de HOY no se puede confiar (el board queda en blanco). **No** se usa para el book viejo (ver fila siguiente) |
| **"Ancla de hace N días"** (banner ámbar, arriba del board) | Scenario Board | el book más fresco está 1–7 días atrasado (su Value Area es de hace N días) — el board **igual muestra** los escenarios, con esta advertencia del vintage; solo con más de 7 días de atraso (o sin data en vivo) queda en blanco |
| **AL DÍA** / **DESACTUALIZADO** / **MUY DESACTUALIZADO** | BookMeta | antigüedad del book: verde si el último día minado es ayer u hoy, ámbar si tiene 2–7 días, rojo si tiene más de 7 |
| **"pendiente de confirmación"** vs **"confirmado"** | Scenario Board, medidor | si la celda mostrada es la versión SIN estratificar por volumen/delta (pendiente) o SI matchea el bucket en vivo actual (confirmado) |

---

## 9. Cómo usar el SPE en la práctica (y cómo NO malinterpretarlo)

### Para qué sirve

El SPE es **contexto probabilístico para decisiones discrecionales y para el diseño manual de estrategias YAML** (Paso 7 del roadmap del proyecto). Sirve para preguntas del tipo:

- "Si hoy abrió arriba de la VA de ayer, ¿tiene sentido históricamente esperar que rompa ambos extremos, o suele quedarse en un solo lado?"
- "Dado que ya tocó el ONL, ¿qué tan probable es que además toque el ONH — vale la pena diseñar una condición `optional` para ese caso?"
- "¿El IB de hoy ya rompió para arriba — cuál es la probabilidad histórica de que extienda 1× ese rango, y con cuánta muestra se midió?"

Esa lectura después alimenta, **de forma manual y discrecional**, el diseño de `required_conditions`/`optional_conditions` en un YAML de estrategia (ver `manual/MANUAL_YAML.md`) — el SPE nunca escribe ni valida un YAML automáticamente, ni entra en la cadena de evaluación del Motor de Señales.

### Cómo NO malinterpretarlo

1. **Un P̂ alto no es una señal de entrada.** Es una frecuencia histórica de un evento estructural (rompió/tocó), sin ningún concepto de entrada, salida, sizing o costo de transacción.
2. **N y CI importan tanto como P̂.** Un 90% con N=55 (justo arriba del mínimo) y un CI ancho es mucho menos confiable que un 65% con N=2.000 y un CI angosto. Siempre mirar los tres juntos.
3. **`INSUFFICIENT_DATA` significa exactamente eso — no "0%" ni "no aplica".** Cuando ves ese badge, no hay suficiente historia para confiar en ningún número; no lo reemplaces mentalmente por un valor propio.
4. **El book NO es en vivo.** Fue calculado con el cierre de ayer. Si el badge de antigüedad dice "DESACTUALIZADO", el contexto en vivo puede haber cambiado desde entonces.
5. **La probabilidad dinámica compara la MISMA celda con y sin precondición** — nunca uses un P̂ base de un outcome para "restarle" el de otro outcome distinto; esa comparación no está soportada ni tiene sentido estadístico.
6. **No es backtesting de PnL.** Ningún número del SPE pasó por un motor de fills, slippage o fees. Para validar una estrategia real con PnL, el camino sigue siendo Cribado → Replay Nautilus (ver `CLAUDE.md`, "Terminología canónica de backtesting").

---

## 10. Cómo agregar un study nuevo

El patrón de registro (`StudyDefinition` + `studies/registry.py`) es lo que mantiene A–F uniformes y hace que agregar un study sea barato — sin tocar el core del runner. Checklist (siguiendo Study F como ejemplo concreto de extensibilidad):

1. **Feature(s):** si el study necesita algo nuevo, agregarlo en `backend/probability/features/` (reusar `volume_profile.py`/`session_structure.py`/`flow_volatility.py` cuando aplique — nunca forkear el cálculo de VP).
2. **Event spec:** agregar la clasificación de evento en `backend/probability/events/specs_phase1.py`.
3. **Outcome specs:** agregar las labels de resultado en `backend/probability/outcomes/labels.py` (reusar los engines genéricos `_mfe_mae_bps_from_reference`/`_time_to_first_touch_min_generic` cuando el patrón calce).
4. **`studies/<nombre>.py`:** definir el `StudyDefinition` (id, family, version, description, required_features, event_spec, outcome_specs, strata, min_n, lookback_policy, no_lookahead_rules).
5. **Registrar en `studies/registry.py`.**
6. **Miner dispatch:** agregar la entrada correspondiente a `_STUDY_MINERS` en `runner.py` (una función `_mine_study_<x>` — el shell genérico de `build_book()` — rango de fechas, seeding RNG, hashing, ensamblado del book — no cambia).
7. **Test:** `backend/tests/test_probability_study_<x>.py` cubriendo el escenario propio del study + el caso de `INSUFFICIENT_DATA` honesto bajo poca muestra.

Ningún paso de arriba requiere tocar `book_store.py`, `research_routes.py`, ni el frontend genérico (`ScenarioBoard`/`StudyExplorer` ya son data-driven contra la lista de studies del registry).

---

## 11. Operación: CLI, refresh diario, API

### 11.1 CLI — construir un book puntual

```bash
# Default: klines_1m solamente, corre en CUALQUIER venv
python scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --seed 1

# Umbral de muestra más chico + verbose
python scripts/build_probability_book.py \
    --study B --from 2026-03-01 --to 2026-03-31 --min-n 30 --verbose

# Enriquecido con order-flow tick-exact donde el rango esté cacheado (opcional)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --enrich-flow

# Modo legacy pre-pivot (Cribado únicamente, sin fallback klines)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --source cache
```

Flags: `--study` (A/B/C/D/E/F), `--from`/`--to` (YYYY-MM-DD), `--seed` (default 1, determinista vía `SeedSequence`), `--symbol` (default `btcusdt`), `--min-n` (default 50), `--source` (`klines`/`klines+flow`/`cache`, default `klines`), `--enrich-flow` (atajo de `--source klines+flow`), `--data-dir`/`--cache-dir` overrideables.

Es **read-only sobre el cache** — nunca lo reconstruye ni lo bloquea, así que es seguro correrlo en paralelo con un build de Cribado en otro proceso. El book resultante es idempotente: re-correr con el mismo rango/config/seed produce el mismo `book_id` byte-idéntico.

### 11.2 Refresh diario — `scripts/refresh_probability_books.py`

**El Scenario Board en vivo SIEMPRE es tiempo real.** **El book es una estimación estadística estable que se refresca a cierre de día** (ver §3.4). El script orquestador es idempotente y corre en CUALQUIER venv para el path default (klines):

```bash
# Refresca todos los studies, ventana default de 180 días hacia atrás desde ayer (UTC)
python scripts/refresh_probability_books.py

# Solo Study B, ventana más corta
python scripts/refresh_probability_books.py --studies B --window-days 90

# Con enriquecimiento opcional de order-flow tick-exact
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/refresh_probability_books.py --studies A,C,D --enrich-flow

# Ver el plan sin ejecutar nada
python scripts/refresh_probability_books.py --dry-run
```

**Cadena diaria** (`date_to` siempre = ayer en UTC):

1. **B0 (default, primario)** — refresca la cola de `klines_1m` invocando `scripts/download_history.py --mode fast` como subproceso, solo sobre los últimos `--klines-tail-days` días (default 7, acotado al inicio de la ventana de minado). Binance solo sirve OI/posiciones netas para ~30 días: con `--from 2020-01-01` el subproceso recorría 2.400 días inútiles y agotaba el timeout cada noche. Si falla, se loguea como WARNING y **nunca aborta el refresh** — cada study sigue minando con lo que ya haya en disco.
2. **B1 (opcional, solo con `--enrich-flow`)** — extiende el cache tick-exact invocando `scripts/build_cache_nautilus.py --allow-partial`. Si falla, degrada honestamente a la aproximación por klines.
3. **B2 (fallback ya existente)** — el degrade honesto que cada study ya tiene: sin `klines_1m` para un día → ese día se saltea (`INSUFFICIENT_DATA`).
4. Cada study se **reconstruye completo y determinista** en el rango, nunca un merge incremental.

**Programación recomendada** (Windows Task Scheduler, ~00:15 UTC):

```
schtasks /create /tn "SPE_Refresh_Daily" /tr "C:\Users\ramir\Desktop\RTB-Flow-v1.0\.venv-nautilus\Scripts\python.exe C:\Users\ramir\Desktop\RTB-Flow-v1.0\scripts\refresh_probability_books.py" /sc daily /st 00:15 /ru SYSTEM
```

El script hace `os.chdir(PROJECT_ROOT)` al arrancar y `backend.config` resuelve `.env` por ruta absoluta, así que el "Iniciar en" de la tarea ya no importa; igual conviene fijarlo a la raíz del proyecto. Cualquier excepción no capturada (incluido un fallo de import del motor) queda registrada en `logs/spe_daily_refresh.log` y el proceso sale con código 1 — nunca muere en silencio. Verificación de la tarea: `LastTaskResult` = 0 y libros nuevos en `GET /api/research/books` con `data_range` terminando en ayer.

El script **no está wireado al supervisor 24/7** (riesgo más bajo, decisión explícita) — se invoca desde el scheduler del sistema operativo. La build manual (CLI o botón "Books/Build" de la UI) sigue disponible en cualquier momento.

### 11.3 API — `/api/research/*`

| Endpoint | Qué hace |
|---|---|
| `GET /api/research/studies` | Lista los studies registrados (A–F) con su descripción, min_n, strata |
| `GET /api/research/books?study_id=` | Índice de books de un study |
| `GET /api/research/books/{book_id}` | Book completo/paginado |
| `GET /api/research/books/latest?study_id=` | Book más reciente de un study |
| `POST /api/research/books/build` | Lanza un job de build (subprocess en `.venv-nautilus`, nunca bloquea el event loop) |
| `GET /api/research/jobs`, `/jobs/{job_id}`, `POST /jobs/{job_id}/cancel` | Polling/cancelación del job |
| `GET /api/research/live/context` | Contexto de apertura de HOY |
| `GET /api/research/live/scenarios` | Celdas del book que matchean el contexto actual (base + dinámicas) |
| `GET /api/research/cells/{study_id}/{cell_key}` | Detalle de una celda puntual (envelope completo: P̂/N/CI/status/descriptivos) |

Toda respuesta trae un campo `disclaimer` de pie de página. El único contacto del SPE con `nautilus_trader` es vía subproceso (`build_probability_book.py` sobre `.venv-nautilus`) — el proceso FastAPI del venv default nunca lo importa en memoria (verificado por `backend/tests/test_research_routes_import_guard.py`).

---

## 12. El 80% de Dalton — por qué se MIDE y no se asume

Ninguna probabilidad "de libro" está hardcodeada en el SPE — ni la regla del 80% de Dalton, ni ninguna otra. **Todo P̂ se mide sobre datos propios de BTCUSDT**, nunca se asume.

**El caso concreto:** la regla popular de Dalton dice, aproximadamente, que cuando el precio vuelve a entrar a la Value Area después de abrir afuera, continúa cruzándola de punta a punta el 80% de las veces. Es una heurística muy citada en literatura de Market Profile — pensada originalmente para mercados de acciones/futuros con sesión acotada.

El outcome más cercano que mide el SPE es `walks_va_end_to_end` (Study B) — "rompió un extremo de la VA de ayer y el cierre del día terminó del otro lado del extremo opuesto". El resultado **medido** sobre BTCUSDT (2020–2026, ~2.390 días):

| Contexto de apertura | P̂ medido de `walks_va_end_to_end` |
|---|---|
| `ABOVE_PRIOR_VAH` | **14,1%** |
| `BELOW_PRIOR_VAL` | **20,3%** |
| `INSIDE_PRIOR_RANGE` | **17,6%** |
| `INSIDE_PRIOR_VA` | **16,7%** |

Estos números están **muy lejos** del 80% de folklore — entre 14% y 20% según el contexto exacto de apertura. Esto no significa que la heurística de Dalton esté "mal" en abstracto (mide algo ligeramente distinto, sobre mercados distintos, con metodología distinta) — significa que **asumirla tal cual para BTCUSDT sin medir habría sido un error**. Es el ejemplo más claro y concreto de por qué el SPE existe: cualquier número de libro puede aparecer, como mucho, como **footnote de comparación post-medición** ("nuestra medida da P̂=X, el folklore dice ~80%") — nunca como valor asumido, default, ni sustituto de una celda con `INSUFFICIENT_DATA`.

---

## 13. Glosario

| Término | Significado |
|---|---|
| **P̂** ("p-hat") | Probabilidad empírica medida — `aciertos / total de eventos evaluados` |
| **N** | Tamaño de muestra — cuántos días/eventos entraron en el cálculo de esa celda |
| **CI (intervalo de confianza)** | Rango donde probablemente cae la verdadera probabilidad, dado N — método Wilson al 95% |
| **Wilson (score interval)** | Método de cálculo de CI robusto en N chico / P̂ extremo — el default del SPE, no la fórmula normal/Wald simple |
| **status** | `OK` (confiable) / `INSUFFICIENT_DATA` (N < mínimo, nunca fabricado) / `DEGRADED` (calculado con salvedad de cobertura de datos) |
| **min_n** | Umbral mínimo de muestra para publicar un P̂ (default 50) |
| **celda (cell)** | Una combinación única de contexto + outcome (+ estrato opcional), con su propio P̂/N/CI |
| **cell_key** | Identificador único de una celda — celdas base nunca contienen `\|`; celdas condicionales siempre tienen la forma `contexto\|precondición::outcome` |
| **Probability Book** | El artefacto JSON persistido con todas las celdas de un study sobre un rango de fechas, versionado y determinista |
| **book_id** | Identificador único de un book — incluye study, rango de fechas, hash de código y fingerprint de los datos minados |
| **Scenario Board** | Panel de la UI que muestra el contexto de apertura de HOY en vivo y las celdas del book que matchean |
| **Study Explorer** | Panel de la UI para navegar cualquier book histórico, celda por celda |
| **Value Area (VA)** | Rango de precio donde se concentró la mayoría del volumen negociado — VAH (borde superior), VAL (borde inferior), VPOC (punto de control, el precio con más volumen) |
| **Opening context** | La clasificación de la apertura del día contra un nivel de referencia (VA de ayer, rango overnight, etc.) |
| **precondición (dynamic/sequential)** | Un evento intradía ya ocurrido HOY (p. ej. "ya tocó el ONL") que condiciona la probabilidad de un outcome relacionado |
| **MFE / MAE** | Máxima excursión favorable / adversa — cuánto se movió el precio a favor/en contra desde la apertura, en basis points |
| **bps (basis point)** | 1 bps = 0,01% |
| **look-ahead** | Usar datos del futuro (respecto al momento del evento) para calcular un número — el SPE lo prohíbe estrictamente y lo verifica con tests |
| **determinismo** | Mismo rango + config + seed → mismo resultado, byte por byte |
| **code_hash / feature_hash** | Huellas del código y de las features usadas para minar un book — cambian si el código/las features cambian, evitando colisiones silenciosas |
| **klines_1m** | Velas de 1 minuto de Binance Data Vision — la fuente de datos primaria del SPE |
| **Cribado (cache)** | El cache de order-flow tick-exact del motor Nautilus — enriquecimiento OPCIONAL del SPE, nunca requerido |

---

## 14. Referencias

- `openspec/changes/setup-probability-engine/{proposal,design,tasks}.md` — diseño completo, decisiones arquitectónicas, boundary de imports, threat matrix.
- `backend/probability/` — paquete del engine (`calendar.py`, `stats/`, `features/`, `events/`, `outcomes/`, `studies/`, `runner.py`, `book_store.py`, `live_context.py`).
- `backend/api/research_routes.py` — router `/api/research`.
- `scripts/build_probability_book.py` — CLI de minado puntual.
- `scripts/refresh_probability_books.py` — orquestador de refresh diario.
- `frontend/src/pages/SetupProbabilityPage.tsx` + `frontend/src/components/setupProbability/` — UI (Scenario Board, Study Explorer, Books/Build).
- `data/probability_books/{A,B,C,D,E,F}/*.json` — books reales usados como fuente de los ejemplos numéricos de este documento.
- `scripts/research/edge_scan.py` + `backend_nautilus/analysis/edge_scan/` + `docs/EDGE_SCAN.md` — edge scan complementario (condiciones del registry sobre cache Cribado read-only).
