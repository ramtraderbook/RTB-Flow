# Session VA direction (opt-in)

This standalone research surface is not registered, scheduled, or connected to
existing books. Study B and its cohorts remain unchanged.

`daily_evidence(date=..., prior_snapshots=..., snapshots=...)` accepts UTC dates
and existing snapshot pairs. It resolves the last prior-day profile with the
shared reader. Opening requires the first close-stamped five-minute bar at
00:05 UTC and a real positive open (the shared reader's close fallback is not
opening evidence). VAL, VPOC and VAH must be finite, positive and strictly
ordered. Inside openings use the nearest anchor, with midpoint ties assigned
to VPOC; outside openings remain below/above.

The bar sequence must be continuous from the open through the first observed
extreme. Both extremes in the same bar are ambiguous; no exact touch timestamp
is inferred. A gap or malformed high/low before the first touch is missing.
`none` requires all 288 bars and a real final close at 00:00 UTC next day.
Thus this study deliberately imposes stricter coverage than the spine's 95%
raw-minute admission gate; incomplete evidence is not a negative outcome.
`DailyEvidence.snapshots` retains close-stamped input bars for later studies;
it is not an assertion about intrabar ordering.

`build_direction_study(evidence, min_n=50)` takes one evidence object or None
per requested day. Counts report requested, missing context, eligible,
identifiable, ambiguous, missing and no-extreme days. Zones and years carry
separate counts and Wilson cells. Direction probabilities condition on the
identifiable VAH/VAL first-touch subset, **not** all observations; no-touch,
ambiguous and missing days remain visible outside that denominator. Cells use
existing aggregation's `n`, `status`, and Wilson outcome schema; under `min_n`
probability and confidence bounds are null. Yearly counts and cells are
reported without an invented stability score. Provenance of supplied snapshots
must be retained by the caller; this pure function does not infer their source.
