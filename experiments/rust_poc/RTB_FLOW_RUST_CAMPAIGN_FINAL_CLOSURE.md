# RTB-Flow — cierre oficial · 2026-11-27 · CLOSED_NO_GO

## A. Resumen ejecutivo
El propietario cierra la campaña. Python sigue siendo la fuente canónica de indicadores; NautilusTrader sigue siendo el motor canónico de backtesting. Ninguna variante demostró simultáneamente fidelidad de reemplazo, ganancia suficiente, operabilidad y conveniencia económica. Sin integración, nueva variante, despliegue ni reconstrucción.

## B. Objetivo
Reducir el tiempo de pared de un Replay individual acelerando cálculos compartidos de Volume Profile, sin alterar publicaciones, decisiones ni resultados económicos.

## C. Arquitectura
A = Python original. B = PyO3 para `compute`, con suma compensada en orden de inserción y resultado redondeado en Python. C fusionó área de valor, nodos y forma en un recorrido compartido del perfil trade-based. C2 corrigió la semántica de mínimo/máximo de C. D reutilizó el binario de C2 con guard de precio/estado y fallback a las operaciones Python originales. No es un motor adicional. No desplegar `sitecustomize.py` en ningún entorno operativo.

## D. Rendimiento medido
BTCUSDT, estrategia diagnóstica VWAP, ejecución `nautilus_trade_fill` sin Cribado. Ventanas de marzo **2026**. Ahorros de pared = medianas de tres diferencias pareadas, procesos frescos y orden alternado. Duración indicada = suma de los seis tiempos de pared sin hashing (no incluye par de fidelidad ni supervisión).

| Variante/comparación | Ventana | Duración | Resultado | Actividad observada |
|---|---|---:|---|---|
| B/A | 9–11 | 2,12 h | 8,99 %; `compute` ~7–9,5× en perfiles representativos | 27 trades; fase de perfilado ~7,82 M callbacks |
| C/A; C/B | 9–11 | 2,14 h; 1,99 h | 23,80 %; 18,62 % adicional | 27 trades |
| C2/A | 9–11 | 1,73 h | 27,94 % (27,89–29,19 %) | 709.061.630 escrituras instrumentadas, 27 señales, 140 fills |
| C2/A | 12–21 | 4,83 h | 32,67 % (32,13–34,42 %) | 1.791.356.690 escrituras instrumentadas, 115 señales, 478 fills |
| D | sintético, no Replay | µs/publicación | A 90,98; C2 12,38; D 81,73; guard 65,66 | ahorro D/A ~10,2 % **solo en ese microbenchmark** |

Los conteos de escrituras y eventos provienen de pares separados con instrumentación, no de las corridas de tiempo. Los nueve `summary.json` conservados reportan `PARITY_OK` en sus observaciones.

## E. Fidelidad
B: equivalencia en escenarios probados, `NO_GO_PERFORMANCE`. C: `[1,1,NaN]` producía `B_SHAPE/SHORT` en vez de ausencia de forma/sesgo. C2 corrigió ese caso (0 diferencias en 2.020 comparaciones de extremos); en sus dos ventanas coincidieron trades, equity, métricas estables y hashes instrumentados. No obstante, el HVN ante `numpy.float32` fue 999999930 en lugar de 999999910 y ciertas cantidades NumPy aceptadas en Python generaron TypeError: `NO_GO_FIDELITY`. D recuperó el HVN correcto, las cantidades probadas y el fallback sin binario. Un callback instrumentado aplanó el perfil entre pasos: Python leyó el estado nuevo y devolvió None, D ya había calculado D_SHAPE. Reproducido en `hybrid/checks/test_order_regression.py`: `NO_GO_FIDELITY`.

## F. Limitaciones
Un host, una estrategia y ventanas limitadas; hubo actividad simultánea de cacheo y variación de recursos. Hash de representación y campos seleccionados de eventos no prueban identidad universal. La mutación de D es una contraprueba controlada al contrato general, no una incidencia histórica demostrada. D no llegó a Replay. No se midieron 300 días ni se certificó equivalencia económica Replay/Paper/Live.

