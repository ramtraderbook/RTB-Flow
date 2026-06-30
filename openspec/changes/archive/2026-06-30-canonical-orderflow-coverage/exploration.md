# Exploration: canonical-orderflow-coverage

## Current State

### Nautilus Actor Coverage Matrix

**Already ported to Nautilus (actors present in `backend_nautilus/indicators/`):**

| Módulo | Actor/Calculator | Nautilus File | Parity Test | Status |
|--------|-----------------|---------------|-------------|--------|
| 3.0 General | OHLCV | `general/ohlcv_actor.py` | `test_ohlcv_parity.py` | ✅ |
| 3.0 General | BarStats | `general/bar_stats_actor.py` | `test_bar_stats_parity.py` | ✅ |
| 3.0 General | VWAP | `general/vwap_actor.py` | `test_vwap_parity.py` | ✅ |
| 3.0 General | VWAP MultiPeriod | `general/vwap_multiperiod_actor.py` | `test_vwap_multiperiod_parity.py` | ✅ |
| 3.0 General | VolumeProfile | `general/volume_profile_actor.py` | `test_volume_profile_parity.py` | ✅ |
| 3.0 General | PriceLevels | `general/price_levels_actor.py` | `test_price_levels_parity.py` | ✅ |
| 3.0 General | OI Tracker | `general/oi_tracker_actor.py` | `test_oi_tracker_parity.py` | ✅ |
| 3.0 General | Volume+TradeActivity | `general/general_accumulators_actor.py` | `test_general_accumulators_parity.py` | ✅ |
| 3.1 OrderFlow | Delta | `orderflow/delta_actor.py` | `test_delta_parity.py` | ✅ |
| 3.1 OrderFlow | CVD | `orderflow/cvd_actor.py` | `test_cvd_parity.py` | ✅ |
| 3.1 OrderFlow | Imbalance | `orderflow/imbalance_actor.py` | `test_imbalance_parity.py` | ✅ |
| 3.1 OrderFlow | Absorption | `orderflow/absorption_actor.py` | `test_absorption_parity.py` | ✅ |
| 3.1 OrderFlow | Aggressive | `orderflow/aggressive_actor.py` | `test_aggressive_parity.py` | ✅ |
| 3.1 OrderFlow | Trapped | `orderflow/trapped_actor.py` | `test_trapped_parity.py` | ✅ |
| 3.1 OrderFlow | Sweep | `orderflow/sweep_actor.py` | `test_sweep_parity.py` | ✅ |
| 3.1 OrderFlow | Footprint | `orderflow/footprint_actor.py` | `test_footprint_parity.py` | ✅ |
| 3.1 OrderFlow | LevelRejection | `orderflow/level_rejection_actor.py` | `test_level_rejection_parity.py` | ✅ |
| 3.1 OrderFlow | OI Signals | `orderflow/oi_signals_actor.py` | `test_oi_signals_parity.py` | ✅ |
| 3.3 Technical | TechnicalIndicators | `technical/technical_actor.py` | `test_technical_indicators.py` | ✅ |

**NOT ported to Nautilus (Batch 4 targets):**

| Módulo | Legacy File | Nautilus Status | YAML Usage |
|--------|------------|-----------------|------------|
| 3.0 General | `general/funding.py` | ❌ No actor | `funding_direction` (generator combinator) |
| 3.0 General | `general/net_positions.py` | ❌ No actor | `net_ls_ratio`, `net_trend_1h/4h`, `net_percentile_7d`, `net_divergence` (generator combinator + archetypes) |
| 3.1 OrderFlow | `orderflow/liquidations.py` | ❌ No actor | `liq_cascade_active` (12 YAMLs), `liq_short_volume`/`liq_long_volume` (2 YAMLs) — **Tier 2 blocked by nautilus_indicator_gate** |

### Producer/Consumer Contracts for Batch 4 Targets

#### LiquidationTracker (Legacy: `backend/indicators/orderflow/liquidations.py`)

