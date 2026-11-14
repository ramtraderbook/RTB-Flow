# Medición offline de falsos negativos del prefiltro

La herramienta toma una muestra reproducible de candidatas `SCREENING` cuyo `fitness_json.screening_evidence.financial_prefilter.verdict` es `rejected` y cuyo gate de actividad no rechazó. Solo incluye evidencia persistida; runs antiguos sin esta evidencia quedan fuera. No usa el PnL de Cribado como aprobación.

```bash
.venv-nautilus/Scripts/python.exe -B scripts/measure_prefilter_false_negatives.py \
  --db /ruta/generator.db --sample 20 --seed 42 --runs run1 run2 \
  --data-dir /ruta/data --output /ruta/informe.json
```

`--runs` es opcional. La base nunca se abre en su lugar: se copia (archivo principal + `-wal` si existe) a un directorio temporal del sistema y se lee esa copia, porque SQLite crea `-wal`/`-shm` junto a una base WAL incluso con `mode=ro`. Es una foto del momento de la copia: si la base o su `-wal` cambian mientras se copian (otro proceso escribiendo o haciendo checkpoint) se reintenta hasta 3 veces y luego falla con `database changed while copying` (código 2); la copia además pasa `PRAGMA quick_check`. Conviene correrlo con el Generador inactivo. Cada candidata seleccionada se ejecuta en un Replay Nautilus fresco de ventana completa, sin flags de cache, en un directorio temporal del sistema; se usan capital, leverage, ventana, fees y slippage del run. Fees/slippage ausentes usan los defaults de `run_economics` y se declaran en `economics_defaults`. Los filtros se resuelven desde el run y se evalúan con `replay_approval`/`FitnessEvaluator`. No se modifica la base, ni `data/` ni `results/`; el único resultado persistido es el JSON explícito. Código 0: informe escrito; 2: argumentos o entrada/salida inválidos.

El informe incluye tamaño de población, seleccionadas, tamaño evaluado, cantidad y tasa que habrían pasado los filtros Replay, intervalo Wilson al 95%, semilla, identidad y hash YAML canónico, ventana, economía y veredicto por candidata. YAML/ventana faltantes, configuración inválida, cobertura Replay incompleta o no verificable y fallos de Replay se listan como `skipped` con motivo; se excluyen del denominador. Muestra vacía produce tasa e intervalo `null`. El intervalo describe solo las candidatas evaluadas; skips, población no registrada y sesgo de selección pueden invalidar su representatividad. Es evidencia observacional, no una aprobación ni promoción, ni una garantía de edge o fidelidad live.
