# Módulo AI — Analysis Engine

> Este archivo contiene detalles de implementación. Para la visión general, ver `CLAUDE.md` en la raíz.

---

## Arquitectura del módulo

```
IndicatorRegistry + DOM store
         │
         ▼
  MarketDataCollector        →  snapshot completo (~150 campos) + data_gaps + uptime
         │
         ▼
    DOMProcessor             →  bid/ask walls, ratio, zona low/mid/high, soporte/resistencia
         │
         ▼
  AnalysisPromptBuilder      →  system_prompt (protocolo 5 pasos) + user_prompt dinámico
         │
         ▼
  ClaudeAnalysisClient       →  Anthropic API (claude-sonnet-4-6, max_tokens=4096)
         │
         ▼
  AnalysisResponseParser     →  secciones, tweets {a,b,c,d}, resumen ejecutivo
         │
         ▼
  AIAnalysisModule._last_analysis  →  caché en memoria
         │
         ▼
  POST /api/analysis/generate  →  frontend AIAnalysisPanel
```

---

## Endpoints

| Método | Ruta | Descripción |
|--------|------|-------------|
| POST | `/api/analysis/generate` | Genera análisis completo (20-40s). Body: `{"user_context": ""}` |
| GET | `/api/analysis/last` | Último análisis en caché (sin llamar a Claude) |
| GET | `/api/analysis/status` | `{in_progress, has_previous, generated_at}` |
| GET | `/api/analysis/snapshot` | Solo el snapshot de datos + DOM (debug) |

---

## Protocolo de análisis (5 pasos)

1. **Paso 1** — Interpretación por timeframe: 1H (operativo), 4H (táctico), 1D (macro)
2. **Paso 2** — Señales clave: absorción, divergencias CVD, imbalance stacked, DOM walls, OI alignment, trapped traders, sweeps, funding
3. **Paso 3** — Análisis convergente: narrativa unificada de los 3 TF
4. **Paso 4** — Plan de acción: dirección (LARGOS/CORTOS/ESPERAR), entrada, invalidación
5. **Paso 5** — Tweets: 4 versiones (2 extendidos ~600 chars, 2 estándar ~260 chars)
6. **Resumen ejecutivo** — Tabla estructurada: sesgo CP/LP, entrada, SL, rango, invalidación

---

## Decisiones técnicas

- `ANTHROPIC_API_KEY` en `.env` — `AIAnalysisModule.__init__` falla silenciosamente si no está (backend sigue funcionando)
- No usar streaming — respuesta completa simplifica el parser
- `_analysis_in_progress: bool` → HTTP 409 si se llama mientras ya está procesando
- `system_uptime_hours` se pasa a Claude para que calibre confianza de datos:
  - `< 2h` → advertencia explícita en prompt (datos muy preliminares)
  - `< 24h` → confianza MUY LIMITADA
  - `< 72h` → confianza LIMITADA
  - `> 168h` → confianza ALTA
- `data_gaps[]` lista los indicadores con valor `None` — Claude ajusta su análisis
- DOM umbral de muros: `3.0x` el promedio de qty (configurable en `DOMProcessor.__init__`)
- Costo estimado por análisis: ~$0.04 USD (~3.000 tokens input + ~4.000 output)
- Recomendación: máximo 4-6 análisis por sesión de trading
- Throttle en frontend: botón deshabilitado 60s después de generar
- Al montar `AIAnalysisPanel`: llama a `GET /api/analysis/last` para restaurar último análisis

---

## Navegación frontend

- Tab **AI** (color `#f59e0b` amber) en `Header.jsx` junto a TRADING y BACKTEST
- Ruta `/analysis` → `AnalysisPage.jsx` → `AIAnalysisPanel.jsx`

---

## Recordatorio crítico

El AI Analysis Engine es **SOLO LECTURA** para Ramiro. NO alimenta al Motor de Señales, NO influye en las decisiones de los bots, NO participa en la cadena de ejecución. Es un módulo completamente independiente de la operativa automatizada.
