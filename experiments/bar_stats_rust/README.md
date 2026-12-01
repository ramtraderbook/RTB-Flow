# Isolated BarStats calculator experiment

This experiment swaps only the calculator inside the unchanged `BarStatsActor` at runtime. It does not change Nautilus source, execution rules, publishing cadence, or any production Cribado artifact. Do not copy the extension into an operational checkout. The domain is finite exact Python float price/size/OI, a nonnegative millisecond timestamp and a Boolean maker flag. It implements the actor's three methods and checkpoint restoration, not the general calculator's external API.

## Reproduce from the isolated worktree

With the existing Windows GNU Rust toolchain and Nautilus CPython 3.14 interpreter (set `PYO3_PYTHON` to that interpreter):

```bash
M=experiments/bar_stats_rust
cargo build --offline --locked --release --manifest-path "$M/Cargo.toml"
cargo test --offline --locked --manifest-path "$M/Cargo.toml"
"$PYO3_PYTHON" -B -m pytest -q -p no:cacheprovider "$M/test_probe.py"
"$PYO3_PYTHON" -B "$M/actor_oracle.py" --calculator barstats_probe_native:BarStatsCalculator
"$PYO3_PYTHON" -B "$M/actor_timing.py" --ticks 120000
```

For native Replay parity, use two fresh processes and fresh output directories:

```bash
O=results/bar_stats/fixture-observed
"$PYO3_PYTHON" -B "$M/replay_fixture.py" python "$O/python" --observe
"$PYO3_PYTHON" -B "$M/replay_fixture.py" rust "$O/rust" --observe
"$PYO3_PYTHON" -B "$M/check_fixture.py" replay-observed "$O"
```

The strategy requires `bar_stats_5m_current.delta > 0` and `bar_stats_5m_last.total_volume > 0`; the observed run checks that both admit and reject bar evaluations. Compare the 2.3 million ordered publications, three entries/closed trades, eight native fills (including partial fills), trade and equity files, and metrics. Only the committed fixture is read. No fidelity receipt is provided for the substituted implementation; the run is `EXPERIMENTAL`, not strategy approval.

For the cache builder, substitute `cache_fixture.py` and omit `--observe`, then use `check_fixture.py cache-parity`. The serial builder writes only the scratch directory. Compare every saved snapshot after excluding exactly `metadata.cache_dir`. Seven snapshots from the partial one-day fixture are not proof for a full day or a multiday warmup. The actor oracle separately tests checkpoint continuation; the one-day cache build is not an interruption/resume test.

For timing, omit `--observe` and run each mode in serial pairs `01-python`/`01-rust`, `02-rust`/`02-python`, `03-python`/`03-rust`. `check_fixture.py replay-timed` and `cache-timed` assert artifact equality before reporting wall and CPU medians. These short-run samples are engineering diagnostics, not estimates of 300-day time savings, calibrated fill parity, or trading edge.

## Observed results (50,000-tick fixture)

| Check | Python median | Rust v2 median | Change |
| --- | ---: | ---: | ---: |
| Synthetic actor, 120,000 ticks per sample | 3.657 s | 1.697 s | −53.6% |
| Complete native Replay | 4.847 s | 4.155 s | −14.3% |
| Complete scratch Cribado build, one worker | 11.220 s | 10.498 s | −6.4% |

Wall time in seconds, three alternating pairs per check, shared host. The short complete-run samples have material noise (one of three pairs was slower for Rust in each mode). The median CPU reductions were 14.0% for Replay and 5.4% for the scratch build. Three timed Replay pairs matched the exported trades, equity, execution evidence, and metrics byte-for-byte; three timed cache pairs matched snapshot payloads, excluding only the scratch directory. The observed Replay matched all 8 fills, including 2 split legs. An earlier assertion expected exactly two fills per closed trade; the capture showed each lane had identical split quantities and timestamps, so the final assertion pins all 8 events instead.

