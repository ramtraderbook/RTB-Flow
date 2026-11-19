# AI Analysis Engine

> Para la visión general del sistema, ver `CLAUDE.md`.

---

## Propósito y restricciones

El AI Analysis Engine es una herramienta de **lectura personal para Ramiro**. Analiza el mercado en horizontes de **mediano y largo plazo** (días a meses) y produce narrativas estructuradas, evidencia trazable y tweets de análisis.

**Restricciones absolutas (invariantes):**
- **SOLO LECTURA** — nunca alimenta el Motor de Señales ni los bots
- Sin intervención en ejecución — el resultado no condiciona ningún sistema automatizado
- Sin corto plazo — el horizonte mínimo son días; el LLM no emite señales de scalping
- Trazabilidad obligatoria — todo claim debe poder contrastarse con el frontend

---

## Horizonte swing — la regla que gobierna todo el módulo

> **El informe se lee minutos u horas después de generarse.** Un nivel que el precio va a tocar en la próxima hora ya está muerto cuando llega al lector.

Caso real que originó la regla (2026-08-03): con BTC en **$63.896** el análisis ancló la tesis en una "resistencia" de **$63.900** — **$4 de distancia, 0,006%**. Técnicamente cierto, operativamente basura.

El escenario que produce el módulo **debe seguir vigente entre 3 y 10 días**. De ahí salen tres mecanismos concretos:

| Mecanismo | Dónde vive | Qué hace |
|-----------|-----------|----------|
| **Banda de ruido** | `dom_processor.compute_noise_band()` | Descarta todo nivel DOM más cercano al precio que `max(0,10% del precio ; 5% del rango diario)`, con cap en 1% del precio. Anclada a volatilidad real, no a un $ fijo. |
| **Piso de peso** | `settings.ai_analysis_dom_min_wall_btc` (50 BTC) | El umbral clásico `qty ≥ 3× promedio` es RELATIVO al libro: en un libro delgado 3× pueden ser 20 BTC. El piso absoluto corrige eso. |
| **Muros persistentes** | `WallPersistenceAnalyzer` (168h) | Fuente **primaria** de niveles DOM. Un muro con 78% de persistencia y 31h en el libro es estructura; uno de hace 3 minutos es ruido o spoofing. |

**Consecuencias de diseño:**
- `nearest_support` / `nearest_resistance` **cambiaron de semántica**: ya no son "el muro más cercano" sino "el muro **estructural** más cercano" — el más próximo que superó ambos pisos. Se buscan sobre el set estructural **completo**, no sobre el top-5 por peso que se publica para el prompt: con 6+ muros estructurales de un lado, el genuinamente más cercano puede ser el más liviano y caer fuera del recorte. Si no hay ninguno, son `None`.
- Cuando son `None`, el prompt **declara la ausencia con texto explícito**, nunca con `N/D`. Motivo: `_prune_dead_lines()` borra toda línea que tenga `N/D`, ningún dígito y ningún `SÍ`/`NO` — una línea "Soporte estructural: N/D (N/D BTC, N/D)" desaparecería entera, y el modelo leería silencio donde había una decisión deliberada. El silencio es peor que el dato faltante: se rellena con el snapshot instantáneo.
- Los descartes **no se ocultan**: `discarded_near_price` y `discarded_light` se cuentan y el prompt los declara, para que el modelo no infiera "no hay nada cerca".
- El bloque de persistencia ramifica por **calidad**, no por truthiness: `WallPersistenceAnalyzer` devuelve un dict completo (truthy) con `analysis_quality="INSUFFICIENT"` y `total_snapshots=0` en un recorder frío. Tratarlo como "hay datos" renderizaría "se analizó la ventana y no calificó nada" y perdería la instrucción anti-sustitución justo en el peor estado de datos.
- La salud de la persistencia entra en `confidence_metadata.persistent_depth` (dominio propio: **no depende del uptime del proceso** sino del historial acumulado en SQLite, que sobrevive reinicios). Sin esto, un recorder caído produce `passive_depth: READY` calculado solo sobre el snapshot live, mientras el bloque promovido a fuente primaria está vacío.
- Los settings del `.env` se **acotan en el call site** a los mismos bounds que el endpoint REST del mismo analyzer aplica (`hours` 1–168, `range_pct` 0,5–10). `ai_analysis_memory_max_age_hours` se acota a 240h: por encima, el scorecard pediría más de 1000 velas de 15m y Binance devolvería las **más viejas** desde `startTime`, calculando high/low sobre un período que no llega hasta "ahora" — veredicto falso y silencioso.
- Los muros persistentes se **reordenan por peso** en el prompt. El analyzer los devuelve ordenados por cercanía al precio — exactamente el sesgo que este cambio vino a corregir.
- La memoria narrativa y el scorecard pasaron de **48h a 168h** (`settings.ai_analysis_memory_max_age_hours`). Un call de horizonte semanal no se puede evaluar ni descartar a los 2 días. El techo de 168h no es arbitrario: es lo que la ventana de klines 15m (límite 1000 velas ≈ 250h) puede verificar sin truncar el high/low.

---

## Jerarquía temporal del análisis

