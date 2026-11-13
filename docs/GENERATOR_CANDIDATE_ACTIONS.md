# Acciones de candidatas del Generator

Una candidata del Cribado no está aprobada financieramente. Sus métricas son aproximadas; la aprobación requiere un Replay Nautilus fresco de toda la ventana y los filtros del run original.

## Uso

1. En la lista corta milestone, abrir **Detalle** para cargar la estrategia persistida. En runs LLM clásicos, seleccionar la iteración como antes.
2. Revisar métricas, equity, exits y YAML disponibles. La ausencia de evidencia no significa cero; sin capital inicial persistido la curva no muestra una referencia inventada.
3. **Validar con Replay completo** usa la identidad y ventana del run dueño y muestra el progreso y el veredicto por filtro. Una validación en curso se comparte entre paneles durante la vida de la página.
4. **Guardar estrategia** usa el endpoint existente y sus gates; una aprobación Replay `REJECTED` bloquea el guardado. `VALIDATED` expresa fidelidad, no aprobación financiera. El Replay acotado de siete días del milestone tampoco aprueba rendimiento.

El milestone muestra el embudo por etapa y los rechazos de Cribado, incluso sin candidatas. Si falla la consulta se puede reintentar; un backend anterior sin endpoint no muestra error. Los porcentajes de actividad se presentan redondeados sin alterar la fracción, y el piso automático admite enteros. Los errores de validación del preflight identifican los campos. Depth no se ofrece en LLM porque Cribado no tiene feed depth; el selector AUTO no cambia.

## Límites

El estado de Replay no sobrevive una recarga de página o reinicio del backend. Los costos de ejecución de Replay lanzado desde la UI son los defaults actuales del flujo compartido, no necesariamente los del run original. Las decisiones finales de identidad, ventana, filtros y robustez pertenecen al servidor; guardar no arma ni ejecuta órdenes.

History polling is bound to each selection lifetime, not just its run ID: returning from run A to B to A does not admit responses or errors from the first A selection.
