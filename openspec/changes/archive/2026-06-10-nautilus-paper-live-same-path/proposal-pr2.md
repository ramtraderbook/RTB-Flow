# Proposal — SDD-3 / PR2: Record → Replay → Parity (WU 4.1/4.2/4.3)

> Phase: propose · Change: `nautilus-paper-live-same-path` (SDD-3) · Slice: PR2 (second slice)
> Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-paper-live-same-path/proposal-pr2`
> Builds on: PR1 (paper native fills via SandboxExecutionClient — MERGED, squash 2a4f15e, PR #7)
> Settings: Interactive · Hybrid · ask-on-risk · stacked-to-main · strict_tdd=true · .venv-nautilus (Python 3.14)

## Executive Summary

Prove that a paper-trading run and a backtest replay of that same run produce the SAME trading
decisions at bar granularity. PR2 adds a side-car recorder that captures a paper session's live
`TradeTick` stream into the EXISTING project aggTrades parquet format, lets that capture replay
through the existing Nautilus backtester with zero new replay code, and locks the equivalence with a
pytest parity gate that asserts STRUCTURAL parity (trade count, direction sequence, exit reasons,
signal bar-windows within ±1 bar) — never tick-level timestamp or exact-PnL equality, because live
WS jitter makes tick timing non-deterministic by design.

## Intent

### Problem — why now

PR1 made paper trading use native Nautilus fills (the SAME `SimulatedExchange` engine as backtest, via
a custom `SandboxLiveExecClientFactory`). That established fill parity *by construction* on the
execution side. But it is still UNPROVEN that the live decision path — the data a paper run actually
consumed and the signals/orders it actually emitted — reproduces under replay. Fidelity is the most
important rule of this project (`CLAUDE.md` → "Fidelity Backtester ↔ Live/Paper/Real (CORE)"): if the
backtester's behaviour diverges from live even subtly, every "edge" found in history is illusory.
PR1 proved the engine is shared; PR2 proves the *full loop* (live data → signals → orders → fills) is
reproducible. Without this gate, "paper validates the backtester" is an assertion, not evidence.

### Success — what done looks like

- An operator can run a paper session, and a recorder transparently writes that session's live trades
  to `data/btcusdt/aggTrades/YYYY-MM-DD.parquet` in the project's canonical schema.
- Re-running `run_backtest_nautilus.py --from/--to` over that captured day, with the same strategy and
  config, reproduces the session deterministically.
- A CI-runnable parity gate fails loudly if paper and replay disagree on what trades happened, in what
  direction, and why they exited — at bar granularity. The gate is the standing PROOF that paper ==
  replay at the level fidelity actually requires.

## The bar-granularity parity philosophy (load-bearing — do NOT weaken)

This is the conceptual core of PR2 and must be reflected verbatim in spec, design, and the gate's
assertions.

- **Two clocks, one timestamp.** In backtest, the sim-clock IS the embedded trade timestamp. In live,
  wall-clock ≠ exchange timestamp — WS delivery jitters, reconnects, OS scheduling all perturb *when*
  a tick arrives. But the **embedded `TradeTick` timestamp** (the exchange's own time) drives bar
  aggregation IDENTICALLY in both worlds. The recorder persists that embedded timestamp, not arrival
  time.
- **Therefore bar-granularity signal parity is meaningful AND achievable; tick-level timing is
  non-deterministic BY DESIGN.** The gate asserts parity over what is reproducible (which bar a signal
  fired in, the sequence/direction of trades, why they exited) and explicitly tolerates what is not
  (the exact tick a boundary signal lands on, exact fill price, exact PnL).
- **±1 bar is principled, not a fudge.** A signal evaluated on the last tick of a bar can, under live
  jitter, be evaluated against the first tick of the next bar (or vice-versa) purely from arrival
  ordering near a boundary — with the SAME underlying data. ±1 bar absorbs ONLY this boundary effect.
  It must NEVER be widened to mask a real divergence (a missing trade, a flipped direction, a different
  exit reason). The gate is structural-first: count/direction/exit_reason are exact-match; the ±1 bar
  window applies only to *where* an otherwise-matched signal landed.

This mirrors the structural-tolerance philosophy already shipped in SDD-1 and PR1 — same family of
gate, applied to the live↔replay seam.

## Scope (in-scope)

**4.1 — Record (side-car recorder).**
- New `backend_nautilus/live/live_recorder.py`: a recorder wired into a paper run
  (`scripts/run_live_nautilus.py`) that buffers incoming `TradeTick` data and flushes it to
  `data/btcusdt/aggTrades/YYYY-MM-DD.parquet` in the EXISTING project schema (columns the `DataLoader`
  reads: `timestamp` int64 ms, `price` float64, `qty` float64, `isBuyerMaker` bool). Pattern follows
  `backend/recorder/` (e.g. `depth_hf_recorder.py`): buffered append, periodic/threshold flush, safe
  shutdown.
- Wiring in `run_live_nautilus.py` (small): subscribe the recorder to the trade stream, flush on
  shutdown alongside the existing PR1 graceful `stop → save_state → dispose` order.

**4.2 — Replay.**
- No new replay engine code expected. Because the capture is in project parquet format, the existing
  `DataLoader.load_agg_trades` / `iter_agg_trades_by_day` + `run_backtest_nautilus.py --from/--to`
  replay it unchanged. Scope here is verifying/documenting that the captured file round-trips through
  the backtester, not building a new path.

**4.3 — Parity gate (pytest).**
- New `backend_nautilus/tests/test_paper_parity.py`: compares a paper run's signal/order/fill log
  against a replay of its recorded aggTrades. Asserts:
  - `trade_count` exact match,
  - direction sequence (LONG/SHORT order) exact match,
  - `exit_reason` per trade exact match,
  - each matched signal's bar-window agrees within ±1 bar.
- The unit/CI gate runs on synthetic/mocked recorded data for determinism — a full live capture is NOT
  required to run the gate in CI. The end-to-end real-capture run is a documented operator/manual step.

## Non-goals (explicit)

- NOT changing the PR1 fill path (`SandboxLiveExecClientFactory`, `execution_mode='nautilus_trade_fill'`,
  native ledger, `_PublisherThread` migration) — done and merged.
- NOT WU 4.5 (`nautilus_exec_client` testnet/real orders) or 4.6 (paper→live promotion doc).
- NOT real capital — stays blocked by safety/config.
- NOT recording depth/L2. aggTrades only for PR2; depth capture is Phase 5 territory.
- NOT changing any signal/indicator logic, the YAML engine, or the convergence model.
- NOT adopting a Nautilus catalog format (`StreamingFeatherWriter`/`ParquetDataCatalog`) — that would
  add a second load path; reuse the existing project format + `DataLoader`.

## Approach & rationale

1. **Capture in project format, not Nautilus catalog.** The decisive rationale: replay must reuse the
   SAME `DataLoader` the backtester already trusts, so the replayed data is byte-for-byte the kind of
   input fidelity tests already cover. A new catalog format would introduce an unvalidated load path
   and undermine the very parity we are trying to prove. This collapses 4.2 to ~zero new code.
2. **Persist embedded exchange timestamp.** The recorder writes the `TradeTick`'s exchange timestamp
   (not arrival/wall-clock). Wall-clock may be used ONLY for file naming/IO/rotation — never in any
   value the replay or signal path will read. This keeps the decision path free of wall-clock leak
   (project anti-pattern) and is what makes bar-granularity parity possible at all.
3. **Structural-first gate, synthetic-data CI.** The gate encodes the bar-granularity philosophy
   directly. Running it on mocked/synthetic recorded data makes it deterministic and CI-safe; the real
   live capture (which needs a network session) is an operator step documented for the end-to-end run.
4. **Reuse the recorder pattern, not invent one.** `backend/recorder/depth_hf_recorder.py` already
   solves buffered live capture → parquet with safe shutdown; the side-car mirrors it for TradeTick to
   minimize new surface and reconnect/gap risk.

## Acceptance criteria (verifiable)

1. During a paper run, the side-car recorder writes live `TradeTick`s to
   `data/btcusdt/aggTrades/YYYY-MM-DD.parquet` in the project schema (loadable by the existing
   `DataLoader`): deterministic, append-safe, no gaps within a session window.
2. The recorded file replays through `run_backtest_nautilus.py` (same strategy/config) and produces a
   deterministic signal/trade log.
3. The parity gate asserts paper-vs-replay STRUCTURAL parity — `trade_count`, direction sequence, and
   `exit_reason` exact-match; matched signal bar-windows within ±1 bar — and does NOT require
   tick-level timestamp or exact-PnL equality. It runs on mocked/synthetic recorded data for
   determinism (full live capture not required for the unit gate).
4. Tests run under the nautilus venv (`.venv-nautilus`, Python 3.14).
5. No change to the PR1 fill path or to signal/indicator logic; no wall-clock leak in the decision path
   (recorder wall-clock allowed for file naming/IO only).

## Hard constraints

- Fidelity inviolable; the parity gate is the PROOF that paper == replay at bar granularity.
- strict_tdd=true; tests under `.venv-nautilus`.
- Review budget ~200–250 lines, single PR. delivery_strategy=ask-on-risk; chain_strategy=stacked-to-main.

## Risks & open questions

1. **Real end-to-end parity needs a live session (network).** The CI/unit gate MUST be deterministic on
   synthetic/mocked recorded data; the real-capture parity run is an operator/manual step and must be
   documented as such. Open question for spec/design: exact shape of the synthetic fixture so the gate
   is meaningful without a live socket.
2. **Recorder data integrity under load/reconnect.** Must not drop ticks under burst load nor duplicate
   across WS reconnects. Ties into `FreshnessTracker` gap semantics — the recorder needs a clear policy
   for stream gaps (record observed ticks honestly; a gap in capture is a gap in replay, not silently
   backfilled).
3. **±1 bar tolerance discipline.** The boundary tolerance must be principled (absorbs only
   last-tick-of-bar jitter for otherwise-matched signals) and must never be widened to hide a real
   divergence. Count/direction/exit_reason stay exact-match.
4. **Schema exactness.** The written parquet must match the `DataLoader` contract precisely
   (`timestamp`/`price`/`qty`/`isBuyerMaker`, dtypes and ms units) or replay silently mismatches.
5. **Session/day boundary & file collision.** A paper session crossing UTC midnight, or recording onto a
   day that already has downloaded historical aggTrades, needs an append/overwrite policy decided in
   spec/design (avoid clobbering real downloaded history with a partial live capture).

## Next recommended

`sdd-spec` and `sdd-design` (can run in parallel). New capability suggested: `paper-replay-parity`
(or `paper-replay-parity-gate`). Spec defines the recorder schema contract + gate assertions; design
covers recorder lifecycle/flush/gap policy, day-boundary file policy, and the synthetic-fixture shape
for the CI gate.
