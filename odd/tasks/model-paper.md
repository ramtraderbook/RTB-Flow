# Model paper bot: two simulated accounts for btc_multi_signal v1

Runs the frozen `btc_multi_signal v1` decisions on the existing Nautilus paper engine with
fictitious money, as its own separately started process, monitored in the `/modelo` page.
Paper only: no API keys, no testnet, no real orders.

## Specs

- S1 Accounts. «1. 10.000usd» «2. 250usd x3 de apalcanmeinto». Account A: 10,000 USDT, leverage 1.
  Account B: 250 USDT, leverage 3. Both receive the same decisions. No third account.
- S13 Account B from 2026-12-27: 500 USDT at 2x (replaces 250 at 3x, which never traded). Limits: day 16%,
  warn 20%, pause 30%, end 40%. Its test starts again; account A is not touched. Minimum rule, account B
  only: when the model's target is not zero but rounds below Binance's minimum (50 USDT, step 0.001 BTC),
  the size is the smallest order Binance accepts, on the model's side. A zero target still closes.
- S2 Decisions. Only the live scorer's decisions are used (every 4 hours, target exposure from
  -1 to 1). Target size = exposure x leverage x current equity / price. The frozen model, its
  scorer and its files are read-only.
- S3 Orders. Resting post-only limit at the current price as soon as a decision is published
  (about minute 12); if it would cross, it is posted again at once; it waits until the next
  decision; an unfilled change merges with the next target. Position changes only when the
  target changes. Binance step 0.001 BTC and 50 USDT minimum for orders that open or increase;
  skipped changes are recorded, never hidden.
- S4 Execution engine. Reuse the repository's Nautilus paper lane (sandbox execution on live
  Binance public market data). Fees 0.02% maker, 0.05% taker; funding charged at settlement.
- S5 Data safety. Missing, stale or unavailable decision: no opening and no increase; reductions
  allowed; shown on screen. Lost market data: same.
- S6 Loss limits, on each account's own equity. A: day loss above 8% pauses; 10% below its peak
  warns; 15% pauses; 20% ends the test. B, three times: 24%, 30%, 45%, 60%. A loss pause cancels
  orders, closes the position and waits for a manual resume. The end is final for the test.
- S7 Position mismatch between engine and expected position: pause, keep the position, show it.
- S8 Always on. «siempre debe estar activo el bot? un arranque separado aparte?» Separate start and stop
  scripts and its own supervisor that restarts it after a crash; state survives restarts without
  duplicate orders; after a short stop it takes the latest decision if at most 60 minutes old
  (counted as late); if older, it takes the current target at the next decision and records
  the missed ones. No automatic start with Windows (owner decision 2026-12-25).
- S9 Monitoring. «como monitoreamos? interfaz grafica?» In `/modelo`: both accounts with equity,
  open position, open orders, result, drawdown, trades, limits, last heartbeat, state (running,
  paused, ended, stopped) and reason; compared with the model's virtual result for the same dates.
  No Telegram.
- S12 Name shown to the owner: MAREA. Internal ids, files, endpoints and the frozen model keep
  `btc_multi_signal_v1`. Other bots may follow: this one has its own id, configuration and state.
- S10 Success after one month: every decision equal to the scorer; at least 95% of orders filled;
  result within 0.5% of capital (account A) of the simulation on the same days. Counters for this
  are kept from the first day.
- S11 Not switched on until the owner is told it is ready and says so.
- **S14** A separate watchdog starts MAREA again if it dies on its own. It does not change how MAREA trades, never undoes a deliberate stop, and is not started by Windows. Every fall is logged with its time. `status` must not show a dead worker as running.

## Tasks

- [x] T1 Paper process: strategy, accounts, orders, limits, state, supervisor, start and stop scripts, status API (S1-S8, S10) - route: worker, independent verifier - commits: 11497fd7, ba5041eb, 8ca8fc9c and the closing one of this branch
- [x] T2 Monitoring in `/modelo` (S9, S10) - route: worker - commits: 4246bb5d and the closing one
- [x] T3 Dry run on live data for several decisions, then report to the owner (S11) - route: parent - evidence: live runs with synthetic and real decisions, 2026-12-26; owner told, not switched on

- [x] T4 Account B: 500 USDT at 2x with the minimum rule (S13) - route: worker, parent check - commit: the closing one of feat/marea-account-b
- [x] T5 (S14) watchdog; route: worker, independent verifier (process control); commits: feat/marea-watchdog (closing one: order and options in one record)

## Log

- L1 (2026-12-26, owner, verbatim): «sacalo, solo 1 y 2 nos quedamos... 1. 10.000usd 2. 250usd x3 de
  apalcanmeinto siemprer debe estar activo el bit? un arranque separadro aparte? como monitoreamos?
  interfaz grafica?»
- L2 Earlier approved wording of the limits: proposed 2026-12-25 for the 10,000 account; the
  owner answered with the account changes only. Account B limits are the same limits times its leverage.
- L4 (2026-12-26, owner, verbatim): «si continúa... y luego puedo seguir creando otros bots o modelos
  cierto? no nos limitamos a este bot?»; asked for a name, MAREA was proposed, and the owner answered «si».
- L5 (2026-12-26) Independent verification of T1: no real order possible and money exact, but S3, S6 and
  S8 unmet (closes fill only the last trade's size and get stuck; a close can leave a remainder or fill at
  the old price; resume stays flat; unfilled remainders and skipped changes lost; `stop` can kill an
  unrelated process). T1 reopened. Late decisions up to 60 minutes accepted (S8 reworded by the parent).
- L6 (2026-12-27, owner, verbatim): «lo minimo que pide deberia ser la cantidad minima que permite
  binance pues»; «500x2!!». Study: results/multi_signal/report/floor.py (the minimum rule changed 250 at 3x
  from +57.2 to +57.4%/yr on 2024-2026, drawdown 61.0 to 60.5%).
- L3 Known before building (results/multi_signal/report/acct2.py): 250 USDT at 3x on 2024-2026 had a
  61% drawdown; about 5% of the changes are below Binance's minimum; largest exposure 2.2x of capital.
- **L7** (2026-12-29) MAREA's supervisor and both workers vanished together at 21:35:35 UTC: no error, no stop request, no Windows reboot, cause unknown. Restarted by hand about 21:53 UTC, both accounts flat, no decision missed. Owner: «no lo apage». Asked whether to add a watchdog that restarts it, respects his own stop and does not start with Windows, he chose «Sí, agregalo (recomendado)».