La jerarquía está **invertida respecto al Motor de Señales** porque el propósito es diferente: macro primero, operativo al final. El peso de cada nivel en la tesis final **no es igual**.

| Nivel | TF | Rol | Aporta niveles al plan |
|-------|----|-----|------------------------|
| **0 — Estructura de fondo** | 1W / 1M | Define el terreno: VP 1W/1M, VWAP semanal/mensual, máximos y mínimos | ✅ **es la fuente principal** |
| **1 — Macro** | 1D | Sesgo dominante del mercado | ✅ |
| **2 — Táctico** | 4H | Confirmación estructural, ajusta timing | ⚠️ solo confirma |
| **3 — Estado actual** | 1H | Qué está pasando ahora mismo | ❌ **nunca** |

Si el 1H contradice al 1D, **manda el 1D** y el modelo debe decirlo explícitamente. No se invierte una tesis semanal por una hora de flujo.

**Fuentes estructurales autorizadas para niveles del plan** (REGLA 6c del system prompt): muros DOM persistentes · VPOC/VAH/VAL de 1D, 1W y 1M · naked VPOCs · VWAP semanal/mensual/semestral/anual · máximos y mínimos semanales y mensuales. **Prohibidos:** snapshot instantáneo del DOM, footprint 1H, VWAP de sesión.

**Fuera de scope:** 5m y 15m no participan en el análisis. Son timeframes operativos del Motor de Señales.

---

## Pipeline

En split, generación, modelos e historial corren en Lab (`127.0.0.1:8001`,
`RTB_LAB_AI=1`); Lab consume insumos de Data mediante rutas privadas
`/api/data/v1/`. Data conserva `/api/analysis/snapshot`. Ante fallo de los
insumos, Lab responde 503 sin fallback. Ver `docs/ADR/ADR-0015-rtb-flow-data-lab-split.md` § "AI en Lab".

```
IndicatorRegistry + DOM store
         │
         ▼
MarketDataCollector v2      →  snapshot alineado con el prompt
                                cobertura: 3.0/3.1 solo en los TFs y campos usados por Claude
                                + used_indicators[] (solo recuperaciones exitosas) + omitted_indicators[]
         │
         ▼
DOMProcessor                →  walls con PISOS de distancia (banda de ruido) y peso (BTC)
   (ai_analysis)               structural_bid/ask_walls · soporte/resistencia ESTRUCTURAL
                               ratio · zona low/mid/high · contadores de descarte
         │
         ▼
WallPersistenceAnalyzer     →  muros del HISTORIAL (DepthRecorder 30s/SQLite, 168h)
   (indicators/depth)          persistence_pct · wall_strength · first_seen_hours_ago · is_new
                               fail-soft: None si no hay recorder/historial (timeout 20s)
         │
         ▼
AIAnalysisModule             →  _build_confidence_metadata() por dominio
                               macro_1D / tactical_4H / contextual_1H / passive_depth
                               basado en uptime + gaps
         │
         ▼
AnalysisPromptBuilder v2    →  system_prompt (jerarquía 1D→4H→1H)
                               user_prompt jerárquico con bloques:
                               1D macro · 4H táctico · 1H contextual
                               + VWAP multi · VP semanal/mensual · naked VPOCs
                               + price levels · volume stats · trade stats
         │
         ▼
LLMAnalysisClient           →  vía OpenCode Zen (no Anthropic SDK directo)
   (alias: ClaudeAnalysisClient)  modelo seleccionable (default claude-sonnet-5) + temperatura
                               max_tokens=12000
                               (finish_reason="max_tokens" loguea WARNING si se trunca)
         │
         ▼
AnalysisResponseParser v2   →  secciones (step1..step5, summary)
                               tweets {a, b, c, d}  ← texto plano, sin markdown, dobles espacios normalizados
                               executive {direction, entry, sl, sesgos, ...}
                               evidence_blocks[] (trazabilidad semi-automática)
         │
         ▼
AIAnalysisModule             →  _last_analysis (caché del más reciente)
                               _analysis_history: deque(maxlen=10)  ← últimos 10 análisis en memoria
                                 • get_analysis_history() → lista slim (sin snapshot/dom)
                                 • get_full_history_item(index) → análisis completo
         │
         ├─→  POST /api/analysis/generate      →  AIAnalysisPanel.tsx
         ├─→  GET  /api/analysis/last          →  AIAnalysisPanel.tsx (restaurar último)
         ├─→  GET  /api/analysis/history       →  HistoryPanel (listado slim, máx 10)
         └─→  GET  /api/analysis/history/{i}   →  HistoryPanel (análisis completo por índice)
```

---

## Endpoints

En split, los endpoints de generación e historial pertenecen a Lab; el snapshot de debug permanece en Data.

