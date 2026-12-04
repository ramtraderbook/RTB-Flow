Round 2, judge B, at `8e57d30a`: every round-1 row is resolved or closed by a domain guard except **JD-B-503**, which is only partly fixed. I found no CRITICAL regression in the fix delta, only one WARNING and two SUGGESTIONs.

| ID | Sev | Verdict @8e57d30a | Evidence |
|---|---|---|---|
| JD-A-501 | CRITICAL | RESOLVED | `native_engine_actor.py:626-635`: `oi_tracker_begin_trade` commits price and period before the lookup. Round-1 repro now gives `oi_current=11.0` in both. |
| JD-A-502, JD-B-502 | CRITICAL / WARNING | RESOLVED | `engine_native.py:73-86,89-109` and `funding.rs:63-70`. `b''`, `b'not a pickle'`, list, `'bogus'`, `__reduce__`, 49 history rows and `next='not-an-int'` all raise `ValueError('invalid funding state')` with the engine unchanged. |
| JD-A-503, JD-B-504 | CRITICAL / WARNING | RESOLVED-BY-DOMAIN | Guard `native_engine_actor.py:325-332` (TypeError, state unchanged). `lib.rs:373-399` also converts rows outside the borrow. |
| JD-A-504, JD-B-501 | WARNING | RESOLVED (residual in R2-B-03) | `native_engine_actor.py:624` uses `oi_tracker_period_warning` (`oi_tracker.rs:213`); no state clone per tick. 400k ticks: 40x slower before, 1.73x now. |
| JD-A-505 | WARNING | RESOLVED | `native_engine_actor.py:352-355` reuses the loaded lookup. |
| JD-A-506 | WARNING | RESOLVED-BY-DOMAIN | `lib.rs:353` u64 extraction: OverflowError, engine state unchanged (probe). |
| JD-A-507, JD-B-507, JD-A-508 | WARNING / SUGGESTION | RESOLVED-BY-DOMAIN | Guard `native_engine_actor.py:359-364`: exact float only, i128 range check. OI fuzz of 1,500 mixed inject/tick sequences (NaN, inf, -0.0, 1e30) with a checkpoint round trip: 0 diffs. |
| JD-A-509 | WARNING | RESOLVED-BY-DOMAIN | `net_positions.rs:15-18,76`: timestamps above 2^53 raise ValueError before `feed`. |
| JD-A-510 | WARNING | RESOLVED | `vwap.rs:112-114`: cold `vwap_state()` raises MissingSimTimeError, also after restore. |
| JD-A-511, JD-A-512 | WARNING | RESOLVED-BY-DOMAIN | `vwap.rs:27` and `lib.rs:347` raise before any mutation; the rows are built inside the host. |
| JD-A-513 | WARNING | RESOLVED-BY-DOMAIN | `lib.rs:348`, `general_accumulators.rs:38,148`. Repro gives ValueError with state unchanged. |
| JD-A-514, JD-A-515 | WARNING | RESOLVED | `funding.rs:49-53` and `net_positions.rs:113-116` republish the cached object. |
| JD-A-516, JD-B-508 | WARNING / SUGGESTION | RESOLVED-BY-DOMAIN | `_check_net_event`, `native_engine_actor.py:52-57,345`. No production caller of `seed_events`. |
| JD-A-517 | WARNING | RESOLVED-BY-DOMAIN | `footprint.rs:54-56,73-75` and `lib.rs:226-234`. Repro gives ValueError with state unchanged. |
| JD-A-518 | WARNING | RESOLVED | `lib.rs:433-466`: the borrow is dropped before either `pickle.dumps`. |
| JD-A-519, JD-A-520, JD-A-522 | WARNING | RESOLVED-BY-DOMAIN | Guards at `native_engine_actor.py:227-233` (imbalance), `:381-388` (absorption), `:602-607` (flow_ema). BarStats lookup is outside the borrow (`:699-703`). |
| JD-A-521 | WARNING | RESOLVED | Calendar helper moved to the host, `native_engine_actor.py:128-147`. |
| JD-A-523 | WARNING | RESOLVED-BY-DOMAIN | `10**5000` raises ValueError in `lib.rs:384` before `seed_row`; state unchanged. |
| JD-B-503 | WARNING | STILL-PRESENT (partial) | Original repros are rejected (`engine_native.py:114-140`). Residuals: R2-B-01, and the vwap reclaim sub-claim is untouched (`vwap.rs:181-187` accepts `('SIDEWAYS','BOGUS_RECLAIM',0.0)`). |
| JD-B-505 | WARNING | RESOLVED | No `.py` callable left under a borrow (grep of `src/`). The threading test passes. |
| JD-B-506 | SUGGESTION | RESOLVED-BY-DOMAIN | `native_engine_actor.py:331`; no production caller. |
| JD-B-509 | SUGGESTION | RESOLVED (residual in R2-B-03) | Unpickle per publish is gone. Funding 11.3x to 2.2x, net 2.3x to 1.8x. |
| **R2-B-01** (new) | WARNING | REGRESSION (fix delta) | `engine_native.py:120` checks only `type(cached) is dict` on the new 12th net field, and `net_positions.rs:113-114` publishes it. With `net[11]={'x':1}`, `__setstate__` succeeds and the next `net_positions_on_trade` returns `[('x',1)]`. With `net_trend_1h='sideways'` and `net_divergence={'type':'X','signal':'Y'}` those labels are published; the Python actor can never emit them. |
| **R2-B-02** (new) | SUGGESTION | REGRESSION (fix delta) | The host accepts a net row with a bool/None timestamp (`native_engine_actor.py:52-57`), but `engine_native.py:134-138` rejects it on restore. `net_positions_seed([{'timestamp': True, …}])` then `pickle.loads(pickle.dumps(engine))` raises `ValueError('invalid net_positions state')`. The same path is hit by the imbalance `detach()` at `native_engine_actor.py:162`. Not reachable from production: the loader casts timestamps to int64. |
| **R2-B-03** (new) | SUGGESTION | Residual | 400k ticks, best of 3: OI 0.100 s Python vs 0.173 s native; funding 0.145 vs 0.320; net 0.208 vs 0.379. Round 1 expected native at or below Python. For OI, the host still makes two engine calls and recomputes the period on every tick (`native_engine_actor.py:621-626`). |

