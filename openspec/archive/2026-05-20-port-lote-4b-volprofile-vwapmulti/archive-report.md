# Archive Report — Fase 2 Lote 4b (port-lote-4b-volprofile-vwapmulti)

**Status: COMPLETE** · Archivado 2026-05-20 · Branch `migrate/nautilus`

## Resumen

Portados los 2 indicadores más pesados del proyecto: **VolumeProfile** (981L, 5 clases) y **VwapMultiperiod** (568L). Cierra el **Lote 4 completo** (4a + 4b). Incluye nuevo helper genérico `aggregate_klines(interval_ms)`.

## Componentes

| Componente | Notas |
|---|---|
| `aggregate_klines` (data/klines.py) | genérico por interval_ms + wrappers 1h/5m; klines_1d.py INTACTO |
| VwapMultiperiodActor | 48 keys; sync seed reproduce async initialize(); _weekly/_monthly_start NON-NULL; update_daily no llamado |
| VolumeProfileActor | 5-source seed (1d/1h/5m); NakedVPOCTracker empty; VPOC/VAH/VAL byte-exact |

## Acceptance criteria — cumplidos
- ✅ aggregate_klines 1h/5m + I-8 tested
- ✅ VwapMulti 48 keys byte-exact + < 1e-9 real-day + VWAP no congelado
- ✅ VolumeProfile VPOC/VAH/VAL byte-exact + 5-source seed + naked lists
- ✅ wall-clock HARD GATE (13 leak sites dead) ambos Actors
- ✅ `git diff master -- backend/` vacío
- ⚠️ perf: VP ~13s/2.8M (límite 20s, excepción documentada)

## Tests: 122/122 suite + 22/22 Lote 4b re-run

## Notas técnicas
- **Seed síncrono en Actor**: reemplaza async initialize()/REST/datetime.now() del calc sin tocarlo. Patrón para indicadores con warmup REST.
- **Riesgo neutralizado**: _weekly_start/_monthly_start NON-NULL — sino los VWAPs trade-based se congelan (gate `is not None`). Test dedicado lo prueba.
- **level_rejection ya estaba desbloqueado** por footprint (Lote 3), NO por volume_profile (sistemas naked VPOC independientes). Corrección de suposición previa.

## Carry-forward
1. Lote 5: level_rejection (desbloqueado), oi_signals, liquidations.
2. Funding/NetPositions → forward recording.
3. Perf real dentro de BacktestEngine.
4. VwapMulti rollover weekly/monthly gap >30d (deviación documentada, Fase 6 si necesario).

## Progreso Fase 2

**17 indicadores portados**: CVD, Delta, Aggressive, VolumeAnalyzer, TradeActivity, OHLCV, BarStats, OpenInterest, Imbalance, Absorption, Trapped, Sweep, VWAP, PriceLevels, Footprint, VolumeProfile, VwapMultiperiod.

**Restantes (~3 tick + 2 forward)**: level_rejection, oi_signals, liquidations + Funding/NetPositions (forward).
