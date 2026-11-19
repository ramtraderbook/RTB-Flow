# ADR-0015 — Separación RTB-Flow Data / RTB-Flow Lab

**Estado:** Aceptado (owner, 2026-11-18); fases desplegadas y corte de producción realizado el 2026-11-19. Para operación actual ver [runbook](../OPERATIONS_RUNBOOK.md); evidencia y límites en el tracker.
**Tracking:** `odd/tasks/rtb-flow-data-lab-split.md`.
**Antecedentes:** `docs/ADR/TRADING_CORE_UI_GATEWAY_ARCHITECTURE.md`, `docs/ADR/ARCHITECTURE_PROPOSAL.md`, `docs/ADR/ADR-0010-two-engine-architecture.md`.

## Problema

`backend/main.py` es un único proceso uvicorn que mezcla captura de Binance (WS/REST), recorders (DepthRecorder 30s, HF, L2 crudo, liquidaciones), indicadores de visualización, la pantalla TRADING, la API que consumen proyectos externos (Hermes, RTB-Flow Public) **y** todo el laboratorio (generador LLM, backtest Nautilus, cache Cribado, campañas, robustez, probabilístico, IA, live/fleet).

Python carga el código una sola vez al arrancar, así que cualquier cambio en el laboratorio obliga a reiniciar el proceso entero. Ese reinicio corta la captura. Los datos que se pierden en ese corte (L2/DOM, liquidaciones `forceOrder`) **no se pueden recuperar**: Binance no los publica para descarga histórica. aggTrades y klines sí se pueden volver a bajar.

## Decisión

**Un repositorio, tres programas.**

| Programa | Responsabilidad | Reinicio |
|---|---|---|
| **RTB-Flow Data** | Conexión Binance, recorders, almacenamiento de datos crudos, indicadores de **visualización**, pantalla TRADING, API/WS de mercado para Hermes, RTB-Flow Public y demás | Raro y planificado |
| **RTB-Flow Lab** | Generador LLM, cache Cribado, backtest Nautilus, compare, robustez/WFO/escenarios, campañas, probabilístico, IA, LIVE/FLEET (por ahora) | Libre |
| **Bots en vivo** | Procesos Nautilus por estrategia (`scripts/trading_supervisor.py` → `scripts/run_live_nautilus.py`) | Independiente |

Recién se van a usar repositorios separados cuando Data esté maduro. Partir el repo ahora duplicaría el código compartido (formato, configuración, loaders) y abriría la puerta a desincronizar los motores, que es justo la regla de fidelidad que el proyecto protege.

### Regla de indicadores (frontera de fidelidad)

- Data comparte **datos crudos** con todos: ticks, L2, liquidaciones, OI, funding y mark price.
- Data comparte **indicadores de visualización** (pantalla TRADING, Public, Hermes, IA, probabilístico). Nadie opera con esos números.
- Los **indicadores que deciden una operación** los calcula siempre el backtest o el bot con los actores Nautilus (`backend_nautilus/indicators/`), con el mismo código en backtest y en vivo (CLAUDE.md, "Fidelity"). Ningún bot decide con indicadores calculados por Data.

### Dueño de los datos

- Data es el **único escritor** de los datos crudos de mercado (`data/btcusdt/**`, `data/depth_history.db`, recorders L2/HF/liquidaciones).
- Lab escribe solo en sus propias superficies (cache Cribado, `results/`, artefactos de campaña y robustez, tablas del generador).
- `rtbflow.db` hoy lo comparten la persistencia de mercado y `GeneratorStorage`, y los workers del generador ya lo abren desde otros procesos (`RTB_DB_PATH`). La fase 1 no migra la base ni mueve el escritor del generador; no se autoriza habilitar escritores nuevos sobre la base compartida. Separar físicamente las tablas del generador es una fase posterior, porque es una migración de datos y necesita autorización propia.

### Bots en vivo (decisión abierta, fase posterior)

Objetivo: **Binance → Data → ejecutor del bot** para mercado; **ejecutor → Binance** para órdenes, confirmaciones y reconciliación de cuenta. Lab genera y valida la estrategia; el ejecutor usa la versión aprobada, calcula sus indicadores de decisión con los mismos actores Nautilus que Replay y no depende de Lab en operación. Hoy `run_live_nautilus.py` tiene un cliente de mercado directo: no se modifica en esta separación. Tampoco se garantiza que el futuro ejecutor pueda seguir abriendo posiciones si Data cae: ante datos vencidos o huecos debe bloquear entradas, mantener las protecciones y reconciliar antes de reanudar. Antes de operar en real se debe probar orden, latencia y recuperación del feed en paper/testnet, respetando los gates existentes.

## Inventario de contratos (T2)

