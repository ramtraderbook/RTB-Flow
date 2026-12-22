# BTC Book Shock Screen — count-only pilot (research only)

Research-only, exploratory feasibility pilot. It **measures no outcomes**, simulates no
trades, emits no forward labels, and never ranks strategies or assets. It never feeds the
Signal Engine, bots, or any operating lane. The user goal of future 5–60 minute holds is
distinct from this one-second measurement; a sustained return study and any ranking await
the parent after T1/T2 coverage and event counts are reviewed.

Hypothesis (mechanism only, not evidence of a BTC edge): compare resting-book recovery vs
persistent depletion after matched aggressive-flow shocks. This is **not** footprint,
iceberg detection, proof of true cancellations, or causal L2 classification: trade×drop
attribution only describes compatible consumption.

## Inputs (read-only)

- Historical converted CryptoHFTData L2 root:
  `D:/RTB-Flow/results/data-recovery/historical/cryptohftdata`, containing
  `btcusdt/depth_l2_raw/{diff,checkpoint,reports}`. Uncertified and not full gap-free.
- Local aggTrades directory: `D:/RTB-Flow/data/btcusdt/aggTrades` (`YYYY-MM-DD.parquet`).

Readers are reused read-only: `DepthL2Reconstructor.reconstruct_book_at`,
`DeclaredDepthCuts`, and the 20-minute chunk anchor convention from
`verify_l2_history_usage.py::_iter_window_snapshots`. No input is modified, no cache is
written, and the CLI refuses outputs inside the input roots. L2 chunks are loaded one
bounded 20-minute anchor at a time; aggTrades are streamed in bounded Parquet row batches
and filtered to the requested window (never a full day of tape in memory).

## Time and as-of protocol

- Bounded UTC window `[start, end]` aligned to whole seconds, at most 2 hours. Candidate
  shock seconds are the fixed one-second grid `(start, end]`.
- For each grid second `T`, the interval is **`(T - 1000 ms, T]`**:
  - Book state is the as-of API result `reconstruct_book_at(T)` compared with the prior
    grid frame at `T - 1000 ms`. The API includes diffs with timestamp `<= T`; the
    interval difference therefore covers `(T - 1000, T]`.
  - Trades are aggregated by `T = ceil(timestamp / 1000) * 1000`, so a trade at exactly
    `T` belongs to the interval ending `T`, while a trade at exactly `T - 1000` belongs to
    the previous interval (no double counting at the shared boundary).
- Trade timestamps and book timestamps share millisecond UTC units, but no within-same-
  millisecond event ordering is guessed. The pilot only matches same-interval book change
  and aggressor volume; it makes no causal fill/queue claim.
- Input rows/books accept only positive finite unambiguous prices/quantities and boolean
  side (`is_buyer_maker`); malformed rows/snapshots are counted as rejected/unknown, not
  repaired. Frame grids are checked for strict 1-second order, duplicates and gaps.
- A shock's affected span is **pre-shock `T - 1000 ms` through decision `T + 30 s`**. Any
  unknown flag anywhere in that span censors the event rather than classifying it:
  `absent`, `stale`, `gap`, `seam`, `reseed`, `cold`, `truncated`, `invalid_book`,
  `invalid_trade`, `missing_trades`, plus explicit `incomplete_end_of_window` when
  `T + 30 s > end`.

## Predeclared pilot rule

- Impacted side: aggressive buy (`is_buyer_maker = False`) impacts asks (`ask` side);
  aggressive sell (`is_buyer_maker = True`) impacts bids (`bid` side).
- Fix the near-touch band on the **pre-shock** impacted-side book, not on a moving mid:
  best ask `a` → `[a, a * (1 + 5 bps)]`; best bid `b` → `[b * (1 - 5 bps), b]`.
- Base valid displayed quantity = summed pre-shock displayed quantity in that fixed band.
  Displayed drop per price = `max(0, pre_qty - post_qty)` inside the fixed band; total
  drop = sum of per-price drops (only positive drops).
- Tentative shock nomination requires all of:
  1. `total_drop / base_qty >= 0.30`;
  2. per-price compatible matching `sum(min(drop_p, aggressor_qty_p)) / total_drop >= 0.50`
     (aggressor volume at the same price, interval-local);
  3. nonzero actual footprint (`aggressor_qty > 0` and `matched > 0`).
- One shared 30-second wait: at `T + 30 s`, measure displayed quantity in the same fixed
  pre-shock band and compare to `base_qty` (initial pre-shock size):
  - `recovered`: `decision_qty / base_qty >= 0.80`;
  - `depleted`: `decision_qty / base_qty <= 0.50`;
  - `intermediate`: otherwise;
  - censored/unknown spans are reported separately, never forced into a class.
  Optional descriptive `+1s/+5s` snapshots are not emitted in this compact pilot; only the
  shared `+30s` decision is classified.
- Non-overlap: an accepted tentative shock reserves `(T - 1 s, T + 30 s]`; a later
  tentative shock whose pre-shock interval overlaps that reservation is discarded as
  `overlap` (prevents burst double counting). Deterministic ordering is by
  `(shock second, side)` with tie order `ask` then `bid`; at the same second the first
  side reserves the span and the other side is discarded `overlap`.
