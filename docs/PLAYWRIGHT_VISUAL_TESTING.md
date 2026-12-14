# Playwright visual testing — frontend Nautilus

Smoke test visual end-to-end del frontend (páginas `/`, `/nautilus`, `/nautilus/live`) usando Playwright. Valida que la UI renderice correctamente sin abrir un browser manualmente.

## Setup

> **Trust gate**: The `--app-dir <ROOT_DIR>` flag is REQUIRED for the supervisor
> trust model (`scripts/supervisor.py`). Without it, the backend cannot be
> identified as project-owned and the supervisor will refuse to manage it.
> See `docs/DEPTH_AND_SUPERVISOR.md` ("Invariantes (test-backed)" section) for the full trust gate invariant.

### Opción A — Playwright Python (uso directo desde scripts)
Ya instalado en `.venv-nautilus`:
```bash
.venv-nautilus/Scripts/python.exe -m pip install playwright
.venv-nautilus/Scripts/python.exe -m playwright install chromium
```

### Opción B — Playwright MCP (para uso interactivo desde Claude Code u otra herramienta MCP)
Ya instalado globalmente vía `npm install -g @playwright/mcp`. Para activarlo en Claude Code:

1. Agregar a settings de MCP (`~/.claude.json` o vía CLI):
   ```bash
   claude mcp add playwright npx @playwright/mcp@latest
   ```
2. Reiniciar Claude Code.
3. En próximas sesiones, el agente tendrá tools `mcp__playwright__*` disponibles para interactuar con el browser de forma estructurada.

Referencia: <https://github.com/microsoft/playwright-mcp>

## Correr el smoke test (opción A — script directo)

Requiere los 3 procesos arriba:
```bash
# Terminal 1 — REQUIRES absolute --app-dir <ROOT_DIR> marker for supervisor trust gate
python -m uvicorn backend.main:app --app-dir <ROOT_DIR_ABSOLUTE> --port 8000 --no-proxy-headers --log-level warning

# Terminal 2
.venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity --capital 500 --testnet

# Terminal 3
cd frontend && npm run dev

# Cuando todo esté listo, en otra terminal:
.venv-nautilus/Scripts/python.exe backend_nautilus/tests/_playwright_visual_smoke.py
```

Replace `<ROOT_DIR_ABSOLUTE>` with the absolute local path to this repo. In PowerShell you can use `$(Get-Location).Path` if you are already at the repo root.

Output esperado:
- 20/20 checks PASS
- Screenshots full-page guardados en `/tmp/playwright_screens/`:
  - `01_home.png`
  - `02_nautilus_backtest.png`
  - `03_nautilus_live.png`
- Resumen JSON en `/tmp/playwright_screens/summary.json`

## Campaign dossier

Con Vite ya iniciado (sin backend), desde la raíz del repo:

```bash
"C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe" backend_nautilus/tests/_playwright_campaign_dossier.py --base-url http://localhost:5173 --out-dir /tmp/campaign-dossier-qa
```

Intercepta las APIs con fixtures locales y bloquea solicitudes inesperadas;
guarda screenshots full-page y `summary.json` con cada check. Exit 0 exige
que todos pasen. El servidor Vite debe estar iniciado por separado.

## Qué valida el test

| Page | Selectores validados |
|---|---|
| `/` | body + header/nav |
| `/nautilus` | form inputs, RUN button, NAUTILUS text |
| `/nautilus/live` | LIVE badge, POSITION/EQUITY/INDICATORS headers, TRADES/SIGNALS tabs, indicators (VWAP/VPOC/VAH/VAL), rolling metrics |

Filtra warnings conocidos-inocuos de librerías (recharts width(-1) durante mount inicial, React 18 style prop rerender warning). Reporta cualquier pageerror real.

## Cuándo correrlo

- Antes de commitear cambios en `frontend/src/components/nautilus/*`
- Antes de un release a producción
- Tras agregar dependencias o cambiar layout pro

## Limitaciones

- Headless por default (no abre browser visible). Si querés ver el browser: edit script + cambiar `headless=True` a `False`.
- Asume frontend en port 5173 y FastAPI en 8000.
- No interactúa con elementos (es solo smoke; no click). Para tests interactivos full, usar Playwright MCP (opción B) en próximas sesiones.
- No es CI-ready aún — requiere los 3 procesos backend arriba manualmente.
