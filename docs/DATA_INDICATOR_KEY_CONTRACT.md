# Data indicator key contract

T1 historically inventoried named registry reads by TRADING, AI snapshot, REST endpoints and the legacy signal engine, and compared them with an empirical Nautilus full-plan registry snapshot. The legacy signal engine consumer is retired from Data (HTTP 410). Runtime contracts are `backend/indicators/data_module_keys.json`, `backend/indicators/data_indicator_keys.json` and `backend/indicators/data_rest_keys.json`. Fixtures and source references are in `backend_nautilus/tests/fixtures/data_indicator_contract/`. Dynamic/open-ended endpoints and strategy references are not proven exhaustive by a finite key inventory. Depth 3.2 is separately retained in Data.

## Reproduction

From the worktree root, with `RTB_NATIVE_ENGINE` unset, regenerate the Python full-plan snapshot from the committed tape fixture:

```sh
C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -B backend_nautilus/tests/fixtures/data_indicator_contract/generate_nautilus_keys.py
C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_data_indicator_key_contract.py -q
```

The snapshot contains 1,419 observed keys. Absence can reflect missing inputs or warmup, not necessarily absence of a producer. The test expands per-key timeframe overrides, merges consumer-scoped gaps, rejects stale or undocumented gaps, and fails any `missing` entry.

## Coverage

Counts are distinct expanded non-depth keys per consumer; overlap between consumers is counted separately. “Observed” means the identical key name was observed, **not** that values or shapes are equivalent. Depth counts are separately inventoried, not included in consumed totals.

| Consumer | Consumed | Observed same name | Gaps by class | Depth keys inventoried |
|---|---:|---:|---|---:|
| TRADING UI components | 645 | 627 | 17 consumer-dead, 1 not-a-registry-key | 66 |
| TRADING UI signals | 245 | 245 | none | 0 |
| AI snapshot | 244 | 229 | 12 event-dependent, 3 not-a-registry-key | 2 |
| Legacy signal engine (historical; retired) | 72 | 71 | 1 event-dependent | 8 |
| REST endpoints | 291 | 279 | 12 event-dependent | 112 |

Across consumer entries: 17 consumer-dead, 25 event-dependent, 4 not-a-registry-key, and 0 missing, renamed or derived-by-consumer. This is not a count of globally unique keys.

## Gaps and adaptations

- OI event-dependent keys: `oi_current`, `oi_trend_1h`, `oi_trend_4h`, `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_change_day_pct`, `oi_high_24h`, `oi_low_24h`, `oi_percentile_24h`, `oi_percentile_week`, `oi_divergence`, `oi_flush`. Nautilus publishes them only with OI input; the historical legacy signal engine consumed `oi_trend_1h`.
- Consumer-dead UI weekly keys: `trades_1W`, `trades_1W_avg`, `trades_1W_zscore`, `trades_1W_percentile`, `trades_1W_unusual`, `trades_1W_increasing`, `trades_1W_regime`, `trades_1W_vol_divergence`, `trades_1W_lookback`, `volume_1W_avg`, `volume_1W_zscore`, `volume_1W_percentile`, `volume_1W_unusual`, `volume_1W_increasing`, `volume_1W_regime`, `volume_1W_lookback`. Legacy's `TIMEFRAMES` excludes 1W (`backend/config.py:174-180`); both analyzers use it (`trade_activity.py:164`, `volume_analyzer.py:195`). These names were not observed in the Nautilus snapshot.
- `vpoc_1h` is also consumer-dead: legacy Volume Profile excludes 1h (`backend/indicators/general/volume_profile.py:50-57`), and the UI has a footprint VPOC fallback (`frontend/src/components/FootprintLiveTable.tsx:236-239`).
- Non-registry fields: UI `vpoc_` is a selector prefix; AI `price_last`, `mark_price`, and `funding_rate` fall back to state fields. `funding_rate_current` is not an identical raw substitute. Sources and explanations are recorded per key in the gap fixtures.
- AI output also adapts `delta_dominance_{tf}` to `delta_direction_{tf}` (`backend/ai_analysis/collector.py:260-268`); this is not a missing registry key.

## Depth and fidelity boundary

The inventory's `depth_keys` lists the 3.2 registry keys retained in Data, including DOM, pulling, stacking, walls, spoofing, layering and exhaustion. DOM, Passive Levels, OB Changes, heatmap and recorders remain Data products. The key test does not validate their payload shapes.

Key presence does **not** prove value, freshness, timing or shape equivalence. T4 compared live warm-node and legacy outputs (L26); the owner signed off (L27). The comparison documented remaining definition and timing differences, not universal value or shape equivalence.
