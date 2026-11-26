# RTB-Flow — PoC Rust: rendimiento y fidelidad del Replay Nautilus

Rama experimental `exp/rust-replay-poc` (worktree `rust-poc`), base `ba68cf0c` = código del rebuild de caché activo (`code_hash ccbd18b643bcba36`). Sin cambios en archivos productivos ni hasheados. Spec: `odd/tasks/rust-replay-poc.md`.

## A. Resumen ejecutivo

- **Qué se probó:** el núcleo numérico de `_VPCalculator.compute()` (VPOC, VAH, VAL, volumen total) portado a Rust (PyO3, función pura, Diseño A) e inyectado solo en procesos de benchmark.
- **Por qué:** es la función individual más cara y aislable del Replay (14,5 % del tiempo total medido); Volume Profile suma 33,6 % de trabajo numérico portable.
- **Paridad:** exacta. Unidad/diferencial `PARITY_EXACT_PASS`; en el Replay real, 709.061.630 escrituras del registro con el mismo SHA-256, `trades.json`/`equity.json`/métricas estables idénticos, 27 trades, 0 fallbacks.
- **Ahorro medido en Replay completo (3 días, 7,8 M ticks):** mediana **−9,0 %** de wall (pares −9,6 / −5,1 / −9,0 %; par con hashing −9,8 %). Velocidad de la función: 7–9,5× incluyendo comunicación.
- **Decisión:** `NO_GO` para integrar solo `compute` (< 10 %, dentro de la banda de ruido del host y con costo de rebuild de caché). La única continuación justificada es **un** experimento acotado que porte los demás núcleos de Volume Profile en la misma llamada (proyección no validada ~18–21 %); si no supera el 15 % medido, cerrar la línea Rust.

## B. Diagnóstico inicial (Fase 0, `results/phase0_profile.md`)

Replay `05152026_diagnostic_vwap_tap_fidelity`, BTCUSDT 2026-03-09..11, `nautilus_trade_fill`, sin depth. Timers in-process con 2,3 % de overhead y artefactos byte-idénticos al run sin timers.

| Trabajo (exclusivo) | % del Replay |
|---|---|
| `_VPCalculator.compute` (1,86 M llamadas) | 14,5 |
| `_classify_shape` | 7,7 |
| `_scan_node_candidates` | 4,8 |
| `NakedVPOCTracker.check_touched` (7,8 M) | 4,3 |
| `_nearest_from_candidates` | 2,3 |
| **Total VP numérico portable** | **33,6** |
| Actor Volume Profile completo (incl. glue/publicación) | 47,1 |
| Actor BarStats completo | 21,1 (mayormente construcción de dicts: `to_dict` 39 M llamadas) |

Tamaños de perfil en `compute`: 4h p50 ≤128, 1D p50 ≤256, 1W ≤1024 niveles. BarStats descartado: su costo es crear objetos Python que Rust tendría que crear igual.

Amdahl: `compute` sola p=0,145 → techo 14,5 %; los cinco núcleos p=0,336 → techo 33,6 %.

## C. Diseño de la PoC

- Crate `rtb_rust_poc/` (Rust 1.100.0, toolchain `x86_64-pc-windows-gnu` en el perfil de usuario; PyO3 0.27.2 con `generate-import-lib`; no hay MSVC en el host). `.pyd` en `build/` (no versionado).
- `vp_compute_core(profile, sorted_levels, value_area_pct) -> None | (vpoc, vah, val, total_raw)`: lee los dicts vivos sin copiarlos en Python, devuelve **los mismos objetos float** de precio (identidad preservada) y la suma cruda; `round(total, 4)` y el perfil opcional siguen en Python (`rust_vp_adapter.py`).
- Semántica replicada: suma en orden de inserción del dict con el algoritmo de `sum()` de CPython ≥3.12 (**compensación de Neumaier**; `sum([1e16, 1.0, -1e16]) == 1.0`); VPOC = primer máximo (empate → precio menor); expansión del Value Area con `>=` hacia arriba, mismo corte por `0`; VAH/VAL = extremos del rango contiguo. Sin fast-math, sin FMA, sin estado, sin globals, sin threads.
- Entrada no-float exacta → `TypeError` → fallback al Python original (contado; fueron 0).
- Inyección: `sitecustomize.py` en la raíz de la rama experimental (nunca mergear), activo solo con `PYTHONPATH=` ese worktree; marcas `RUST_POC_INSTALLED` / `RUST_POC_CALLS` en cada `run.log`.

