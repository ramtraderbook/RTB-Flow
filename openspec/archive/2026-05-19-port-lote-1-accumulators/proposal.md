# Proposal: Lote 1 Accumulators — Port to NautilusTrader

**Change name:** `port-lote-1-accumulators`
**Worktree:** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Master (READ-ONLY ref):** `C:\Users\ramir\Desktop\RTB-Flow-v1.0`
**Predecessor:** `port-cvd-nautilus` (Fase 1 — archived, byte-exact parity achieved)

---

## 1. Intent

### Problem
Fase 1 validated **one** indicator (CVD) on the Actor-wrapping-Calculator pattern. Fase 2 must scale that pattern to ~80 indicators across Módulos 3.0 / 3.1 / 3.2 without losing byte-exact parity. Doing all 80 in one shot is reckless; doing them one-by-one is wasteful. Lote 1 is the **first batch** that exercises the pattern on a representative mix:

- A trivial CVD-sibling (Delta) — confirms template reuse with no surprises.
- A wall-clock-sensitive tracker (Aggressive) — exercises sim-time discipline beyond CVD.
- A bar-driven analyzer with large lookbacks (VolumeAnalyzer) — exercises bar-close pipeline.
- A soft-coupled consumer (TradeActivity) — exercises intra-Actor cross-calculator wiring.

### Why now
1. Fase 1 patterns are fresh; carry-forward fixes (S2, W5, W1) need to land before they age.
2. The Lote 1 mix forces every Lote 2+ design question (wall-clock, bar pipeline, cross-calc deps) early, where the blast radius is 4 indicators, not 80.
3. NetPositionTracker — the only Lote 1 candidate that **doesn't fit** — is explicitly deferred to unblock the rest.

### Success
- 4 indicators producing byte-exact output vs master on synthetic + 1 real day post-warmup.
- `time.time()` provably never fires in the AggressiveOrderTracker handler path.
- CVD's 3 carry-forward items (publish_data, data_dir injection, history-field parity) closed.
- `git diff master -- backend/` empty. Worktree-only changes.
- Lote 2 onboarding requires zero rework of Lote 1 Actor scaffolding.

---

## 2. Scope

### In-scope (4 indicators, 3 Actors)

| # | Indicator | Actor | Module | Effort |
|---|---|---|---|---|
| 1 | DeltaCalculator | `DeltaActor` | orderflow | S (~2–3h) |
| 2 | AggressiveOrderTracker | `AggressiveOrderTrackerActor` | orderflow | M (~4–5h) |
| 3 | VolumeAnalyzer | `GeneralAccumulatorsActor` (shared) | general | M (~3–4h) |
| 4 | TradeActivityAnalyzer | `GeneralAccumulatorsActor` (shared) | general | M (~3–4h) |

Plus the **3 CVD carry-forward fixes** applied to `CVDActor` and its parity test in the same change.

### Carry-forward fixes from Fase 1 (in scope here)
1. **SUGGESTION-2 (CVD verify):** add `publish_data(snapshot)` on the Nautilus message bus alongside registry write. Apply to CVDActor AND every new Lote 1 Actor as the canonical pattern.
2. **WARNING-5 (CVD verify):** replace hardcoded `data_dir` Windows path with config injection (env var or actor config kwarg). Apply to CVDActor AND every new Actor that loads warmup parquet (Delta, GeneralAccumulators).
3. **WARNING-1 (CVD verify):** extend CVD parity test to validate `cvd_history_{tf}` field, and adopt this as the parity-test standard. New tests MUST validate `delta_history_{tf}`, full `_history{tf}` deque content for VolumeAnalyzer, and full `_buffers{tf}.history` for TradeActivity.

