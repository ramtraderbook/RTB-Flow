# Liquidación: cuándo mejorar el modelo intrabar

## Decisión del ítem 5

**Mantener el halt v1 y condicionar la mejora intrabar a evidencia concreta.**
No se encontró en esta comprobación evidencia suficiente de un finalista/configuración
actual afectado que justifique reescribir la ejecución. Eso no demuestra ausencia de
finalistas ni seguridad de todas las estrategias. La brecha de simulación sigue abierta
como limitación conocida; no se declara resuelta ni se retira como inexistente.

Lo aplicado ahora es esta decisión y la precisión de la guía operativa, **no un nuevo
motor intrabar ni un guard automático de promoción**. No cambia PnL, fills, ledger,
capital, órdenes, límites de apalancamiento ni cachés.

## Qué garantiza v1 y qué no

El halt nativo comprueba el peor precio de la vela después de las salidas normales.
Captura el caso elegible que sigue abierto y cruzó el nivel de liquidación. No reconstruye
toda la secuencia entrada → precios → SL/TP → liquidación dentro de la vela.

Ejemplo ilustrativo, no una calibración de Binance: entrada en 100, liquidación en 98,
TP en 102. Una secuencia 100 → 97 → 102 puede liquidar antes del TP; una posición cerrada
por TP antes de la comprobación al cierre puede conservar una ganancia en v1. A la
inversa, un mínimo de 97 anterior a la entrada no justifica liquidar esa posición.
Comparar solamente OHLC no distingue esos recorridos.

Además, se usa precio de trades como proxy de mark-price, y el cierre sintético a `liq`
no reproduce todo el costo de liquidación del venue. Pasar a ticks no elimina por sí solo
esas otras limitaciones. Ver la [guía operativa](NAUTILUS_BACKTESTER_USAGE.md).

## Cómo leer `breach_but_escaped`

- Cuenta cruces que la comprobación puede observar **con un snapshot disponible**;
  no es un registro completo de todas las liquidaciones intrabar omitidas.
- El snapshot se toma cuando ejecuta `on_bar`, antes de su bucle de salidas. No es un
  muestreo continuo del estado de la posición durante toda la vela.
- Si la posición ya está cerrada al capturarlo, puede no haber snapshot. El cierre por
  TP entre callbacks de vela es un hueco posible por la estructura del código, no una
  pérdida real medida ni una reproducción completa con `BacktestEngine` en esta auditoría.
- **Cero no certifica ausencia de escapes.** Un positivo tampoco prueba una liquidación
  omitida: el rango puede incluir un precio anterior a la entrada o una salida protectora
  que ocurrió primero. Es una señal para investigar, no una corrección de PnL ni un
  criterio suficiente por sí solo para aceptar/rechazar una estrategia.

## Qué registrar y cuándo reabrir

Para una estrategia/configuración concreta, conservar YAML y versión del código, capital,
apalancamiento y sizing efectivos, cantidad realmente abierta, comisiones/funding, estado
real de las órdenes SL/TP y sus timestamps. Evaluar notional/equity y la distancia entre
entrada, SL y liquidación; **el número de apalancamiento por sí solo no decide el riesgo**.

La evidencia histórica consultada del fixture `enginetest_a_vwap_long` usó capital 1.000,
5x y sizing YAML del 10%: una exposición inicial nominal aproximada del 50% del capital,
antes de comisiones/funding. Es un fixture diagnóstico, no evidencia de un finalista ni
de la configuración actual del operador. No extrapolar ese tamaño a otros runs.

Reabrir si aparecen recorridos que alteran materialmente el resultado, stops por detrás
de liquidación/no operativos, o exposición que vuelve relevante el orden intrabar. Puede
ser durante investigación, sin esperar a promover un finalista. Antes de confiar en el
PnL afectado, reconstruir precios **desde la entrada** y ordenar fills/SL/TP/liquidación;
no imponer una liquidación usando un extremo anterior a la posición ni aceptar un TP que
ocurrió después de una liquidación real.

Una eventual implementación necesita pruebas de competencia intrabar y carreras con
`BacktestEngine` real, parciales y funding, reconciliación del ledger y determinismo.
El precio disparador y los costos del venue deben distinguirse de sus proxies. El cambio
no se justifica simplemente porque el contador sea positivo o el apalancamiento sea alto.

## Comprobación realizada y alcance

- [Halt y captura de snapshot](../backend_nautilus/signals/yaml_signal_strategy.py),
  diseño v1 y pruebas existentes contrastados sobre `3aaa120`.
- Suites `test_liquidation_halt_guards.py`, `test_liquidation_halt_golden.py` y
  `test_liquidation_halt_determinism.py`: **46 passed**. Avisos de deprecación de
  NumPy/Nautilus y configuración futura de pytest-asyncio, sin fallos.
- Los tests cubren el contrato de v1 con harnesses. El test de escape TP prepara su
  snapshot manualmente; no prueba que todos los cierres nativos entre velas lo conserven.
  El test de salida en curso comprueba el guard, no la carrera asíncrona completa.
- Sin nuevo replay histórico, evidencia empírica de fills, build ni operaciones live.

**Resultado:** decisión de prioridad aplicada y límites aclarados; simulación intrabar
completa aún no implementada. No certificar con estos checks la ausencia de escapes.