## D. Pruebas de equivalencia (`results/t2_parity.json`)

- 3.613 casos / 7.372 comparaciones (con y sin `include_profile`): vacío, un nivel, empates de máximo, empates arriba/abajo, gaps, volúmenes 1e-12 y 1e12, cancelación, niveles de volumen 0, total 0, `-0.0`, inserción ≠ orden de precio, 3.000 perfiles aleatorios con semilla, y 300.000 aggTrades reales del 2026-03-09 con resets de barra 4h.
- Comparación estructural exacta: tipos, orden de claves, floats bit a bit, identidad de vpoc/vah/val, efecto sobre el cache de niveles.
- Fuzz de la suma: 200.000 arrays (incl. inf, subnormales, ±0) bit-exactos contra `builtins.sum`.
- Determinismo: repetición idéntica. Veredicto `PARITY_EXACT_PASS`, 0 fallbacks.

## E. Microbenchmark (`results/t2_bench.json`, `include_profile=False`, incluye conversión y retorno)

| Niveles | Python | Rust total (adapter) | núcleo PyO3 | glue Python | Speedup |
|---|---|---|---|---|---|
| 8 | 4,4 µs | 1,3 µs | 0,7 µs | 0,6 µs | 3,4× |
| 128 | 47,3 µs | 6,4 µs | 5,6 µs | 0,8 µs | 7,3× |
| 256 | 101,9 µs | 11,4 µs | 10,6 µs | 0,8 µs | 9,0× |
| 512 | 186,7 µs | 21,9 µs | 21,3 µs | 0,7 µs | 8,5× |
| 1024 | 398,6 µs | 42,0 µs | 39,7 µs | 2,2 µs | 9,5× |

El costo Rust (~40 ns/nivel) está dominado por leer dicts Python desde PyO3, no por el cálculo: es el límite del Diseño A.

## F. Benchmark Replay Nautilus (`scripts/benchmark_nautilus_replay.py`)

Baseline = `git archive ba68cf0c`; candidato = mismo árbol + inyección. Mismos datos (`Desktop/RTB-Flow-v1.0/data`, solo lectura; OI y liquidaciones ausentes 3/3 en ambos), YAML, config, motor. Procesos frescos, orden alternado.

| Corrida | Baseline wall s | Candidato wall s | Δ wall | Δ CPU |
|---|---|---|---|---|
| fidelidad (hash registro) | 4.634,2 | 4.178,4 | −9,8 % | −9,8 % |
| par 0 (B→C) | 1.404,1 | 1.268,7 | −9,6 % | −9,5 % |
| par 1 (C→B) | 1.284,1 | 1.218,6 | −5,1 % | −5,0 % |
| par 2 (B→C) | 1.279,0 | 1.164,0 | −9,0 % | −11,6 % |
| **mediana pares** | 1.284,1 | 1.218,6 | **−9,0 %** | — |

- Fidelidad: `PARITY_OK` en todas; registro 709.061.630 escrituras, SHA-256 `8a9e46f1…cbebc0` idéntico; 27 trades; RAM pico 3,12 GB en ambos lados (sin impacto).
- Sustitución probada: `compute=1.856.878` llamadas Rust, `fallbacks=0` en cada candidato; baselines sin marca.
- Ruido: los baselines varían 1.279–1.404 s (~9 %), del mismo orden que el efecto; el signo es consistente en 4/4 pares. Host con dos builders de caché corriendo todo el tiempo (carga de fondo constante).
- El ahorro realizado (≈62 % del 14,5 % atacado) es menor que la proyección micro (~12,8 %): glue por llamada, `_sorted_levels`, y lectura de dicts en el lado Rust.

## G. Proyección a 300 días — `PROYECCIÓN_NO_VALIDADA`

Con ~460 M aggTrades y la estimación histórica de ~40 h por Replay sin depth, −9 % ≈ **3,5 h por Replay**. Supone escalado lineal en ticks y mezcla de tamaños de perfil similar a marzo; no se corrió ningún Replay largo.

## H. Riesgos de fidelidad

