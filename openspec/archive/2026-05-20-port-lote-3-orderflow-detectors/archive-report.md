# Archive Report — Fase 2 Lote 3 (port-lote-3-orderflow-detectors)

**Status: COMPLETE** · Archivado 2026-05-20 · Branch `migrate/nautilus`

## Resumen

Portados 4 detectores de Order Flow (módulo 3.1) a NautilusTrader: **Imbalance, Absorption, Trapped, Sweep**. level_rejection diferido hasta que sus dependencias (footprint, vwap, price_levels) estén portadas.

## Componentes

| Detector | Actor | Notas |
|---|---|---|
| Imbalance | ImbalanceActor (standalone, bar-close) | zone payloads list[dict], parity element-wise |
| Absorption | AbsorptionActor (standalone + klines seed) | seed pre-replay estricto; NO replica path vectorizado fast-mode |
| Trapped | TrappedActor (standalone, bar-close + bar_index aging) | `_{tf}` keys; sim-time inject en snapshot_window (leak 188) |
| Sweep | SweepActor (standalone, **tick-driven**) | publish 250ms sim-time throttle; 30s decay; leaks 214+298 neutralizados |

## Acceptance criteria — cumplidos

- ✅ Keys byte-exact synthetic por detector
- ✅ < 1e-9 real-day (2026-03-10) por detector
- ✅ imbalance zones element-wise (sort + 1e-9 tol)
- ✅ 3 wall-clock leak monkeypatch tests GREEN (trapped:188, sweep:214, sweep:298) ≥36h slice
- ✅ sweep 30s decay GREEN
- ✅ absorption no-double-count GREEN
- ✅ `git diff master -- backend/` vacío
- ✅ perf <<5s todos

## Tests: 75/75 suite completa + 10/10 sweep+trapped re-run

## Hito técnico

SweepActor es el **primer Actor tick-driven** (publica desde on_trade_tick con throttle sim-time de 250ms, no on_bar). Valida el patrón canónico de throttle por sim-time de CLAUDE.md para los detectores que necesitan publicación de alta frecuencia. Reutilizable para futuros indicadores tick-driven.

## Diferido

- **level_rejection**: depende de footprint (VPOC/VAH/VAL) + naked_vpoc (price_levels/oi_signals) + vwap_session (general) + soft depth dep (passive_absorption_active, Fase 5). Portar tras esas deps.

## Carry-forward

1. level_rejection (tras footprint + vwap + price_levels)
2. Fix eventual bugs fidelity en master (trapped:188, sweep:214, sweep:298)
3. Perf real dentro de BacktestEngine

## Progreso Fase 2

Portados acumulados (12): CVD, Delta, Aggressive, VolumeAnalyzer, TradeActivity, OHLCV, BarStats, OpenInterest, Imbalance, Absorption, Trapped, Sweep.

Restantes de 3.0/3.1 (~9): orderflow (level_rejection, oi_signals, liquidations, footprint), general (price_levels, vwap, vwap_multiperiod, volume_profile), + Funding/NetPositions (forward).
