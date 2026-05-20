# Design — Fase 2 Lote 4b (port-lote-4b-volprofile-vwapmulti)

**Escrito INLINE por el orquestador** (sub-agentes sin créditos). Basado en explore (1058) + proposal (1059) + spec.

## 1. File layout (worktree)
```
backend_nautilus/data/klines.py                          # generic aggregate_klines + 1h/5m wrappers
backend_nautilus/indicators/general/vwap_multiperiod.py  # copia verbatim (1 import edit TIMEFRAMES si aplica)
backend_nautilus/indicators/general/vwap_multiperiod_actor.py
backend_nautilus/indicators/general/volume_profile.py    # copia verbatim (get_logger→logging)
backend_nautilus/indicators/general/volume_profile_actor.py
backend_nautilus/tests/test_klines_aggregation.py
backend_nautilus/tests/test_vwap_multiperiod_parity.py
backend_nautilus/tests/test_volume_profile_parity.py
```
`backend_nautilus/data/klines_1d.py` queda INTACTO. El nuevo `klines.py` es genérico; `klines_1d.py` NO se refactoriza (preserva promesa zero-edit de Lote 4a y evita re-test).

## 2. Generic aggregate_klines
```python
def aggregate_klines(data_dir, replay_start_ms, interval_ms) -> list[dict]:
    # lee klines_1m parquet (mismo loader que klines_1d)
    # agrupa por bucket = open_time // interval_ms
    # OHLCV: open=first, high=max, low=min, close=last, volume=sum
    # I-8: incluir bucket solo si (bucket+1)*interval_ms <= replay_start_ms
    # retorna ordenado por open_time asc, dict-shape idéntico a klines_1d

def aggregate_klines_1h(data_dir, replay_start_ms):
    return aggregate_klines(data_dir, replay_start_ms, 3_600_000)

def aggregate_klines_5m(data_dir, replay_start_ms):
    return aggregate_klines(data_dir, replay_start_ms, 300_000)
```
**Decisión**: helper genérico para DRY; klines_1d.py sin tocar. Razón: re-testear klines_1d sería gasto sin valor; el genérico se valida aparte.

## 3. VwapMultiperiodActor — sync seed (la parte delicada)
El calc copiado NO se toca. El Actor implementa un seed síncrono que reproduce `initialize()`:

```python
def _seed(self):
    k1h = aggregate_klines_1h(data_dir, replay_start_ms)
    k1d = aggregate_klines_1d(data_dir, replay_start_ms)
    calc = self._calc
    # weekly (168×1h), monthly (720×1h): poblar acumuladores manualmente
    for k in k1h[-168:]:
        pv = ((k.high+k.low+k.close)/3) * k.volume
        calc._cum_pv_weekly += pv; calc._cum_v_weekly += k.volume
        calc._cum_pv2_weekly += pv * ((k.high+k.low+k.close)/3)
    calc._weekly_start = <UTC datetime del primer kline weekly>   # NON-NULL (gate is not None)
    # idem monthly con k1h[-720:] → _cum_*_monthly + _monthly_start NON-NULL
    # semiannual/annual: poblar deques + _calc_deque_with_sd
    for k in k1d[-365:]: calc._klines_annual.append(k)
    for k in k1d[-180:]: calc._klines_semiannual.append(k)
    calc.vwap_semiannual, calc._sd_semiannual = calc._calc_deque_with_sd(calc._klines_annual? semiannual)
    calc.vwap_annual, calc._sd_annual = calc._calc_deque_with_sd(calc._klines_annual)
```
**CRÍTICO**: `_weekly_start`/`_monthly_start` NON-NULL — sino get_indicators (gate `is not None` en línea 331) congela los VWAPs trade-based. Test SCEN-VM-4 lo prueba.

`update_daily()` NUNCA se llama (datetime.now + REST). Deviación: rollover weekly/monthly no ocurre en backtest >30d. Documentada, aceptada.

Publicación: tick-driven con throttle sim-time 250ms (patrón sweep/vwap), `now_s = tick.ts_event/1e9`.

## 4. VolumeProfileActor — 5-source seed + boundary detection
Calc copiado verbatim (get_logger→logging stdlib). on_start seed exacto (recipe del explore):
```python
k1d = aggregate_klines_1d(...); k1h = aggregate_klines_1h(...); k5m = aggregate_klines_5m(...)
vp.update_from_klines_1d(k1d)          # 6M(180)+1Y(365)
vp.update_from_klines_1h(k1h[-720:])   # 1M
vp.seed_trade_based("4h", k5m[-48:])   # 4h current bar
vp.seed_trade_based("1D", k1h[-24:])   # 1D current bar
vp.seed_trade_based("1W", k1h[-168:])  # 1W current bar
# NakedVPOCTracker vacío (sin SQLite)
```
**Boundary detection**: el Actor subscribe a BarTypes 4h/1D/1W (trade-based) y dispara close/roll de cada profile en el bar-close correspondiente. Profiles kline-based (1M/6M/1Y) se actualizan en sus boundaries vía bars mayores o se mantienen del seed (confirmar en apply leyendo cómo el calc maneja update vs close para kline-based). naked VPOCs se acumulan en bar closes desde replay.

## 5. Wall-clock HARD GATE
Monkeypatch `time.time` Y `datetime.now` → raise. Correr ambos Actors sobre slice ≥36h (cruce de día). Si pasa → los 13 leak sites son dead:
- vwap_multiperiod 163,180,210,246 (initialize/load — NO llamados en Actor)
- 327 (update_with_trade fallback — dead si trade_timestamp_ms>0, siempre lo pasamos)
- 363,399,420,426,446 (update_daily — NO llamado)
- 471 (get_indicators fallback — dead si _last_ts_s>0)
- volume_profile 508 (get_nearest — siempre pasamos now_ts_s), 927 (_calc_age_days — dead tras primer trade)

## 6. A/B harness
Old-calc y Actor seedean del MISMO output de aggregate_klines_* (R1 paridad por construcción). El old-calc se siembra replicando el seed manual (mismos klines), luego ambos reciben el mismo stream synthetic/real-day. Comparar:
- VwapMultiperiod: 48 keys, floats round(2), < 1e-9.
- VolumeProfile: VPOC/VAH/VAL byte-exact; naked lists element-wise (sort).

## 7. Risks + mitigations
- **R1** sentinel null start congela VWAPs → setear non-null, SCEN-VM-4 assert avance.
- **R2** helper genérico I-8 off-by-one sub-daily → SCEN-K-3 straddle test explícito.
- **R3** empty NakedVPOCTracker temprano → documentado live-equivalent, SCEN-VP-5.
- **R4** boundary detection kline-based (1M/6M/1Y) — confirmar en apply si se cierran por bar o se mantienen del seed.

## 8. Open questions resueltas
- klines.py genérico, klines_1d.py sin tocar.
- VwapMulti seed: poblar _cum_*_weekly/monthly + _weekly/monthly_start (NON-NULL) + deques semiannual/annual + _calc_deque_with_sd.
- VolumeProfile boundary: subscribe 4h/1D/1W BarTypes; kline-based del seed (confirmar apply).
- Actor granularity: 1 Actor por indicador.