- Python–Rust: igualdad exacta demostrada para `compute` en datos sintéticos, reales y en Replay (registro completo). Riesgo residual: entradas que nunca ocurren hoy (NaN en `vol`) — el comportamiento de `max`/comparaciones con NaN no se verificó; se recomienda fallback explícito si se integrara.
- Objetos publicados: `compute` devuelve dicts nuevos y floats inmutables; no hay mutación posterior posible.
- **Replay ≠ Paper/Real**: la divergencia conocida (exits intrabar nativos en backtest vs cierre de vela en live) sigue intacta y **no** queda certificada por comparar dos Replays.
- Live/Paper: comparten el mismo código de indicadores; una integración haría que el `.pyd` corra también en live (mismo resultado por paridad), pero exige distribución del binario en el VPS y un fallback Python idéntico si falta.

## I. Impacto sobre el caché

- La PoC no tocó la huella: `code_hash` operativo intacto, ningún archivo hasheado modificado, rebuild activo protegido (guard de RAM + vida de CPU de los builders; ver Log L4/L7/L8).
- Integración definitiva = **Tipo B**: editar `backend_nautilus/indicators/general/volume_profile.py` (directorio hasheado) cambia el `code_hash` aunque las salidas sean idénticas → invalida todo el Cribado (~300 días; el rebuild actual lleva >14 h y sigue en curso, el anterior ~93 h). No hay mecanismo seguro de alias de hash; crear uno exigiría probar igualdad sobre los 300 días, es decir, rehacer el trabajo.

## J. Costo/beneficio

- Beneficio medido: ~9 % del Replay (≈3,5 h/Replay de 300 días, proyectado).
- Costos de integrar `compute`: toolchain Rust y build del `.pyd` en Windows y VPS, empaquetado/CI, fallback Python, tests de paridad permanentes, mantenimiento de una segunda implementación del mismo algoritmo, y **un rebuild completo del caché**.
- Con menos de ~10–20 Replays completos al mes, el ahorro no compensa un rebuild de ~3–4 días ni la carga de mantenimiento. Por debajo del umbral del 10 % de la tabla de decisión.

## K. Recomendación final

**`NO_GO`** para integrar Rust en `compute` sola: ahorro medido −9,0 % (mediana; rango −5,1 a −9,8 %), con paridad exacta pero por debajo del umbral y comparable al ruido del host.

La PoC sí respondió la pregunta de fondo: con nuestro código, Rust + PyO3 **puede** acelerar exactamente sin tocar fidelidad, y el límite real es la comunicación con dicts Python (~40 ns/nivel). Eso hace plausible —no demostrado— que portar los cinco núcleos de Volume Profile en **una sola** llamada por publicación (p = 33,6 %) dé ~18–21 % (`PROYECCIÓN_NO_VALIDADA`).

## L. Próximos pasos (solo los justificados)

1. **Opcional, acotado, decisión del owner:** un único experimento más en esta misma rama — `_classify_shape` + `_scan_node_candidates` + `_nearest_from_candidates` dentro de la misma llamada Rust que `compute` (reutiliza la lectura de niveles). Incertidumbre que resuelve: si el ahorro total medido pasa del 15 %. Regla de corte: < 15 % medido en 3 pares → cerrar la línea Rust definitivamente. Si ≥ 20 %: verificador independiente + Judgment Day y propuesta de integración (sin implementarla) que incluya fallback, distribución VPS y una sola reconstrucción del caché.
2. Si no se autoriza el paso 1: cerrar la investigación Rust y quedarse con la estrategia operativa (Cribado → ventanas cortas → Replays en paralelo).
3. Pendiente independiente de esta PoC: certificar el caché nuevo con `--verify-parity` al terminar el rebuild.

## Trazabilidad

- Commit de referencia `ba68cf0c`; Python 3.14.4, nautilus_trader 1.227.0; rustc/cargo 1.100.0 gnu; PyO3 0.27.2.
- Evidencia: `results/phase0_profile.md`, `phase0_{off,on}/timers.json`, `phase0_kernel_micro.json`, `t2_parity.json`, `t2_bench.json`, `t3_fidelity/summary.json`, `t3_timing/summary.json`, `run.log` de cada par.
- No ejecutado: Replay de 10 días, Replay de 300 días, verificador independiente y Judgment Day (requeridos solo antes de una conclusión GO).
