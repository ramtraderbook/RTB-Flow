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

- [x] T1 [S1-S10] Architecture decision record and phase plan: docs/ADR/ADR-0015-rtb-flow-data-lab-split.md. Route: inline. Commit: `dda3e621`.
- [x] T2 [S3,S4,S7] Contract inventory recorded in ADR-0015 § "Inventario de contratos". Route: delegated read-only explore. Commit: `dda3e621`.
- [x] T3 [S1,S2,S5,S7] Phase 1: `backend/lab_app.py` (loopback, port 8001) mounts the state-free routers (cache, nautilus backtest/live/fleet/robustness/wfo/scenarios/campaign) from one shared list; `backend/main.py` omits them only when `RTB_LAB_EXTERNAL=1` (default unchanged); Vite proxy routes those prefixes (and `/ws/nautilus/live`) to Lab only when `RTB_LAB_URL` is set. Route: delegated writer + independent verifier. Commit: `7e747ed3`; 3,588 backend and 1,221 frontend tests passed.
- T8 [S1,S2,S4,S5,S7] Move Generator, Research and AI to Lab behind explicit read-only Data contracts; give Lab its own progress channel and persistence ownership. No production DB migration or cache-hashed edits. Progress:
  - Generator: both strict-validation stages share one seam (`c0c45aa2`); a source-text call-count test was replaced by iterator behavior coverage (VPIN, unknown keys, retry rollback). 2,121 passed, 1 skipped. No inter-process contract yet.
  - Probability: private market-input capture `a139b581` (58 tests; falsy payload regression reproduced and fixed). Default-off Data producer `/api/data/v1/research/live-inputs` `e4bd027b` (3,624 Legacy passes). Optional Lab consumers for `/api/research/live/context` `093e197d` and `/api/research/live/scenarios` `ef87d018`: shared assembly, single Study B object, stale capture refused after assembly; 107 focused passes, exact before/after Data responses for two cases, 3,658 Legacy passes. Lab selects books from canonical files only; Data unions index and files, so indexed parity is not certified.
  - AI: `/api/analysis/snapshot` defaults to no model call and no persistent-wall query, but reads Data registry, DOM and uptime; `/generate` also needs persistent walls, scorecard/klines, model and history. Keep DOM provenance on Data. Not migrated.
  - Browser routing of the Probability screen to Lab not done. Data must keep serving research routes because RTB-Flow Public consumes them (T6).
- [x] T4 [S3,S7] Frontend split: opt-in Data (TRADING only) and Lab (other tabs) profiles; default all-in-one unchanged; Data does not start Generator polling. Route: delegated writer + independent verifier. Commit: `cee9d3a9`; 1,250 frontend tests passed.
- [x] T5 [S6,S7] Optional read-only Data monitor with Telegram alerts (stale trade/WS/health, expected L2 recorder off/unreachable, recovery). Commit: `e23ea32f`; 11 mocked tests and 14 independent CLI checks passed. Not activated; no live delivery tested. Cannot prove persisted L2 freshness or whole-host/consumer outages.
- T6 [S4] Consumer contracts. RTB-Flow Public verified from its source (`Desktop/RTB-Flow-Public`): direct loopback GETs to `http://127.0.0.1:8000` for price, metrics, general/orderflow/depth indicators, internal mark-source, research books and live scenarios; it publishes via FTPS and accepts no inbound connections. Hermes found on this VPS (`%LOCALAPPDATA%\hermes`): cron job "Evolución BTC RTB-Flow" (Wed/Fri 09:10) reads Data at `127.0.0.1:8000`: `/api/price`, `/api/metrics/`, `/api/health`, `/api/health/hot-path`, `/api/health/pollers`, `/api/indicators/general`, `/api/indicators/orderflow` (+ delta/cvd history), `/api/indicators/depth` (+ walls), `/api/indicators/snapshot`, `/api/depth/persistent-walls`, `/api/depth/wall-history`, `/api/dom` (+ passive-levels, orderbook-changes), `/api/liquidations`, `/api/aggressive-orders` and `/api/analysis/snapshot`. So Data must keep serving `/api/analysis/snapshot` even after AI moves to Lab. Live check 2026-11-18: Public's publisher held 5 connections to 8000.
- T9 [S4,S7] Data network allowlist: Data accepts HTTP and WebSocket only from loopback and Tailscale (100.64.0.0/10), configurable by `RTB_DATA_ALLOWED_NETWORKS`; other peers get 403/close. No firewall change. Uvicorn runs with `proxy_headers=False` in the supervisor wrapper and `__main__`; manual CLI examples use `--no-proxy-headers`. RED 20 + 2 failures, then 58 focused and 3,680 Legacy passes (1 skipped). Independent review: blocker found and closed. Commit: `3535ff91`. Takes effect only after an authorized Data restart.
- T10 [S1,S8] Launch commands: today `scripts/supervisor.py start` still starts the all-in-one backend; split mode needs `RTB_LAB_EXTERNAL=1` in the supervisor's environment plus a separate Lab launcher. Add explicit Data/Lab start commands (Lab supervised without touching Data). Pending.
- T7 [S1,S4,S7,S8] Rehearsal and cutover. Runbook `docs/RTB_FLOW_DATA_LAB_REHEARSAL.md` and synthetic Lab-only restart test `0e1b5c2f`: one WebSocket kept receiving and the real L2 recorder persisted gap-free sequences; passed with base Python and the Windows Nautilus venv; skips by default. No production proxy exists; Data binds `0.0.0.0:8000` and the Windows Private/Public firewall profiles are off, so until an authorized Data restart the whole Data API stays network-reachable; after it, T9 (`3535ff91`) rejects peers outside loopback/Tailscale (bind and firewall unchanged). Vite dev proxy now refuses `/api/data/v1/*` including normalized variants: `0d5f5073`; 12 focused and 1,262 frontend tests passed (one earlier run had a single unidentified failure that did not reproduce in two reruns). Real browser/Binance continuity, Hermes, and cutover pending; cutover requires separate owner authorization.

