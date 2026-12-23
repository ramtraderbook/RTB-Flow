# Event trading below 5 minutes, in Replay and in paper/live

Continues `event-driven-evaluation.md` (PR #414). Branch `feat/event-trading-live`, stacked on 370515bd.
NautilusTrader is the reference (`examples/strategies/orderbook_imbalance.py`); reuse its pattern before writing our own.
No Cribado-hashed file is edited: hash stays `58fcc43c78e8010e`. Mainnet stays blocked.

## Specs

- S1 — Owner: "necesito tener operativo por completo el tema de operativa por evento o 0.5 segundos o 1 segundo.... en backstesting y claro en paper/live". Entries can be evaluated per event, every 0.5 s and every 1 s in Replay, paper and testnet.
- S2 — Owner: "Pausa de 300 s: si no la bajás en el YAML con cooldown_seconds, limita las entradas aunque se evalúe en cada evento." In `interval` and `on_change`, an absent `cooldown_seconds` means 1 s, the default of the Nautilus example (`min_seconds_between_triggers`). An explicit value always wins. `bar_close` keeps 300 s.
- S3 — `evaluation.interval_seconds` accepts `0.5` besides the integers accepted today. Any other fraction, bool, string, NaN or infinity is rejected with the current style of error. The grid stays on UTC trade time and the metrics report the real value.
- S4 — Owner: "Freno propio en L2: nuestros indicadores del libro se actualizan como máximo cada 0,5 s. Alcanza para operar al segundo, pero no para reaccionar a cada cambio del libro." The seven raw-L2 actors already publish on every 100 ms sample, and bucketed data is recorded once per second, so only Layering needs it: optional `evaluation.l2_update_ms`, an integer multiple of 100 from 100 to 500, default 500 (byte-identical), only valid in `interval` and `on_change`. It is part of the strategy, so Replay and live read the same value, and the metrics record it.
- S5 — Owner: "Orden FOK: es lo que más conviene copiar. Fija el peor precio aceptable; una orden a mercado no lo hace." Intrabar strategies can enter with a limit order FOK (all or nothing) or IOC at a worst price declared in the YAML. A killed order leaves no position, signal, cooldown or daily count. Position size is never changed silently to obtain a fill. Replay states how much liquidity it assumes. YAML: `execution: {entry_order: limit_fok | limit_ioc, max_slippage_bps: N}`; the worst price is the decision price moved by N bps against the entry and rounded so that it is never worse than declared. In Replay the paired quote offers the full order at the touch price, the same assumption market entries already have, so price protection and latency are modelled and available quantity is not; the metrics label it.
- S6 — Owner: "Vivo: en Nautilus el mismo código corre en backtest y en real. En nuestro caso, estos modos todavía son solo para backtest". `interval` and `on_change` run in paper and testnet with the same strategy code, with stops acting inside the bar. Mainnet rejects them with a clear error. Paper and testnet always use native brackets for these modes (there is no bar-close alternative inside the bar); the run says so. As in Nautilus, the venue book is fed by the real quote stream (best bid and ask) in paper; no synthetic quote is invented in live. Decisions use exchange event time, never the wall clock.
  A real venue fills market, FOK and IOC entries in several slices as a rule: the open quantity is always covered by the stop, and targets never exceed it, whatever the order of fills, acceptances and rejections.
- S7 — "para que luego ppaper/live no se quede solo con operativa de 5 miniutos": L2 conditions work in paper with `on_change`: the snapshot reaches the strategy after its actor, as in Replay. Depth keeps its SCREENING, non-promotable tier.
- S8 — Owner: "recuerda que tenemos dia del juicio": Judgment Day over the complete change before the final merge.
- S9 — Real paper sessions are compared with a fresh Replay of the same period, trade by trade.
- S11 — A strategy can always be evaluated when its own conditions can: the actor that publishes `ohlcv_close` is planned for every strategy, in every lane and mode, also with `macro_entry_gate_enabled: false`. A run in which a guard blocked every entry evaluation says so loudly in the log and in the metrics, naming the guard; it never looks like a run without signals.
- S10 — One L2 idea at second-level cadence is tested in fresh Replay. Its result does not condition S2-S9.

## Tasks

- [x] T1 — S2, S3, S4 — writer — commit: `feat(signals): sub-second cadence for intrabar entries`
- [x] T2 — S10 — study — parent and writer
- [x] T3 — S5 — writer — commit: `feat(signals): FOK and IOC limit entries for intrabar strategies`
- [x] T4 — S6 — writer — commit: `feat(live): run intrabar strategies in paper and testnet`
- [x] T5a — S6, S26 — writer — commit: `fix(live): protect every filled slice of an intrabar entry`
- [x] T5b — S6, S9 — writer — commit: `fix(live): act on what the first real paper session showed`
- [ ] T5c — S11 — writer — commit: `fix(signals): never skip a strategy silently for a missing price`
- [ ] T5 — S7 — writer — commit: `feat(live): deliver L2 snapshots to intrabar strategies in paper`
- [ ] T6 — S8 — Judgment Day
- [ ] T7 — S9 — paper run and comparison — parent

## Log

- L1: "acepto tu orden y luego resuelve: Diferencias que importan - Pausa de 300 s: si no la bajás en el YAML con cooldown_seconds, limita las entradas aunque se evalúe en cada evento. - Freno propio en L2: nuestros indicadores del libro se actualizan como máximo cada 0,5 s. Alcanza para operar al segundo, pero no para reaccionar a cada cambio del libro. - Orden FOK: es lo que más conviene copiar. Fija el peor precio aceptable; una orden a mercado no lo hace. - Vivo: en Nautilus el mismo código corre en backtest y en real. En nuestro caso, estos modos todavía son solo para backtest.... receurda que tenemos dia del juicio... necesito tener operativo por completo el tema de operativa por evento o 0.5 segundos o 1 segundo.... en backstesting y claro en paper/live (aunque paper y live aun no la tenemos perfeccionado, pero ya deberiamos, aunque sea este tema) para que luego ppaper/live no se quede solo con operativa de 5 miniutos"
- L2: earlier message: "recuerda que nautilus trader es nuestro repositorio de referencia!! no tienes que inventar el agua tibia!!1 revisa como ellos implementan este tema y hagamos algo semejante!"
- L3 (exploration): synthetic Replay quotes carry the size of one trade, so a position-sized FOK would be killed almost always; the Nautilus example caps the size to the level. The scope check runs in `__init__`, before the `--native-brackets` opt-in. `LiveL2FeedThread` delivers only to `LayeringActor`, never to the strategy. The L2 zone-trigger line is closed without edge.
- L4 (T1): reviewed by the parent, 93 new tests rerun. `max_daily_trades` keeps its default of 10, which also limits second-level strategies unless the YAML declares it; kept as a safety limit and documented.
- L5 (T3): reviewed by the parent, 53 tests rerun. `_strategy_uses_limit_tif` hides a load error behind `strategies = {}`; the CLI sets the flag before, so it is left to Judgment Day (T6). T2 lives in `l2-second-level.md` on branch research/l2-second-level.
- L6 (T4): 55 new tests rerun by the parent; live files 584 passed (writer). Gap reported by the writer and not accepted by the parent: a slice that fills after the stop was accepted does not resize it (T5a).
- L7 (first real paper session, commit 70d353f0, 20 min, interval 0.5 s, FOK 2 bps, a diagnostic strategy without edge; log and harness in `D:/RTB-Flow/results/event_paper`): 48 entries sent, 37 filled, 11 killed; no unprotected position seen. Findings for T5b:
  1. Five stops that had been resized after TP1 were filled twice by the sandbox; the engine rejected the second fill ("Order overfill rejected"), 9 messages. Find out whether the sandbox account or position was altered and whether our resize causes it.
  2. "Cannot cancel an order with INITIALIZED" 48 messages, several per killed FOK entry (11 killed).
  3. Decision to submit takes 88 ms (median) and up to 217 ms, because the entry waits for a later market event. That wait exists so that Replay cannot fill on the decision trade; live has a real book and does not need it unless the book is older than the decision.
  4. Trades reach us about 120 ms older than the best bid and ask, so the sandbox logs "Skipping stale trade" 18,716 times; and it skips 311,285 quotes as stale, often by 1 ms (60 of the 62 MB of log). Find out whether these are duplicates or real quotes that the simulated venue is losing, because that would make paper fills wrong.
- L8 (T5a): RED 33 failed, GREEN 80 passed; reruns by the parent passed. The non-intrabar live market entry does not have the gap: its stop covers the intended quantity.
- L9 (T2, details in `l2-second-level.md` on research/l2-second-level): null, 0 of 12 configurations pass; the best gross mean equals its baseline. The technical Replay of 2026-12-15 made 0 signals while the independent counter finds 82. Cause: with `macro_entry_gate_enabled: false` and no price indicator in the conditions, the planner leaves OHLCVActor out, `ohlcv_close` stays None and the guards of `on_bar` and `_intrabar_entry_guards_allow` skip every evaluation (206,340 of 206,340 in a probe). It exists on master and affects bar_close too. S11 and T5c added.
- L10 (T5b): 1, the stop was not resized after TP1 for non-maker entries, so the sandbox kept its full size and refilled it on the next tick; the account was not altered (final balance equals 500 plus the ledger). 2, harmless: the sandbox cancels a killed FOK before its acceptance is applied. 3, live now submits at the decision when the last real quote is not older than it, with a fixed limit of 1 s of exchange time. 4, the 311,285 skipped quotes were real: trades advanced the clock of the simulated book, so intrabar paper now feeds the venue with quotes only. Fills of the first session were made with an incomplete book.