- Counts are reported globally, by side (`ask`, `bid`) and by active UTC day of the shock
  second. `tentative_shocks`, `discarded` reasons (`overlap`, `unknown_span`,
  `incomplete_end_of_window`), `censor_flags`, and `classified` counts are separated.

## CLI and T2 bounded real command (Windows)

Run from the repository worktree with the Nautilus venv. This is a single 10-minute core
window inside the 12:00–12:20 UTC chunk; it is a feasibility geometry run, not continuity
or edge evidence. The prior 540 old 10-minute window probes (median 5.87 s, max 16.1 s)
were timing probes, not continuity proof.

```bat
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/research/book_shock_screen.py ^
  --l2-root D:/RTB-Flow/results/data-recovery/historical/cryptohftdata ^
  --agg-trades-dir D:/RTB-Flow/data/btcusdt/aggTrades ^
  --start 2026-06-18T12:02:00Z ^
  --end 2026-06-18T12:12:00Z ^
  --out D:/RTB-Flow/results/book_shock_screen/pilot_core_20260618_1202_1212.json ^
  --min-free-ram-gb 15 ^
  --max-rss-gb 5 ^
  --low-priority
```

Resource limits: bounded window cap 2 h; shared memory guard defaults `15 GiB` available
system RAM and `5 GiB` process RSS (checked during the run and before writing); below-
normal CPU priority via `--low-priority`; output must be a new JSON file outside inputs.
Exit statuses: `0` report written; `2` invalid inputs/arguments/IO; `3` memory/resource
abort (no report written). A null aggTrades `timestamp` is unlocalizable and fails closed
with documented exit `2`; null/malformed `price`, `quantity` or `is_buyer_maker` on a row
with a valid in-window timestamp is localized to its second and counted as rejected
(`invalid_trade` censor flag, no fabrication, exit `0`), while null fields on rows outside
the bounded window are ignored. Output is deterministic JSON (`sort_keys=True`) with counts,
flags, and read-only input evidence (`l2_root`, `agg_trades_dir`, `l2_reports_root`,
`fidelity: uncertified`, `read_only_inputs: true`, `outcomes_measured: false`,
`full_history_run: false`, `trades_simulated: false`, `ranking_performed: false`).

## Bounded verification fixes (T1)

- **B1 seam coverage:** truncation is no longer inferred from the chunk-local
  `last_data_ts` or from an unclipped file max timestamp. A bounded diff-sequence
  continuity oracle streams only `timestamp`, `U`, `u`, `pu` (and checkpoint
  `timestamp`, `last_u`), clipped to the window plus 20 minutes of lookahead, and proves
  each frame T by checking that the next observed diff inside that bound chains from the
  last observed diff/checkpoint baseline at T. It never reads/applies future
  quantity/side/price or uses a checkpoint after T as continuity proof; missing or
  ambiguous metadata, an out-of-lookahead next row, a broken `pu` chain, or an
  intervening checkpoint fails closed (broken next sequence flags `gap`; unproven/missing
  suffix flags `truncated`). Chunk start/checkpoint load bounds stay unchanged. A
  continuous seam (`u3→pu3` at seam+51ms) classifies `depleted` with zero false
  `truncated` seconds, while a broken next event just past decision, a row 3h away
  outside lookahead, a missing suffix, declared gap or reseed still censors. An
  after-decision future quantity update cannot change the as-of decision.
- **B2 malformed trades:** null/malformed price/quantity/side with a known timestamp is
  counted once at its second (`rejected_trades=1`, `invalid_trade` censor, no
  classification, exit `0`), instead of aborting. Null timestamps fail closed exit `2`;
  out-of-window null fields do not abort.
- **B3 decimal boundaries:** price band edges, 30% drop, 50% per-price attribution,
  80% recovery and 50% depletion comparisons use exact `Decimal` semantics (no broad
  epsilon; float only prefilters candidates before an exact Decimal inclusion check).
  This keeps the boundaries inclusive at market decimal steps while remaining bounded.

Regression outcomes (synthetic test fixtures, no market returns): focused suite 66
passed; existing reader preservation 35 passed, 2 skipped; CLI `--help` exit `0`. No real
T2 pilot run or outcome measurement was performed in this verification fix.

## Verification

Focused behavior tests (test-first RED observed before source, then GREEN):

```bat
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/analysis/test_book_shock_screen.py -q
```

Existing reader preservation check (shared reader files unchanged):

```bat
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -m pytest backend/tests/test_depth_l2_reconstructor.py backend/tests/test_depth_l2_reconstructor_perf_parity.py backend/tests/test_depth_l2_report_gaps.py -q
```

Covered: input validation/no outputs, as-of interval join, shared last-second boundary,
gap/reseed/seam/cold/stale/truncated/absent invalidation anywhere in pre-shock..+30s,
fixed band and per-price matching thresholds, recovered/depleted/intermediate/censored
classes, overlap/tie determinism, explicit incomplete end-of-window censor, real reader
CLI read-only input bytes/mtimes and deterministic JSON, declared-gap censor, and memory
abort with no output.
