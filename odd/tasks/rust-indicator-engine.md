# Rust indicator engine

Replace the per-tick Python work of the canonical Nautilus indicator actors (3.0/3.1/3.3) with one native Rust engine, exact to the current Python output, used identically in backtest, paper and live. Branch `feat/rust-indicator-engine` from master `cc33e356`. Cribado rebuild paused until this lands.

## Specs

- **S1 — Exact parity.** For every actor ported, the sequence of registry writes (key, value, order, timing incl. throttles, rounding, `None`) and every published `Data` object must be byte-identical to master `cc33e356` on real days (2026-08-01, 2026-08-02, 2026-08-04) and on synthetic edge tapes (empty periods, weekend zero-row days, day/week/month/quarter rollovers, exact bucket-boundary trades, checkpoint save/resume). Owner: "El objetivo es mantener fidelidad, determinismo y cualquier cuestión técnica semejante, parecida a estos dos términos, porque de qué me sirve tener un backtesting irreal o un backtesting que no simule eh co cómo se desarrolla una estrategia en operativa real y paper".
- **S2 — One code path.** The same native engine runs in Replay, Cribado cache build, paper, testnet and live; no backtest-only branches.
- **S3 — Determinism.** Identical inputs give bit-identical outputs across runs and processes; Replay Aug 1 repeated twice identical; Cribado day identical across two builds.
- **S4 — End-to-end identity.** Fresh Replay metrics/trades/equity byte-identical to master for Aug 1/2/4; Cribado Aug 1 snapshots identical in every key; full Nautilus suite green; fidelity gates PR pass.
- **S5 — Measured speed.** Report per phase the measured wall time of the Aug 1 cache build and Replay vs master (master baseline: cache 107.8–109.0 s, Replay 36.5–37.6 s, one worker). Owner goal: "hacer más eficiente el tema del backtesting ... utilizar un lenguaje más rápido como RUST"; target is as close as exactness allows to the bare engine (1.5–3.6 s/day measured).
- **S6 — Rollback.** Each ported actor keeps a switch to the Python implementation until its parity is proven; the switch is removed only after S1–S4 pass for that actor.

## Tasks

- T1 (S1, S5) Inventory and oracle harness: list every canonical actor, its keys, cadence, cross-actor reads and state; record master registry-write streams for the real days and edge tapes as golden files. Route: explorer + worker. Commit: —
- T2 (S2, S3, S6) Engine skeleton: PyO3 crate, single native dispatch per trade, registry bridge, checkpoint state, Python fallback switch. Commit: —
- T3.. (S1, S4) Port actors in cost order (measured Aug 1 share): PriceLevels, AggressiveOrderTracker, VwapMultiperiod, OHLCV, Imbalance, VWAP, AggTradeOrderFlowExtras, Absorption, Delta, LevelRejection, CVD, remaining 3.0/3.1, Technical 3.3; fold existing native VP/BarStats/Footprint/Sweep glue into the engine. One work unit per actor group, each with parity evidence. Commit: —
- Tfinal (S4, S5) End-to-end identity, suite, gates, independent verification, timing report; then Cribado rebuild plan. Commit: —

## Log

- L1 (owner, 2026-12-02): "Vamos a conversar sobre el siguiente tema... Un solo "motor de indicadores" en Rust que reemplace a los 27 actores de Python ... ¿Unautilus trader tiene todos sus indicadores en RADs? ... Nos estamos enfocando en la decisión incorrecta, y lo mejor, y la decisión correcta sería hacer más eficiente el tema del backtesting, el tema de. de cómo procesamos la información o utilizar un lenguaje más rápido como RUST ... y quiero poder tomar la decisión de migrar por completo todo lo que corresponde obviamente no a Rast o quedarnos así como estamos ... El objetivo es mantener fidelidad, determinismo ... Esto nos ayuda a encontrar con mayor rapidez estrategias rentables mucho mejor."
- L2 (owner decision, 2026-12-02): "Pausar el caché y migrar todo a Rust primero" — no Cribado rebuild until the migration is complete.
- L3 (evidence): bare NautilusTrader 1.227.0 engine on Aug 1 (399,219 ticks): 1.5 s no actor, 1.75 s one empty Python actor, 3.6 s with five internal bar timeframes; our Replay 37 s, cache 108 s (>90 % is our indicator code). Prior native ports: VP, BarStats, Footprint, Sweep (Replay −41/−44 %, cache −31 %). Lazy-publication prototype was exact but slower (+31 %/+82 %), rejected.
- L5 (T1 evidence): oracle recorder + record_oracle.py; Aug 1 recorded twice byte-identical (27 actors, ~94M registry writes, ~15 min with recorder vs 120 s without); golden/2026-08-01.json; five synthetic tapes (weekend, gaps, quarter, week, boundaries) goldens, two fresh processes identical; tests 13 passed, 3 opt-in real-day skipped, 1 strict xfail.
- L6 (T1 finding, pre-existing behavior to reproduce, not fix): Footprint `_expire_pending` drops pending 15m/1h copies only on a cold start with a leading gap (17×15m, 76×1h on the gaps tape; 0 on real Aug 1). Fix separately later with its own golden update.
- L7 (T1 finding): checkpoint resume of the same chunk: all 576 5m decision snapshots identical to continuous; Monday streams identical for all actors; Sunday has extra pre-restore `on_start` seed writes (Funding 10, Liquidation 145, NetPositions 8) later overwritten by restore (funding value None = restored value). Native engine must reproduce this or the resume oracle must treat pre-restore on_start writes as their own bucket.
- L8 (T1 evidence): goldens for 2026-08-02 (1,312 s with recorder) and 2026-08-04 (1,898 s; 163,768,100 registry writes, 0 unattributed — full coverage proven) added; T1 complete except Aug 2 coverage counters (recorded before the counter existed).
- L9 (owner decision, 2026-12-03): Judgment Day (dual blind review) at the close of each tanda (design + that tanda's ports) and one final round over the whole engine before the PR; not per indicator (per-indicator exactness is covered by unit parity, edge tapes and the real-day oracle).
- L4 (fact): NautilusTrader 1.227.0 ships classic indicators in both Cython and Rust (PyO3: EMA, RSI, VWAP, ATR, Bollinger, MACD…) but no order-flow indicators; ours are custom.