| Método | Ruta | Descripción |
|--------|------|-------------|
| GET | `/api/analysis/models` | Catálogo de modelos disponibles + default (`{default, models[]}`, cada uno con `supports_temperature`) |
| POST | `/api/analysis/generate` | Genera análisis completo (25-60s). Body opcional: `{"user_context", "model", "temperature", "use_memory"}`. **429** con `Retry-After` si el throttle backend sigue activo (`ai_analysis_throttle_seconds`, 60s) |
| GET | `/api/analysis/last` | Último análisis en caché (sin llamar al LLM) |
| GET | `/api/analysis/status` | `{in_progress, has_previous, generated_at}` |
| GET | `/api/analysis/history` | Listado de los últimos 10 análisis (sin snapshot/dom) |
| GET | `/api/analysis/history/{index}` | Análisis completo por índice (0 = más reciente, incluye snapshot) |
| POST | `/api/analysis/reset` | Resetea el flag `in_progress` si un análisis quedó trabado |
| GET | `/api/analysis/snapshot` | Snapshot de datos + DOM + confidence_metadata (debug). Con `?include_persistence=true` agrega `persistent_walls` y muestra exactamente el material que recibe el modelo. **Off por default**: ese bloque dispara una agregación SQLite sobre toda la ventana y este endpoint, a diferencia de `/generate`, **no tiene throttle** |

---

## Modelos disponibles (selector)

El módulo expone un catálogo de **8 modelos de frontera** vía OpenCode Zen
(`AI_ANALYSIS_MODELS` en `backend/ai_analysis/claude_client.py`). La UI permite elegir modelo y
temperatura; si no se pasa temperatura, se usa la `temp_recommended` del modelo. El default sale de
`settings.ai_analysis_default_model` (fallback `claude-sonnet-5`).

> Catálogo **verificado empíricamente contra OpenCode Zen el 2026-07-17**: solo se listan modelos que
> respondieron 200 a un generate real. Los IDs de la generación previa (`claude-sonnet-4-6`,
> `claude-haiku-4-5`, `gpt-5.4-mini`, `gemini-3-flash`) devuelven **401 "Model is disabled"** y quedan
> FUERA del selector.

| Modelo | Familia | temp_recomendada | Nota |
|--------|---------|------------------|------|
| `claude-sonnet-5` | claude | 0.5 | Default del módulo — balance calidad/costo |
| `claude-opus-4-8` | claude | 0.5 | Máxima calidad de razonamiento. El más caro |
| `gpt-5.6-sol` | gpt | 0.5 | Frontera GPT 5.6, ventana de 400K |
| `gpt-5.6-terra` | gpt | 0.5 | Variante para contraste de lectura |
| `gemini-3.1-pro` | gemini | 0.5 | Ventana de 1M tokens |
| `gemini-3.5-flash` | gemini | 0.6 | Rápido y económico, ventana de 1M |
| `deepseek-v4-pro` | oss | 0.6 | Económico y capaz |
| `glm-5.2` | oss | 0.6 | Alternativa OSS de costo medio |

---

## Calidad del análisis — mejoras activas

El prompt y el post-procesado incorporan varias capas para que la lectura sea de nivel profesional y auditable:

- **Razonamiento previo obligatorio** — antes del PASO 1, el modelo desarrolla un bloque `<razonamiento>` (cuaderno de trabajo privado) donde pesa datos, descarta ruido y refuta hipótesis. Se extrae a `parsed["reasoning"]` para auditoría, no se publica como análisis. `MAX_TOKENS=12000` para que no trunque tweets/resumen.
- **Anclaje cuantitativo** — el system prompt obliga a ponderar cada lectura por percentil/z-score/régimen (un volumen "alto" en percentil 55 es ruido; en percentil 95 es evento). Separa señal de ruido explícitamente.
- **Pruning de ruido `N/D`** — `AnalysisPromptBuilder._prune_dead_lines()` elimina del prompt las líneas de datos 100% no disponibles (conserva booleanos `NO`/`SÍ`, que informan ausencia de señal, y cualquier línea con números).
- **Probabilidades de escenario** — el RESUMEN incluye bandas Alcista/Lateral/Bajista que suman 100. Se parsean a `executive["scenarios"]` y se muestran como barra apilada (`ScenarioBar`).
- **Estructura de mercado objetiva** — `_market_structure()` deriva HH/HL/LH/LL por período (daily/weekly/monthly) comparando máximos/mínimos vs período previo, y se la da explícita al modelo (ALCISTA / BAJISTA / EXPANSIÓN / CONTRACCIÓN) en vez de que la infiera.
- **Scorecard de aciertos** (`scorecard.py`) — al generar con memoria activa, evalúa el call anterior (dirección, entrada, SL, invalidación) contra el recorrido REAL del precio. Usa klines (15m) para el high/low del período; degrada a puntos discretos si la red falla. Veredicto: `ACIERTO`/`FALLO`/`PARCIAL`/`EN_CURSO`/`SIN_DATOS` → `parsed["prev_scorecard"]`. También se inyecta al prompt para que el modelo se autoevalúe con honestidad.

  > **Modo discreto: un `False` no es "no pasó", es "no me consta".** Sin klines, el "rango" del período son solo dos puntos (precio entonces, precio ahora). Eso PRUEBA que un nivel fue tocado —si uno de los dos ya lo cruza, se cruzó— pero **nunca puede probar lo contrario**: entre ambos puntos el precio pudo ir a cualquier lado. Por eso `sl_hit`/`invalidation_hit`/`entry_touched` devuelven `None` (no `False`) cuando el cálculo da negativo en modo discreto, y un escenario que terminó a favor pero con niveles de corte no verificables se veredicta **`PARCIAL`, nunca `ACIERTO`** — el detalle de `ACIERTO` afirma textualmente "sin tocar el stop loss", y esa es una afirmación que el modo discreto no sostiene. Sin niveles de corte parseados no hay nada que verificar y `ACIERTO` sí es legítimo.
