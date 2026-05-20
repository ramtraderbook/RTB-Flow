# Spec — Fase 2 Lote 4b (port-lote-4b-volprofile-vwapmulti)

**Escrito INLINE por el orquestador** (sub-agentes sin créditos). Basado en explore (engram 1058) + proposal (engram 1059).

## Componentes
1. Helper genérico `aggregate_klines(data_dir, replay_start_ms, interval_ms)` + wrappers `aggregate_klines_1h` / `aggregate_klines_5m`.
2. `VwapMultiperiodActor` — wraps MultiPeriodVWAPCalculator (48 keys).
3. `VolumeProfileActor` — wraps VolumeProfileCalculator (5 clases, ~60 keys).

---

## Functional Requirements

### Helper (FR-K)
- **FR-K-1**: `aggregate_klines(data_dir, replay_start_ms, interval_ms)` agrupa klines_1m por `open_time // interval_ms`; OHLCV = open(first), high(max), low(min), close(last), volume(sum).
- **FR-K-2**: I-8 boundary — solo buckets que cierran ESTRICTAMENTE antes de replay_start: `(bucket_idx + 1) * interval_ms <= replay_start_ms`.
- **FR-K-3**: wrappers `aggregate_klines_1h` (interval=3_600_000), `aggregate_klines_5m` (interval=300_000). `klines_1d.py` queda INTACTO (promesa zero-edit de Lote 4a).
- **FR-K-4**: salida ordenada por open_time ascendente; mismo dict-shape que klines_1d.

### VwapMultiperiodActor (FR-VM) — 48 keys exactas
- **FR-VM-1**: keys publicadas (de get_indicators):
  - Values (4): `vwap_weekly/monthly/semiannual/annual`
  - Deviations (4): `vwap_{p}_dev`
  - Positions (4): `vwap_{p}_position`
  - SD bands (16): `vwap_{p}_{1,2}sd_{upper,lower}` para p in {weekly,monthly,semiannual,annual}
  - Taps (4): `vwap_{p}_tap`
  - Band taps (16): `vwap_{p}_{1,2}sd_{upper,lower}_tap`
- **FR-VM-2**: sync seed en el Actor (calc zero-edit) reproduce initialize(): weekly de klines_1h[-168:], monthly de klines_1h[-720:], semiannual/annual de klines_1d (180/365) vía `_calc_deque_with_sd()`.
- **FR-VM-3**: `_weekly_start` y `_monthly_start` se setean a datetime UTC NON-NULL (sino get_indicators congela trade-based VWAPs — gate en `is not None`).
- **FR-VM-4**: `update_daily()` NO se llama (usa datetime.now + REST). Deviación documentada: rollover weekly/monthly no ocurre en backtest >30d.
- **FR-VM-5**: tap cooldown 300s vía sim-time (`now_s` del tick), no wall-clock.

### VolumeProfileActor (FR-VP)
- **FR-VP-1**: keys por TF (4h/1D/1W trade-based + 1M/6M/1Y kline-based): `vpoc_{tf}`, `vah_{tf}`, `val_{tf}`, `{vpoc,vah,val}_{tf}_position`, `{vpoc,vah,val}_{tf}_tap`.
- **FR-VP-2**: naked VPOC: `naked_vpocs_{daily,weekly,monthly}` (lists), `naked_vpoc_{daily,weekly,monthly}_tap` (bools), `naked_vpoc_nearest` (dict).
- **FR-VP-3**: 5-source seed en on_start: `update_from_klines_1d` (6M/1Y), `update_from_klines_1h(k1h[-720:])` (1M), `seed_trade_based("4h", k5m[-48:])`, `seed_trade_based("1D", k1h[-24:])`, `seed_trade_based("1W", k1h[-168:])`.
- **FR-VP-4**: NakedVPOCTracker arranca VACÍO (sin SQLite en backtest). Keys naked None/False al inicio (equivalente a boot live).
- **FR-VP-5**: VPOC/VAH/VAL byte-exact (grid discreto, sin tolerancia float).

---

## Non-Functional Requirements
- **NFR-1**: byte-exact synthetic por indicador.
- **NFR-2**: < 1e-9 real-day (2026-03-10); VolumeProfile VPOC/VAH/VAL byte-exact.
- **NFR-3 (HARD GATE wall-clock)**: monkeypatch `time.time` Y `datetime.now` → raise; ambos Actors producen output correcto sobre slice ≥36h. Prueba que los 11 leaks de vwap_multiperiod (163,180,210,246,327,363,399,420,426,446,471) + 2 de volume_profile (508,927) son dead en contexto Actor.
- **NFR-4**: `git diff master -- backend/` vacío.
- **NFR-5**: < 5s por Actor (o documentar límite del for-loop harness como Lotes previos).

---

## Test Scenarios (Given/When/Then)

### aggregate_klines
- SCEN-K-1: agregación 1h correcta (OHLCV de 60×1m).
- SCEN-K-2: agregación 5m correcta (OHLCV de 5×1m).
- SCEN-K-3: I-8 boundary — bucket que straddlea replay_start se EXCLUYE.
- SCEN-K-4: último bucket parcial se excluye si no cierra antes de replay_start.

### VwapMultiperiod
- SCEN-VM-1: synthetic byte-exact (48 keys) vs old-calc seeded igual.
- SCEN-VM-2: real-day 2026-03-10 < 1e-9.
- SCEN-VM-3: sync seed reproduce initialize() — vwap_weekly/monthly/semiannual/annual matchean old-calc post-seed.
- SCEN-VM-4: **_weekly_start/_monthly_start NON-NULL** → vwap_weekly avanza con trades (NO congelado). Test que falla si quedan None.
- SCEN-VM-5: SD bands parity.
- SCEN-VM-6: **HARD GATE wall-clock** — monkeypatch time.time+datetime.now raise, ≥36h slice, output correcto.

### VolumeProfile
- SCEN-VP-1: synthetic byte-exact.
- SCEN-VP-2: real-day 2026-03-10; VPOC/VAH/VAL byte-exact.
- SCEN-VP-3: 5-source seed correcto (cada TF profile matchea old-calc seeded igual).
- SCEN-VP-4: naked VPOC lists element-wise.
- SCEN-VP-5: NakedVPOCTracker empty start (naked keys None/False al inicio, se pueblan tras bar closes).
- SCEN-VP-6: **HARD GATE wall-clock**.

## Edge cases
- VwapMulti: sentinel null start (debe ser non-null).
- VolumeProfile: empty NakedVPOCTracker temprano (live-boot-equivalent).
- aggregate_klines: straddle de boundary, bucket parcial.
- backtest >30d: rollover deviation (documentada).