Notes:
1. Contract mapping: RESOLVED and RESOLVED-BY-DOMAIN = `verified`; JD-B-503 = `corroborated`; R2-B-01/02 = `regression`.
2. Tests: `-k "native_engine and not changepoint and not liquidation and not oi_signals and not technical"` gives 1362 passed; `rust_engine_oracle` gives 24 passed, 6 skipped, 2 xfailed. The four excluded groups have no native port yet (`changepoint_seed` is missing from the engine), so they fail by design.
3. In-domain fuzz, host vs Python actor, comparing writes, exception class, state after error and checkpoint round trip: funding 3,000 runs, net live 4,000, net recorded drain 600 (with mid-stream restores) and OI 1,500. The only diffs are the fail-closed cases (timestamp at or above 2^127, or above 2^53 for net).
4. The new host type guards accept real data: all seed slots ran on `pilot_input` with `replay_start` 2026-08-02, including 399,219 aggTrade warmup rows; a production `net_positions` parquet yields plain int/float rows.
5. L24: the `l24_call_audit.md` sites match the code. The remaining imports under a borrow are `builtins`, `datetime`, `operator` and `pickle` on engine-built or guarded exact builtins. Production runs Python 3.14.4, where GC does not run inside C allocations.
6. Direct engine methods (`cvd_seed`, `delta_seed`, `imbalance_seed`, `absorption_seed`, `flow_ema_on_data`, `seed_vwap_multiperiod`) still run hooks under the borrow if called with hook objects, bypassing the host. This matches the audit's "guarded host" wording, not the letter of L22.
7. I did not run a real-day replay at this commit; real-data coverage here is the seeds and the oracle tapes.
8. The repo is untouched (`git status` clean). Probes are in `%TEMP%\jdb_r2\`; the harness blocked my cleanup `rm`, so they are still there.