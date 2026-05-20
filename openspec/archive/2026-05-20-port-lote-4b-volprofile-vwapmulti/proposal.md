# Proposal: Lote 4b — VolumeProfile + VWAPMultiperiod (Fase 2 Nautilus port)

- **Change name**: `port-lote-4b-volprofile-vwapmulti`
- **Phase**: SDD propose
- **Artifact store**: hybrid (engram + openspec)
- **Worktree (write here)**: `C:\Users\ramir\Desktop\RTB-Flow-nautilus`
- **Master (read-only)**: `C:\Users\ramir\Desktop\RTB-Flow-v1.0`

---

## 1. Intent

### Problem
Fase 2 of the Nautilus migration is porting the master indicator modules (3.0/3.1) to
standalone NautilusTrader Actors that wrap the **unchanged** master calculators. Lote 4a
shipped 15 indicators (CVD, Delta, Footprint, VWAP-session, PriceLevels, ...). Lote 4b is the
**two heaviest remaining 3.0 indicators**: `MultiPeriodVWAPCalculator` (568L, 44 keys) and
`VolumeProfileCalculator` (981L, 5 classes, ~60 keys including naked-VPOC lists).

Both calculators were written for **live**: they bootstrap via `async initialize(rest_client)`
(REST fetch) and use `datetime.now()` in their warmup paths. Neither can be seeded in a
deterministic backtest without an offline, sim-time-only seed path. They also depend on **1h
and 5m kline aggregations** that do not yet exist in `backend_nautilus/data/` — only
`aggregate_klines_1d()` exists (from Lote 4a). Without these helpers, neither Actor can reach
byte-exact parity with master.

### Why now
- These are the last two big 3.0 calculators. Closing them unblocks Lote 5 cleanup
  (`oi_signals`, `liquidations`, and `level_rejection` — the latter is **already** unblocked by
  FootprintActor from Lote 3; see §6).
- The 1h/5m helpers are reusable infrastructure that later lotes will need.
- The FIDELITY rule (CLAUDE.md CORE) demands backtest == live. A live-only `async initialize()`
  with `datetime.now()` is a fidelity hole until we replace it with a deterministic seed.

### Success looks like
- VwapMultiperiodActor + VolumeProfileActor publish the **same registry keys** as master
  (44 + ~60), byte-exact on synthetic data, and `< 1e-9` on a real day (2026-03-10).
  VolumeProfile VPOC/VAH/VAL are **byte-exact** ($10 grid, integer-bin algorithm).
- `aggregate_klines_1h()` + `aggregate_klines_5m()` exist, tested for aggregation correctness
  and the I-8 replay boundary.
- A **wall-clock HARD GATE** test proves all 11 `datetime.now()` leak sites in vwap_multiperiod
  (and the 2 in volume_profile) are dead paths in Actor context.
- `git diff master -- backend/` is **empty** (master untouched — INVIOLABLE).
- Each Actor runs `< 5s` over the harness slice (or the for-loop harness limit is documented).

---

## 2. Scope

### In scope
1. **Shared kline helpers (PREREQUISITE / BLOCKER)** in `backend_nautilus/data/`:
   - `aggregate_klines_1h()` and `aggregate_klines_5m()`.
   - **Decision: ONE generic `aggregate_klines(data_dir, replay_start_ms, interval_ms, symbol)`**
     plus three thin named wrappers (`aggregate_klines_1d/1h/5m`) that call it. See §5.1.
2. **VwapMultiperiodActor** (effort **M**): wraps `MultiPeriodVWAPCalculator` (copied
   ZERO-edit, or import-only edit). Synchronous seed method replaces `async initialize()`.
   `update_daily()` is **never** invoked in Actor (documented rollover deviation).
3. **VolumeProfileActor** (effort **L**): wraps `VolumeProfileCalculator` (copied ZERO-edit).
   Multi-source seed (1d + 1h + 5m). NakedVPOCTracker starts empty (no SQLite in backtest).
   Inline bar-boundary detection via the calculator's own `update_trade()` (already boundary-aware).
