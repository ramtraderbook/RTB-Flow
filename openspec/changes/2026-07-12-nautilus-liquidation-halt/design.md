# Design: Real Maintenance-Margin Liquidation Halt (Nautilus native lane v1)

## Owner Decision — Option B (conservative bar-close v1)

This revision addresses JD round-1 CHANGES_REQUESTED (both blind judges). The
seam stays a **5m `on_bar` bar-close check** — NOT a full intrabar
`SimulatedExchange` liquidation-order rewrite (that is a documented fast-follow,
`simulator.py` / native intrabar competition). The design is reworded to the
ACTUAL, defensible behavior below; the earlier "liquidation always precedes
SL/TP" framing (D-001) is retracted.

**What v1 actually guarantees.** The dangerous *fabricated-edge* case — the
worst intrabar price breaches the liquidation price AND the position survives
the bar without its SL/TP filling — IS caught: the position is still open when
`on_bar` reaches the liquidation check, `_check_liquidation` fires, and
force-closes at the liquidation price. **That is the fidelity win.** Three cases,
all defensible:

| Case | Reality | v1 behavior | Verdict |
|---|---|---|---|
| Worst price breaches `liq`; SL/TP does NOT fill this bar; position survives to bar-close | Real venue liquidates | Liquidation fires at bar-close at `liq` | ✅ fidelity win (kills fabricated edge) |
| Wider SL (beyond `liq`) fills intrabar first (default bracket mode) | Venue would liquidate at `liq` (smaller loss) | Exit booked at SL price = LARGER loss than `liq` | ✅ CONSERVATIVE — never fabricates edge, if anything pessimistic (accepted v1) |
| SL is CLOSER to entry than `liq` | SL fires first in reality too — no liquidation | SL fires; no halt | ✅ correct |

So the spec MUST NOT claim liquidation precedes SL/TP. It states: **liquidation
fires at bar-close when, after the bar's normal exit processing, the position
remains open AND the bar's worst intrabar price breached the liquidation
price.** This is a **per-position halt, not a run halt** (D-009).

## Technical Approach