- **Verificación de fidelidad narrativa** (`fidelity.py`) — cruza los claims direccionales inequívocos (CVD/Delta por TF) contra el snapshot numérico. Si el modelo dice "CVD 4H alcista" pero el dato es bajista, emite un warning `fidelity_contradiction` visible en la UI. Conservador por diseño: no marca claims ambiguos.
- **Render markdown** — los Pasos 1-4 (que piden negrita/bullets) se renderizan con `MarkdownLite` en el frontend (antes mostraban asteriscos literales).
- **Percentiles de flujo** — delta y CVD **sí** traen percentil (`percentiles.py`). Ojo con la semántica: el de CVD es **posicional** (dónde está el CVD dentro de su ciclo de reset actual; satura en 0/100 en tendencia sostenida) y el de delta es **distribucional** (rank de una barra vs sus barras previas). El prompt incluye la leyenda que lo explica.
- **Horizonte de validez** — el PASO 4 y el RESUMEN piden el horizonte del escenario en días (mínimo 3). Se parsea a `executive["validity_horizon"]`; el valor del resumen gana sobre el del PASO 4 porque el resumen es la tabla canónica que el trader copia. Si el modelo no puede sostener un escenario a 3 días, la dirección correcta es `ESPERAR`.

## Protocolo de análisis (5 pasos + resumen)

### PASO 1 — MACRO (1D)
- Estructura diaria implícita: precio, price levels y flujo (sin panel OHLCV dedicado)
- VWAP diario/semanal/mensual: ¿dónde está el precio relativo a estos niveles?
- Volume Profile 1D/1W/1M: ¿dentro o fuera del área de valor?
- Naked VPOCs: ¿imanes de precio sin visitar?
- Delta acumulado 1D, CVD 1D: sesgo dominante del flujo
- OI 24h/7d: ¿expansión o contracción, con qué dirección?
- Net Positions: ¿smart money long o short?
- Funding rate: ¿señal extrema de sentimiento?
- Price levels: ¿ruptura de máximo/mínimo semanal o mensual?

### PASO 2 — TÁCTICO (4H)
- VP 4H: ¿precio en qué zona respecto al VPOC 4H?
- Delta 4H acumulado 42 barras (≈ semana): tendencia de flujo táctico
- CVD 4H: ¿divergencia vs precio? ¿fuerza? ¿cuántas barras?
- Absorción 4H: ¿señal de continuación o reversión?
- OI squeeze 4H + alineación triple (OI+Delta+Precio)
- Liquidaciones 4H: ¿cascadas activas? ¿dominan longs o shorts?
- Volume/Trade 4H: ¿régimen EXPLOSIVE o normal? ¿WHALE o RETAIL?

### PASO 3 — CONTEXTUAL (1H)
- ¿Qué está haciendo el precio en la última hora que sea relevante para la estructura macro?
- CVD 1H + Delta 1H: ¿confirman o contradicen el flujo 4H?
- Absorción 1H: ¿hay absorción relevante respecto a nivel de VP 4H o semanal?
- Imbalance 1H: ¿stacked en alguna dirección?
- Liquidaciones 1H: ¿hay presión liquidatoria activa?

### PASO 4 — PLAN DE ACCIÓN OPERATIVO

Comienza SIEMPRE con una de estas dos frases en **texto plano** (sin asteriscos):

```
🔍 Trade de alta probabilidad detectado: [señal clave en una línea]
⚠️ Escenario de alta probabilidad: [razón en una línea]
```

Luego desarrolla obligatoriamente estos 4 bullets:

- **Dirección:** `LARGOS` / `CORTOS` / `ESPERAR` en mayúsculas, sin ambigüedad.
- **Justificación convergente:** absorción, delta acumulado, CVD, imbalances stacked, muros DOM, VWAP, OI, net positions, price levels, macro. Solo los indicadores que confluyen.
- **Contexto adicional** (si aplica): sesión de mercado activa, evento macro próximo, ETF flows, funding extremo.
- **Condición de invalidación:** nivel de precio o señal concreta que invalida el escenario.

> *Tono: seguro y experto, sin sobreconfianza. Probabilidades, no certezas. No usar lenguaje de scalping.*

### PASO 5 — TWEETS DE ANÁLISIS

**Formato obligatorio: TEXTO PLANO PURO** — sin `**`, sin `##`, sin `_`. Listo para copiar/pegar directo en Twitter/X o Telegram sin modificar.

Genera exactamente 4 versiones con estos encabezados en texto plano:

**📝 Versión A — Tweet Extendido 1** *(500-700 caracteres)*
Enfoque técnico-analítico. Niveles con probabilidad, no certeza. Emojis con criterio. Hashtags al final: `#BTC #Bitcoin #OrderFlow`

**📝 Versión B — Tweet Extendido 2** *(500-700 caracteres)*
Misma información, ángulo diferente: educativo / narrativo / macro. Hashtags al final.