**Producer keys** (from `get_all_indicators()`):
- Global: `liq_cascade_active`, `liq_cascade_direction`, `liq_cascade_volume`, `liq_cascade_count`, `liq_recent_list`
- Per-TF (×5 TFs): `liq_long_volume_{tf}`, `liq_short_volume_{tf}`, `liq_total_volume_{tf}`, `liq_long_count_{tf}`, `liq_short_count_{tf}`, `liq_total_count_{tf}`, `liq_long_value_usd_{tf}`, `liq_short_value_usd_{tf}`, `liq_total_value_usd_{tf}`, `liq_imbalance_pct_{tf}`, `liq_readiness_{tf}`, `liq_confidence_score_{tf}`, `liq_raw_dominant_{tf}`, `liq_raw_signal_{tf}`, `liq_raw_context_{tf}`, `liq_dominant_{tf}`, `liq_signal_{tf}`, `liq_severity_{tf}`, `liq_context_{tf}`, `liq_price_direction_{tf}`, `liq_bar_range_pct_{tf}`, `liq_events_per_min_{tf}`, `liq_above_avg_{tf}`, `liq_history_bars_{tf}`, `liq_window_label_{tf}`, `liq_percentile_ready_{tf}`, `liq_value_percentile_{tf}`, `liq_count_percentile_{tf}`

**Total: 5 global + 28×5 TFs = 145 keys**

**Consumer usage in YAMLs** (from grep):
- `liq_cascade_active` — used in 12 YAMLs (exit condition)
- `liq_short_volume` (with `timeframe: "5m"`) — `sweep_continuation_long.yaml` (optional)
- `liq_long_volume` (with `timeframe: "5m"`) — `sweep_continuation_short.yaml` (optional)

**Data source**: Binance `forceOrder` WebSocket stream (live-only, no historical REST). Legacy uses `LiquidationRecorder` to persist to Parquet.

**Critical porting constraint**: In backtest, the legacy module checks `has_liquidation_data` flag — if False, all liq_* keys are set to `None`. This means the Nautilus actor must also support an "absent data" mode where keys are published as `None` (or not published at all, with the registry returning `None`).

#### FundingTracker (Legacy: `backend/indicators/general/funding.py`)

**Producer keys** (from `update()`):
- `funding_rate_current`, `funding_rate_annualized`, `next_funding_time`, `next_funding_countdown_s`, `funding_direction`, `funding_trend`, `funding_hours_in_zone`, `funding_prev_settlement`, `funding_avg_recent`, `funding_history`

**Total: 9 scalar + 1 list = 10 keys**

**Consumer usage**:
- Generator combinator: `funding_direction` (archetype `smart_money_divergence`)
- No direct YAML usage found (generator creates YAMLs with it)

**Data source**: Binance `markPrice@1s` WebSocket stream. Samples every 30 min for 24h history. The `funding_rate` field changes slowly (every 8h settlement).

**Porting notes**: Simple tracker — no wall-clock leak risk. Nautilus actor would subscribe to `markPrice` data type and sample at 30-min sim-time intervals.

#### NetPositionTracker (Legacy: `backend/indicators/general/net_positions.py`)

**Producer keys** (from `poll()`):
- `net_ls_ratio`, `net_long_pct`, `net_short_pct`, `net_trend_1h`, `net_trend_4h`, `net_percentile_7d`, `net_divergence` (dict with `type`, `signal`, `ratio_change`, `price_change_pct`), `timestamp`

**Total: 6 scalar + 1 dict + 1 timestamp = 8 keys**

**Consumer usage**:
- Generator combinator: `net_divergence.signal`, `net_trend_1h`, `net_trend_4h`, `net_ls_ratio`, `net_percentile_7d`
- Generator archetype: `net_percentile_7d` (smart_money_divergence)
- No direct YAML usage (generator creates YAMLs with these)

**Data source**: Binance REST endpoint `/futures/data/topLongShortPositionRatio` — polled every 5 min. Requires `BinanceRESTClient`. Has `seed_from_history()` for 5m (8h) and 1h (7d) history.

**Porting notes**: REST polling is the main challenge. Nautilus actors typically subscribe to data streams, not poll REST. The actor would need a custom polling mechanism (similar to `OITracker` which already does REST polling in Nautilus via `oi_tracker_actor.py`). The `update_price()` dependency for divergence calculation needs the current trade price.

### Sweep/Trapped/Absorption/Imbalance — Current Definitions

#### SweepDetector

