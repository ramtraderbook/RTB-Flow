## Can the frozen signal pay less to trade? (V10 maker execution, corrected after verification)

**Question.** Every change of the frozen 12-rule position currently pays 6.5 bps
(taker at the open of minute 5 after the decision). Could a post-only limit order
at that same minute-5 open, filled only after price goes through the limit by at
least 0.5 bps, pay less without hurting the strategy? Four posting policies were
frozen before any result: P1 deadline 15 minutes; P2 60 minutes; P3 until minute
5 of the next decision (240 minutes), with an unfilled change rolled into the next
target; P4 re-posting at the current minute open every 15 minutes up to 60 minutes,
then taker. Maker fee 2.0 bps, no slippage; deadline taker 6.5 bps. Profit was
recomputed from actual fills and times (including funding on the real fill
minute), not by adding an average saving to the frozen result. The engine was
proved by reproducing the frozen result exactly with taker-at-minute-5 (max PnL
difference 0.0 on A and B). The signal itself is unchanged.

**Read first: the sealed saving metric was biased.** The sealed saving leaves out
changes that were carried because price ran away and were rolled into a later
order. For P3 that omission makes the sealed saving 4.5 bps by construction
(exactly the 6.5 - 2.0 fee/slippage difference), so E1, E2, E4 and E5 cannot fail
for P3. This also favoured P3 on the A selection in advance. P3 still wins on A by
honest saving and by annual return. Below, **honest saving** means total profit
difference versus the frozen execution divided by frozen turnover.

**Selection on A (2021-2024).** All four policies were eligible (positive saving,
annual return and Sharpe not below frozen). The sealed study selected P3 with its
sealed 4.5 bps saving; under the honest saving P3 is still highest (2.40 bps) and
has the highest annual return, so the selection stands.

**Four policies on both windows** (net of fees/funding; 6.5 bps frozen reference;
honest saving defined above):

| Window | Policy | Honest saving (bps/unit) | Annual gain (points) | Fill rate | Annual return | Sharpe | Max drawdown |
|---|---|---:|---:|---:|---:|---:|---:|
| A 2021-2023 | Frozen (taker at min 5) | 0.000 | 0.00 | 0% | 21.837% | 1.469 | 15.276% |
| A | P1 (15 min) | 1.37 | 0.54 | 92.7% | 22.379% | 1.505 | 15.050% |
| A | P2 (60 min) | 1.89 | 0.74 | 96.4% | 22.582% | 1.519 | 14.920% |
| A | P3 (next decision / 240 min) | 2.40 | 0.95 | 98.3% (994 of 1011) | 22.784% | 1.532 | 14.824% |
| A | P4 (re-post 4 x 15 min) | 1.40 | 0.55 | 100.0% | 22.389% | 1.506 | 15.006% |
| B 2024-2026 | Frozen (taker at min 5) | 0.000 | 0.00 | 0% | 19.321% | 1.316 | 26.291% |
| B | P1 (15 min) | 2.62 | 1.46 | 92.4% | 20.784% | 1.416 | 24.936% |
| B | P2 (60 min) | 2.98 | 1.67 | 95.9% | 20.986% | 1.430 | 24.886% |
| B | P3 (next decision / 240 min) | 3.45 | 1.93 | 98.5% (1030 of 1046) | 21.250% | 1.448 | 24.501% |
| B | P4 (re-post 4 x 15 min) | 2.90 | 1.62 | 99.9% | 20.938% | 1.427 | 24.783% |

P3 had 17 carries on A and 16 on B, none of which helped. Fees add 1.78 and 2.51
points a year on A and B; carries cost 0.83 and 0.59. Under the sealed metric P3's
4.5 bps was exactly the fee difference because carried changes were not priced;
under the honest definition it is 2.40 bps on A and 3.45 on B. The difference from
frozen comes from lower cost and actual fill timing.