**📝 Versión C — Tweet Estándar 1** *(240-280 caracteres)*
Síntesis del sesgo + nivel clave + probabilidad. Impactante y directo.

**📝 Versión D — Tweet Estándar 2** *(240-280 caracteres)*
Variante con diferente énfasis o estructura de frase.

> ⚠️ **Regla absoluta:** Lenguaje probabilístico siempre: *"podría", "probabilidad de", "posible soporte en", "escenario probable", "si se sostiene", "en caso de ruptura"*. Voz de trader real, no de bot.

### RESUMEN EJECUTIVO

**Formato obligatorio: TEXTO PLANO PURO** — sin markdown. Solo texto, emojis y separadores `━━━`.

Tabla estructurada: precio · sesgos CP/LP · escenario de alta probabilidad (dirección + justificación) · entrada · SL · rango operativo (mínimo/máximo) · invalidación.

---

## Response JSON (contrato de salida)

```python
{
    "raw": str,                         # Texto completo sin parsear
    "reasoning": str,                   # Cuaderno de trabajo privado del modelo
                                        #   (bloque <razonamiento>), para auditoría
    "sections": {
        "step1": str, "step2": str, "step3": str,
        "step4": str, "step5": str, "summary": str,
    },
    "tweets": {"a": str, "b": str, "c": str, "d": str},
    "executive": {
        "trade_signal": str,
        "direction": str,               # "LARGOS" | "CORTOS" | "ESPERAR"
        "entry": str, "stop_loss": str,
        "range_min": str, "range_max": str,
        "sesgo_corto": str, "sesgo_largo": str,
        "invalidation": str,
        "validity_horizon": str,        # "5-7 días" — horizonte swing declarado.
                                        #   "" si el modelo no lo emitió (nunca ausente)
        "scenarios": dict,              # {"alcista": int, "lateral": int, "bajista": int}
                                        #   probabilidades que suman ~100; {} si no se parseó
    },

    # ── Scorecard del call anterior (verificación de fidelidad temporal) ──
    "prev_scorecard": {                 # None si no hay análisis previo con memoria
        "verdict": str,                 # ACIERTO | FALLO | PARCIAL | EN_CURSO | SIN_DATOS
        "mode": str,                    # "klines" (fiel) | "discrete" (degradado)
        "direction_correct": bool,
        "entry_touched": bool, "sl_hit": bool, "invalidation_hit": bool,
        "detail": str,
        "evaluated_at": str, "evaluated_direction": str,
    },

    # ── Trazabilidad ────────────────────────────────────────────────────
    "evidence_blocks": [
        {
            "claim": str,               # Descripción del indicador + valor
            "indicator": str,           # Nombre del indicador en el snapshot
            "value": Any,               # Valor del snapshot
            "timeframe": str,           # "1h" | "4h" | "1D" | ""
            "verifiable": bool,         # True si tiene panel visible en el frontend
            "frontend_section": str,    # Ej: "CVD", "OI", "Volume Analysis"
        }
    ],

    # ── Inventario ──────────────────────────────────────────────────────
    "used_indicators": [str],            # Solo indicadores recuperados con valor no-None
    "omitted_indicators": [{"indicator": str, "reason": str}],

    # ── Confianza por dominio ───────────────────────────────────────────
    "confidence_metadata": {
        "macro_1D":      {"status": str, "uptime_h": float, "gaps": int},
        "tactical_4H":   {"status": str, "uptime_h": float, "gaps": int},
        "contextual_1H": {"status": str, "uptime_h": float, "gaps": int},
        "passive_depth": {"status": str, "uptime_h": float, "gaps": int},
        "overall": str,                 # "ALTA" | "MEDIA" | "LIMITADA" | "MUY LIMITADA"
    },

    "snapshot": dict,                   # Snapshot completo de indicadores (debug)
    "dom_analysis": dict,               # + structural_bid/ask_walls, noise_band_usd,
                                        #   min_wall_btc, discarded_near_price, discarded_light
    "persistent_walls": dict | None,    # WallPersistenceAnalyzer (168h). None si no hay
                                        #   historial, el recorder no está listo, o timeout
    "generated_at": str,                # ISO 8601 UTC
    "parsed_at": str,
}
```

### Niveles de confianza por uptime

| Uptime | Overall | Implicación |
|--------|---------|-------------|
| ≥ 168h (7d) | ALTA | Todos los TFs con historial completo |
| ≥ 72h (3d) | MEDIA | 1D tiene ~3 barras, 4H ~18 barras. Suficiente para tendencia |
| ≥ 24h (1d) | LIMITADA | 4H completo, 1D preliminar (1-2 barras) |
| < 24h | MUY LIMITADA | Sistema recién iniciado. Solo 1H es confiable |

---

## Cobertura de indicadores

