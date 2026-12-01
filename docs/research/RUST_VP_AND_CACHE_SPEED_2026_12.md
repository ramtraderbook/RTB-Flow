# Rust Volume Profile y velocidad del cacheo — resultados

Programa aprobado por el owner (2026-11-30): prototipo Rust del Volume Profile con oráculo de paridad, y medición del build del caché Cribado. Todo corrió aislado en la rama `exp/rust-vp-actor` (base `7e5a984f`): ni el caché instalado (300/300 días, `ccbd18b643bcba36`), ni Lab, ni ningún archivo hasheado fueron modificados. Nada de esto es evidencia de promoción de estrategias.

## Línea Rust

**Qué se construyó.** Crate PyO3 `rtb_vp_actor` (compilado offline con el toolchain gnu local, Python 3.14.4) con los tres componentes del Volume Profile portados como clases con estado propio (`RustVPCalculator`, `RustKlineVPCalculator`, `RustNakedVPOCTracker`), la superficie privada que usa el actor (incl. `_get_tolerance`), contrato de tipos fail-closed (rechaza NaN/inf/no-float con error, nunca cae a Python en silencio) y un comparador que corre cada llamada contra el módulo Python intacto. 22 tests pytest + cargo test verdes; 100.000 operaciones mixtas aleatorias con igualdad bit a bit, dos veces con la misma semilla.

**Fidelidad en Replays reales** (fixture `enginetest_c_rsi_long`, datos reales de agosto, economía estándar): en todas las corridas A/B los archivos de trades y equity fueron **byte-idénticos** entre el carril Python y el Rust — 21 trades (2 días, dos arquitecturas distintas) y 94 trades (7 días, 2 pares alternados). La afirmación "Rust pierde fidelidad" queda refutada también a nivel de Replay completo.

**Velocidad.** Tres arquitecturas medidas, mismas entradas:

| Configuración | Medición real | Resultado |
|---|---|---|
| Estado en Rust con accesores snapshot | A/B 2 días | **2,03× MÁS LENTO** (254,4 → 517,5 s): el cruce de frontera repetido domina (`nearest_nodes` 52,9 s en 394k llamadas; kernels Python corriendo encima) |
| + publicación fusionada (una llamada Rust por publish, caché de candidatos por versión) | A/B limpio de 7 días, host sin otra carga | **−24,0 %** (945,97 → 719,30 s medianas; corridas 946,97/944,97 vs 722,65/715,96) |
| + fusión total de publicación y tick agrupado | sintético 10k publishes / 100k ticks | MÁS LENTO que la anterior (0,417→0,486 s; 0,433→0,506 s); descartada, el carril quedó revertido y verificado (día 1 idéntico al control, 12 trades) |

**Veredicto contra el gate pre-declarado (≥30 % por Replay): NO LO ALCANZA.** El mejor resultado honesto es **−24 %** por Replay individual. Extrapolado, un backtest de 300 días pasaría de ~40 h a ~30 h. El perfil del carril ganador muestra el costo restante repartido (VP residual ~17 s/día instrumentado, BarStats ~23 s, OHLCV ~13 s): no queda una palanca única grande dentro del VP.

**Nota de mantenimiento:** el kernel fusionado duplica el algoritmo del kernel por clases; si se adoptara, hay que elegir una sola implementación o ligarlas con un test de paridad permanente. Live/paper tendrían que cargar el mismo binario con fallo cerrado si falta.

## Línea cacheo

- **No hacen falta 4 días seguidos.** Cada día se guarda atómicamente al terminar y el checkpoint retoma: pérdida máxima ≈ el día en curso. Verificado en código (`build_cache_nautilus.py`, `cache.py`) y documentación.
- **El paralelismo es seguro y ya existe** (`--workers`, default min(8, CPUs)). Piloto en scratch (6 días, chunk 3/warmup 6): 1 worker 4.891 s vs 2 workers 3.284 s (**−32,9 %**), con los 6 días de snapshots **idénticos** (solo difiere el eco de la ruta en metadata).
- **Estimación 300 días, geometría de producción (chunk 30/warmup 60):** 840 día-réplicas (64 % es warmup repetido). Al ritmo del piloto (~272 s/día-réplica, host compartido): **~63,5 h en serie; ~13–16 h con 8 workers** (2–3 GiB por proceso, entra en 64 GiB). Con el VP Rust adoptado, proporcionalmente menos. Son estimaciones de host compartido, no un SLA.
- **La geometría de bloques NO se puede cambiar para ahorrar warmup:** el experimento (mismo rango, chunk 1 vs 2) dio el primer día idéntico y el segundo **distinto en 288/288 snapshots** (adx/atr/bb/bar_stats/…): cada corte da otra profundidad de historia continua. Cualquier rebuild debe conservar 30/60.
- Tasas históricas reales: 181 días ≈ 39 h continuos (12,9 min/día); 39 días ≈ 19,7 h (30,2 min/día, rango corto que amortiza mal el warmup). Los 300 archivos instalados el 27/11 fueron renombrados desde el build verificado previo, no reconstruidos.

## Evidencia local (no versionada)

`results/rust_ab/` (A/B, perfiles, resúmenes JSON), `results/cache_speed/` (piloto, geometría, logs), `experiments/rust_vp_actor/` (crate, adapter, tests, benchmarks). ODD: `odd/tasks/rust-vp-and-cache-speed.md`.