**Routers sin dependencia de estado vivo** (se mueven limpio a Lab en la fase 1):
`/api/cache` (`backend/api/cache_routes.py:51`), `/api/nautilus/backtest` (`backend_nautilus/api/backtest_routes.py:55`), live (`backend_nautilus/api/live_routes.py:99`, WS `/ws/nautilus/live`), fleet (`backend_nautilus/api/fleet_routes.py:113`), `/api/robustness`, `/api/robustness/wfo`, `/api/robustness/scenarios`, `/api/campaigns`.

**Routers del laboratorio acoplados al estado vivo de Data** (fase 2):
- `/api/generator`: el `GeneratorEngine` recibe `indicator_registry`, `GeneratorStorage` usa `state.db` y emite progreso por el WS de Data (`backend/api/generator_routes.py:163-174, 1310-1321, 1518-1529, 3211-3219`).
- `/api/research`: lee `indicator_registry`, `signal_engine`, `last_price` y `db` en memoria (`backend/main.py:1721-1724`).
- `/api/analysis` (IA): recibe registry, DOM store, state, db y REST client (`backend/main.py:1706-1714`).

**Data:** router base `/api` (`backend/api/routes.py:27`) y WS `/api/ws` (`frontend/src/hooks/useWebSocket.ts`).

**Frontend:** TRADING (`frontend/src/pages/TradingPage.tsx`) consume `/api/ws` y `/api/dom/*`. El hook global `useGeneratorProgressSync` (`frontend/src/App.tsx:27`) consulta el generador incluso desde TRADING. `frontend/src/config/endpoints.ts` fija el puerto 8000.

**Superficie hasheada del cache Cribado:** ninguna fase toca los archivos listados en CLAUDE.md. Si alguna lo necesitara, se para y se pide autorización.

## Fases (plan histórico)

1. **Lab backend separable** (no rompe nada): `backend/lab_app.py` (puerto 8001) monta los routers sin estado vivo. `backend/main.py` solo los omite si `RTB_LAB_EXTERNAL=1`; el default sigue idéntico al de hoy. El proxy de Vite enruta esos prefijos a Lab solo si `RTB_LAB_URL` está seteada.
2. **Generador, probabilístico e IA a Lab:** contratos HTTP de Data (catálogo de keys vivas, snapshot de indicadores, DOM) en vez de memoria compartida; el progreso del generador pasa a un canal propio de Lab.
3. **Dos frontends en un paquete:** app Data (solo TRADING) y app Lab (resto de las pestañas), con componentes compartidos.
4. **Supervisor de Data con frescura y alertas Telegram:** último trade, L2 grabando, WS de clientes y API de consumidores.
5. **Runbook y corte:** Data corre desde un checkout fijo a una versión estable; Lab, desde el de desarrollo. El corte en producción requiere autorización explícita del owner y una ventana planificada.

## Fase 1 — cómo correr Lab separado (histórico)

La descripción siguiente corresponde a la fase 1, no al despliegue actual; usar el [runbook](../OPERATIONS_RUNBOOK.md).

El comportamiento por defecto sigue intacto: Data monta también los routers Lab. Para probar la separación, iniciar Lab con `python -m backend.lab_app` (solo `127.0.0.1`, puerto 8001 por defecto; `RTB_LAB_PORT` lo cambia) y lanzar Data con `RTB_LAB_EXTERNAL=1`. Generator, research e IA permanecen en Data. Lab no inicia la captura ni importa `backend.main`. No publicar los controles de Lab; Data conserva su advertencia de configuración anterior.

Para Vite dev, definir `RTB_LAB_URL=http://127.0.0.1:8001` para enrutar los prefijos Lab y su WebSocket mediante el proxy. Los consumidores con URLs absolutas usan `VITE_LAB_URL=http://127.0.0.1:8001` y `VITE_LAB_WS_URL=ws://127.0.0.1:8001`; sin ellos conservan sus destinos anteriores. Las rutas relativas restantes requieren el proxy equivalente en despliegues no-Vite. Configurar los tres valores coherentemente cuando se use Lab separado.

En el ensayo de fase 1, usar el mismo checkout y rutas de cache/resultados mientras el generador sigue en Data. Dejar terminar los trabajos de cache y robustez antes de cambiar de modo o reiniciar Lab: los registros de trabajos activos viven en memoria. Comprobar HTTP y WebSocket desde el navegador y verificar que un reinicio de Lab no interrumpe la captura de Data. El corte de producción requiere autorización explícita del owner y una ventana planificada.

## Acceso de red a Data (T9)

