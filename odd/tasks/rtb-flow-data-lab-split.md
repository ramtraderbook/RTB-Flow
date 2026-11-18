# RTB-Flow Data / Lab split

Split the single backend process into RTB-Flow Data (Binance capture, storage, processing, TRADING UI, public data API; rarely restarted) and RTB-Flow Lab (generator, backtest, cache, campaigns, robustness, probability, AI; restarted freely). One repository, three programs (Data, Lab, live bots). Current behavior must keep working until an owner-authorized cutover.

## Specs

- S1 — Data keeps capturing while Lab restarts. Owner: "cada vez que reinicio el backend, obviamente mi supervisor se desconecta, deja de descargar data, me pierdo de esa data descargada, and my other projectos como RTV, Flow, Public, se quedan sin data".
- S2 — Data owns capture, storage and serving. Owner: "un proyecto, por ejemplo, RTB Flow Data, que sirva solo para. El tema del supervisor, para el tema de descargar data, almacenar data y enviar esta data al frontend de RTB Flow, el que muestra las tablas de trading."
- S3 — Data keeps the TRADING tables frontend; everything else moves to Lab. Owner: "quiero que RTB-FLOW Data conserve el frontend de tablas de trading... todo lo demas del frontend deberia quedar con RTB-Flow Lab.... asi el backesting, campaing generadot llm (frontend) se qeudan dondeestara su propio backend...."
- S4 — External projects consume processed data from Data. Owner: "RTB-FLOW Data, RTB-FLOW Public y demas proyectos se conectararna RTB-FLOW Data tomar informacion que Data maneja como precio, L2, tick, liquidacion, UI y todo lo concerniente!!!" and "la idea general es que RTB-Flos Data se conecte a Binance y consiga y procese la data.. para que los demas indicadores se puedan conectar a RTB-Flow Data y tomen la data ya procesada para sus calculos...."
- S5 — The cache goes with Lab. Owner: "el cacheo es obvio que va con RTB-flow Lab..."
- S6 — Data supervisor alerts when data stops, via Telegram. Owner: "si es que se cae el servidor, si es que se desconecta, me avise que no estoy descargando data, que el front-end de través de trading se quedó sin esta data. Y que mis demás proyectos están sin data también." Alert channel chosen: "Telegram".
- S7 — Do not break what exists. Owner: "Obviamente, no, no debemos corromper ni dañar lo que ya tenemos."
- S8 — Structure: "1. Un repo, tres programas (Data, Lab, bots). Los repos separados los dejaría para cuando Data esté maduro.. teniendo en consideracion lo anterior...."
- S9 — Live bots come later; they are created and approved in Lab. Owner: "el tema de bots envivo, va luego de pulir todo el motor de backesting, generator llm, campains, analisis sensibilidad y robuztes..... ya que de estos modulo saldran los bots que operaran en vivo (con todo el dashboard necesario para su monitoreo y analisis de resultados para comparalos con los resultados de su backstesint...)".
- S10 — Fidelity boundary (agent recommendation, presented to owner, not objected): Data shares raw data with everyone and display indicators for viewing; indicators that decide a trade are always computed inside the backtest/bot with the Nautilus actors (CLAUDE.md fidelity rule).

## Tasks

- T1 [S1-S10] Architecture decision record and phase plan (docs/ADR). Route: inline. Commit: pending.
- T2 [S3,S4,S7] Contract inventory: every HTTP/WS endpoint used by the TRADING page vs the other pages, and every router's dependency on in-process live state. Route: delegated read-only explore. Commit: pending.
- T3 [S1,S2,S5,S7] Lab backend entrypoint (own process/port) mounting research routers; Data role mounts market/recorder routers; default role keeps today's all-in-one behavior. Route: TBD after T2. Commit: pending.
- T4 [S3,S7] Frontend split: Data app (TRADING only) and Lab app (all other tabs) from one package, shared components. Route: TBD after T2. Commit: pending.
- T5 [S6] Data supervisor freshness checks + Telegram alerts. Route: TBD. Commit: pending.
- T6 [S4] Verify Hermes and RTB-Flow Public consumption contracts. Blocked: needs their repository paths from owner.
- T7 [S7,S8] Operations runbook: Data runs from a pinned checkout; cutover steps. Cutover itself requires separate owner authorization. Commit: pending.

## Log

- L1 (original request, verbatim excerpt): "Estoy pensando en separar RTB Flow. Un proyecto, por ejemplo, RTB Flow Data, que sirva solo para. El tema del supervisor, para el tema de descargar data, almacenar data y enviar esta data al frontend de RTB Flow, el que muestra las tablas de trading. Y obviamente no mediante GET o cómo funcione enviar a mis demás proyectos. Y quedarme en otro proyecto con todos los demás motores: el de backtesting, el de campaña, el de generador, el de probabilistico. [...] Obviamente, no, no debemos corromper ni dañar lo que ya tenemos."
- L2 Owner chose Telegram alerts; asked the agent to find out how Hermes/Public consume data.
- L3 Owner: Data keeps the TRADING frontend, everything else to Lab; asked who owns indicators.
- L4 Owner approved "Un repo, tres programas" and asked to start now: "Esto qusiera hacerlo ya!! si divididmos los programas, y creamos RTB-FLOW DATA, pues ya deberiamos hacerlo!!!". Owner clarified bots: Lab creates the bot logic; "el programa maneja la data indicadores logicas y toma de decisiones y claro las ordenes de apertura, cierre de operaciones la mandamos a Binance... no es que el bot envivo se conecta a binance para la data de precio". Open decision for the later live phase: whether a live bot's market data comes directly from Binance (current run_live_nautilus.py) or relayed from Data. Does not block T1-T7.
- L5 Existing prior art: docs/ADR/TRADING_CORE_UI_GATEWAY_ARCHITECTURE.md and docs/ADR/ARCHITECTURE_PROPOSAL.md (older proposals). Production backend runs from C:/Users/Administrator/Desktop/RTB-Flow-v1.0 (master); this work happens in the orca worktree on branch feat/rtb-flow-data-lab-split and never touches the running services.