**Legacy** (`backend/indicators/orderflow/sweep.py`) and **Nautilus** (`backend_nautilus/indicators/orderflow/sweep.py`): **Nearly identical code**. Key differences:
- Nautilus version has `MissingSimTimeError` guards instead of wall-clock fallbacks
- Nautilus actor (`sweep_actor.py`) injects sim-time from `tick.ts_event` and `bar.ts_event`

**Definition**: Aggressive trades in 100ms window that cross ≥3 unique price levels with ≥0.05 BTC volume, with progressive price direction (BUY ascending, SELL descending). Score = volume × levels × range/10.

**Published keys (32 flat)**: `sweep_detected`, `sweep_direction`, `sweep_volume`, `sweep_price_range`, `sweep_levels`, `sweep_score`, `sweep_intensity`, `sweep_recent_list`, `sweep_count_{5m|15m|1h}`, `sweep_buy_{5m|15m|1h}`, `sweep_sell_{5m|15m|1h}`, `sweep_dominant_{5m|15m|1h}`, `sweep_percentile_{5m|15m|1h}`

**YAML consumer contract**:
- `sweep_detected` (bool) — required in `sweep_continuation_long/short.yaml`
- `sweep_direction` (string "UP"/"DOWN" or "BUY"/"SELL") — required in `sweep_continuation_long/short.yaml`

**⚠️ CONTRACT MISMATCH**: YAML expects `sweep_direction == "UP"` but the detector returns `"BUY"` or `"SELL"`. The `sweep_continuation_long.yaml` line 43 checks `value: "UP"` — this may be resolved by a mapping layer or may be a latent bug.

#### TrappedTraderDetector

**Legacy** (`backend/indicators/orderflow/trapped.py`) and **Nautilus** (`backend_nautilus/indicators/orderflow/trapped.py`): **Identical logic**. Key differences:
- Nautilus version drops `backend.config` import, defines TIMEFRAMES locally
- Nautilus version has `MissingSimTimeError` guard in `snapshot_window()`

**Definition**: Tracks significant volume clusters per $50 price bin per TF. When price moves away from a level by ≥TF-specific threshold (0.15%–1.00%), those traders are "trapped". Uses p75 intra-bar filter and rolling expiry.

**Published keys (16 per TF × 5 TFs = 80)**: `trapped_longs_active_{tf}`, `trapped_longs_count_{tf}`, `trapped_longs_volume_{tf}`, `trapped_longs_zones_{tf}`, `trapped_longs_nearest_{tf}`, `trapped_shorts_active_{tf}`, `trapped_shorts_count_{tf}`, `trapped_shorts_volume_{tf}`, `trapped_shorts_zones_{tf}`, `trapped_shorts_nearest_{tf}`, `trapped_longs_count_pct_{tf}`, `trapped_shorts_count_pct_{tf}`, `trapped_volume_pct_{tf}`, `trapped_severity_{tf}`, `trapped_dominant_{tf}`, `trapped_max_loss_pct_{tf}`

**YAML consumer contract**:
- `trapped_shorts_active` (bool, with `timeframe: "4h"`) — `trapped_squeeze_long/short.yaml`
- `trapped_longs_active` (bool, with `timeframe: "4h"`) — `trapped_squeeze_short.yaml`

#### AbsorptionDetector

**Legacy** (`backend/indicators/orderflow/absorption.py`) and **Nautilus** (`backend_nautilus/indicators/orderflow/absorption.py`): **Identical logic**. No wall-clock calls.

**Definition**: Per-bar analysis: |delta| ≥ P75 of recent history AND price doesn't move in the expected direction (within TF-specific tolerance 0.08%–0.80%). Cluster = ≥2 consecutive bars of absorption.

**Published keys (13 per TF × 5 TFs = 65)**: `absorption_buy_{tf}`, `absorption_sell_{tf}`, `absorption_percentile_{tf}`, `absorption_avg_delta_{tf}`, `absorption_buy_cluster_{tf}`, `absorption_sell_cluster_{tf}`, `absorption_buy_streak_{tf}`, `absorption_sell_streak_{tf}`, `absorption_buy_count_{tf}`, `absorption_sell_count_{tf}`, `absorption_buy_strength_{tf}`, `absorption_sell_strength_{tf}`, `absorption_active_{tf}`

