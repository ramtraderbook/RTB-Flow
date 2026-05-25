# Archive Report — Fase 3b: trade parity (port-signal-engine-3b-trades)

**Status: COMPLETE** · Archivado 2026-05-25 · Branch `migrate/nautilus`

## Resumen
Agregado position management + exits a YAMLSignalStrategy, con paridad de TRADES probada vs el motor + TradeSimulator viejos. El position gate elimina las 2 señales extra de 3a.

## Componentes
| Componente | Tipo |
|---|---|
| `backtest/config.py` (BacktestConfig) | copia verbatim (0 diffs) |
| `backtest/simulator.py` (TradeSimulator+SimulatedTrade) | copia verbatim (imports) |
| `signals/exit_manager.py` (+OpenPosition+ExitSignal) | copia verbatim (drop FreshnessTracker, imports, type hints) |
| `signals/yaml_signal_strategy.py` | extendido: position gate + exit loop on_bar(5min) + entry + on_stop force-close |

## Resultado
- Trade A/B: trade_history matchea master (entry_time, direction, exit_reason, exit_time ±300s, pnl ±0.001%, exit_price ±0.01). TP1 = 2 legs.
- Signal A/B: 0 extras (position gate funciona).
- 7/7 exit scenarios. ohlcv_5m extremes == numpy (gate). Master intacto.

## Decisiones clave
- Exit prices del registry `ohlcv_5m_low/high` (tick-exact), NO de Nautilus bar OHLC — resolvió el riesgo principal (un tick de diferencia flipea SL/TP).
- Exit loop LOW FIRST (seg_low → seg_high → seg_close) replica replay.py para precedencia SL-vs-TP.
- _process_exit_inline sync, sin _exit_guard.

## Commits
6a87a71 (A), 791fa81 (B), bef9c86 (C), + D tests.

## Estado de Fase 3
- 3a ✅ paridad de señales (0%)
- 3b ✅ paridad de trades
- 3c pendiente: matching engine real de Nautilus (reemplaza slippage fijo por fills L2 reales). NO es paridad — es la MEJORA. Se benchmarkea divergencia, no se exige match.

## Carry-forward
- 3c: matching real + benchmark de divergencia vs slippage viejo.
- Fase 4: frontend adapter. CUT-OVER. Fase 5: depth. Fase 6: paper+live (decidir cadencia eval live).

## Próximo
Fase 3c (matching real) o Fase 4 (frontend) → CUT-OVER.