| Módulo | TFs | Indicadores clave |
|--------|-----|-------------------|
| 3.0 — VWAP | sesión, semanal, mensual, semestral, anual | precio, desviación %, posición, tap |
| 3.0 — Volume Profile | 4H, 1D, 1W, 1M | VPOC, VAH, VAL, posición, tap, naked VPOCs |
| 3.0 — Volume Analysis | 1H, 4H, 1D | regime, zscore, percentile, SMA6/24, unusual, increasing |
| 3.0 — Trade Activity | 1H, 4H, 1D | regime, zscore, percentile, vol_divergence (WHALE/RETAIL) |
| 3.0 — OI | global | current, change %, trend, percentile, divergencia, flush |
| 3.0 — Net Positions | global | ratio L/S, tendencia 1H/4H, percentile 7D, divergencia |
| 3.0 — Price Levels | daily, weekly, monthly | high/low actual/previo, tap, breakout, false breakout |
| 3.1 — Delta | 1H, 4H, 1D | actual, accum 24bars, direction; 1H también closed + buy/sell vol |
| 3.1 — CVD | 1H, 4H, 1D | valor, direction, divergencia; 1H/4H también fuerza y barras |
| 3.1 — Absorción | 1H, 4H | detected, type, signal; 1H también strength |
| 3.1 — Imbalance | 1H | stacked_buy, stacked_sell |
| 3.1 — OI Signals | 1D, 4H | alignment, squeeze, squeeze_bars |
| 3.1 — Liquidaciones | 1H, 4H | long/short vol, dominant (1H), cascade (4H) |
| 3.1 — Sweeps | últimos 5 | side, qty, price_range, levels, timestamp |
| 3.1 — Trapped | top 5 longs + 5 shorts | price, volume, distance_pct, age_minutes |
| 3.1 — Whales | top 10 | side, price, qty, timestamp |
| 3.2 — DOM (estable) | snapshot live | dom_pressure, bid_ask_ratio, walls BID/ASK **estructurales**, nearest_support/resistance estructural, zone_analysis |
| 3.2 — **Wall persistence** | historial 168h | persistence_pct, wall_strength, first_seen_hours_ago, is_new, analysis_quality — **fuente primaria de niveles DOM** |

**Excluidos del 3.2:** spoofing, layering, pulling, stacking, flipping, exhaustion, LTHT, absorption_passive, heatmap.
Criterio de exclusión: requieren historial del libro o son experimentales. Una señal inestable en un análisis textual produce afirmaciones que Ramiro no puede refutar mirando el frontend.

> **`wall_persistence` ya NO está excluido.** La razón original —"necesita historial de duración/aparición para ser confiable"— era correcta cuando no había historial acumulado. Hoy el DepthRecorder 30s/SQLite lleva semanas grabando (`data/depth_history.db`), y es justamente la fuente que el horizonte swing necesita. Se consume desde `module.py::_fetch_persistent_walls`, **fuera del IndicatorRegistry**, porque el analyzer es async y lee de SQLite — no publica claves al registry.

### Por qué el analyzer usa un ranking y no un umbral

Al medir contra la DB real (40.371 snapshots / 14 días) aparecieron **dos defectos encadenados** que dejaban la sección primaria vacía justo en la ventana larga: a 24h devolvía 2 muros, a **168h devolvía cero**.

**1 — Los ceros del otro lado.** `depth_levels` guarda una fila por (snapshot, bucket) con **ambos** lados. Un bucket arriba del precio tiene `bid_qty = 0`. Promediar el lado bid sobre todas las filas del nivel metía esos ceros en su propio promedio:

| nivel | aparece en | tenía bid | promedio viejo | promedio real siendo bid |
|-------|-----------:|----------:|---------------:|-------------------------:|
| 64.500 | 18.162 | 2.452 | 32 BTC | **239 BTC** (7,4x) |
| 65.000 | 15.901 | 89 | 1,5 BTC | **270 BTC** (178x) |

Con ventanas largas eso hunde a todo nivel que haya cruzado el precio durante el período — y en una semana tendencial los cruza a todos. Ahora los promedios, los conteos y el `first_seen` son **por lado** (`AVG(CASE WHEN qty>0 ...)`).

**2 — El umbral `3x el promedio` es inalcanzable sobre datos promediados en el tiempo.** Ese test es correcto para un *snapshot instantáneo* —ahí sí hay picos de 3x, y por eso el DOM live del módulo AI lo sigue usando— pero promediar 24h o 168h suaviza los picos: un muro de 400 BTC que aguanta veinte minutos se promedia a nada en un día. Medido en la banda ±3%: **max/promedio = 1,86x a 24h y 1,82x a 168h**, p90 = 1,6x. Calificaban **cero** niveles, ni bajando el umbral a 1,8x.

**Se reemplazó por un ranking:** los `wall_persistence_top_n` (6) niveles de mayor **peso sostenido** por lado — tamaño medio *cuando el lado estuvo presente* × fracción del tiempo que lo sostuvo — con un piso absoluto en BTC (`wall_persistence_min_wall_btc`, 25) contra libros flacos y el piso de permanencia (`wall_persistence_min_appearances_pct`, **0,15**; bajó de 0,30 porque el conteo por lado es estrictamente más estricto y a 0,30 un nivel que alterna de lado quedaba descartado de ambos).