**YAML consumer contract**:
- `absorption_sell_cluster` (bool, with `timeframe: "4h"`) — `absorption_fade_long.yaml`
- `absorption_buy_cluster` (bool, with `timeframe: "4h"`) — `absorption_fade_short.yaml`

#### ImbalanceCalculator

**Legacy** (`backend/indicators/orderflow/imbalance.py`) and **Nautilus** (`backend_nautilus/indicators/orderflow/imbalance.py`): **Identical logic**.

**Definition**: Per $10 price level, buy_vol/sell_vol ≥ 3:1 ratio = imbalance zone. Stacked = ≥3 adjacent levels with same-side imbalance. Diagonal = buy[n] vs sell[n+1] cross-level pressure. Dominant = one side exceeds other by ≥50%.

**Published keys (16 per TF × 5 TFs = 80)**: `imbalance_buy_count_{tf}`, `imbalance_sell_count_{tf}`, `imbalance_buy_percentile_{tf}`, `imbalance_sell_percentile_{tf}`, `imbalance_buy_zones_{tf}`, `imbalance_sell_zones_{tf}`, `imbalance_stacked_buy_{tf}`, `imbalance_stacked_sell_{tf}`, `imbalance_stacked_buy_count_{tf}`, `imbalance_stacked_sell_count_{tf}`, `imbalance_stacked_buy_zone_{tf}`, `imbalance_stacked_sell_zone_{tf}`, `imbalance_dominant_{tf}`, `imbalance_diagonal_buy_{tf}`, `imbalance_diagonal_sell_{tf}`, `imbalance_trend_{tf}`

**YAML consumer contract**: No direct YAML usage found (available via generator).

## Affected Areas

- `backend/indicators/orderflow/liquidations.py` — Legacy LiquidationTracker (667 lines). Source of truth for liq_* keys.
- `backend/indicators/general/funding.py` — Legacy FundingTracker (103 lines). Source of truth for funding_* keys.
- `backend/indicators/general/net_positions.py` — Legacy NetPositionTracker (295 lines). Source of truth for net_* keys.
- `backend/indicators/orderflow/module.py` — Legacy OrderFlowModule wires LiquidationTracker. ~1012 lines.
- `backend/indicators/general/module.py` — Legacy GeneralModule wires FundingTracker + NetPositionTracker. ~932 lines.
- `backend_nautilus/indicators/orderflow/` — Nautilus orderflow actors (10 actors, no liquidation actor).
- `backend_nautilus/indicators/general/` — Nautilus general actors (8 actors, no funding/net_positions actors).
- `backend_nautilus/registry/adapter.py` — Flat key registry used by all Nautilus actors.
- `backend_nautilus/registry/bridge.py` — Two-arg bridge for SignalEngine compatibility.
- `backend/generator/nautilus_indicator_gate.py` — Blocks liq_* and depth indicators from Nautilus Cribado.
- `backend/generator/combinator.py` — Uses net_divergence.signal, net_trend_1h/4h, net_ls_ratio, net_percentile_7d, funding_direction, liq_above_avg.
- `backend/generator/llm_designer/indicator_catalog.py` — Catalog filters for generator.
- `backend/generator/llm_designer/archetypes.py` — Uses net_percentile_7d in smart_money_divergence archetype.
- `backend/signals/strategies/*.yaml` — 12 YAMLs reference liq_cascade_active, 2 reference liq_short/long_volume.
- `backend_nautilus/tests/test_*_parity.py` — 29 parity tests exist. Missing: liquidation, funding, net_positions parity tests.
- `docs/BACKTEST_INDICATOR_TIERS.md` — Documents Tier 1/2/3 classification.
- `openspec/specs/actor-planner-parity/spec.md` — Quarantines strategies with liq_* or depth indicators.

## Approaches

### 1. **Incremental Actor Port + Alias Layer**

Port each missing component as a Nautilus actor, then add backward-compatible aliases in the registry adapter.

