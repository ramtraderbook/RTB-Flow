# Experimento 2: milestone frente a classic + V3 (resultado)

- **Fecha:** 2026-11-24.
- **Script:** `scripts/generator_ab.py --experiment exp2 --max-total-usd 6`. Reintento de un run: `--only S05:milestone` en un journal aparte (`exp2_s05_retry`).
- **Corpus:** `briefs_v1.json`, 12 briefs con la ventana 2026-07-25 → 2026-08-05.
- **Condiciones:** DeepSeek V4.1 Flash, prompt v1, 8 iteraciones, `target_passed` 3 en los dos carriles, memoria apagada, `provider_fallback: none`, una repetición.
- **Volumen:** 24 runs más 1 reintento.
- **Costo real:** US$ 2,71 (el reintento de S05 costó US$ 0,07).
- **Fallos de proveedor:** ninguno.
- **Datos crudos:** `docs/generator_evals/results/exp2/` y `results/exp2_s05_retry/` (locales, en `.gitignore`).

## Veredicto preregistrado: **inconcluso**

El paquete V3 pasa si tiene más candidatas y más diversidad que milestone, con un costo de hasta 1,5 veces el de milestone. Dos briefs quedaron con métricas requeridas desconocidas (los runs de milestone de S04 y S05 afectados por los defectos de abajo), así que el veredicto formal es inconcluso. Con los totales disponibles, **V3 no cumple ninguno de los tres criterios**:

| Criterio | Classic + V3 | Milestone | ¿Cumple V3? |
|---|---|---|---|
| Candidatas del Cribado | 42 | **55** | ❌ |
| Diversidad (tesis distintas) | 73 | **91** | ❌ |
| Costo | US$ 1,85 | US$ 0,86 (V3 = 2,15×) | ❌ (límite 1,5×) |

Signo brief por brief en candidatas: V3 mejor en 2, empate en 1, peor en 7 e inconclusos en 2.

## Validación con Replay Nautilus en milestone

| Brief | Estado final | Estrategia | Replay fresco (7 días) |
|---|---|---|---|
| 10 briefs | `COMPLETED_NO_VALIDATED_CANDIDATE` (lista corta vacía) | — | — |
| S04 | `COMPLETED_NO_VALIDATED_CANDIDATE` (lista corta vacía) | — | — |
| S06 | **`VALIDATED`** | `short_daily_low_tap_cvd_no_bull_div` | 2026-07-28 → 08-03: 10 trades, WR 50 %, PF 1,13 (1,05 con *haircut*), PnL +US$ 0,87 sobre US$ 1.000 (+0,09 %), DD 0,35 % |
| S05 (reintento) | **`VALIDATED`** | `short_15m_buying_climax_fade` | 2026-07-30 → 08-05: 24 trades, WR 58 %, PF 0,99 (0,88 con *haircut*), PnL −US$ 0,13 (−0,01 %), DD 0,46 % |

**`VALIDATED` no significa rentable.** En el carril milestone significa que la candidata pasó la validación acotada con Replay Nautilus fresco (`nautilus_trade_fill`) y el chequeo de fidelidad. El reintento de S05 quedó `VALIDATED` con PnL negativo. Además:

- Las ventanas de validación caen **dentro del mismo período en que se generaron las estrategias** (2026-07-25 → 08-05): no son pruebas fuera de muestra.
- Son 10 y 24 trades: muestras demasiado chicas para hablar de edge.
- Para cualquier promoción hace falta Replay sobre meses, robustez (Paso 6) y paper.

## Defectos encontrados durante el experimento

1. **Milestone sin registro de señales (corregido).** El recibo de señales del worker (`backend_nautilus/signals/signal_observations.py`) no trae `ledger_sha256` y la evidencia del Cribado lo exigía, así que **ninguna candidata del carril milestone podía llegar al Replay**. La recuperación reintentaba cada segundo para siempre. Corregido en `aff3ef5b` y `b6786619`: el recibo se acepta como registro ligado al YAML canónico de la candidata; un rechazo determinístico del preflight rechaza esa candidata y pasa a la siguiente; los fallos pasajeros (por ejemplo, un archivo de precios que cambia) se reintentan. Día del Juicio: **ESCALATED** (ver `odd/tasks/generator-providers-fallback-exp3.md`, L16).
2. **Bloqueo de la base en la recuperación de milestones (abierto).** El run de S04 terminó a las 09:13 UTC, pero la recuperación falló con `database is locked` cada segundo durante 5 horas, hasta reiniciar el Lab. La causa no está identificada.

## Decisión

Ningún default cambia por este experimento. Con estos datos, el paquete V3 **no se justifica** frente a milestone: genera menos y cuesta más del doble.
