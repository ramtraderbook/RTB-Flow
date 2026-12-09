# Deprecation Notice: backend/ (Legacy System)

**Created:** 2026-05-26
**Author:** Ramiro (@ramTraderBook)
**Status:** LEGACY — active but not canonical

---

## What was deprecated

The original Python backtesting and signal engine located in `backend/`.

## Why

The `backend_nautilus/` system replaces `backend/` as the canonical trading engine.

**NautilusTrader** (backend_nautilus/) provides:
- Deterministic backtest by architecture (Rust kernel, TestClock)
- Real matching engine (SimulatedExchange L2_MBP) — pluggable when needed
- Guaranteed backtest-live parity (same code path, no branches)
- Production-grade WS reconnection and data ingestion

**backend/** had structural limitations:
- TradeSimulator: fixed slippage, no order book fills
- Determinism by convention (easy to accidentally break with time.time())
- Fragile WS reconnection logic
- Known wall-clock leaks (net_positions.py:163, funding.py:55, trapped.py:188)

## Alternative

Use `backend_nautilus/` for all new work:

```bash
# Backtesting
python scripts/run_backtest_nautilus.py \
    --strategy <name> \
    --from 2026-01-01 --to 2026-03-01

# Live paper trading
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py \
    --strategy <name> \
    --capital 500 --leverage 5
```

## Data runtime after the indicator-node migration

Data retains Binance capture, depth 3.2, recorders, its FastAPI and AI snapshot; Lab-side AI and Generator code remain active. Data no longer computes legacy 3.0/3.1 or runs the legacy SignalEngine: signal-engine endpoints return HTTP 410 (`legacy_signal_engine_retired`). The indicator-only Nautilus node supplies 3.0/3.1; the legacy general/orderflow calculators remain as parity-test references and for the LLM Generator. See PRs #331, #332, #335 and #337; recovery tag `archive/data-legacy-3x-before-removal`.

## What is still used from backend/

| Path | Usage |
|---|---|
| `backend/signals/strategies/*.yaml` | Shared — loaded by both systems |
| `backend/main.py` + FastAPI routes | Live API server (supervisor) — untouched |
| `backend/ai_analysis/` | AI Analysis Engine — independent, not affected |
| `backend/generator/` | LLM Strategy Generator — independent, not affected |
| `backend/indicators/depth/` and `backend/recorder/` | Data depth and recording |
| `backend/indicators/general/` and `backend/indicators/orderflow/` | Reference calculators for parity tests and LLM Generator; not Data runtime |

## Timeline for physical removal

Physical deletion of `backend/` is blocked until ALL of the following are met:

1. `backend_nautilus/` paper trading runs N >= 4 consecutive weeks without critical issues
2. FreshnessTracker: >1000 live evaluations without false-positive HOLDs
3. OI REST polling: >24h of stable operation without errors
4. Frontend live feed (Fase 6.1b) implemented and working
5. LLM Generator decoupled from `backend/` (or migrated)
6. Supervisor migrated to launch `run_live_nautilus.py` instead of legacy uvicorn+backend

**DO NOT delete backend/ before all 6 conditions are met.**

## Monitoring

Run the standard supervisor to check legacy system health:

```bash
python scripts/supervisor.py status
python scripts/supervisor.py log --lines 100
```