4. **Tests**: per-Actor parity (synthetic byte-exact + real-day), helper aggregation + I-8
   boundary, the wall-clock HARD GATE.

### Out of scope (explicit)
- `level_rejection`, `oi_signals`, `liquidations` → Lote 5. (level_rejection is **already**
  unblocked; it may be done in Lote 5, NOT here.)
- Fixing the weekly/monthly rollover gap for backtests > 30 days → documented deviation,
  candidate for Fase 6.
- SQLite persistence of closed bars / naked VPOCs → live-only; entirely skipped in Actor.
- VolumeProfile depth (mode `full`) — not relevant; VP is trade+kline based.
- Any edit under `backend/` in master.
- WebSocket / frontend wiring of these keys (backtest-only consumption for now).

---

## 3. Approach (per work-unit, with rationale)

### WU-1: Generic kline helper + named wrappers
Mirror `klines_1d.py`'s proven structure (concat parquet → `astype int64` → `key = open_time //
interval_ms` → groupby → OHLCV agg → I-8 filter → sorted ASC). Parameterize the interval.
- **I-8 boundary, generalized**: include a bucket iff `(bucket_key + 1) * interval_ms <=
  replay_start_ms` (the full bar closed strictly before replay). The 1d helper hard-codes
  `86_400_000`; the generic one takes `interval_ms`.
- Rationale: DRY — three identical 30-line functions diverging only by a constant is a
  maintenance trap. A single tested core + thin wrappers keeps the I-8 logic in **one** place,
  which is exactly where a subtle off-by-one would otherwise multiply.

### WU-2: VwapMultiperiodActor
- Standalone `Actor` (mirror `vwap_actor.py`): `__init__(registry, data_dir, replay_start_ms)`,
  `on_start()` seeds then `subscribe_trade_ticks`, `on_trade_tick()` → `update_with_trade(...,
  trade_timestamp_ms=sim_ts_ms)` + throttled `get_indicators()` publish (250ms sim-time).
- **No `on_bar` / `update_daily`** — the calculator's semiannual/annual deques are fully seeded
  at start and the rollover logic is live-only. This is the documented deviation.
- **Synchronous seed method** (replaces `async initialize()`): see §5.2.

### WU-3: VolumeProfileActor
- Standalone `Actor`. `on_start()` runs the 5-step seed (recipe in §5.3), then
  `subscribe_trade_ticks`. `on_trade_tick()` → `update_trade(trade_dict)` (the calculator
  already detects 4h/1D/1W boundaries internally via `_period_start_ms` / `_week_start_ms`),
  then throttled `get_indicators()` publish.
- **No SQLite**: `load_history()` is never called; the return value of `update_trade()`
  (`closed_bars` / `new_naked_vpocs` for persistence) is simply discarded.
- NakedVPOCTracker starts empty and accumulates from replay bar-closes — live-equivalent to
  first boot without DB.
- Bar-close boundary detection: **already inside the calculator** — the Actor does NOT
  reimplement boundaries (unlike `bar_stats_actor`). It just feeds trades. Confirmed in
  `_update_trade_tf()` (master lines 733-769). See §5.4.

### WU-4: Tests + HARD GATE
- Parity harness: old-calc and Actor seed from the **same helper outputs** → R1 parity by
  construction. Drive both with the same trade stream; assert key-by-key equality.
- HARD GATE: monkeypatch `datetime.now` (and `time.time` where relevant) to `raise`, run the
  vwap_multiperiod Actor over a `>= 36h` slice, assert correct output → proves the 11 leaks dead.

---

## 4. Effort & granularity

| Component | Effort | Why |
|---|---|---|
| `aggregate_klines(interval_ms)` + 1h/5m wrappers | S | Mechanical mirror of klines_1d; one I-8 generalization |
| VwapMultiperiodActor | M | Pure-math calc; complexity is the sync seed + sentinel handling |
| VolumeProfileActor | L | 5-source seed, 5 internal classes, empty-naked semantics, ~60 keys |

**Actor granularity (confirmed)**: ONE Actor per indicator, each wrapping its **full**
Calculator. No splitting sub-calculators into separate Actors — they share state
(`_tap`, accumulators, deques) and must publish atomically.

---

## 5. Key decisions (opinionated)

### 5.1 — Generic helper vs per-interval files → **GENERIC + thin wrappers**
**Decision**: `aggregate_klines(data_dir, replay_start_ms, interval_ms, symbol="btcusdt")` as the
single implementation in a new `backend_nautilus/data/klines.py`; `aggregate_klines_1h` and
`aggregate_klines_5m` are 2-line wrappers. Leave `aggregate_klines_1d` as-is (already shipped,
Lote 4a ZERO-edit promise) but optionally have it delegate in a follow-up — **do NOT** refactor
the 1d helper in this lote to avoid touching a verified file.
**Justification**: three near-identical I-8 implementations is the kind of duplication that
silently rots — an off-by-one in the boundary would have to be fixed in three places. One tested
core keeps the boundary invariant singular. The wrapper names preserve readable call sites.
**Tradeoff**: a generic function is slightly less greppable by interval; mitigated by named
wrappers that grep cleanly.

### 5.2 — VwapMultiperiod synchronous seed → replace `async initialize()`
**Decision**: implement `seed_from_klines(klines_1h: list, klines_1d: list)` on the **Actor**
(not the calculator — keep the calc ZERO-edit) that reproduces `initialize()` arithmetic exactly:
- Weekly: `klines_1h[-168:]` → compute `pv_w`, `v_w`, `pv2_w` with TP=`(h+l+c)/3`; set
  `_cum_pv_weekly`, `_cum_v_weekly`, `_cum_pv2_weekly`, `vwap_weekly = round(pv_w/v_w, 2)`.
- Monthly: all 720 `klines_1h` → same three accumulators (`_cum_*_monthly`), `vwap_monthly`.
- Semiannual/annual: build `{tp, volume, tp_sq_v}` dicts from `klines_1d`, populate
  `_klines_annual` (365) and `_klines_semiannual` (last 180), then call the calc's own
  `_calc_deque_with_sd()` to fill `vwap_semiannual/_sd_semiannual` and `vwap_annual/_sd_annual`.
- **Set `_weekly_start` and `_monthly_start` to a NON-NULL sentinel** (e.g. the seed's last
  kline timestamp as a UTC datetime). This matters: `update_with_trade()` only accumulates into
  weekly/monthly **if those starts are not None** (master lines 331, 344). A null sentinel would
  silently freeze the trade-based VWAPs. The sentinel value itself is irrelevant to output (only
  used by `update_daily`, which never runs).
**Justification**: the calc must reach the exact post-`initialize()` state via sim-time-only
inputs. Putting the seed on the Actor honors the ZERO-edit copy discipline that Lote 4a
established and that `git diff master` enforces.
**Accepted deviation**: weekly/monthly never roll over during backtest (no `update_daily`).
For runs > 30 days the "monthly" window over-accumulates. Cosmetic for signals; documented.

### 5.3 — VolumeProfile multi-source seed (exact)
```
on_start():
  k1d = aggregate_klines_1d(data_dir, replay_start_ms)   # REUSE
  k1h = aggregate_klines_1h(data_dir, replay_start_ms)   # NEW
  k5m = aggregate_klines_5m(data_dir, replay_start_ms)   # NEW
  vp.update_from_klines_1d(k1d)         # 6M(last 180) + 1Y(last 365)
  vp.update_from_klines_1h(k1h[-720:])  # 1M
  vp.seed_trade_based("4h", k5m[-48:])  # 4h current bar
  vp.seed_trade_based("1D", k1h[-24:])  # 1D current bar
  vp.seed_trade_based("1W", k1h[-168:]) # 1W current bar
  # NakedVPOCTracker empty, NO SQLite