- Committed aggTrade file SHA-256: `24ffc82ce773eb7e10c45b4c9d1b8a92532f32c7851319e86af3c9f3e834ed47`.
- Local Rust v2 artifact SHA-256 (recorded, not distributed): `7a14f8e0d6ba2e5efe802adfa2c62f955bbaa7679f432eea60a86538ba86c70b`.
- Exact actor stream, 12,000 synthetic ticks: `6701d0769a32d8d689bd98b7f7b7937307ddd6623dd0697408e272826d3121af`; checkpoint continuation also exact, 279 present and 90 missing OI lookups.
- Observed Replay stream SHA-256, 2,300,000 ordered writes: `09061350feae047def49fa988eb52fe95045208998c156d9d1c1c44886c6da2c`.
- Full-plan scratch profile (19.90 s instrumented): 50,000 calls each to OHLCV (1.601 s inclusive), VWAP (0.659 s), Delta (0.428 s), CVD (0.240 s). OHLCV is the most plausible next small probe; even completely removing its callback would only bound the saving at 8.0% of this instrumented run. These figures are not independent or production speed estimates.

Decision: keep BarStats v2 as an isolated candidate. Require longer controlled A/B runs and a multiday checkpoint-resume comparison before proposing production adoption; do not combine this experiment with an installed-cache rebuild.

## Owner-approved local market pilot

Run `"$PYO3_PYTHON" -B "$M/market_pilot.py" pilot` only in the authorized isolated worktree. It requires the already-staged Campaign A inputs in the sibling research worktree, copies only the approved tapes and immediate kline/OI context by SHA-256, and refuses an existing output root. It runs observed and timed Replay pairs on August 1 and 4 and a serial scratch Cribado build over August 1–2. A second build in each lane exits at the first durable checkpoint, and a fresh process must report resume at August 2. Compare the saved state continuation against both uninterrupted lanes, including first-day artifact invariance. The whole run is serial; do not overlap its timing with other benchmark or suite workloads. No production changes are authorized by the pilot.

### Observed market results

Harness commit `03f4171a1b7e3955ad54ea0e76c2aeaaae202daf`, job 175. All 13 staged files matched the original manifest and were unchanged after the pilot. Source manifest SHA-256: `ad33223cd1095b0143b8838f4669ecc91ba4313961911044b3335cb5975e0673`. Both lanes use the same Rust VP code; the measured difference is incremental to it.

| Workload | Python wall | Rust wall | Reduction | Parity |
| --- | ---: | ---: | ---: | --- |
| Aug 1 Replay, median of two alternating pairs | 43.382 s | 36.169 s | 16.6% | 399,219 ticks, 18,364,074 ordered writes, 50 entry signals/trades, 141 native fills |
| Aug 4 Replay, median of two alternating pairs | 87.127 s | 69.318 s | 20.4% | 927,811 ticks, 42,679,306 ordered writes, 50 entry signals/trades, 126 native fills |
| Aug 1–2 Cribado, one uninterrupted pair | 321.134 s | 301.476 s | 6.1% | 958,544 ticks and 576 snapshots, all payloads exact except `metadata.cache_dir` |

The faster lane won all four timed Replay pairs. In a separate observed pair on each date, both BarStats conditions were evaluated, ordered publications and stable `OrderFilled` fields matched, and metrics, trade ledgers, equity, and execution evidence were byte-identical. The diagnostic strategy reached its trading cap on both days; this is fidelity evidence for the observed paths, not a result about edge, all strategy regimes, or paper/live.

For checkpoint continuation, the controlled stop returned 75 **after** the durable day-1 checkpoint in each lane. Fresh processes returned 0 and logged `1/2 day(s) already replayed, next day 2026-08-02`; neither refused or replayed day 1. The first-day artifact bytes were unchanged, the checkpoint was retired on success, and resumed payloads matched the uninterrupted outputs on both days.

Artifacts: `results/bar_stats/market-pilot-v1/{inputs,replay-evidence,cache-evidence}.json` and the per-process logs in the same directory. Separate from the Replay medians, the builder has only one timed market pair, cold chunk 0, and a single worker. No 60-day warmup or production rebuild speed was measured. Do not extrapolate to 300 days or add this percentage to the earlier VP gain. BarStats v2 is a candidate for an explicitly authorized integration and broader fidelity validation, not an installed or promoted change.
