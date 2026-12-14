# Generator bounded Fresh pre-roll

## Warmup guard

Milestone filters its effective catalog and rejects before Cribado any strategy
referencing a known requirement above the bounded Fresh budget (14 pre-roll +
7 sealed = 21 days), including optional and exit conditions. Restored catalog
snapshots are filtered without changing their audit record. Classic and AUTO
retain their existing behavior. The estimate is a convergence threshold, not a
guarantee of valid values throughout the sealed window.
El gate de warmup también examina referencias a indicadores en `exit_config.take_profit` y `exit_config.take_profit_2`.

| Key | Required days | Within 21 days |
| --- | ---: | --- |
| `macd_4h` | 13 | yes |
| `macd_1D` | 78 | no |
| `adx_1D` | 84 | no |
| `ema_1D_50` | 150 | no |
| `changepoint_prob_4h` | 41.67 | no |

Technical thresholds mirror `technical_actor.py` ADR-0012 convergence bars;
changepoint uses its 250-bar gate. Unknown families return `None` and remain
allowed: this guard does not establish their readiness or data availability.

Milestone bounded Fresh requests use 14 calendar days before the sealed window as
indicator pre-roll. The sealed binding remains unchanged; its start becomes
`signal_start`, and its exclusive end is converted to the inclusive CLI end.
The replay processes the pre-roll without entries or results, then measures the
sealed window only. A 5m bar closing exactly at the boundary belongs to pre-roll;
the first eligible entry evaluation is on a later bar. Compat parity uses the same
boundary. Entry evaluation is also suppressed at the exclusive end; exits and
accounting still run. Campaign OOS gates reject pre-roll metrics as full-window
evidence. This increases replay work roughly threefold for
a seven-day holdout.

The Fresh Replay API accepts optional `signal_start` in `YYYY-MM-DD` form at
UTC midnight. It must satisfy `date_from < signal_start <= date_to`; malformed or
out-of-range values receive HTTP 422. Omission or null does not add a CLI flag.
This control is not accepted for Cribado, L2, or Generator-associated full replay.

For declared pre-roll, Fresh verification binds `signal_start`, `preroll_from`
and `preroll_days` into the receipt. It requires the complete ordered processed-day
list and one ordered checkpoint per UTC day from pre-roll through the sealed
window. Each pre-roll checkpoint must report zero observed trades. Native fills
must be chronological and at or after the sealed start; entry observations must
be strictly after it, matching the bar-close boundary. The first native fill must
be after the boundary and have a direction-matching entry observation no later
than one millisecond after it, allowing that projection only at a 5-minute
bar-close timestamp. Each fill carries a strictly increasing callback sequence `seq`, its
`client_order_id`, and its submission-time `role` (`entry` or `exit`). Timestamp
and sequence must be chronological; the first fill must be an entry, and each
entry tied at the first millisecond must have a matching observation. Ordered
entry and exit fills may share a millisecond. Missing provenance fails closed.
This is not a complete per-fill causality proof. Metrics and checkpoints are
content-bound; tampering is rejected. Legacy runs without pre-roll
retain their existing receipt format.

Pre-roll also requires historical inputs across the full replay range. Fresh Replay
checks OI filenames for every day from `--from` through `--to`, including pre-roll;
a missing OI day demotes the result to `EXPERIMENTAL`, which Fresh verification
rejects because it is not `VALIDATED`. This filename check is not proof of readable
contents or actual consumption. Admission checks all 21 days (14 pre-roll plus the
7-day holdout), requiring both OI and aggTrades filenames; missing inputs are
reported before admission even when OI indicators are excluded from the LLM
catalog. The default macro entry gate still consumes OI-derived market context,
so catalog exclusion does not eliminate Replay's OI dependency. Filename
presence does not establish readability.