### Out-of-scope (explicit)
- **NetPositionTracker** — async REST polling, no backtest replay path. Deferred to Lote 2+ with dedicated design (historical ratio parquet feed or live-only DataProvider).
- Signal Engine integration.
- Frontend.
- Módulo 3.2 (Depth) — Lote 3+.
- `strict_warmup` config knob — deferred to Fase 6 (live). Lote 1 keeps graceful warmup + WARNING.
- Performance optimization. Measure per-Actor cost; only optimize if any single indicator > 5s on the 2026-03-10 parity day.
- CVDCalculator copy-drift CI lint (deferred again; logged on carry-forward list).
- Quarterly/weekly reset fallback — Fase 6.

---

## 3. Approach

### 3.1 Architectural decision — Actor granularity

**Decision: Option (B) — one Actor per Calculator for standalone indicators; one combined Actor for tightly-coupled Calculators.**

Concretely for Lote 1:
- `DeltaActor` — standalone (1 Calculator).
- `AggressiveOrderTrackerActor` — standalone (1 Calculator).
- `GeneralAccumulatorsActor` — **combined**, wraps both `VolumeAnalyzer` and `TradeActivityAnalyzer`.

#### Why this hybrid, not pure (A) or pure (B)

Pure (A) "one-Actor-per-Calculator-always" forces `TradeActivityAnalyzer` to read `volume_{tf}_percentile` from `RegistryAdapter` every bar close. That adds:
- **Ordering risk** — the volume Actor must publish before the trade-activity Actor reads, same bar close, same instant. Nautilus does not guarantee handler ordering across Actors subscribed to the same Bar.
- **Warmup coordination** — TradeActivity stays in degraded mode (vol_divergence=None) until VolumeAnalyzer warms up, AND until the bar closes that publishes the first percentile. Two-phase warmup across Actors is a new failure mode we don't need.
- **Token cost on the message bus** — percentile crosses Actor boundary as serialized data every bar close, ×5 TFs.

Pure (B) "one giant Actor" loses the property that broke CVD parity bugs cheaply — small surface per Actor, focused test harness.

The hybrid keeps standalone Calculators in their own Actor (preserving CVD precedent and isolated test surface) and only co-locates when there is an **actual shared input or cross-calc read inside the same bar close** — which is exactly the VolumeAnalyzer → TradeActivity coupling. Net: 3 Actors for 4 indicators in Lote 1; for the ~80-indicator endgame this scales to "roughly one Actor per Calculator, fused only where coupling demands it" — not 80 Actors and not 3 monoliths.

**Rule for Lote 2+:** co-locate Calculators in one Actor **iff** one reads another's output within the same on_bar callback. Otherwise, separate Actors.

### 3.2 Implementation outline

For each indicator:

1. **Copy Calculator verbatim** from master into `backend_nautilus/indicators/{general|orderflow}/<name>.py`. Header comment with source commit hash + path. Local `TIMEFRAMES` dict re-import from `backend_nautilus.config`.
2. **Build Actor** following the CVDActor template:
   - `on_start`: subscribe `TradeTick` (+ `Bar` for snapshot/bar-driven indicators), schedule daily reset `TimeEvent` (Delta only).
   - `on_trade_tick`: derive `now_s = tick.ts_event / 1e9`, route into Calculator.
   - `on_bar`: drive bar-close updates (VolumeAnalyzer.update_bar, TradeActivity.update_bar, Aggressive.snapshot_rolling_window).
   - `_publish`: explode snapshot into flat registry keys; **also** `self.publish_data(snapshot)` on the message bus.
   - Warmup in `on_start`: load klines parquet via injected `data_dir`, call `seed_from_klines` per TF, on miss → WARNING + zero-init.
3. **Wall-clock audit** (Aggressive only): every Calculator method call passes `now_ts_s` from sim-time. A handler-level test (see §4) verifies no fallback fires.
4. **Parity test** per indicator: synthetic byte-exact + real 2026-03-10 day post-warmup, validating every published key **including** the full history field.

### 3.3 Carry-forward fixes — concrete