Data limita HTTP y WebSocket a la IP cliente ASGI: por defecto `127.0.0.0/8`, `::1/128`, `100.64.0.0/10` y `fd7a:115c:a1e0::/48`, incluyendo IPv4 mapeadas en IPv6. `RTB_DATA_ALLOWED_NETWORKS` reemplaza la lista con CIDRs separados por comas; valores inválidos impiden el arranque. No se confía en cabeceras de forwarding. El cambio solo entra en vigor tras reiniciar Data; no modifica firewall ni binds. Si un proxy o middleware del servidor reescribe la IP ASGI, esta ya no representa necesariamente el peer directo: no confiar en forwarding ni exponer Data detrás de un proxy no confiable. Por eso el wrapper del supervisor y `python -m backend.main` arrancan Uvicorn con `proxy_headers=False`; un arranque manual por CLI debe usar `--no-proxy-headers` (ver README). Aun así, un reenviador en loopback que sea accesible desde la red ocultaría el peer original: el proxy de Vite solo escucha en `127.0.0.1`.

## Contrato privado de inputs de research (T8, aditivo)

Data monta `GET /api/data/v1/research/live-inputs` solo si el entorno del proceso contiene `RTB_DATA_RESEARCH_INPUTS=1`; por defecto no existe y nunca aparece en OpenAPI. Es lectura interna, sin credenciales, `Cache-Control: no-store`: retorna `symbol`, `is_stale`, `captured_at_ms` (UTC, milisegundos), `price`, `general_values` y `orderflow_values`. Los valores generales se limitan a `volume_5m_zscore`, `price_prev_high_daily`, `price_prev_low_daily`, `price_high_daily` y `price_low_daily`; orderflow solo contiene `delta_history_5m`, en orden, con `delta` por barra. Se preservan null, claves ausentes y cero; formas no soportadas o números no finitos responden 503, sin fabricar datos. El timestamp es de captura, no del evento de mercado. No mueve research ni prueba un consumidor o continuidad de captura.

Solo acceso directo local: se comprueba la IP cliente ASGI como loopback y no se interpretan cabeceras de forwarding en el handler. **No reenviar esta ruta desde ingress o proxy público**; servirla únicamente mediante acceso local directo. Middleware de proxy del servidor puede reescribir la IP cliente ASGI antes del handler, por lo que ese control por sí solo no asegura la frontera detrás de un proxy. No enviar secretos por esta ruta. No usar estos indicadores para decisiones de trading.

### Consumidor Lab opcional de contexto y escenarios (T8)

Lab monta `GET /api/research/live/context` y `GET /api/research/live/scenarios` cuando `RTB_LAB_RESEARCH_DATA_PORT` contiene un puerto decimal explícito entre 1 y 65535; un valor inválido impide el arranque. Sin la variable, Lab no monta estas rutas. El consumidor consulta exclusivamente `http://127.0.0.1:<puerto>/api/data/v1/research/live-inputs`, sin proxy de entorno ni redirects, con límite de 3 segundos para toda la solicitud y 1 MiB para el cuerpo. Rechaza esquemas inválidos, capturas de más de 30 segundos y timestamps futuros con más de 5 segundos de tolerancia. Vuelve a comprobar la edad después de seleccionar el libro y antes de clasificar. Ante fallo devuelve 503 `no-store`, sin recurrir al estado local. `is_stale` sigue representando la frescura de mercado de Data; el timestamp solo mide transporte/captura. Éxitos también llevan `no-store`.

Los selectores de Lab leen exclusivamente archivos canónicos `data/probability_books/<study>/*.json` relativos a su directorio de trabajo; Data y Lab deben apuntar al mismo directorio físico para comparar resultados. Ambos reutilizan los selectores canónicos: Study B por su perfil previo y los demás por recencia de datos. Lab enumera solo archivos canónicos, mientras Data parte de la unión del índice SQLite y del directorio y carga cada candidato por su ID canónico. La paridad con los mismos archivos no certifica paridad con cualquier estado del índice. Lab no abre ni migra SQLite; los jobs de build de Lab escriben libros en archivos y omiten explícitamente el índice SQLite cuando no hay DB. Ambos comparten el ensamblado de escenarios y reutilizan el mismo objeto Study B para clasificar y emparejar; Lab vuelve a comprobar la edad de captura después de ensamblar y rechaza resultados vencidos. Data conserva sus rutas y selección existentes. En el perfil Lab, `VITE_LAB_URL` dirige las llamadas research de la pantalla a Lab sin fallback a Data; sin ese valor se mantienen las URLs anteriores. Data conserva todas sus rutas research para Public. Esto no activa producción; el productor sigue requiriendo exclusión del ingress público.

## Generator en Lab (T11, opt-in)

