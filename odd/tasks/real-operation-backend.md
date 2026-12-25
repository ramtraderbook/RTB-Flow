# Real-operation backend, ready with the gates closed

Goal: the backend can operate with real money when the owner decides it. Nothing is armed and no real order is sent here.
Branch `feat/real-operation-backend`, on top of `feat/open-intrabar-testnet` (see `event-trading-live.md`).

## Specs

- S1 — Owner: "No voy a operar en real aun, solo quiero tener listo el backend para poder operar en real cuando lo necesite". The five gates stay closed by default and none is weakened. No test or script of this work sends an order to any venue.
- S2 — Only sessions whose orders really went to the testnet venue count as evidence. A plain `--testnet` session with simulated fills never counts, even with a gate that says `enabled=True, dry_run=False`. An old snapshot that cannot prove it does not count.
- S3 — Mainnet requires the same latency and robustness receipts as paper and testnet, and there is no flag that skips them on mainnet.
- S4 — The daily loss limit holds for the whole UTC day and the whole account lane: a restart or a new session id does not give a new budget. It counts realized results with fees plus the open loss. An unreadable ledger refuses to arm. The position limit counts the open exposure plus the new order.
- S5 — One operator command shows the position and the orders of the venue, and flattens them when asked, also with the trading process dead. It only shows by default; flattening needs an explicit confirmation, uses reduce-only orders for the exact position, cancels the rest, and reads the venue again to prove that it ended flat. Testnet by default; mainnet needs its own explicit flag.
- S6 — The operator learns of a problem where they already look: the fleet page, the session list and the Telegram monitor show process death with a possible open position, protection fault, safety net, entry hold by data delay, unproved difference with the venue and kill switch.
- S7 — One operator guide, in Spanish, short: before arming, arm, watch, stop, disarm, and what to do if the process dies with an open position. The other documents point to it and do not contradict it.
- S8 — Event modes (`interval`, `on_change`, FOK, IOC, native brackets) stay refused on mainnet until the supervised testnet session passes. Installing their protection in the mainnet branch is a later task with its own Judgment Day.

## Tasks

- [x] T1 — S1, S2, S3, S4 — writer — commit: `fix(live): count only real testnet evidence and keep the daily loss`
- [x] T2 — S1, S5, S6 — writer — commit: `feat(live): flatten from the venue and alert on a dead session`
- [x] T3 — S7 — writer, after T1 and T2 — commit: `docs(live): operator guide for real operation`
- [ ] T4 — S8 — after the testnet session — commit: `feat(live): install intrabar protection in the mainnet lane, closed`
- [ ] T5 — Judgment Day of the whole branch, then merge with the gates closed

## Log

- L1 (owner, 2026-12-25): "No voy a operar en real aun, solo quiero tener listo el backend para poder operar en real cuando lo necesite". Earlier: "cuando sea necesario lana la skill dia del juicio... continua hasta terminar todos estos pendientes y luego debemos dejar perfecta la operativ en paper y luego operativa real...".
- L2 (read-only map, ee1807bc): no path to a real order without the five gates was found. Gaps: `derive_mainnet_evidence.py` accepts plain `--testnet` sessions, because the pass-through gate of simulated fills publishes `enabled=True, dry_run=False` and the snapshot says `mode=testnet` (confirmed by the parent); mainnet skips the latency and robustness receipts (confirmed by the parent); a flat restart or a new session id gives a full daily loss budget again, and open loss does not count; the flatten request is a file that only a live process reads; the fleet page and the Telegram monitor do not show the new states; the promotion guide contradicts the code in several places.
- L3 (T2, 18b631df): `scripts/flatten_venue.py` and the alerts of the fleet page, session list and Telegram monitor. The parent repeated 77 Python and 53 frontend tests: pass. The command has never spoken to a real venue: first use, read only, on testnet before the supervised session. Fields that no producer writes yet: live orders in the snapshot (`open_orders`), so a dead session with orders and no position is not detected; `unproved_in_a_row` arrives with T15 of the event document.
- L4 (parent, reading of the first version of T1): suspected and given to a writer to prove: an entry that waits counted twice against the position limit; unknown exposure or open loss read as zero; a failed write of the ledger that does not stop entries; a result realized with the process dead missing from the day.
- L5 (T1, 5758b046): of the parent's doubts, the double count of a waiting entry was refuted; proved and repaired: overlap of a filled LIMIT entry, unknown exposure or open loss read as zero, failed ledger write, stale price, kill switch across days, and a result realized with the process dead (`--declare-daily-result`). Earlier testnet sessions no longer count as evidence, because they carry no venue proof. The parent repeated the gate, evidence, ledger, maker and reconciliation tests: pass.
- L6 (T3, f1d6c8bb): docs/REAL_OPERATION_GUIDE.md, and the other documents point to it. The snapshot lists the live orders, so a process that dies with orders and no position is detected. Pending after the merge of the event branch: the old refusal text quoted in docs/SIGNAL_ENGINE.md and docs/NAUTILUS_BACKTESTER_USAGE.md.
- L7 (parent, 10163706, 2026-12-25 09:06 UTC): first real use of `scripts/flatten_venue.py`, read only, against Binance Futures testnet: exit 0, flat, 0 normal and 0 conditional orders. The owner's testnet keys work. Before this the command did not load the keys as the launcher does; repaired with 19 more tests (56 pass). Flattening a real testnet position is still untested: to do during the supervised session.
- L8 (testnet, bot alive, 12:56 UTC): `--flatten` closed 0.0080 at once, but did not recognise its filled order (enum text) and waited 28 s; the live bot opened another position 7 s later. Repaired in 230d350b, 63 tests with the real decoded types; exit 3 when the live bot reopens. Order for the operator: stop the bot, check, flatten.
- L9 (testnet, crash drill 1, 13:18 UTC): bot killed with a LONG of 0.0040. Five seconds later the venue still had the stop for the whole quantity and the second target; 14 s after the kill the stop filled by itself and the account was flat. The flatten command only confirmed it, so the drill is repeated with a wide stop.
- L10 (testnet, crash drill 2, stop at 1.5 %, 13:20 UTC; `results/event_testnet/crash2.out`): bot killed with a LONG of 0.0080, and `flatten_venue.py --flatten` closed exactly 0.0080 at 13:20:20.774 in three slices; account flat, no order left.
- L11 (merge of origin/master with testnet open, PR #441): the ledger was opened before the wiring check, so a refused start left its lock held; now it is opened after. Guide and documents say that testnet accepts event modes under supervision. T4 is unblocked by the supervised sessions and waits for T17 of the event document.
