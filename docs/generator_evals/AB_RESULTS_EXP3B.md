# Experimento 3b: modelos adicionales (resultado)

- **Fecha:** 2026-11-23/24.
- **Script:** `scripts/generator_ab.py --experiment exp3b` (tope US$ 17, ampliado a US$ 17,19 para el último run: lo que quedaba del presupuesto de US$ 40 aprobado para exp3 + exp3b).
- **Corpus y reglas:** las mismas de exp3 (12 briefs, ventana 2026-07-25 → 2026-08-05, carril classic, prompt v1, 8 iteraciones, `target_passed` 8, memoria apagada, `provider_fallback: none`).
- **Diferencia de condición:** los dos GLM corren con `max_tokens` 32768 porque con 8192 gastaban toda la salida razonando y nunca escribían el YAML (smoke: `finish_reason=length` en todas las llamadas). El resto usa 8192, como en exp3.
- **Volumen:** 48 runs (12 por modelo).
- **Costo real conocido:** US$ 13,50. Contable: US$ 14,25, porque un run tuvo un *timeout* de proveedor con costo desconocido y se cargó con un tope conservador de US$ 0,76.
- **Fallos de proveedor que cortaran un run:** ninguno.
- **Interrupciones:** otra sesión detuvo el Lab a mitad de la tanda; el harness se reanudó sin repetir ni perder runs.
- **Datos crudos:** `docs/generator_evals/results/exp3b/` (local, en `.gitignore`).

## Resultados (totales de los 12 briefs)

| Modelo | Candidatas Cribado | Diversidad | YAML válidos (de 96) | Rechazos (parse / semántico / frecuencia) | Costo conocido | Costo por candidata | Primer puesto en briefs |
|---|---|---|---|---|---|---|---|
| GLM 5.3 (Zen, 32k) | **55** | **96** | **87** | 0 / 1 / 8 | US$ 7,75 | US$ 0,14 | **6** |
| gpt-6.2-sol (OpenAI) | 48 | 86 | 85 | 3 / 0 / 8 | US$ 3,39 | US$ 0,071 | 3 |
| gpt-6.1-terra (OpenAI) | 44 | 82 | 81 | 8 / 0 / 7 | US$ 1,71 | US$ 0,039 | 1 |
| GLM 5.3 Flash (Zen, 32k) | 43 | 87 | 79 | 6 / 0 / 10 | US$ 0,65* | **US$ 0,015*** | 2 |

\* Excluye el costo desconocido del run con *timeout* (brief S02).

## Comparación con exp3 (mismos briefs y reglas, corrido antes)

| Modelo | Candidatas | Costo por candidata |
|---|---|---|
| Claude Opus 5.5 | 63 | US$ 0,19 |
| **GLM 5.3** | **55** | US$ 0,14 |
| Claude Sonnet 5.5 | 51 | US$ 0,12 |
| DeepSeek V4.1 Flash | 51 | US$ 0,017 |
| **gpt-6.2-sol** | **48** | US$ 0,071 |
| gpt-6.1-sol | 44 | US$ 0,075 |
| **gpt-6.1-terra** | **44** | US$ 0,039 |
| **GLM 5.3 Flash** | **43** | US$ 0,015 |
| Claude Haiku 5.5 | 20 | US$ 0,022 |

## Lectura

- **GLM 5.3** queda segundo entre los nueve modelos, detrás de Opus, y gana la mitad de sus briefs. Necesita el límite de 32k tokens y cuesta parecido a Sonnet por candidata.
- **gpt-6.2-sol** mejora a gpt-6.1-sol (48 contra 44 candidatas) con el mismo precio.
- **gpt-6.1-terra** rinde como gpt-6.1-sol a la mitad del costo, pero tiene más errores de formato (8 de parseo).
- **GLM 5.3 Flash** es el más barato por candidata, a la par de DeepSeek Flash, aunque con 8 candidatas menos que DeepSeek.

## Límites

- «Candidata» solo significa que generó señales en el Cribado. No dice nada de rentabilidad; eso requiere Replay Nautilus fresco.
- Una repetición por modelo y una tanda separada de exp3: las diferencias chicas pueden ser ruido o efecto del momento.
- Los GLM corren con 4 veces más salida permitida que el resto.
- La temperatura no es comparable entre proveedores (ver exp3).

## Decisión

Ningún default cambia por este experimento. La elección queda en manos del owner, junto con Exp2.
