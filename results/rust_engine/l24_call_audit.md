# L24 call audit — COMPLETE

The pymethod entry audit below classifies the requested non-primitive input paths. Internal engine-built builtin values are C-level operations.

| File:line | Operation | Input/guard | Status |
|---|---|---|---|
| `lib.rs:348,353` | funding pickle dumps/loads | Indicators constructed from Rust numeric/string primitives; these calls occur outside explicit `slf.borrow_mut()` scopes. | FIXED (borrow-free; nested cached state still needs audit) |
| `lib.rs:406,411,448-449` | checkpoint pickle encode/decode and reducer | Explicit borrow dropped before encode; decoding and reducer run without an engine borrow. | FIXED (borrow-free) |
| `flow_ema.rs:31-32,51` | builtin format/dict get | `NativeEngineActor.on_data` checks exact `str` timeframe, exact `dict` and keys and builtin numeric delta. Direct-engine contract still needs review. | C-level-only for guarded host |
| `volume_profile.rs:36-43,171-172` | datetime parse/subtraction/format | Rust-owned date `String`; host `_seed` checks seed dates are exact `str`. | C-level-only for guarded host |
| `delta.rs:28` | dict `.get` and `float` conversion | `_seed_all` checks exact `list`, exact `dict`, exact `str` keys and builtin scalar values before either calculator is seeded. | C-level-only for guarded host; direct-engine calls remain unaudited |
| `absorption.rs:21,26,28` | dict `.get`, `int`/`float` | Exact list, dict, string keys, builtin scalar values, str timeframe and int replay timestamp. | C-level-only, guard at native_engine_actor.py:341 |
| `imbalance.rs:79-99` | integer/float conversion, item access, sort and arithmetic | Loader `DataLoader.load_agg_trades_before` returns pandas records; numeric timestamp/price/quantity and bool maker validated before reference warmup; host materializes rows and timeframes into exact lists. Sort keys are engine-built int timestamp and unique int index. | C-level-only, guard at native_engine_actor.py:184 |
| `cvd.rs:100` | row `.get` | Host checks exact list, dict, str keys and builtin scalar values before reference seed, then constructs exact dicts and converts selected fields. | C-level-only, guard at native_engine_actor.py:427 |
| `net_positions.rs:38-42` | numeric conversion | Host checks exact event dict and builtin values in loaded rows and live injection; builtin strings retained for REST/malformed-value parity. `parse_row` runs before mutable borrow in both live and recorded paths (`lib.rs:92,372`). | C-level-only, guard at native_engine_actor.py:50; conversion also borrow-free |
| `funding.rs:22-23,50-68,83` | builtin conversions, event get and pickle | `Funding::seed` is unused; active `funding_seed` validates plain events at host `seed_mark_events` and converts outside borrow. Cached indicators are Rust-built builtin dicts; checkpoint decoding validates nested pickle with `_safe_load_checkpoint` before detached restore, and trade/bar/state load only that builtin payload. | C-level-only (guarded host and validated cached payload; seed/restore borrow-free) |
| `vwap_multiperiod.rs:146-160,206-207,271-273,306-309` | datetime and exception construction | Host `_seed` validates exact list/dict/key/numeric types; datetime operates on Rust numeric primitives. Missing-sim-time propagates as a builtin error, and the wrapper constructs the Python-defined exception after dropping the engine borrow. | FIXED (C-level-only datetime and guarded seed; exception borrow-free) |
| `lib.rs:38-40,90` | operator/datetime and dict copy | Calendar input is Rust `i128`, so operator division and datetime use builtin numbers; recorded-event dict copying in `drain_net_positions` occurs after the short read borrow is dropped. Host validates events. | C-level-only (calendar); FIXED (dict copy borrow-free) |
| `trapped.rs:52` | list sort | `volumes` is Rust `Vec<f64>` built from Rust-owned `f64` buffer; `PyList::new(py, &volumes)` creates an exact list of exact builtin floats, including NaNs. Sorting runs under the engine borrow but cannot dispatch Python bytecode. | C-level-only (engine-built exact floats; no host guard needed) |
| `volume_profile.rs:27-33` | exception import/construction | Missing-sim-time propagates as a builtin error; `volume_profile_on_trade` constructs the Python-defined exception after dropping the borrow, preserving its message and partial state. | FIXED (exception borrow-free) |

## Pymethod entry audit — COMPLETE

| Entry | Non-primitive args | How made safe |
|---|---|---|
| seed_vwap_multiperiod | hourly, daily | Host exact-type guard in `native_engine_actor.py:_seed`. |
| volume_profile_seed_klines | hourly, daily | Host uses lists from aggregation and `daily_refresh_windows`; rollover bars are built by `VolumeProfileActor._roll_bar` from float tick values. |
| cvd_seed | klines | Host exact-type guard in `native_engine_actor.py:_seed_all_from_parquet`. |
| delta_seed | klines | Host exact-type guard in `native_engine_actor.py:_seed_all`. |
| imbalance_seed | trades, timeframes | Host materializes and validates builtin rows/timeframes in `native_engine_actor.py:seed_from_aggtrades`. |
| absorption_seed | klines | Host exact-type guard in `native_engine_actor.py:seed_history`. |
| flow_ema_on_data | timeframe, indicators | Host exact-type guard in `native_engine_actor.py:on_data`. |
| general_accumulators_seed | count rows | `GeneralAccumulatorsActor._load_aggtrade_counts` constructs lists of dicts with builtin integer counts; host constructs builtin float volume rows in `native_engine_actor.py:_seed_all`. |
| funding_seed | events | Host exact-type guard in `native_engine_actor.py:seed_mark_events`; conversion outside borrow. |
| net_positions_seed / net_positions_on_data | events | Host exact-type guard in `native_engine_actor.py:_check_net_event`; row conversion outside borrow. |
| __setstate__ | checkpoint bytes | Safe decoding and validation outside borrow in `engine_native.py:_safe_load_checkpoint`. |
| footprint_seed_calculator | calculator state | Host extracts and checks builtin snapshot in `native_engine_actor.py:_seed_footprint`; Rust accepts typed state. Populated parity and rejected-level tests cover it. |
| volume_profile_seed_trade_state | profiles, starts, naked | Host extracts and checks builtin snapshots in `native_engine_actor.py:_volume_profile_seed_trade_state`; Rust accepts typed vectors. |
| bar_stats_seed | OI | No production callers; `lib.rs` validates exact float or None before borrowing and passes `Option<f64>` to the calculator. |
| footprint_build_profile | dict | Direct caller is a parity test; `lib.rs` validates exact dicts and builtin keys/values before borrowing. Internal production profile calls use Rust-built dicts. |
| footprint_seed | timestamp | No production caller; `lib.rs` validates exact int and extracts i128 before borrowing, retaining the existing overflow error contract. |