> ⚠️ **Consecuencia que hay que leer bien: la lista ya NO es un test de significancia.** Antes, que un nivel apareciera implicaba "es ≥3x el nivel típico". Ahora implica "está entre los más pesados y sostenidos", que en un libro parejo puede no ser nada especial. Lo que dice cuán destacado es un nivel es la columna **Fuerza** (`wall_strength` = ratio contra el nivel típico × fracción sostenida): cerca de 1 es un nivel del montón. El prompt se lo advierte explícitamente al modelo y el panel del frontend cambió su copia ("niveles sostenidos", no "muros significativos").

> **`is_new` puede ser `None`** = antigüedad desconocida (recorder de esquema anterior, sin `first_seen` por lado). No se cae al `first_seen` global: ese es la primera vez que apareció el bucket *de cualquier lado*, y usarlo apagaría la alerta de spoofing justo en el caso que la necesita — un nivel que fue ask hace días y recién ahora se volvió muro bid.

Costo medido de la query: **1,9 s** a 168h sobre ~1,4M filas (timeout del call site: 20 s).

---

## Trazabilidad — Evidence blocks

Todo claim del LLM puede verificarse en el dashboard via `evidence_blocks`.

### Mapping indicador → panel frontend

| Indicador | Panel | Verifiable |
|-----------|-------|-----------|
| `cvd_{1h,4h,1D}`, `cvd_divergence_*` | CVD | ✅ |
| `delta_accum_24bars_*`, `delta_direction_*` | Delta | ✅ |
| `volume_{tf}_regime`, `volume_{tf}_zscore` | Volume Analysis | ✅ |
| `trades_{tf}_vol_divergence`, `trades_{tf}_regime` | Trade Activity | ✅ |
| `oi_current`, `oi_change_*`, `oi_divergence` | OI | ✅ |
| `net_ls_ratio`, `net_divergence` | Net Positions | ✅ |
| `absorption_detected_*` (cluster), `absorption_type_*` (última barra) | Absorción | ✅ |
| `imbalance_stacked_*`, `imbalance_ratio_*` | Imbalance | ✅ |
| `liq_{long,short}_vol_*`, `liq_readiness_*`, `liq_cascade_active` (global, ventana 60s) | Liquidaciones | ✅ |
| `trapped_{longs,shorts}_zones_{4h,1h}` | Trapped Traders | ✅ |
| `sweeps_recent` | Sweeps | ✅ |
| `vpoc_{tf}`, `vah_{tf}`, `val_{tf}` | Volume Profile | ✅ |
| `footprint_vpoc_*`, `footprint_vah_*` | Volume Profile | ✅ |
| `vwap_session`, `price_vs_vwap_session_pct` | VWAP Multi | ✅ |
| `price_{period}_breakout`, `price_{period}_tap` | Price Levels | ✅ |
| `bid_walls`, `ask_walls`, `nearest_support/resistance` | DOM | ✅ |
| `persistent_bid_walls`, `persistent_ask_walls` | Muros persistentes (`PersistentWallsTable`) | ✅ — es la fuente DOM **más** auditable: el panel del frontend consulta el mismo `GET /api/depth/persistent-walls` |
| `ob_depth_ratio_*pct` | OB Depth | ❌ no recolectado por el prompt AI v2 |
| `vwap_weekly`, `vwap_monthly`, `vwap_semiannual`, `vwap_annual` | VWAP Multi | ✅ |
| `vpoc_1W`, `vpoc_1M`, `naked_vpocs_*` | Volume Profile | ❌ solo via snapshot |
| `net_trend_1h` | Net Positions | ❌ solo via snapshot |

Los indicadores marcados ❌ están disponibles via `GET /api/analysis/snapshot`.

### Flujo de verificación

```
Claude afirma algo sobre CVD 4H
        │
        ▼
evidence_blocks contiene chip [CVD | 4H | BEARISH | verifiable=true]
        │
   click en chip
        │
        ▼
navigate('/#panel-cvd') → TradingPage detecta el hash
        │
col3.scrollTo(panel-cvd) + highlight azul 1.8s
        │
        ▼
Ramiro verifica directamente en el panel CVD
```

**v2.1 (activo):** Los claims se extraen del texto de Claude (PASOS 1–4 + RESUMEN) y se cruzan con el snapshot. Solo aparecen chips para indicadores mencionados explícitamente. Si no hay matches, fallback v2.0 (snapshot) con `parse_warning` tipo `evidence_fallback`.

---

## Decisiones técnicas