- Add `publish_data(snapshot)` call to existing `CVDActor._publish_to_registry` (or its successor) and include it in Lote 1 Actor template from line one.
- Add `data_dir: str | Path` to CVDActor + Lote 1 Actor `__init__` configs; default reads from env var `RTB_DATA_DIR`; warmup paths derived from that.
- Extend `test_cvd_actor_parity.py` to assert `cvd_history_{tf}` matches master deque content for all 5 TFs. Lote 1 parity tests follow the same shape from day one.

### 3.4 Rationale alternatives considered

- **Port NetPositions in Lote 1 anyway**: rejected. The REST-polling shape doesn't share template with the other 3; building a parquet-replay layer for one indicator is wasted scaffolding if it turns out Lote 2 surfaces a better generalization (e.g., reusing it for OI history).
- **Skip the carry-forward fixes; do them in a separate change**: rejected. They are template-shaping fixes; merging them into Lote 1 ensures the 3 new Actors don't replicate the same defects.
- **Use one Actor per Module (3 total: orderflow, general, depth)** like the old `OrderFlowModule`: rejected. That trades the CVD precedent for the old monolith pattern and loses isolated test surfaces. The hybrid above keeps the per-Calculator default and fuses only on real coupling.

---

## 4. Acceptance criteria

- All published keys byte-exact on synthetic input for each of the 4 indicators (max diff = 0).
- Max float deviation `< 1e-9` on 2026-03-10 post-warmup, every key, every TF.
- **Wall-clock leak test:** `AggressiveOrderTrackerActor` handler path verified to never invoke `time.time()` (monkeypatch + assert never-called).
- Full-history fields (`delta_history_{tf}`, VolumeAnalyzer `_history{tf}`, TradeActivity `_buffers{tf}.history`) validated in their parity tests.
- CVDActor enhanced: `publish_data(snapshot)` emitted, `data_dir` injected via config, parity test extended with `cvd_history_{tf}`.
- `git diff master -- backend/` empty.
- Wall-clock effort ≤ 4 days (~16h).

---

## 5. Risks (3, each with mitigation)

| # | Risk | Likelihood | Mitigation |
|---|---|---|---|
| R1 | **AggressiveOrderTracker wall-clock leak slips through** — one of 4 methods called without `now_ts_s`, parity holds on first day but drifts on multi-day runs. | Medium | Monkeypatch-based handler test asserts `time.time` never invoked. Parity test runs over a day boundary (≥ 36h slice spanning 2026-03-10 00:00 UTC). |
| R2 | **VolumeAnalyzer warmup parquet mismatch** — klines resampled from 1m parquet ≠ Binance kline `volume` for the target TF, causing off-by-epsilon parity on day 1 post-warmup. | Medium | Parity test asserts identity of `_history{tf}` deque content vs master after `seed_from_klines`, before any live ticks. Catches resampling drift before tick replay. |
| R3 | **`delta_history_{tf}` and similar large-list payloads** explode RegistryAdapter / message-bus serialization cost beyond budget. | Low–Medium | Measure per-Actor publish latency in parity test. If any single Actor > 5s on the 2026-03-10 day, evaluate truncating or skipping history keys in the RegistryAdapter (escalate before optimizing). |

---

## 6. Carry-forward to Lote 2+

- **NetPositionTracker** port — async REST polling. Needs separate design for historical ratio replay (parquet feed or live-only DataProvider).
- **Per-indicator perf profiling** — Lote 1 measures total; Lote 2 must break down per Actor.
- **CVDCalculator copy-drift CI lint** — deferred again. Becomes blocking when Lote 3 lands more Calculator copies.
- **`strict_warmup` config knob** — Fase 6 (live).
- **Quarterly/weekly reset in-handler fallback** — Fase 6.
- **Cross-Actor coupling rule** validated: any future Calculator whose `update_*` signature reads another Calculator's output → co-locate in the same Actor.

---

## 7. Next phases

- `sdd-spec` and `sdd-design` can run in parallel.
- Spec: enumerate published keys per indicator + parity / wall-clock test contracts.
- Design: Actor class skeletons, warmup coordinator pattern, RegistryAdapter behavior for large-list payloads.
