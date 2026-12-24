# L2 book-imbalance continuation at second-level cadence

Task T2 / S10 of `event-trading-live.md`. Branch `research/l2-second-level`, stacked on 9d005eab.
Research only: SCREENING evidence, no promotion.

## Specs

- S1 — Owner: "la idea es poder abrir operaciones/logicas menor a 5minutos o en el caso de operar con data L2 pues abrir operaciones al evento o al segundo". One idea, taken from NautilusTrader's `OrderBookImbalance` example: enter in the direction of a strong resting-book imbalance, confirmed by aggressive flow in the same direction, away from the closed zone-trigger line (VAH, VAL, VPOC).
- S2 — Preregister before looking at any return: exact condition, sides, thresholds, stop, target, maximum hold, cooldown, costs, days for design and days held out, and the pass rule. At most 12 configurations in total, all reported.
- S3 — Step A measures the gross forward return after the trigger at 1, 5, 30, 60, 300 and 900 s against a same-time-of-day random baseline. Step B is the fresh Replay Nautilus of the frozen configuration and is run in any case on at least one full held-out day, because it also proves the event path on a real L2 day.
- S4 — Costs: taker 0.05 % per side plus the existing slippage haircut. The verdict states gross and net separately.
- S5 — Memory: stream one day in bounded chunks, never `load_raw_l2()`. One process at a time, below-normal priority, stop itself under 12 GB free.

## Tasks

- [x] T1 — S1-S5 — protocol, streaming script, tests, strategy YAML — writer
- [x] T2 — S3, S4 — run and verdict — parent

## Log

- L1: the owner approved the order of `event-trading-live.md` L1, where this study is step 2.
- L2: local raw L2 days: 2026-12-14 to 2026-12-23 from our recorder (`data/btcusdt/depth_l2_raw`), and 2026-06-17 to 2026-12-13 from an uncertified historical provider (`results/data-recovery/historical/cryptohftdata`).
- L3: protocol amended twice before any return was computed (first trigger was absorption at value areas; then the burst key, which checks BUY first, was replaced by 5-minute net aggressive volume). Frozen in this commit.
- L4 (step A, design 2026-12-15..19): 0 of 12 configurations pass. Best gross mean +5.41 bps at 900 s (long_t25), equal to its same-minute baseline (+5.43); largest uplift over the baseline +0.78 bps at 300 s, against 12 bps of round-trip cost. Verdict: null for this idea on these days and this bucketed book; no thresholds are retuned.
- L5 (step B, long_t25_medium, event-path check only, 2026-12-20..22): 0 trades. The independent counter finds 0 triggers of that threshold on the three days, so the Replay is right but proves nothing about the path; it is repeated on 2026-12-15 (design day, 82 admitted triggers) as a technical check.
- L6 (technical check of the event path, 2026-12-15): with the missing price actor fixed (PR #422) and a valid order size, all 57 decisions (42 LONG, 15 SHORT) fall on the exact millisecond of a trigger of the independent counter. The YAML files of this study ask for 100 USDT, which rounds below the venue minimum, so they trade only with a larger size (900 was used). Net -49.21 and -10.02 USDT.
