# Resumen de los experimentos A/B del Generator (2026-11-23/24)

Objetivo: que el Generator produzca más estrategias que valga la pena validar, gastando menos. Se probaron por separado el prompt (Exp1), el carril de trabajo (Exp2) y el modelo (Exp3 y Exp3b), con los mismos 12 briefs y la ventana 2026-07-25 → 2026-08-05.

| Experimento | Runs | Costo real | Resultado | Informe |
|---|---|---|---|---|
| Exp1: prompt v1 vs v2 | 48 | US$ 3,26 | `fail` formal por un criterio no medible; v2 iguala a v1 y copia la mitad de veces el ejemplo de exits | [AB_RESULTS_EXP1.md](AB_RESULTS_EXP1.md) |
| Exp2: milestone vs classic+V3 | 24 + 1 | US$ 2,71 | inconcluso formal; V3 pierde los 3 criterios (menos candidatas, menos diversidad, 2,15× el costo) | [AB_RESULTS_EXP2.md](AB_RESULTS_EXP2.md) |
| Exp3: 5 modelos | 60 | US$ 22,81 | descriptivo | [AB_RESULTS_EXP3.md](AB_RESULTS_EXP3.md) |
| Exp3b: 4 modelos más | 48 | US$ 13,50 | descriptivo | [AB_RESULTS_EXP3B.md](AB_RESULTS_EXP3B.md) |
| **Total** | **181** | **~US$ 42,3** | | |

## Recomendación (decisión del owner; ningún default cambió)

- **Carril:** milestone. Rinde más y cuesta menos que classic+V3, y desde `b6786619` sus candidatas pueden llegar al Replay.
- **Prompt:** v2. Iguala a v1 y reduce la copia del ejemplo de exits; vigilar los rechazos semánticos (5 contra 1).
- **Modelo:** DeepSeek V4.1 Flash (Zen) para explorar barato (US$ 0,017 por candidata). Si la cantidad importa más que el costo: Claude Opus 5.5 (63 candidatas) o GLM 5.3 (55, necesita 32k tokens de salida). Evitar Claude Haiku 5.5.

## Límites comunes

- «Candidata» solo significa que generó señales en el Cribado: el PnL/WR del Cribado nunca aprueba ni rankea.
- Una sola repetición en Exp2/3/3b: las diferencias chicas pueden ser ruido.
- Los dos `VALIDATED` del milestone pasaron el Replay fiel, pero con PnL ≈ 0 (uno negativo), pocas operaciones y ventanas dentro del período de generación. **Ninguna estrategia de estos experimentos tiene edge demostrado.**