A bespoke, in-process cross-margin breach check runs each 5m `on_bar` in
`yaml_signal_strategy.py`, **AFTER the SL/TP/condition exit loop** (:1001–1059+),
gated so it only evaluates when a position is *still open* at bar-close. It
reuses the open-position state (`_native_open_trade`: entry_price/qty/side;
`_native_current_equity`). On breach it synthesizes a forced close at the
liquidation price in the shadow ledger (`native_trade_history` →
`native_trades_for_metrics`, the native lane's source of truth), mirroring the
trusted END_OF_DATA synthetic-close pattern (:4059–4154), books the loss+fee via
one equity snapshot, then submits a **ledger-neutral** reduce-only NT flatten and
suppresses further entries that bar. Native lane only; compat mirror deferred.

**Seam placement (D-001 resolution).** Moved from *before* the exit loop to
*after* it. In default native-bracket mode the SL/TP are native reduce-only
orders the `SimulatedExchange` fills intrabar in tick order and dispatches as
events *before* `on_bar` runs — so a position closed by SL/TP is already
`_native_open_trade is None` when the check runs and the check no-ops. Only a
position that genuinely survived the bar reaches the check.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Seam timing | Bar-close, AFTER exit loop, position-still-open gate | Before exit loop (round-1 D-001) | SL/TP are intrabar native orders; "liq first" was false under default mode. Post-exit gate = defensible conservative v1 |
| Margin model | Cross (one rolling equity pool = `_native_current_equity`) | Isolated per-position | Repo funds all positions from one pool; isolated = larger arch change |
| Trigger price | Last-price proxy: `bar.low` (LONG) / `bar.high` (SHORT) | Binance mark-price | No mark series in backtest; documented revisable default |
| Close mechanics | In-ledger synthesis at `liq` price + **ledger-neutral** reduce-only flatten to NT | Real NT market close as price source | NT flatten fills next-tick, not at `liq` → non-deterministic; in-ledger keeps bit-exact liq PnL. Flatten only keeps NT portfolio flat |
| Halt PnL | `sign·(liq−entry)·qty_rem − taker_exit_fee` (entry fee handled separately per F1) | Bankruptcy price + clearance fee | Simpler faithful default; revisable |
| Halt signal | **Event-based**: count `exit_reason="liquidation"` rows → `liquidation_halts` metric | Reuse depletion `liquidated` flag | Cross liquidation leaves residual equity>0 ⇒ `liquidated` stays False (D-003) |
| Tier selection | **Iterative bracket search** on solved `liq` | Entry-notional tier (self-inconsistent) | Closed-form valid only if tier matches tier at the solved liq notional (D-006) |
| MMR data | Versioned JSON + typed accessor module | Literals in code | Auditable, dated, Binance updates tiers |
| Enablement | `liquidation_halt_enabled=True`, CLI `--no-liquidation-halt` | Always-on hardcode | No-op on non-liquidating bars ⇒ bit-exact regardless; flag = rollback/debug |

## Firing Gate (D-002 — never fire in live/paper/testnet)

`_check_liquidation` mirrors the EOD synthetic-close 5-condition gate
(:4061–4067). It returns immediately unless ALL hold:

```
    self._sim is None
    and self._config.execution_mode == "nautilus_trade_fill"
    and not self._config.live_mode                 # ← D-002: never in live/paper/testnet
    and self._native_open_trade is not None
    and self._native_open_trade.get("status") == "OPEN"
```

Plus v1 breach preconditions:

```
    liq > 0.0                                       # ← D-011 guard (no phantom liq at 0)
    and position was OPEN at the START of this bar  # ← v1: avoid same-bar-entry false liq
    and worst_price breaches liq
        (LONG: bar.low  <= liq ; SHORT: bar.high >= liq)
```

The "open at bar start" flag is sampled at the top of `on_bar` (before the exit
loop) into a local, so a position *entered this same bar* cannot be liquidated on
its entry bar (v1 conservative scope; refine with intrabar sequencing in the
fast-follow).

## Liquidation Formula (LOCKED — Binance USDT-M cross)

Both judges independently verified the math (LONG/SHORT numeric examples match
the Binance cross formula). Maintenance-margin identity at liquidation
(`mark = liq`), `WB = equity_cross`, `side_sign = +1` LONG / `−1` SHORT, tiered
`mmr` + maintenance amount `ma`:

    WB + side_sign·qty·(liq − entry) = qty·liq·mmr − ma      (MM = notional·mmr − ma)
  ⇒ liq = (WB + ma − side_sign·qty·entry) / (qty·(mmr − side_sign))

- **LONG**: `liq = (WB + ma − qty·entry) / (qty·(mmr − 1))` (denom < 0 ⇒ liq below entry)
- **SHORT**: `liq = (WB + ma + qty·entry) / (qty·(mmr + 1))` (liq above entry)

### WB basis (D-007)

`WB` = `_native_current_equity` **minus the open trade's un-booked entry fee**.
Rationale: `_native_current_equity` changes only on realized closes; while a
position is open its ENTRY commission has NOT yet been rolled into the shadow
equity (same F1 asymmetry the EOD path books at :4113–4146). Using the raw
equity overstates `WB` by one entry fee ⇒ liq slightly optimistic. So:

    WB = _native_current_equity − entry_fee_open        (entry_fee_open from _native_open_trade["entry_fee"])

If `_native_position_snapshot_fired` is True (a partial TP already booked the
full entry fee via its snapshot), `entry_fee_open` is treated as 0 for `WB` (the
fee is already inside equity) — same discriminator the F1 machinery uses.

### `qty` — remaining quantity (D-005)

`qty` in the formula and in the halt PnL/notional is the position's **REMAINING**
open quantity after any partial TP, NOT the original entry quantity. Read from
the live position state (`_current_position` remaining size / `_native_open_trade`
residual), never the entry qty.

## Tier Selection — Iterative Bracket Search (D-006)

The closed-form `liq` is only valid if `(mmr, ma)` are the tier for the notional
*at the solved liq price*, not at entry. On large excursions entry-notional and
liq-notional can fall in different brackets ⇒ self-inconsistent.

```
solve_liq(equity, entry, qty, side):
    tier = maintenance_tier(qty * entry)          # seed with entry notional
    for _ in range(MAX_TIER_ITERS = 8):           # bounded, deterministic
        liq = liquidation_price(equity, entry, qty, side, tier)
        if liq <= 0: return liq                    # degenerate; caller guards liq>0
        tier2 = maintenance_tier(qty * liq)        # tier at the SOLVED liq notional
        if tier2 == tier: return liq               # fixed point → consistent
        tier = tier2
    return liq                                      # converged-enough / last iterate
```

Bounded iteration count keeps it deterministic and terminating. A **cross-tier
accessor test** asserts a position whose liq notional lands in a different
bracket than its entry notional resolves to the liq-notional tier.

## MMR Reference Data

`backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`:
`{version, source_url, retrieved_date, symbol, brackets:[{max_notional, mmr, ma}]}`.
Seed (BTCUSDT USDT-M, **verify vs live Binance before merge**): 50k→0.4%/0;
600k→0.5%/50; 3M→1.0%/3050; 12M→2.5%/48050; 70M→5.0%/348050; …
Accessor `margin_tiers.py`: `maintenance_tier(notional)->(mmr,ma)` (first bracket
whose `max_notional ≥ notional`), `liquidation_price(equity, entry, qty, side,
tier)`, `solve_liquidation_price(...)` (iterative wrapper above).

## Halt Signal — Event-Based (D-003)

Do **NOT** reuse the depletion `liquidated` flag (`realized_final <= eps`,
metrics.py:259) as the halt signal: a *cross* liquidation force-closes ONE
position at its liq price and leaves residual account equity > 0, so
`realized_final` stays well above `eps` and `liquidated` stays False.

Instead:

- Each forced close writes `exit_reason="liquidation"` on its trade row.
- `metrics.py` `calculate()` computes a new **`liquidation_halts`** = count of
  trades with `exit_reason == "liquidation"` (naturally available from the
  `by_exit` iteration at :549–566; also expose in the return dict at :581+).
- "A halt occurred" reporting ORs `liquidation_halts > 0` into the existing
  `liquidated`/`equity_floor_masked`/`mtm_liquidation_breach` banners — it does
  NOT overwrite `liquidated`'s depletion semantics.

`liquidation_modeled` (run_backtest_nautilus.py:2452) flips to **True** when the
halt path is enabled (was hardcoded `False`).

## Close Mechanics — Ledger-Neutral Flatten (D-004)

The synthetic in-ledger close is the source of truth for the liq PnL. The NT
reduce-only flatten exists ONLY to keep the `SimulatedExchange` portfolio flat.
Its fill MUST NOT fabricate a phantom entry row or double-book a fee (mem #2483).
Route it through the **existing** `_native_compensating_close_ids` ledger-neutral
swallow (the overfill-flatten pattern, :2718–2736 build + :2354–2358 swallow):

```
    order = self.order_factory.market(instrument_id=..., order_side=<opp>,
                                      quantity=<remaining>, reduce_only=True)
    self._native_liquidated_position_id = <closing position_id>   # D-008 scoped guard
    self._native_compensating_close_ids.add(str(order.client_order_id))
    self._record_submitted_client_order_id(order)
    self.submit_order(order)
```

When the flatten fill arrives, `on_order_filled` (:2354–2358) sees the
client_order_id in `_native_compensating_close_ids`, records only its commission
(already ledger-neutral — the synthetic row owns the PnL), and returns WITHOUT
opening an entry row. Do **NOT** add a bare `_native_liquidation_fired` boolean
on `on_position_closed`.

## Partial-TP-then-Liquidation Payload (D-005)

A position that took a partial TP and is then liquidated must not double-count
the entry fee (the F1 blocker class). Mirror the EOD `eod_fee_booked_to_equity`
machinery (:4122–4146):

- Discriminator: `_native_position_snapshot_fired`. If True, a prior partial
  snapshot already booked the FULL entry commission (NT `Position.realized_pnl`
  is cumulative and nets the entire entry fee from the first fill) ⇒ do NOT
  re-book it; stamp `liq_fee_booked_to_equity=False` so `reconcile_three_way`
  doesn't subtract it again.
- If False (no partial), book the entry fee once alongside the liq loss.
- The equity snapshot passes an **exact cumulative** `realized_pnl` payload to
  `_record_native_equity_snapshot` (which deltas against
  `_native_last_realized_pnl`), NOT a raw per-leg delta — so the remainder-leg
  liq loss is `cumulative_liq_realized − _native_last_realized_pnl`.
- Liq PnL/notional use the **REMAINING** qty (post-partial), per WB/qty section.

## Guard Lifecycle — Position-ID-Scoped (D-008)

Store `self._native_liquidated_position_id = <closing pid>` (not a bare boolean).
- `on_position_closed`: if the incoming event's `position_id` matches
  `_native_liquidated_position_id`, it is the NT echo of the flatten — **no-op**
  (the synthetic row already finalized it): skip the re-book, then clear
  `_native_liquidated_position_id = None`, and run the same guarded state resets
  the EOD path does (`_native_open_trade`, `_current_position`,
  `_pending_native_exit(_reason)` already None from the synth close; assert/clear
  defensively).
- Non-matching `position_id` ⇒ normal close, untouched.
- **Timeout/clear if the flatten never fills** (e.g. last-bar liquidation where
  no further tick arrives): the END_OF_DATA sweep and run teardown clear
  `_native_liquidated_position_id`; the synthetic row is already CLOSED in the
  ledger, so a never-arriving flatten cannot strand an open row.

## Data Flow

    on_bar(5m)
      └ sample _pos_open_at_bar_start = (_native_open_trade is not None)   # v1 gate
      └ _update_mtm_drawdown(low, high)                    # unchanged
      └ EXIT LOOP (SL/TP/condition, native or compat)      # unchanged
      └ _check_liquidation(low, high)  ← NEW (AFTER exit loop)
           ├ gate (D-002 5-cond + _pos_open_at_bar_start + liq>0)
           ├ if flat now (SL/TP already closed intrabar) → no-op
           ├ tier ← solve_liquidation_price(WB, entry, qty_rem, side)  # iterative (D-006)
           ├ breach? low≤liq (LONG) / high≥liq (SHORT)
           │    ├ synthesize row: exit_price=liq, exit_reason="liquidation",
           │    │   realized_pnl (qty_rem), exit_fee(taker), status=CLOSED,
           │    │   exit_source="native_liquidation_synthetic"
           │    ├ _record_native_equity_snapshot(cumulative payload)  # D-005 fee-safe
           │    ├ _cancel_bracket_orders(); reduce-only flatten via
           │    │   _native_compensating_close_ids (D-004 ledger-neutral)
           │    ├ _native_liquidated_position_id = pid  # D-008 scoped guard
           │    └ reset _native_open_trade/_current_position → None
           └ if fired: suppress new-entry evaluation this bar

## File Changes (D-011 corrected)

| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json` | Create | Versioned MMR tier table |
| `backend_nautilus/backtest/margin_tiers.py` | Create | Loader, `maintenance_tier`, `liquidation_price`, `solve_liquidation_price` (iterative) |
| `backend_nautilus/backtest/config.py` | Modify | `liquidation_halt_enabled: bool = True` |
| `yaml_signal_strategy.py` | Modify | `_check_liquidation` seam AFTER exit loop (~:1060); D-002 gate; `_native_liquidated_position_id` scoped guard in `on_position_closed` (~:3193); flatten via `_native_compensating_close_ids`; `_pos_open_at_bar_start` sample; init new attrs |
| `scripts/run_backtest_nautilus.py` | Modify | `--no-liquidation-halt`; flip `liquidation_modeled=True` (:2452) when enabled; **`mtm_liquidation_breach` lives HERE (:2487), not metrics.py**; OR `liquidation_halts>0` into halt banners |
| `backend_nautilus/backtest/metrics.py` | Modify | Add `liquidation_halts` count (from `by_exit` at :549–566; return dict :581+); exclude `native_liquidation_synthetic` `exit_source` from haircut like EOD; **:238 note** — `liquidated` stays depletion-only, does NOT absorb the halt signal |
| `simulator.py` | Deferred | Compat intrabar mirror (fast-follow) |
| `backend_nautilus/tests/` | Create | Golden + determinism + cross-tier accessor tests |

## Determinism

`bar.low/high` are sim data — no `time.*`. On non-liquidating bars the check
solves `liq` and returns without mutating ledger/equity ⇒ **bit-exact
byte-identical**. Iterative tier search is bounded pure arithmetic; the flatten
client_order_id is generated by the same deterministic `order_factory` path the
overfill flatten already uses. No ordering/wall-clock.

## Metrics Reconciliation

Synthetic row flows through `native_trades_for_metrics` →
`calculate_from_event_ledger`. Its `realized_pnl` (negative) enters `sum_pnl`.
`liquidation_halts` (event count) is the halt signal; `liquidated`
(`realized_final ≤ eps`) keeps its DEPLETION meaning and is only *OR-ed* into the
"a halt occurred" banner, never overwritten (D-003). `reconcile_three_way` stays
warn-only and closes: `final == initial + Σscored`; the `liq_fee_booked_to_equity`
stamp (D-005) prevents double-subtracting the entry fee. New `exit_source`
excluded from haircut like EOD. The synthesized loss changes the downstream trade
sequence (halted ⇒ no further entries that bar) — the fidelity win.

## Run Semantics (D-009)

This is a **per-position halt, not a run halt.** After a cross liquidation the
run CONTINUES with residual equity (~maintenance margin minus fees). Consequences,
stated as intentional v1:

- Post-liq equity is small ⇒ subsequent position sizing is dust; if it falls
  below the venue min-notional, the entry is skipped (existing min-notional
  behavior, unchanged).
- The run is NOT terminated; multiple per-position liquidations can occur, each
  incrementing `liquidation_halts`.
- Title/claims corrected accordingly: "liquidation halt" = halts the *position*,
  not the *backtest*.

## Testing Strategy

| Layer | What | How |
|---|---|---|
| Unit | Formula vs Binance examples (LONG/SHORT, tier boundary, `ma`) | `test_margin_tiers.py` |
| Unit | Tier lookup boundaries, JSON version load | `test_margin_tiers.py` |
| Unit | **Cross-tier iterative search**: liq notional in a different bracket than entry resolves to liq-notional tier (D-006) | `test_margin_tiers.py` |
| Golden | Wide-SL/high-lev bar: position survives exit loop, breaches `liq` → halt at liq price, `exit_reason="liquidation"`, `liquidation_halts=1`, PnL/equity correct, no post-halt entry | `test_liquidation_halt_golden.py` |
| Golden | **Conservative case**: wider SL fills intrabar first → booked at SL (larger loss), NO halt (documents accepted v1) | `test_liquidation_halt_golden.py` |
| Golden | **Partial-TP-then-liq**: entry fee NOT double-counted (`_native_position_snapshot_fired` path), remainder qty used | `test_liquidation_halt_golden.py` |
| Guard | Flatten fill swallowed via `_native_compensating_close_ids` (no phantom row); `on_position_closed` echo matched by `_native_liquidated_position_id` no-ops (D-004/D-008) | harness test |
| Gate | `not live_mode` blocks the seam (D-002) | harness test |
| Determinism | Non-liquidating run byte-identical to pre-change (parity gate green) | `test_backtest_determinism` extension |

## Parity (D-010)

Once the native lane halts on wide-excursion fixtures, native/compat outputs
diverge (compat has no intrabar halt until the fast-follow mirror). Add a
**skip/exclusion note** to the parity fixtures for wide-excursion / liquidating
scenarios pending the compat fast-follow, so the parity gate does not flag an
expected, documented divergence as a regression.

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or process-integration boundary. Pure in-process backtest math.

## Migration / Rollout

Additive behind `liquidation_halt_enabled` (default on; no-op on non-liquidating
runs). Revert = drop seam edits + module + config; flags revert to post-hoc.
No data migration. Bad revert caught by determinism gate.

## Open Questions

- [ ] Verify seed MMR brackets against live Binance BTCUSDT USDT-M schedule (dated) before merge.
- [ ] Confirm the guarded reduce-only flatten leaves NT portfolio flat and never re-books (harness-verified) — primary risk seam.
- [ ] Compat lane parity tolerance / fixture exclusions until the fast-follow mirror lands.
- [ ] Intrabar sequencing (SimulatedExchange native liq order competing in tick order) — fast-follow that would also lift the "open at bar start" v1 restriction.
