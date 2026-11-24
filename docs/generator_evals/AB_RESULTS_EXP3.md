# Experimento 3: comparación de modelos (resultado)

- **Fecha:** 2026-11-23.
- **Script:** `scripts/generator_ab.py --experiment exp3 --max-total-usd 40`.
- **Corpus:** `briefs_v1.json`, 12 briefs con la ventana 2026-07-25 → 2026-08-05.
- **Condiciones:** carril classic, prompt v1, 8 iteraciones, `target_passed` 8, memoria apagada, `provider_fallback: none`, 1 repetición por modelo.
- **Volumen:** 60 runs (12 por modelo).
- **Costo real:** US$ 22,81.
- **Fallos de proveedor:** ninguno.
- **Datos crudos:** `docs/generator_evals/results/exp3/` (journal y resumen del harness). La carpeta está en `.gitignore`: queda en el checkout local, no en el repositorio.

Comparación **descriptiva**: no hay veredicto preregistrado ni cambia ningún default.

## Resultados (totales de los 12 briefs)

| Modelo | Candidatas Cribado | Diversidad | YAML válidos (de 96 iteraciones) | Rechazos (parse / semántico / frecuencia) | Costo | Costo por candidata | Primer puesto en briefs |
|---|---|---|---|---|---|---|---|
| Claude Opus 5.5 | **63** | **96** | 87 | 0 / 0 / 9 | US$ 11,99 | US$ 0,19 | **6** |
| Claude Sonnet 5.5 | 51 | 93 | **89** | 0 / 0 / 7 | US$ 6,22 | US$ 0,12 | 3 |
| DeepSeek V4.1 Flash (Zen) | 51 | 88 | 82 | 4 / 2 / 8 | US$ 0,84 | **US$ 0,017** | 2 |
| gpt-6.1-sol (OpenAI) | 44 | 84 | 85 | 3 / 1 / 7 | US$ 3,32 | US$ 0,075 | 1 |
| Claude Haiku 5.5 | 20 | 80 | 64 | 0 / 17 / 15 | US$ 0,44 | US$ 0,022 | 0 |

El costo por candidata es el costo total dividido por las candidatas totales. Ningún modelo tuvo rechazos por rangos de salida. «Primer puesto» cuenta en cuántos briefs el modelo generó más candidatas que el resto; en los briefs con empate se cuenta el primero del ranking.

## Lectura

- **Opus 5.5** genera la mayor cantidad y diversidad de candidatas, y gana en la mitad de los briefs. Es el más caro: unas 11 veces el costo por candidata de DeepSeek.
- **DeepSeek V4.1 Flash** empata con Sonnet en candidatas (51) a una séptima parte del costo de Sonnet. Es por lejos el más eficiente.
- **Sonnet 5.5** tiene la mayor cantidad de YAML válidos y ningún error de formato ni semántico.
- **gpt-6.1-sol** queda por debajo de DeepSeek en candidatas y cuesta unas 4 veces más por candidata.
- **Haiku 5.5** es el más flojo: 17 rechazos semánticos (usa indicadores o condiciones inválidas) y menos de la mitad de candidatas que el resto.

## Límites

- **«Candidata» solo significa que la estrategia generó señales en el Cribado.** No dice nada de rentabilidad: el PnL/WR del Cribado es aproximado y nunca sirve para aprobar ni rankear estrategias. Eso requiere Replay Nautilus fresco.
- Una sola repetición por modelo: las diferencias chicas (por ejemplo DeepSeek vs Sonnet) pueden ser ruido.
- La temperatura no es comparable: DeepSeek corre a 0,7 fija; gpt-6.1-sol y los Claude 5.5 no aceptan temperatura y usan la del proveedor.
- Claude 5.5 devuelve razonamiento (*thinking*) que consume tokens de salida. No hubo respuestas cortadas en este experimento, pero el riesgo existe con `max_tokens` 8192.

## Decisión

Ningún default cambia por este experimento. La elección del modelo por defecto del Generador queda en manos del owner, junto con los resultados de Exp3b (modelos adicionales) y Exp2.
