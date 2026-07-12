# Design: Real Maintenance-Margin Liquidation Halt (Nautilus, native lane v1)

## Technical Approach

A bespoke, in-process cross-margin breach check runs each 5m `on_bar` in
`yaml_signal_strategy.py`, **immediately after** `_update_mtm_drawdown(bar.low,
bar.high)` (:954) and **before** the SL/TP exit loop (:956+). It reuses the same
open-position state (`_native_open_trade`: entry_price/qty/side,
`_native_current_equity`). On breach it synthesizes a forced close at the
liquidation price in the shadow ledger (the native lane's source of truth,
`native_trades_for_metrics`), mirroring the trusted END_OF_DATA synthetic-close
pattern, then suppresses further exits/entries that bar. Native lane only
(`_sim is None`); compat mirror is a fast-follow (out of scope).

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Margin model | Cross (one rolling equity pool = `_native_current_equity`) | Isolated per-position | Repo already funds all positions from one pool; isolated = larger arch change |
| Trigger price | Last-price proxy: `bar.low` (LONG) / `bar.high` (SHORT) | Binance mark-price | No mark series in backtest; documented revisable default |
| Close mechanics | In-ledger synthesis at liq price + reduce-only flatten to NT, guarded | Real NT market close as price source | NT flatten fills next-tick, not at liq price → non-deterministic; in-ledger keeps bit-exact liq PnL |
| Halt PnL | `sign·(liq−entry)·qty − entry_fee − taker_exit_fee` (taker `fees_pct`) | Bankruptcy price + clearance fee | Simpler faithful default; revisable |
| MMR data | Versioned JSON + typed accessor module | Literals in code | Auditable, dated, Binance updates tiers |
| Enablement | `liquidation_halt_enabled=True`, CLI `--no-liquidation-halt` | Always-on hardcode | No-op on non-liquidating bars → bit-exact regardless; flag = rollback/debug |

## Liquidation Formula (LOCKED — Binance USDT-M cross)

Maintenance-margin identity at liquidation (`mark = liq`), `WB = equity_cross`,
`side_sign = +1` LONG / `−1` SHORT, tiered `mmr` + maintenance amount `ma`:

    WB + side_sign·qty·(liq − entry) = qty·liq·mmr − ma      (MM = notional·mmr − ma)
  ⇒ liq = (WB + ma − side_sign·qty·entry) / (qty·(mmr − side_sign))

- **LONG**: `liq = (WB + ma − qty·entry) / (qty·(mmr − 1))` (denom < 0 ⇒ liq below entry)
- **SHORT**: `liq = (WB + ma + qty·entry) / (qty·(mmr + 1))` (liq above entry)

`WB = _native_current_equity` (recomputed each bar; changes only on realized
partial-TP closes). Tier selected by entry notional `qty·entry_price`.

## MMR Reference Data

`backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`:
`{version, source_url, retrieved_date, symbol, brackets:[{max_notional, mmr, ma}]}`.
Seed (BTCUSDT USDT-M, **verify vs live Binance before merge**): 50k→0.4%/0;
600k→0.5%/50; 3M→1.0%/3050; 12M→2.5%/48050; 70M→5.0%/348050; …
Accessor `margin_tiers.py`: `maintenance_tier(notional)->(mmr,ma)` (first bracket
whose `max_notional ≥ notional`), `liquidation_price(equity, entry, qty, side)`.

## Data Flow

    on_bar(5m)
      └ _update_mtm_drawdown(low,high)          # unchanged
      └ _check_liquidation(low,high)  ← NEW
           ├ tier(notional) → mmr, ma
           ├ liq = liquidation_price(WB,...)
           ├ breach? low≤liq (LONG) / high≥liq (SHORT)
           │    ├ synthesize row: exit_price=liq, exit_reason="liquidation",
           │    │   realized_pnl, exit_fee(taker), status=CLOSED,
           │    │   exit_source="native_liquidation_synthetic"
           │    ├ _record_native_equity_snapshot(...)  # books loss+fee
           │    ├ _cancel_bracket_orders(); reduce-only flatten to NT
           │    ├ set _native_liquidation_fired  # on_position_closed no-op guard
           │    └ reset _native_open_trade/_current_position → None
           └ if fired: return  # skip SL/TP loop + _evaluate this bar

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json` | Create | Versioned MMR tier table |
| `backend_nautilus/backtest/margin_tiers.py` | Create | Loader, `maintenance_tier`, `liquidation_price` |
| `backend_nautilus/backtest/config.py` | Modify | `liquidation_halt_enabled: bool = True` |
| `yaml_signal_strategy.py` (~:954, on_position_closed ~:3209, init) | Modify | `_check_liquidation` seam; `_native_liquidation_fired` guard so NT PositionClosed does not re-book |
| `scripts/run_backtest_nautilus.py` | Modify | `--no-liquidation-halt`; reconcile flags as halt confirmations |
| `backend_nautilus/backtest/metrics.py` (:238 note, reconcile) | Modify | `liquidated`/`equity_floor_masked`/`mtm_liquidation_breach` = halt confirmations, not post-hoc-only |
| `simulator.py` | Deferred | Compat intrabar mirror (fast-follow) |
| `backend_nautilus/tests/` | Create | Golden + determinism tests |

## Determinism

`bar.low/high` are sim data — no `time.*`. On non-liquidating bars the check
computes `liq` and returns without mutating any ledger/equity state ⇒ **bit-exact
byte-identical**. Formula is pure arithmetic over floats; no ordering/wall-clock.

## Metrics Reconciliation

Synthetic row flows through `native_trades_for_metrics` →
`calculate_from_event_ledger`. Its `realized_pnl` (negative) enters `sum_pnl`; the
`liquidated` (`realized_final ≤ eps`) and `equity_floor_masked` branches now
**confirm** an upstream halt rather than relabel. `reconcile_three_way` stays
warn-only and closes: `final == initial + Σscored`. New `exit_source` excluded like
EOD from haircut. The synthesized loss changes the downstream trade sequence
(halted ⇒ no further trades that bar), which is the fidelity win.

## Testing Strategy

| Layer | What | How |
|---|---|---|
| Unit | Formula vs Binance published examples (LONG/SHORT, tier boundary, `ma`) | `test_margin_tiers.py` |
| Unit | Tier lookup boundaries, JSON version load | `test_margin_tiers.py` |
| Golden | Synthetic wide-SL/high-lev bar breaches → halt at liq price, PnL/equity/`liquidated` correct, no post-halt trades | `test_liquidation_halt_golden.py` |
| Determinism | Non-liquidating strategy run byte-identical to pre-change (parity gate green) | `test_backtest_determinism` extension |
| Guard | NT PositionClosed after synthetic close does not double-book (`_native_liquidation_fired`) | harness test |

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or process-integration boundary. Pure in-process backtest math.

## Migration / Rollout

Additive behind `liquidation_halt_enabled` (default on; no-op on non-liquidating
runs). Revert = drop seam edits + module + config; flags revert to post-hoc.
No data migration. Bad revert caught by determinism gate.

## Open Questions

- [ ] Verify seed MMR brackets against live Binance BTCUSDT USDT-M schedule (dated) before merge.
- [ ] NT-flatten vs in-ledger liq price: confirm the guarded reduce-only flatten leaves NT portfolio flat and never re-books (harness-verified) — primary risk seam.
- [ ] Compat lane parity tolerance until fast-follow mirror lands.