- **PR 1**: `LiquidationActor` — port LiquidationTracker to Nautilus actor pattern. Needs custom data source (Parquet from LiquidationRecorder in backtest, forceOrder stream in live). 145 keys.
- **PR 2**: `FundingActor` — port FundingTracker. Subscribe to markPrice data. 10 keys.
- **PR 3**: `NetPositionsActor` — port NetPositionTracker. REST polling (similar to OI Tracker pattern). 8 keys.
- **PR 4**: Coverage/semantics matrix document + parity tests for all three.
- **PR 5**: Alias layer for any renamed keys + update nautilus_indicator_gate to unblock liq_*.

**Pros**: Clean incremental delivery, each PR independently testable, preserves existing contracts.
**Cons**: More PRs (5), each needs individual parity validation.
**Effort**: Medium-High (5 PRs × ~200-350 lines each)

### 2. **Canonical Redesign + Port (Breaking)**

Redesign the indicator contracts for sweep/trapped/absorption/imbalance/liquidation/funding/net_positions with cleaner semantics, then port everything at once.

- Redefine key naming conventions (e.g., `liq_cascade_active` → `liquidation_cascade_active`)
- Unify severity/intensity scales across all indicators
- Add formal type contracts (TypedDict or dataclass for each indicator family)
- Single large PR with all actors + alias shims for old keys

**Pros**: Clean slate, consistent contracts, no legacy debt.
**Cons**: Breaking change affects all 12+ YAMLs, generator combinator, archetype catalog. High risk of fidelity regression. Single large PR exceeds 400-line budget.
**Effort**: High (1 PR, 800+ lines)

### 3. **Port-First, Redesign-Later (Recommended)**

Port the three actors with EXACT key compatibility (no renames), add parity tests, then do a separate canonical redesign pass for the semantics/contract cleanup.

- **PR 1** (~300 lines): `LiquidationActor` + `test_liquidation_parity.py` + unblock liq_* in nautilus_indicator_gate
- **PR 2** (~200 lines): `FundingActor` + `test_funding_parity.py`
- **PR 3** (~250 lines): `NetPositionsActor` + `test_net_positions_parity.py`
- **PR 4** (~300 lines): Coverage/semantics matrix doc + sweep_direction contract fix + formal indicator type definitions
- **PR 5** (~200 lines): Generator catalog updates + archetype validation + actor-planner-parity quarantine updates

**Pros**: Each PR under 400 lines, no breaking changes, incremental validation, fidelity preserved.
**Cons**: Two-pass approach (port then redesign), some rework if redesign changes keys.
**Effort**: Medium (5 PRs, ~250 lines each)

## Recommendation

**Approach 3: Port-First, Redesign-Later.** Rationale:

1. **Fidelity is inviolable.** Porting with exact key compatibility means existing parity tests (for sweep/trapped/absorption/imbalance) don't break, and new parity tests validate the three new actors against legacy behavior.
2. **Each PR fits the 400-line budget.** The largest PR (LiquidationActor) is ~300 lines including the actor, parity test, and gate update.
3. **liq_* unblocking is high-value.** Currently 12 YAMLs are blocked from Nautilus Cribado by the indicator gate. Unblocking them enables screening of liquidation-dependent strategies.
4. **The canonical redesign (sweep/trapped/absorption/imbalance contract cleanup) is a separate concern.** The current definitions work and have parity. Redesigning them while porting new actors increases risk unnecessarily.

### PR Slicing Detail

**PR 1: LiquidationActor** (~300 lines)
- `backend_nautilus/indicators/orderflow/liquidation.py` — ported LiquidationTracker calculator (copy from legacy with Nautilus isolation: drop `backend.config`, add local TIMEFRAMES, add `MissingSimTimeError` guards)
- `backend_nautilus/indicators/orderflow/liquidation_actor.py` — Actor wiring: subscribe to forceOrder-like data (or Parquet replay), publish 145 keys to registry
- `backend_nautilus/tests/test_liquidation_parity.py` — parity test comparing legacy vs Nautilus output on synthetic data
- Update `backend/generator/nautilus_indicator_gate.py` — remove `liq_` from `_UNSUPPORTED_INDICATOR_PREFIXES`
- Update `openspec/specs/actor-planner-parity/spec.md` — remove liq_* quarantine

**PR 2: FundingActor** (~200 lines)
- `backend_nautilus/indicators/general/funding.py` — ported FundingTracker calculator
- `backend_nautilus/indicators/general/funding_actor.py` — Actor wiring: subscribe to markPrice data, sample at 30-min sim-time intervals
- `backend_nautilus/tests/test_funding_parity.py` — parity test