**Descriptive checks (never used to choose).** Adverse selection and runaway cost
show up mostly in unfilled orders: on B, P1 filled orders saved +4.500 bps/unit
while the 78 unfilled P1 orders (taken at the deadline after price ran away) saved
-20.788 bps/unit; P2 filled +4.500 vs -33.961 for its 42 unfilled orders. P4's
only unfilled B order saved 0.0. P3 had no unfilled executed orders; its 16 carries
were rolled forward (27 carries under the 2 bps stress), and none of those carries
helped. With maker fee 0 instead of 2, P3's B annual return was 22.367% (Sharpe
1.524, drawdown 23.434% versus fee-2 21.250%, 1.448, 24.501%). By change size,
P1/P2 savings are positive in every size bucket; entries and exits both have
positive saving under all four policies (for example B P1 entries +2.759 vs exits
+2.496 bps/unit). Flips are the weak spot on A only: A P1 flips -11.707; on B all
29 flipped orders filled.

**Gates on B, once, for selected P3.** The sealed gates E1 (4.500), E2 (p =
0.0001), E4 (4.500 in each year) and E5 (4.500) could not fail because they used
the sealed metric. The honest gates are:

- E1 honest weighted saving >= 1.0 bps/unit: **3.45** -> pass.
- E2 month-block bootstrap one-sided p of saving <= 0 <= 0.05: **p = 0.0001**
  (10,000 draws, 36 monthly blocks) -> pass.
- E3 annual return and Sharpe above frozen, drawdown not more than 1 point larger:
  annual **21.250% vs 19.321%**, Sharpe **1.448 vs 1.316**, drawdown **24.501% vs
  26.291%** (limit 27.291%) -> pass.
- E4 honest saving positive in each of 2024, 2025, 2026: **3.84 / 3.19 / 3.43 bps**
  -> pass.
- E5 stress with 2.0 bps required penetration: honest saving **2.78 bps** -> pass.

On A with 2 bps required penetration, P3 adds only +0.26 points a year (p 0.26).

**Verification checks on the assumptions.**

- The reference charges 1.5 bps of taker slippage that real trades do not show for
  small orders (+0.03, -0.10, -0.27 bps at 1, 5, 30 s). Against a 5.0 bps taker P3
  adds +0.36 points on A (p 0.12) and +1.09 on B (p < 0.001). Planning value: about
  0.8 points a year, range 0.4 to 1.1.
- Tick replay (2025-11..2026-12-14, 414 orders): 3.76 / 3.53 / 2.98 bps at 1 tick /
  0.5 / 2 bps with a 1 s delay, close to klines (3.51 / 2.78 at 0.5 / 2 bps); 98-99%
  filled, median wait 6-9 s; a 9 BTC queue changes nothing at this size; 35-62% of
  posts would be rejected and must be re-posted at once. Three deliberately bad
  months (2021-05, 2023-03, 2025-04) lost up to 8 bps per unit: tail risk.
- The gain nearly disappears if price must go through by 3 bps.
- Without the 5 best episodes: A 6.93 to 7.79%, B 3.38 to 5.23%. In 2025-04..2026-07:
  -8.82 to -6.46%/yr, still losing.

**Verdict: a cost saving, not a new edge.** The sealed verdict was IMPROVES, and
corrected P3 still passes the honest gates on B, but the economic gain is small and
sensitive to slippage and penetration assumptions. P3 with immediate re-posting is
the candidate execution for paper. Carries are about 5 a year, so a few months
cannot measure the tail; paper fills are simulated and testnet has its own book, so
only small real orders show the queue. What to measure: real fees, taker slippage
at size, rejection rate and re-post time, fill rate and wait, partial fills, and
profit difference per unit including carries against a shadow taker at the same
second.

**Limits.** This is a kline study and cannot see queue position or partial fills.
The tick replay shows 98-99% filled, a median wait of 6-9 s and savings close to
the klines, but it covers one window and three deliberately bad months lost up to
8 bps per unit, so tail risk remains. P3 waits up to four hours and relies on
almost always getting filled. Only small real orders can measure the actual queue
behaviour. `IMPROVES` means worth measuring live, not proven, and the signal is
unchanged.
