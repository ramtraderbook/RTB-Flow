# Generator bounded Fresh pre-roll

Milestone bounded Fresh requests use 14 calendar days before the sealed window as
indicator pre-roll. The sealed binding remains unchanged; its start becomes
`signal_start`, and its exclusive end is converted to the inclusive CLI end.
The replay processes the pre-roll without entries or results, then measures the
sealed window only. A 5m bar closing exactly at the boundary belongs to pre-roll;
the first eligible entry evaluation is on a later bar. Compat parity uses the same
boundary. This increases replay work roughly threefold for
a seven-day holdout.

The Fresh Replay API accepts optional `signal_start` in `YYYY-MM-DD` form at
UTC midnight. It must satisfy `date_from < signal_start <= date_to`; malformed or
out-of-range values receive HTTP 422. Omission or null does not add a CLI flag.
This control is not accepted for Cribado, L2, or Generator-associated full replay.

For declared pre-roll, Fresh verification binds `signal_start`, `preroll_from`
and `preroll_days` into the receipt. It requires the complete ordered processed-day
list from pre-roll through the sealed window, consistent chronological native fills,
and no native fill or recorded entry signal before the sealed start. Metrics and
checkpoints are content-bound; tampering is rejected. Legacy runs without pre-roll
retain their existing receipt format.