**PR 3: NetPositionsActor** (~250 lines)
- `backend_nautilus/indicators/general/net_positions.py` — ported NetPositionTracker calculator
- `backend_nautilus/indicators/general/net_positions_actor.py` — Actor wiring: REST polling (similar to `oi_tracker_actor.py`), seed_from_history for warmup
- `backend_nautilus/tests/test_net_positions_parity.py` — parity test

**PR 4: Coverage Matrix + Contract Fixes** (~300 lines)
- `docs/ORDERFLOW_COVERAGE_MATRIX.md` — formal coverage/semantics matrix for all Módulos 3.0/3.1 indicators
- Fix `sweep_direction` contract mismatch (YAML expects "UP"/"DOWN", detector returns "BUY"/"SELL")
- Add formal indicator type definitions (TypedDict or documented contracts)

**PR 5: Generator + Planner Updates** (~200 lines)
- Update `backend/generator/combinator.py` — verify net_*, funding_* keys are correctly mapped
- Update `backend/generator/llm_designer/indicator_catalog.py` — ensure liq_* are included in catalog when available
- Update actor-planner-parity quarantine registry — remove liq_* quarantine
- Validate archetypes still reference correct indicator names

## Risks

- **Liquidation data source in Nautilus**: The legacy LiquidationRecorder writes Parquet files. The Nautilus actor needs to read these in backtest mode and subscribe to the forceOrder stream in live. This is a novel data path — no existing Nautilus actor reads Parquet-sourced events (they all use aggTrades/klines). May need a custom data loader.
- **Net positions REST polling fidelity**: The legacy `NetPositionTracker.poll()` uses `time.time()` for `ts_ms` — wall-clock leak. The Nautilus actor must use sim-time. But REST polling in backtest doesn't make sense (historical data doesn't exist for this endpoint). May need to pre-seed from historical Parquet (if available) or accept that net_* are `None` in backtest.
- **funding_rate data in backtest**: Similar to net_positions — the `markPrice@1s` stream is live-only. In backtest, funding data would need to come from a recorder or be `None`. The legacy module works in live because it subscribes to the stream; in backtest it would need recorded data.
- **sweep_direction contract**: The YAML expects `"UP"` but the detector returns `"BUY"`. This is either a latent bug (strategy never triggers) or there's a mapping layer I haven't found. Must investigate before PR 4.
- **liq_* unblocking impact**: Removing liq_* from the gate means strategies with liq_* conditions can now enter Cribado. If the LiqutationActor isn't running in Cribado mode (cache), those strategies will get `None` for liq_* keys — same as today's behavior for non-recorded data. Need to verify the gate behavior is "warn" not "silently zero".

## Missing Tests to Create

| Test | PR | Type |
|------|----|------|
| `test_liquidation_parity.py` | PR 1 | Parity: legacy vs Nautilus on synthetic liquidation events |
| `test_funding_parity.py` | PR 2 | Parity: legacy vs Nautilus on synthetic markPrice data |
| `test_net_positions_parity.py` | PR 3 | Parity: legacy vs Nautilus on synthetic REST responses |
| `test_sweep_direction_contract.py` | PR 4 | Contract: verify sweep_direction values match YAML expectations |
| `test_liq_gate_removed.py` | PR 5 | Gate: verify liq_* no longer blocked in nautilus_indicator_gate |

## Ready for Proposal

**Yes.** The exploration has sufficient evidence to proceed to proposal. The recommended approach (Port-First, Redesign-Later) is clear, the PR slicing fits the 400-line budget, and the risks are identified with mitigation strategies.

The orchestrator should tell the user:
1. Three actors need porting: Liquidation (high-value, unblocks 12 YAMLs), Funding (medium-value, used in generator), NetPositions (medium-value, used in generator).
2. The existing sweep/trapped/absorption/imbalance definitions are already ported and have parity — no redesign needed for Batch 4.
3. A formal coverage matrix and contract cleanup (including sweep_direction fix) should follow the ports.
4. Total: 5 PRs, ~250 lines each, all under the 400-line budget.
