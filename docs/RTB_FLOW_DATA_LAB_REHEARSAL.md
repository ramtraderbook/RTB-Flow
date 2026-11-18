# Ensayo de separación RTB-Flow Data / Lab

**Estado: no habilitado en producción.** Este ensayo verifica que Lab sea reiniciable sin cortar Data. No usa credenciales, cuentas, grabaciones ni procesos de producción. Ver [ADR-0015](ADR/ADR-0015-rtb-flow-data-lab-split.md) y [perfiles del frontend](../frontend/README.md).

## Antes del ensayo

- Fijar la revisión de Data y registrar la revisión de Lab. Usar directorios y puertos de prueba separados, sin apuntar a bases, cachés ni directorios de escritura de producción. No reutilizar los comandos de parada global del supervisor.
- Usar un feed sintético continuo con secuencias L2 conocidas y ritmo controlado. Habilitar explícitamente el grabador de la prueba; comprobar que persiste antes de ensayar el reinicio. No usar el estado `running` como prueba de persistencia.
- Preparar libros de probabilidad sintéticos. Comparar el ID seleccionado, el contexto y los escenarios de Data y Lab sobre los mismos archivos canónicos, incluyendo un libro ausente y candidatos con la misma fecha. Si difieren, mantener el frontend consultando a Data hasta explicar la diferencia. Compartir archivos no garantiza paridad con cualquier estado del índice SQLite.
- Con la API interna habilitada solo en el ensayo, verificar que Lab pueda consultar `/api/data/v1/research/live-inputs` por loopback. Por separado, verificar desde el punto de entrada destinado a navegadores y consumidores que esa ruta se rechaza sin reenviarla a Data. El chequeo de loopback dentro de Data no reemplaza el bloqueo en el proxy; no publicar la ruta si ese bloqueo no está demostrado.

## Prueba de continuidad

1. Con Data y Lab activos, registrar el PID y el tiempo de arranque de Data. Abrir TRADING y registrar la secuencia de mensajes recibidos y la última secuencia L2 persistida. Confirmar que un endpoint de Lab responde.
2. Reiniciar **solo el proceso de Lab**, identificado por PID y puerto. Durante toda la ventana, mantener el feed sintético activo y observar la misma conexión de TRADING. Registrar que Lab estuvo fuera de servicio y luego recuperó su API.
3. Verificar que la identidad de Data no cambió, TRADING siguió recibiendo mensajes sin reconectarse por el reinicio y la grabación contiene la secuencia esperada sin huecos en la ventana. Esperar el flush normal del grabador de prueba antes de revisar lo que quedó en disco; no forzarlo deteniendo Data en medio del ensayo.
4. Guardar revisiones, puertos, tiempos UTC, secuencias esperadas y observadas, y resultado de cada prueba. Si falta evidencia de persistencia o de la conexión del navegador, el ensayo queda incompleto aunque las APIs respondan.

## Prueba sintética aislada

`backend/tests/test_data_lab_restart_rehearsal.py` prueba procesos Uvicorn propios en loopback con puertos efímeros: Lab usa `backend.lab_app` y Data es un harness sintético con `DepthL2RawRecorder` real en un directorio temporal. El mismo cliente WebSocket recibe diffs antes, durante la caída y mientras el reemplazo espera un gate de prueba previo al bind, y después de su recuperación; se comparan los shards Parquet tras el `stop()` público. El proceso Lab se mata abruptamente: esto no prueba apagado ordenado. La respuesta HTTP de Lab incluye un PID añadido únicamente por el harness.

La prueba es opt-in y rechaza ejecutarse desde un checkout o worktree Git, o con scratch dentro de uno. Preparar un archivo Git aislado de fuentes con settings dummy y, desde su raíz (incluyendo los archivos candidatos aún no commiteados), ejecutar:

```bash
RTB_SYNTHETIC_REHEARSAL=1 python -B -m pytest -p no:cacheprovider backend/tests/test_data_lab_restart_rehearsal.py
```

El ensayo pasó en un archivo aislado de fuentes con Python base (`job-13`) y con el entorno virtual Nautilus de Windows (`job-14`). Sin el opt-in, la prueba se omite (`job-12`). La prueba sintética no establece continuidad con el navegador TRADING, Binance, el backend Data real, el acceso privado, los consumidores externos ni la paridad de libros. T7 sigue abierto.

## Antes de activar en producción

- Verificar contratos reales de Hermes y RTB Flow Public en sus repositorios y después en el punto de entrada que usan. El ensayo sintético no prueba la continuidad de esos consumidores.
- Dejar Data en una revisión estable y Lab con ciclo de despliegue propio. No mover el Generador LLM, la IA ni sus bases mientras no pasen sus pruebas de migración.
- Acordar una ventana y un plan de vuelta: si falla Lab, revertir solo Lab y el enrutamiento de la UI; no reiniciar Data como parte de esa reversión. Una actualización real de Data necesita un plan aparte para el grabador.
- Mantener los flags experimentales apagados hasta completar las verificaciones y obtener autorización explícita para el corte. Ni el ensayo ni este documento autorizan órdenes ni cambios en bots.