`RTB_LAB_GENERATOR=1` monta `/api/generator/*` y `/ws/lab/generator` en Lab, abre SQLite con WAL y ejecuta recuperación de milestones al arrancar y cada segundo. En modo split, Lab exige `RTB_DB_PATH` explícita y absoluta con directorio padre existente, apuntando a la misma base ya inicializada por Data; no usa un default por checkout. Lab abre solo una DB existente, verifica el schema compartido y rechaza columnas ausentes sin crear ni alterar tablas de Data. `GeneratorStorage.initialize()` sigue siendo dueño de crear y migrar sus propias tablas; Data conserva la inicialización del schema compartido. SQLite usa WAL y busy timeout de 10 segundos. Data all-in-one conserva la ruta legacy `rtbflow.db` relativa al directorio de trabajo e ignora `RTB_DB_PATH`; AUTO, MANUAL y LLM reciben la ruta que abrió su storage. Al cerrar Lab se cancela la espera del watcher antes de cerrar SQLite, sin terminar el subprocess; la recuperación vuelve a observar el trabajo persistido. El WS emite `generator_progress` con el mismo payload de Data. Con `RTB_LAB_EXTERNAL=1`, Data no monta el router ni inicializa el generador o su recuperación; sin esa variable conserva el comportamiento all-in-one. Para evitar dos dueños de generación usar ambas opciones juntas. No implica corte de producción ni migración de DB.

La guardia de admisión consulta runs AUTO/MANUAL persistidos en estado activo, pero no bloquea por una fila `pending` sin worker registrado como iniciado. Esto deja una ventana residual: si Lab reinicia después de lanzar el subprocess y antes de que este marque `in_progress`, puede admitir otro run. La salida del worker tampoco se verifica al limpiar explícitamente un run de liveness desconocido; `/stop` devuelve `worker_exit_verified: false`, y el operador debe comprobarlo antes de iniciar otro. Esta etapa no implementa heartbeat ni identidad de proceso.

La paridad garantizada es **catálogo Lab API = catálogo offline del worker**, incluyendo orden y metadata; ambos usan `build_backtest_registry`. No es paridad con las publicaciones cambiantes del registry live de Data: el catálogo general depende de los valores publicados. Esta diferencia aceptada afecta los snapshots de catálogo creados por `POST /api/generator/llm/runs` y `POST /api/generator/llm/milestones`, y por tanto las vistas persistidas de run (`GET /api/generator/runs/{run_id}` y `GET /api/generator/llm/runs`, cuando incluyen config), el contenido ofrecido y la validación del worker durante esos runs. También afecta `GET /api/generator/llm/runs/{run_id}/quality/compare/{other_run_id}`: compara snapshots persistidos y puede reportar `catalog_drift` o corpus no comparable entre runs Data y Lab; la excepción de deriva live solo aplica a sus claves conocidas. `GET /api/generator/catalog` usa el catálogo estático del combinador y `POST /api/generator/validate-yaml` el catálogo semántico, no el registry live; no se declaran diferentes por este motivo. El Data all-in-one conserva el registry live anterior.

## AI en Lab (T12, opt-in)

`RTB_LAB_AI=1` habilita generación, modelos e historial en Lab; `RTB_LAB_AI_DATA_PORT` debe indicar el puerto decimal de Data, distinto del de Lab. Lab obtiene el snapshot y muros persistentes desde Data por loopback; ante fallo responde 503 sin fallback. Hermes conserva `/api/analysis/snapshot` en Data. Lab comparte la ruta SQLite del Generator y no conecta Binance. `RTB_DATA_AI_INPUTS=1` habilita en Data `GET /api/data/v1/ai/klines`, privado, excluido de OpenAPI y restringido al peer ASGI loopback directo, con parámetros validados y `no-store`; no reenviarlo desde un proxy público. Lab solicita las mismas klines que Data para el scorecard; si no están disponibles cuando son necesarias, Lab responde 503 `no-store` sin llamar al modelo ni guardar análisis. El modo all-in-one conserva su degradación a comparación discreta ante fallo REST. Ambos consumidores Lab rechazan redirects y contenido codificado y limitan el cuerpo a 2 MiB crudos. El snapshot tiene un plazo total de 25 segundos, superior al presupuesto de 20 segundos de Data para muros persistentes; klines conserva cinco segundos. Klines vacías, incompletas o con high/low no numéricos o no finitos se rechazan. No implica corte de producción.

## Consecuencias

- Lab se puede reiniciar sin cortar la captura en cuanto las fases 1+2 estén activas en producción.
- Actualizar Data sigue cortando la captura, pero pasa a ser algo raro y planificado.
- Aparecen contratos HTTP entre Data y Lab que hay que versionar y testear.
- Hasta el corte, el modo default (todo en un proceso) sigue funcionando sin cambios.
