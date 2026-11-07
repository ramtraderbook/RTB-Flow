# Fitness con costos: disposición del ítem 2

**Estado: retirado como pendiente operativo de selección/promoción del Replay actual.**
La mezcla matemática del evaluador existe y se conserva como limitación conocida;
no se corrigió la fórmula ni se afirma que esté completamente ajustada por costos.

## Qué se comprobó

En la revisión sobre `f7fa3f1241e0197203675077f42619fd61cb7653`:

| Superficie | Uso efectivo encontrado |
|---|---|
| `FitnessEvaluator.evaluate()` | La llamada productiva localizada está en el worker de Cribado. Ese carril no emite claves `*_haircut`. |
| Worker SCREENING | Después del cálculo aplica integridad y `_apply_screening_authority()`, que sustituye el pase y pone el score en cero. |
| Iterator | Construye `_fitness_eval`, pero no se encontraron lecturas de ese atributo ni llamadas a su `evaluate()`. |
| Fresh Replay / promoción | No llama al evaluador compuesto; comprueba estado, modo fresco/nativo, clasificación, identidad YAML, ventana y lineage. |
| Coordinador y `ReplayGate` | No consumen este compuesto para seleccionar o promover finalistas. |
| WFO | Tiene objetivos separados. Su objetivo predeterminado es PnL% ajustado; esto no certifica sus ratios opcionales ni cierra otros residuales de costos. |

Fuentes: [worker](../backend_nautilus/generator/nautilus_batch_worker.py),
[iterator](../backend/generator/llm_designer/iterator.py),
[promoción Fresh](../backend/api/generator_routes.py),
[coordinador](../backend/generator/milestone_coordinator.py) y
[ReplayGate](../backend_nautilus/campaign/gates/backtest_gates.py).
El alcance es el flujo actual inspeccionado, no todos los consumidores externos posibles.

## Qué limitación sigue siendo cierta

Si se proporcionan métricas nativas con haircut a `FitnessEvaluator`, PnL/PF/WR
prefieren esos importes ajustados, mientras DD y estancamiento conservan la base RAW.
El ratio de retorno/DD divide PnL ajustado por DD absoluto RAW. Por tanto, el resultado
no representa un compuesto íntegramente ajustado y puede cambiar diagnósticos.

El ejemplo sintético anterior demostró esa diferencia; no fue una ejecución de Replay
ni prueba de que un finalista del flujo actual hubiera cambiado de decisión.
Las advertencias del [código del evaluador](../backend/generator/fitness.py), de la
[guía del backtester](NAUTILUS_BACKTESTER_USAGE.md) y del
[LLM Generator](LLM_GENERATOR.md) siguen siendo válidas.

## Límite de uso y condición de reapertura

- No presentar este diagnóstico como un fitness nativo completamente ajustado.
- No habilitarlo como criterio de comparación/aprobación de finalistas sin resolver
  antes su base de costos o excluir explícitamente los términos incompatibles.
- Si se introduce ese consumidor decisorio, reabrir el trabajo con una curva/costo
  alineados por eventos y pruebas de parciales, comisiones y empates de timestamp.
- No reconstruir la curva restando una fila de costo por índice de snapshot: un trade
  parcial puede generar varios snapshots y esa correspondencia no está garantizada.

Esto es una restricción de uso documentada; no un nuevo guard de runtime. No se cambiaron
umbrales, ledger, fills, comisiones, ejecución, cashflows ni políticas de promoción.
Tampoco se retiran otros gates económicos o advertencias de robustez.

## Verificación realizada

- Trazado de llamadas y AST sobre engine, iterator, worker y las dos rutas API.
- `tests/test_fitness_haircut_basis.py` y `tests/test_iterator_haircut_fallback.py`:
  **17 passed**, con un aviso de configuración futura de pytest-asyncio.
- La prueba existente de congelación de fórmula conserva la base mixta; pasarla no
  demuestra coherencia de costos, sino que no se alteró el comportamiento declarado.
- Sin backtests nuevos, builds, acceso a credenciales ni operaciones en vivo.

Se retira la clasificación como bloqueo operativo, **no se oculta la limitación real**.