## G. Aprendizajes
La fusión puede ahorrar recorridos incluso con igual número de cruces Python/Rust. Conversión y validación tienen costo real. El tipo numérico, el orden de las operaciones y cuándo se lee el estado son parte del contrato. Resultados económicos iguales no bastan para generalizar equivalencia.

## H. Riesgos operativos
ABI y aritmética según versión Python; binarios Windows/Linux; fallback y reinicio verificables; trazabilidad de rutas activas. Los distintos modelos de salida intrabar/bar-close siguen siendo un tema independiente. Las herramientas experimentales no son launchers operativos.

## I. Costo/beneficio
B no alcanza el umbral. C2 acredita ahorro, pero no fidelidad general. D no acredita ni el contrato general ni ahorro de Replay. No hay una estimación de amortización validada para una implementación desplegable. Empaquetado, mantenimiento, validación por plataforma y eventual rebuild son costos adicionales.

## J. Preservación
Worktree `rust-poc`, rama `exp/rust-replay-poc`, base `ba68cf0c6284b62311cb19639d14ffcdcbeacba0`, último commit experimental `fcf89a97e2eb348aa9927bdf825d2f8ad5b78a01`. Hitos: `d447c39f` B; `d9ffd364` y `86c1fc23` fusión; `6ccee4f8` NaN; `277b2d8f` corrección; `58b891ca` revisión NumPy; `fcf89a97` D. Informes, fuentes, tests y microbenchmarks están en la rama; las conclusiones de verificadores y Judgment Day se conservan en los informes de cada fase (no se acredita una copia íntegra de todas las conversaciones ni scratch temporales).

Archivo **local** en `rust-poc/campaign-archive-20261127/`:
- `experiment.bundle`: commits experimentales hasta `fcf89a97`; `git bundle verify` OK. Requiere la base indicada. SHA-256 `d0280077761f018708b1ec9bf6e0edb2a258a64ed2f929d0c585e27704e20e5f`.
- `local-evidence.zip`: 326 entradas de lista permitida, incluidas las 314 de `experiments/rust_poc/results/`, binarios identificados, herramientas de instrumentación y los contenidos locales de `run_final.sh` y `poc_mode.txt`. Verificación SHA-256 por relectura de cada entrada. SHA-256 del ZIP `52eb9b0d9d4f288c56f83ab27320866aeabf43884e386460192edb23bb9f529c`.
- `CAMPAIGN_CLOSURE_MANIFEST.json` (también junto a este informe): ruta, tamaño, hash y condición de seguimiento Git por archivo del ZIP. Las dependencias, compiladores, entornos, árboles duplicados y datos históricos operativos no fueron copiados ni borrados. La copia es local: no sustituye un respaldo independiente del host. El commit no incluye el ZIP ni los binarios. No hacer limpieza automática.

## K. Producción y procesos
La diferencia versionada base→último commit experimental solo alcanza `experiments/`, `odd/` y el hook experimental de raíz. El checkout productivo y el de cacheo no mostraron cambios tracked en `git status -uno`; su backend Nautilus no difiere de la base. En la inspección no se identificaron procesos experimentales ni acciones de tareas programadas con los identificadores de esta campaña. Es una observación puntual, no un historial exhaustivo del sistema. No se detuvo ningún proceso.

## L. Caché
Sin cambios de la campaña en los inputs de código hasheados. Se observaron 150 archivos diarios por nombre en cada salida p1/p2, ambos reportes presentes, identidad `ccbd18b643bcba36` en los nombres muestreados y cero procesos coincidentes con el builder al consultar. No equivale a 300 días únicos ni a certificación del contenido. No se abrieron snapshots/checkpoints, no se recalculó cobertura ni se inició reconstrucción. No hay evidencia de invalidación por la campaña; sin auditoría histórica completa no se puede garantizar que ningún tercero haya movido un archivo antes del cierre.

## M. Decisión
**CLOSED_NO_GO**. No integrar ninguna variante. Se preserva la investigación sin invalidar el caché.

## N. Reapertura
Solo por autorización expresa para una campaña nueva, con contrato de estado/lectura y tipos verificable, medición del costo total y justificación económica. Selección de estrategias, priorización en Cribado, evitar Replays innecesarios, paralelismo y fidelidad Replay/Paper/Live son áreas futuras, no tareas abiertas aquí.
