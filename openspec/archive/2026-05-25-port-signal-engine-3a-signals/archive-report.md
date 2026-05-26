# Archive Report — Fase 3a: Signal parity (port-signal-engine-3a-signals)

**Status: COMPLETE** · Archivado 2026-05-25 · Branch `migrate/nautilus`

## Resumen
Portado el Motor de Señales de RTB-Flow a una Nautilus Strategy (`YAMLSignalStrategy`) que produce señales (LONG/SHORT/HOLD) consumiendo los 19 indicadores ya portados vía el RegistryAdapter compartido. Paridad de señales viejo-vs-nuevo PROBADA con A/B real cross-env: 0% mismatch (7/7 señales OLD).

## Componentes
| Componente | Tipo |
|---|---|
| `registry/bridge.py` | RegistryBridge (two-arg API → flat adapter; get_module→None para depth en precise) |
| `signals/models.py`, `context_state.py`, `strategy_loader.py` | copia verbatim |
| `signals/market_mode.py`, `context_evaluator.py` | copia + async→sync |
| `signals/trigger_evaluator.py` | copia + adapt bridge, freshness=None |
| `signals/yaml_signal_strategy.py` | Nautilus Strategy (eval on_bar 5min, 3 capas → signals[]) |

## Bugs reales encontrados por el A/B de integración
El A/B real (no rubber-stamp) caçó 3 bugs que los tests byte-exact per-indicador NO veían:
1. OHLCVActor publicaba ohlcv_close cada tick (debía ser on_bar).
2. bar_stats_4h_history no se publicaba (market mode roto).
3. Cadencia de eval: master evalúa 1x/300s, no 5s.
Todos arreglados. Lección: paridad de valores ≠ paridad de señales; cadencia y timing importan.

## Resultado
- A/B 0% mismatch (7/7 OLD), vwap_session_tap byte-idéntico.
- 2 señales extra/día en NEW = artefacto de scope (3a sin position gate); se resuelven en 3b.
- byte-exact indicadores intacto. Master intacto.

## Commits
17bc809 (RegistryBridge), 53b0d45 (signals async→sync), b29107f (YAMLSignalStrategy), bdb16d8 (tests), 63b4486 (BUG-1), 15d4fb0 (BUG-2), 51cf90e (regression tests), 1121389 (BUG-3 cadencia), 5c9a639 (on_bar 5min eval), + A/B harness.

## Carry-forward
- **Fase 3b**: exit_manager + OpenPosition + position gate (elimina las 2 extras) + slim simulator → paridad de TRADES.
- **Fase 3c**: matching engine real de Nautilus.
- **Fase 6**: decidir cadencia de eval en live (el viejo backtest evalúa 300s vs live 2s).
- Re-correr el A/B con position management en 3b para confirmar 0 extras.

## Próximo
Fase 3b — paridad de trades (exits + posición).