- `AI_ANALYSIS_ZEN_API_KEY` en `.env` (dedicada al módulo AI, **separada** de la del LLM Generator) — si falta, `LLMAnalysisClient.__init__` **lanza `ValueError`** (no falla silenciosamente); el cliente enruta vía OpenCode Zen (`OpenCodeZenProvider`), no por el SDK de Anthropic directo
- La clase es `LLMAnalysisClient`; se mantiene el alias `ClaudeAnalysisClient` para no romper imports existentes
- Sin streaming — respuesta completa simplifica el parser
- `MAX_TOKENS = 12000` — el bloque `<razonamiento>` previo consume output tokens antes de los PASOS 1-5 + RESUMEN; con 8000 el razonamiento truncaba tweets y resumen
- Si `finish_reason == "max_tokens"` → log WARNING para detectar truncamiento temprano
- `_analysis_in_progress: bool` → HTTP 409 si se llama mientras ya está procesando
- `system_uptime_hours` calibra la confianza de Claude: `< 2h` → advertencia explícita en prompt
- `data_gaps[]` lista indicadores con valor `None` — usa `g.get("data_gaps") or []` para manejar `None` explícito
- DOM umbral de muros: `3.0x` el promedio de qty (configurable en `DOMProcessor.__init__`)
- Costo estimado: ~$0.08 USD por análisis (~5.000 tokens input + ~6.000 output)
- Throttle frontend: botón deshabilitado 60s **solo si el análisis se generó exitosamente** (no en errores 409/500)
- Al montar `AIAnalysisPanel`: carga `GET /api/analysis/last` e `GET /api/analysis/history` para restaurar estado
- `latestGeneratedAt` ≠ `lastGeneratedAt`: el badge "viendo historial" compara contra `latestGeneratedAt` (solo se actualiza al generar, no al cargar del historial)
- Raw de Claude volcado a `logs/ai_last_raw.txt` **solo si** `AI_ANALYSIS_DUMP_RAW=true` en `.env` (default: off) — útil para diagnosticar truncamiento o errores de parser
- Los paneles de `TradingPage` tienen `id="panel-xxx"`; los chips navegan a `/#panel-xxx` y el scroll se hace en el div `col3Ref` (no en el window, que tiene `overflow: hidden`)

### Historial — memoria + SQLite

`AIAnalysisModule` mantiene `_analysis_history: deque(maxlen=10)` en memoria, **y además persiste cada análisis en SQLite** (`ai_analysis_history`). Al arrancar, `initialize()` recarga los últimos 10 desde la DB → el historial **sobrevive reinicios del backend**. La persistencia es token-safe: solo se guarda tras pasar los stale-checks, con rollback selectivo (`delete_ai_analysis_by_id`) si el resultado queda stale.

`save_ai_analysis` excluye del JSON los bloques pesados: `snapshot`, `dom_analysis`, `persistent_walls`, `used_indicators`, `omitted_indicators` (mantener sincronizado con `get_analysis_history()`, que aplica el mismo criterio en memoria).

**`scorecard_anchor` — el scorecard sobrevive al reinicio.** Como `snapshot` no se persiste, un análisis recargado desde SQLite perdía `price_last` y el veredicto salía siempre `SIN_DATOS`. Con la ventana de 168h eso es sistemático: un call de una semana atraviesa reinicios. Se persiste un anclaje mínimo — `{price_last, collected_at}` — en vez de la foto entera. `_evaluate_prev_scorecard` lee primero `snapshot.price_last` (comportamiento en memoria sin cambios) y cae al anclaje solo cuando no está. Las filas anteriores a este cambio no lo tienen y degradan a `SIN_DATOS` sin romper. **No agregar `scorecard_anchor` a la lista de exclusión de `save_ai_analysis`** — es justamente lo que hace que el veredicto sobreviva.

`collected_at` no es decorativo: `generated_at` se estampa DESPUÉS de la llamada al LLM (25-60s), pero el precio se leyó antes de construir el prompt. La ventana de klines arranca en la observación, no en la generación — si no, el primer tramo del recorrido queda fuera del high/low y un toque temprano de SL se vuelve invisible.

| Método | Descripción |
|--------|-------------|
| `get_analysis_history()` | Lista slim sin `snapshot`/`dom_analysis` para el listado del panel |
| `get_full_history_item(index)` | Análisis completo por índice (0 = más reciente) |

El `HistoryPanel` en el frontend muestra timestamp UTC, dirección (▲/▼/◆), nivel de confianza y señal de cada análisis. Al hacer click carga el análisis completo y regresa a la vista principal con un badge naranja si no es el más reciente.

### Por qué 1D + 4H + 1H (y no todos los TFs)

| Alternativa | Resultado |
|-------------|-----------|
| Todos los TFs (5m–1D) | Contamina el análisis con señales de scalping; confunde el horizonte |
| Solo 1D y 4H | Pierde contexto del estado actual del precio |
| **1D + 4H + 1H** | Máxima cobertura de mediano plazo sin entrar en operativa de corto |

### Por qué el 3.2 avanzado está excluido

Los indicadores de spoofing, layering, pulling, stacking, flipping, exhaustion y LTHT requieren historial de cambios del libro para ser confiables. Una señal inestable en un análisis textual produce afirmaciones incorrectas que Ramiro no puede refutar mirando el frontend — exactamente lo opuesto al principio de trazabilidad.

**Wall persistence es la excepción, y por el mismo criterio.** Exigía historial del libro — y ahora lo hay: `WallPersistenceAnalyzer` no infiere nada, mide directamente cuántos de los N snapshots grabados contenían el nivel. Es lo contrario de una señal inestable: es la única fuente DOM del módulo que un humano puede auditar contra el panel de muros persistentes del frontend. Por eso entró (ver arriba), mientras el resto del 3.2 avanzado sigue afuera.

---

## Navegación frontend

- Tab **AI** (color `#f59e0b` amber) en `Header.tsx`
- Ruta `/analysis` → `AnalysisPage.tsx` → `AIAnalysisPanel.tsx`
- Sección **Evidencia Trazable**: chips clicables agrupados por sección con badge de verificabilidad y navegación directa al panel del dashboard
