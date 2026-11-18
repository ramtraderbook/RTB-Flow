# RTB-Flow frontend profiles

The default (unset `VITE_APP_PROFILE`) remains the all-in-one UI. For isolated local development, start these in separate terminals from `frontend/` (PowerShell):

```powershell
# Data terminal; open http://127.0.0.1:5174
$env:VITE_APP_PROFILE='data'; $env:VITE_API_BASE_URL='http://127.0.0.1:5174'; $env:VITE_WS_URL='ws://127.0.0.1:5174/api/ws'; npm run dev -- --port 5174
# Lab terminal; open http://127.0.0.1:5173
$env:VITE_APP_PROFILE='lab'; $env:VITE_API_BASE_URL='http://127.0.0.1:5173'; $env:VITE_WS_URL='ws://127.0.0.1:5173/api/ws'; $env:VITE_LAB_WS_URL='ws://127.0.0.1:8000'; $env:VITE_DATA_UI_URL='http://127.0.0.1:5174'; npm run dev -- --port 5173
```

Data shows TRADING only; Lab shows the other pages and starts at Generator. Lab retains the market feed for its header. Generator runs on Lab when the Lab backend is started with `RTB_LAB_GENERATOR=1`; AI remains on Data until the later split. In the Lab profile all Probability research requests go to Lab (`VITE_LAB_URL`, or `http://<host>:8001` when unset), never to Data, including on errors. Data continues serving research for external consumers. Lab evidence chips link to Trading when `VITE_DATA_UI_URL` is an explicit HTTP(S) Data UI origin; otherwise they display text with a configuration hint. Profiles restrict the UI, not backend access or authorization. No production action or cutover is required.

For these local examples the HTTP base must match each browser origin: Vite proxies `/api` to Data at 127.0.0.1:8000. The market hook interprets `VITE_WS_URL` as a complete WebSocket URL, including `/api/ws`; that same-origin candidate is tried first, via Vite's WS proxy. On connection failure the hook also tries a derived candidate that appends `/api/ws` to `VITE_WS_URL` (therefore duplicated for this setting), then direct port 8000 candidates and finally same-origin. Without the override it tries port 8000 first. `VITE_API_BASE_URL` must not include `/api`; callers append their paths. `VITE_LAB_WS_URL` is a base, not a complete URL: the live hook appends `/ws/nautilus/live`. It must be set separately as shown, or it inherits `VITE_WS_URL` and constructs an incorrect URL. In the Lab profile Vite proxies the Lab-owned prefixes (including Generator, cache, Nautilus backtest and research) and `/ws/lab/generator` to `http://127.0.0.1:8001` by default; `RTB_LAB_URL` overrides that proxy target. Generator progress uses the same-origin proxy, while `/api/ws` remains on Data. The live hook still uses `VITE_LAB_WS_URL` separately: set it to `ws://127.0.0.1:5173` to use Vite's `/ws/nautilus/live` proxy. Outside the Lab profile, without `RTB_LAB_URL`, proxy routing remains on Data. For Probability on a separate Lab backend, also set `VITE_LAB_URL='http://127.0.0.1:8001'` and enable `RTB_LAB_RESEARCH_DATA_PORT` on Lab plus `RTB_DATA_RESEARCH_INPUTS=1` on Data for live context/scenarios. Without the consumer, those live routes are absent. `VITE_LAB_URL`, if set, overrides the Lab HTTP base and may bypass the proxy. Lab stays on 5173 because the existing direct Lab HTTP preflight permits that origin. No live connectivity is certified by these instructions.

# React + Vite

This template provides a minimal setup to get React working in Vite with HMR and some ESLint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Babel](https://babeljs.io/) (or [oxc](https://oxc.rs) when used in [rolldown-vite](https://vite.dev/guide/rolldown)) for Fast Refresh
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/) for Fast Refresh

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the ESLint configuration

If you are developing a production application, we recommend using TypeScript with type-aware lint rules enabled. Check out the [TS template](https://github.com/vitejs/vite/tree/main/packages/create-vite/template-react-ts) for information on how to integrate TypeScript and [`typescript-eslint`](https://typescript-eslint.io) in your project.