```
Confirmed against master: `update_from_klines_1d` slices `[-180:]`/`[-365:]` internally (lines
795-796), `seed_from_klines` uses `(h+l+c)/3` → `_bucket()` → 50/50 buy/sell split (lines
221-233). Byte-exact parity is achievable because VP bins on a fixed $10 grid (integer-stable).

### 5.4 — VolumeProfile bar-close boundary detection → **inside the calculator, not the Actor**
**Decision**: the Actor does NOT detect 4h/1D/1W boundaries. It feeds every trade to
`vp.update_trade(trade_dict)`; the calculator's `_update_trade_tf()` already handles
period/week rollover (`_period_start_ms`, `_is_new_week`, `on_bar_close()`). 1M/6M/1Y are
kline-rebuilt at seed and not advanced intra-backtest (live advances them on daily REST close,
which the Actor skips — same class of accepted deviation as VwapMulti, but here it only affects
the **current** profile freshness, not historical bins).
**Confirm**: yes — single Actor, boundaries internal. This is simpler and safer than mirroring
`bar_stats_actor`'s external boundary detection, and it preserves the ZERO-edit copy.

### 5.5 — Parity reference → same helper outputs (R1 by construction)
Both master-calc and Actor seed from the identical `aggregate_klines_*` lists and the identical
replayed trade stream. Therefore parity is structural, not coincidental. VolumeProfile
VPOC/VAH/VAL must be **byte-exact** (integer grid). VWAP values are `round(_, 2)` so byte-exact
on synthetic and `< 1e-9` on real-day.

### 5.6 — Wall-clock HARD GATE
Monkeypatch `datetime.now` → `raise RuntimeError`. Drive the vwap_multiperiod Actor over a
`>= 36h` trade slice (crosses enough taps to exercise `is_active`/`check_tap`). If any of the 11
leak sites were live, the test would raise. Green = all dead. Repeat a lighter gate for
volume_profile's 2 leaks (508 `get_nearest`, 927 `_calc_age_days`).

---

## 6. Correction to a prior assumption (important)

The Lote 4a archive (engram #1056) states 4b's volume_profile "completa unblock de
level_rejection". **This is wrong** and the explore (#1058) corrects it: `level_rejection`
consumes `naked_vpoc_nearest_{above|below}_{tf}` which are published by the **footprint**
NakedVPOCTracker (orderflow, already ported in Lote 3). VolumeProfileCalculator publishes a
**separate** naked-VPOC system (`naked_vpoc_daily_tap`, `naked_vpoc_nearest` dict) that
level_rejection does **not** read. **Lote 4b does NOT unblock level_rejection.** This proposal
treats that as settled — do not re-investigate.

---

## 7. Acceptance criteria

- All keys byte-exact on synthetic per indicator (44 vwap-multi + ~60 VP).
- `< 1e-9` on real day 2026-03-10 per indicator; VP VPOC/VAH/VAL **byte-exact**.
- Wall-clock HARD GATE GREEN (vwap_multiperiod 11 leaks proven dead; VP 2 leaks dead).
- `aggregate_klines_1h` + `aggregate_klines_5m` tested (aggregation correctness + I-8 boundary).
- `git diff master -- backend/` empty.
- `< 5s` per Actor over harness slice, or the for-loop harness limit documented.

---

## 8. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Null `_weekly_start`/`_monthly_start` sentinel silently freezes trade-based VWAPs (master gates accumulation on `is not None`). | Set both to a NON-NULL UTC datetime in the seed; assert `vwap_weekly`/`vwap_monthly` advance after first trade in the parity test. |
| Generic `aggregate_klines` I-8 off-by-one for sub-daily intervals (5m/1h bucket boundary vs daily). | Generalize boundary as `(key+1)*interval_ms <= replay_start_ms`; add explicit boundary test per interval (a bar straddling replay_start_ms must be excluded). |
| Empty NakedVPOCTracker yields `None`/`False` naked keys for early backtest hours → strategy conditions misfire. | Documented as live-equivalent (first boot without DB). Parity test seeds replay long enough to populate at least one daily naked VPOC, asserting equality with master's empty-start path. |

---

## 9. Carry-forward

- **Lote 5**: `level_rejection` (already unblocked — can be done now), `oi_signals`, `liquidations`.
- **Fase 6 (optional)**: fix VwapMultiperiod weekly/monthly rollover for backtests > 30 days
  (documented deviation here).

---

## 10. Next recommended phases
`sdd-spec` and `sdd-design` can run **in parallel** (both read this proposal).
