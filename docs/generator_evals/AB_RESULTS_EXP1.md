# Experimento 1: prompt de sistema v1 vs v2 (resultado)

- **Fecha:** 2026-11-23.
- **Script:** `scripts/generator_ab.py --experiment exp1 --max-total-usd 6`.
- **Corpus:** `briefs_v1.json` (manifest `71c4d98b…`), 12 briefs con la ventana 2026-07-25 → 2026-08-05.
- **Condiciones:** carril classic, DeepSeek V4.1 Flash, temperatura fija 0,7, 8 iteraciones, `target_passed` 8, memoria apagada, 2 repeticiones por brazo.
- **Volumen:** 48 runs y 384 iteraciones.
- **Costo real:** US$ 3,26.
- **Fallos de proveedor:** ninguno.
- **Trazabilidad:** todos los runs guardaron `system_prompt_version` (v1/v2).

## Veredicto preregistrado: **fail**

| Criterio (totales pareados de los 12 briefs, promedio de repeticiones) | v1 | v2 | ¿Cumple? |
|---|---|---|---|
| Candidatas del Cribado ≥ 90 % de v1 | 54,5 | 53,0 (−2,8 %) | ✅ |
| Diversidad (tesis distintas) ≥ v1 | 90,5 | 92,0 | ✅ |
| Rechazos por rangos de salida **menores** que v1 | 0 | 0 | ❌ |
| Proxy de exits copiados **menor** que v1 (suma de proporciones por brief) | 1,256 | 0,543 | ✅ |

Signo brief por brief en candidatas: 4 mejores, 2 empates y 6 peores para v2.

## Lectura

- El **fail** se debe al criterio de reducción estricta de rechazos por rangos: ninguno de los dos brazos tuvo rechazos de ese tipo, así que este corpus no permite demostrar la reducción. El resultado no identifica la causa de ese cero.
- v2 cumple los otros tres criterios:
  - candidatas prácticamente iguales (−2,8 %);
  - un poco más de diversidad;
  - el proxy agregado de coincidencia con los exits del ejemplo es **57 % menor**. Es una comparación del proxy, no un conteo de copias ni una prueba de calidad financiera.
- Costo igual (v1 US$ 1,64 vs v2 US$ 1,62).
- Señal menor en contra de v2: 5 rechazos semánticos contra 1 de v1 y 4 de parseo contra 3, sobre 192 iteraciones por brazo. No se estableció si esa diferencia se repite.

## Decisión

La regla preregistrada **no** convierte a v2 en default. V2 sigue siendo opt-in. El Cribado no aprueba estrategias ni demuestra rendimiento financiero; para eso se requiere Replay Nautilus fresco.
