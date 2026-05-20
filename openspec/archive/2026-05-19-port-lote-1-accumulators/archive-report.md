# Archive Report — Fase 2 Lote 1 (port-lote-1-accumulators)

**Status: COMPLETE** · Archivado 2026-05-19 · Branch `migrate/nautilus`

## Resumen

Portados 4 indicadores acumulativos de los Módulos 3.0/3.1 a NautilusTrader usando el patrón validado en Fase 1 (Actor envolviendo Calculator copiado verbatim), con granularidad **híbrida**: un Actor por Calculator por default, fusionando solo cuando hay lectura cross-calc intra-bar.

## Indicadores portados

| Indicador | Actor | Notas |
|---|---|---|
| Delta | `DeltaActor(BaseAccumulatorActor)` | 13 keys/TF, daily reset, ratio puede ser None |
| Aggressive | `AggressiveOrderTrackerActor` (standalone) | Disciplina sim-time crítica; snapshots 5m/15m/1h |
| VolumeAnalyzer | `GeneralAccumulatorsActor(BaseAccumulatorActor)` | Fusionado con TradeActivity |
| TradeActivity | (mismo Actor) | vol_divergence lee Volume in-process (Volume cierra primero) |

Además: nueva clase base `BaseAccumulatorActor` (warmup/resampler + daily reset opt-in) y 3 carry-forward fixes de Fase 1 (publish_data, data_dir por config, history-field parity).

## Acceptance criteria — todos cumplidos

- ✅ Keys byte-exact en synthetic por indicador
- ✅ Max deviation < 1e-9 en 2026-03-10 post-warmup
- ✅ Aggressive sin wall-clock leak (monkeypatch GREEN)
- ✅ History list fields validados element-wise
- ✅ vol_divergence funciona (ambos calcs en un Actor)
- ✅ CVD parity sigue GREEN tras refactor a base class
- ✅ `git diff master -- backend/` vacío
- ✅ Perf < 5s/día

## Tests: 29/29 GREEN (re-run independiente, 472s)

## Commits

- `6515e74` A — BaseAccumulatorActor + CVDActor refactor + history parity
- `b2b5a91` B — DeltaCalculator copy + DeltaActor + parity tests
- `ef17d4e` C — AggressiveOrderTracker copy + Actor + parity tests
- `01bf1e3` D — Volume/TradeActivity + GeneralAccumulatorsActor + parity tests

## NetPositions — DEFERIDO a Lote 2+

NetPositionTracker NO se portó: es REST polling async con wall-clock leak en `poll()` y sin equivalente de backtest replay. Requiere diseño separado de data-replay. Movido a Lote 2+.

## Carry-forward a próximos lotes

1. **NetPositions**: portar con diseño de REST polling / OI replay (Lote 2+).
2. **Perf profiling por indicador** (no solo total < 5s) — VolumeAnalyzer usa `sorted()` O(N log N) con lookback de hasta 1440 bars en 15m.
3. **CI lint de copy-drift**: detectar si un Calculator copiado diverge de master.
4. **Payloads grandes**: `delta_history_{tf}` y `aggressive_recent_list` publican listas largas — medir costo de publish a escala.
5. **Disciplina de path para sub-agentes**: spec/tasks escribieron a master por path relativo. Exigir cd worktree + path absoluto + `git rev-parse` check.

## Pattern establecido

`BaseAccumulatorActor` + Actors standalone donde no hay warmup/reset. Escala limpio para los ~75 indicadores restantes. Siguiente: Lote 2.
