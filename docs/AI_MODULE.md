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

## Jerarquía temporal del análisis

La jerarquía está **invertida respecto al Motor de Señales** porque el propósito es diferente: macro primero, operativo al final.

| Nivel | TF | Rol | Pregunta que responde |
|-------|----|-----|-----------------------|
| **1 — Macro** | 1D | Estructura y sesgo dominante | ¿Cuál es la tendencia/régimen del mercado? |
| **2 — Táctico** | 4H | Confirmación estructural | ¿El flujo de 4H confirma o contradice el macro? |
| **3 — Contextual** | 1H | Señal de estado actual | ¿Qué está pasando ahora que sea relevante para mediano plazo? |

**Fuera de scope:** 5m y 15m no participan en el análisis. Son timeframes operativos del Motor de Señales.

---

## Pipeline

```
IndicatorRegistry + DOM store
         │
         ▼
MarketDataCollector v2      →  snapshot alineado con el prompt
                                cobertura: 3.0/3.1 solo en los TFs y campos usados por Claude
                                + used_indicators[] (solo recuperaciones exitosas) + omitted_indicators[]
         │
         ▼
DOMProcessor                →  bid/ask walls · ratio · zona low/mid/high · soporte/resistencia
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
   (alias: ClaudeAnalysisClient)  modelo seleccionable (default claude-sonnet-4-6) + temperatura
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

| Método | Ruta | Descripción |
|--------|------|-------------|
| GET | `/api/analysis/models` | Catálogo de modelos disponibles + default (`{default, models[]}`) |
| POST | `/api/analysis/generate` | Genera análisis completo (25-60s). Body opcional: `{"user_context", "model_id", "temperature"}` |
| GET | `/api/analysis/last` | Último análisis en caché (sin llamar al LLM) |
| GET | `/api/analysis/status` | `{in_progress, has_previous, generated_at}` |
| GET | `/api/analysis/history` | Listado de los últimos 10 análisis (sin snapshot/dom) |
| GET | `/api/analysis/history/{index}` | Análisis completo por índice (0 = más reciente, incluye snapshot) |
| POST | `/api/analysis/reset` | Resetea el flag `in_progress` si un análisis quedó trabado |
| GET | `/api/analysis/snapshot` | Snapshot de datos + DOM + confidence_metadata (debug) |

---

## Modelos disponibles (selector)

El módulo expone un catálogo de **5 modelos de frontera** vía OpenCode Zen
(`AI_ANALYSIS_MODELS` en `backend/ai_analysis/claude_client.py`). La UI permite elegir modelo y
temperatura; si no se pasa temperatura, se usa la `temp_recommended` del modelo. El default sale de
`settings.ai_analysis_default_model` (fallback `claude-sonnet-4-6`).

| Modelo | Familia | temp_recomendada | Nota |
|--------|---------|------------------|------|
| `claude-sonnet-4-6` | claude | 0.5 | Default del módulo — balance calidad/costo |
| `claude-haiku-4-5` | claude | 0.5 | Rápido y económico |
| `gemini-3.1-pro` | gemini | 0.5 | Ventana de 1M tokens |
| `gemini-3-flash` | gemini | 0.6 | Muy económico, calidad media |
| `gpt-5.4-mini` | gpt | 0.6 | Económico y rápido |

---

## Calidad del análisis — mejoras activas

El prompt y el post-procesado incorporan varias capas para que la lectura sea de nivel profesional y auditable:

- **Razonamiento previo obligatorio** — antes del PASO 1, el modelo desarrolla un bloque `<razonamiento>` (cuaderno de trabajo privado) donde pesa datos, descarta ruido y refuta hipótesis. Se extrae a `parsed["reasoning"]` para auditoría, no se publica como análisis. `MAX_TOKENS=12000` para que no trunque tweets/resumen.
- **Anclaje cuantitativo** — el system prompt obliga a ponderar cada lectura por percentil/z-score/régimen (un volumen "alto" en percentil 55 es ruido; en percentil 95 es evento). Separa señal de ruido explícitamente.
- **Pruning de ruido `N/D`** — `AnalysisPromptBuilder._prune_dead_lines()` elimina del prompt las líneas de datos 100% no disponibles (conserva booleanos `NO`/`SÍ`, que informan ausencia de señal, y cualquier línea con números).
- **Probabilidades de escenario** — el RESUMEN incluye bandas Alcista/Lateral/Bajista que suman 100. Se parsean a `executive["scenarios"]` y se muestran como barra apilada (`ScenarioBar`).
- **Estructura de mercado objetiva** — `_market_structure()` deriva HH/HL/LH/LL por período (daily/weekly/monthly) comparando máximos/mínimos vs período previo, y se la da explícita al modelo (ALCISTA / BAJISTA / EXPANSIÓN / CONTRACCIÓN) en vez de que la infiera.
- **Scorecard de aciertos** (`scorecard.py`) — al generar con memoria activa, evalúa el call anterior (dirección, entrada, SL, invalidación) contra el recorrido REAL del precio. Usa klines (15m) para el high/low del período; degrada a puntos discretos si la red falla. Veredicto: `ACIERTO`/`FALLO`/`PARCIAL`/`EN_CURSO`/`SIN_DATOS` → `parsed["prev_scorecard"]`. También se inyecta al prompt para que el modelo se autoevalúe con honestidad.
- **Verificación de fidelidad narrativa** (`fidelity.py`) — cruza los claims direccionales inequívocos (CVD/Delta por TF) contra el snapshot numérico. Si el modelo dice "CVD 4H alcista" pero el dato es bajista, emite un warning `fidelity_contradiction` visible en la UI. Conservador por diseño: no marca claims ambiguos.
- **Render markdown** — los Pasos 1-4 (que piden negrita/bullets) se renderizan con `MarkdownLite` en el frontend (antes mostraban asteriscos literales).

> **Deuda conocida:** el anclaje cuantitativo de delta/CVD es parcial — esos indicadores aún no traen percentil propio en el snapshot. Calcularlos es trabajo de indicadores (Módulo 3.1), no del prompt.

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
    "dom_analysis": dict,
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
| 3.2 — DOM (estable) | snapshot live | dom_pressure, bid_ask_ratio, walls BID/ASK, nearest_support/resistance, zone_analysis |

**Excluidos del 3.2:** spoofing, layering, pulling, stacking, flipping, exhaustion, LTHT, wall_persistence, absorption_passive, heatmap.
Criterio de exclusión: requieren historial del libro o son experimentales. Una señal inestable en un análisis textual produce afirmaciones que Ramiro no puede refutar mirando el frontend.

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

`AIAnalysisModule` mantiene `_analysis_history: deque(maxlen=10)` en memoria, **y además persiste cada análisis en SQLite** (`ai_analysis_history`). Al arrancar, `initialize()` recarga los últimos 10 desde la DB → el historial **sobrevive reinicios del backend**. La persistencia es token-safe: solo se guarda tras pasar los stale-checks, con rollback selectivo (`delete_ai_analysis_by_id`) si el resultado queda stale. El `snapshot` completo (incluido `price_last`) se guarda en el JSON — esto habilita el scorecard de aciertos. Cada entrada ocupa ~50-100KB.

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

Los indicadores de spoofing, layering, pulling, stacking, flipping, exhaustion, LTHT y wall persistence requieren historial de cambios del libro para ser confiables. Una señal inestable en un análisis textual produce afirmaciones incorrectas que Ramiro no puede refutar mirando el frontend — exactamente lo opuesto al principio de trazabilidad.

---

## Navegación frontend

- Tab **AI** (color `#f59e0b` amber) en `Header.tsx`
- Ruta `/analysis` → `AnalysisPage.tsx` → `AIAnalysisPanel.tsx`
- Sección **Evidencia Trazable**: chips clicables agrupados por sección con badge de verificabilidad y navegación directa al panel del dashboard
