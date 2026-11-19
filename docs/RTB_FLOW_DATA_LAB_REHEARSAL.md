# Ensayo de separación RTB-Flow Data / Lab

**Estado: no habilitado en producción.** Este ensayo verifica que Lab sea reiniciable sin cortar Data. No usa credenciales, cuentas, grabaciones ni procesos de producción. Ver [ADR-0015](ADR/ADR-0015-rtb-flow-data-lab-split.md) y [perfiles del frontend](../frontend/README.md).

## Arranque diario (Windows)

Al arrancar, la UI Lab imprime `[RTB-Flow] Perfil UI: lab (...)`. Si dice `all-in-one`, la variable no llegó: esa pantalla mostrará TRADING y las pestañas Lab apuntando a Data, con errores 404/CORS. Usar `scripts\start_lab_ui.cmd`.

Desde la raíz del repositorio, ejecutar en una terminal:

- `scripts\start_data_split.cmd`: Data y su UI TRADING en http://127.0.0.1:5174.
- `scripts\start_lab.cmd`: API Lab en http://127.0.0.1:8001.
- `scripts\start_lab_ui.cmd`: UI Lab en http://127.0.0.1:5173; queda en primer plano, Ctrl+C la detiene.
- `scripts\start_monitor.cmd`: monitor en primer plano; Ctrl+C lo detiene. No supervisa la caída completa del host.

Para Telegram, crear la carpeta `%LOCALAPPDATA%\RTB-Flow` y el archivo `%LOCALAPPDATA%\RTB-Flow\telegram_monitor.ini` con un editor, fuera del repositorio. Si `LOCALAPPDATA` no está definido, usar `~/.rtb-flow/telegram_monitor.ini`. Agregar estas líneas, reemplazando los marcadores por los valores reales sin compartirlos (no colocarlas en el `.env` de Data):

```text
RTB_MONITOR_TELEGRAM_TOKEN=REEMPLAZAR_TOKEN
RTB_MONITOR_TELEGRAM_CHAT_ID=REEMPLAZAR_CHAT_ID
```

Las variables del entorno del proceso tienen prioridad. Para verificar la entrega desde la raíz:

```cmd
scripts\start_monitor.cmd --send-test
```

La prueba envía un mensaje real; ejecutarla solo cuando se quiera verificar la entrega. En PowerShell, `set "X=Y"` no establece variables de entorno: usar `$env:X="Y"` o los launchers.

Para detener, desde la raíz del repositorio:

```cmd
python scripts\supervisor.py stop
.venv-nautilus\Scripts\python.exe scripts\lab_supervisor.py stop
```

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

## Consumidores y exposición reales (relevado 2026-11-18)

- **RTB Flow Public** (`Desktop/RTB-Flow-Public`) consulta a Data directamente en `http://127.0.0.1:8000`, sin proxy: `/api/price`, `/api/metrics`, `/api/indicators/general` (+ VWAP, VP, VPOC/VAH/VAL, naked VPOCs, OI), `/api/indicators/orderflow`, `/api/indicators/depth/ob-depth`, `/api/internal/mark-source`, `/api/research/books/latest`, `/api/research/books/{...}` y `/api/research/live/scenarios`. Publica hacia la web por FTPS; no recibe conexiones entrantes. Por eso **Data debe seguir sirviendo esas rutas research** aunque el Probabilístico de la UI pase a Lab.
- **Hermes**: no se encontró en esta máquina código que consulte a Data (la configuración local es de su dashboard remoto). Su contrato sigue sin verificar.
- No hay proxy de producción en el repositorio. El único reenvío es el proxy de Vite (`127.0.0.1:5173`), que **bloquea** `/api/data/v1/*` incluso con variantes codificadas, mayúsculas, barras repetidas o segmentos `.`/`..` (`frontend/src/config/viteProxy.test.js`).
- Data escucha en `0.0.0.0:8000` y el firewall de Windows tiene los perfiles Privado y Público **apagados**. Sin proxy delante, el chequeo de loopback de la ruta privada ve la IP real del cliente. **Hasta el próximo reinicio autorizado de Data**, toda su API (incluido el control live) sigue alcanzable desde la red. Decisión del owner: permitir solo loopback y Tailscale. Desde `3535ff91`, Data rechaza cualquier otro peer (HTTP 403 o WebSocket cerrado) y arranca Uvicorn sin cabeceras de proxy. El bind y el firewall no cambian, y la restricción rige recién después de ese reinicio.

## Antes de activar en producción

- Verificar contratos reales de Hermes y RTB Flow Public en sus repositorios y después en el punto de entrada que usan. El ensayo sintético no prueba la continuidad de esos consumidores.
- Dejar Data en una revisión estable y Lab con ciclo de despliegue propio. No mover el Generador LLM, la IA ni sus bases mientras no pasen sus pruebas de migración.
- Acordar una ventana y un plan de vuelta: si falla Lab, revertir solo Lab y el enrutamiento de la UI; no reiniciar Data como parte de esa reversión. Una actualización real de Data necesita un plan aparte para el grabador.
- Mantener los flags experimentales apagados hasta completar las verificaciones y obtener autorización explícita para el corte. Ni el ensayo ni este documento autorizan órdenes ni cambios en bots.

## Vuelta atrás de Lab

Detener primero el supervisor de Lab (`.venv-nautilus\Scripts\python.exe scripts\lab_supervisor.py stop`), cambiar el código y volver a arrancar con `scripts\start_lab.cmd`, de modo que supervisor y backend salgan de la misma revisión. Un supervisor nuevo verifica la identidad de instancia en `/api/lab/health`; si se deja corriendo mientras se instala un backend anterior que no la devuelve, lo considera caído y lo reinicia en bucle. Data sigue corriendo durante este procedimiento.