## Delivery boundaries

- Architecture and baseline: `dda3e621`.
- Optional Lab API and routing: `7e747ed3` (shared API contract).
- Optional frontend profiles: `cee9d3a9` (shared navigation contract).
- Optional Data freshness monitor: `e23ea32f` (credentials and alert delivery).
- Generator validation parity: `c0c45aa2`.
- Probability in-process inputs: `a139b581`.
- Optional Data research-input producer: `e4bd027b` (keep disabled until exposure is decided).
- Optional Lab research context: `093e197d`.
- Optional Lab scenarios: `ef87d018`.
- Synthetic restart rehearsal and runbook: `0e1b5c2f`.
- Vite private-route block and consumer/exposure findings: `0d5f5073`.
- Data network allowlist: `3535ff91` (separate review slice, network access control).
- No publishing or cutover done.

## Log

- L1 (original request, verbatim excerpt): "Estoy pensando en separar RTB Flow. Un proyecto, por ejemplo, RTB Flow Data, que sirva solo para. El tema del supervisor, para el tema de descargar data, almacenar data y enviar esta data al frontend de RTB Flow, el que muestra las tablas de trading. Y obviamente no mediante GET o cómo funcione enviar a mis demás proyectos. Y quedarme en otro proyecto con todos los demás motores: el de backtesting, el de campaña, el de generador, el de probabilistico. [...] Obviamente, no, no debemos corromper ni dañar lo que ya tenemos."
- L2 Owner chose Telegram alerts; asked the agent to find out how Hermes/Public consume data.
- L3 Owner: Data keeps the TRADING frontend, everything else to Lab; asked who owns indicators.
- L4 Owner approved "Un repo, tres programas" and asked to start now: "Esto qusiera hacerlo ya!! si divididmos los programas, y creamos RTB-FLOW DATA, pues ya deberiamos hacerlo!!!". Owner clarified bots: "el programa maneja la data indicadores logicas y toma de decisiones y claro las ordenes de apertura, cierre de operaciones la mandamos a Binance... no es que el bot envivo se conecta a binance para la data de precio". Target for the live phase: Data supplies market data; the executor computes Replay-equivalent indicators and sends orders to Binance. The current direct market-data client in `run_live_nautilus.py` is unchanged.
- L5 Prior art: docs/ADR/TRADING_CORE_UI_GATEWAY_ARCHITECTURE.md and docs/ADR/ARCHITECTURE_PROPOSAL.md. Production backend runs from C:/Users/Administrator/Desktop/RTB-Flow-v1.0 (master); this work happens in the orca worktree and never touches running services.
- L6 Owner: "continúa. soluciona tu" — agent located consumer repositories itself (RTB-Flow Public verified; Hermes not found locally) and the real exposure (no proxy; 0.0.0.0 bind; firewall profiles off).
- L8 Owner chose "Permitir solo IPs conocidas" for Data port 8000 and answered "Solo equipos de mi red Tailscale"; on access: "mis proyectos corren en este vos. rtb-flow public una parte corre aqui y otra en hostinger". Ethernet is in the Public profile with firewall off; enabling the profile could cut RDP/other services, so the allowlist is enforced inside Data (loopback + Tailscale 100.64.0.0/10), effective only after an authorized Data restart.
- L7 Incident: an in-place text substitution truncated this file's uncommitted edits; rebuilt from HEAD Specs, the Engram mirror and recorded commit evidence.
