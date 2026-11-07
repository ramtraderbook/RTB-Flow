# Session VA direction (opt-in)

Study G is an opt-in research surface, not connected to signals. Study B and
its cohorts remain unchanged. Daily refresh defaults and `--studies all`
exclude G; request `--studies G` or `--studies B,G` explicitly to include it.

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

## Post-touch study

`post_touch_evidence(day)` takes `DailyEvidence | None`, returning `None` for
missing context or `PostTouchEvidence(date, zone, reach, follow_up, closes)`.
All opening zones, including below/above, are retained. Reach is `reached`,
`none`, or `missing`; follow-up is `vah`, `val`, `none`, `ambiguous`, `missing`,
or `not_reached`. Five-minute OHLC must be finite, positive and internally
consistent. Duplicate stamps invalidate the day. Continuity is necessary for
ordering and a negative result; a valid positive reach remains observable after
a gap, but its follow-up order is missing. Same-bar ordering is ambiguous except when the
session opens exactly at VPOC and only one extreme is reached in that bar.

`closes` maps each independently observed reached extreme to `beyond`, `inside`,
`opposite`, or `missing`. The UTC closing bar must be present and valid; an
inside close includes both VA boundaries. A gap does not invalidate a separately
observed extreme or genuine UTC close, but it cannot establish ordering. An
outside opening does not itself touch the nearer VA extreme unless a valid bar
actually includes that level.

`build_post_touch_study(evidence, min_n=50)` returns `min_n`, requested and
missing-context `counts`, `denominators`, and `zones`. Every zone contains
`reach`, `follow_up`, `close` (by extreme), and `years` with the same groups.
Each group has `counts` and Wilson `cells`; absent cells mean no known sample.
Reach cells use known reach/no-reach; follow-up cells use known outcomes after
reach; close cells use known closes after that extreme. Missing and ambiguous
observations are counted but excluded from those respective denominators.

## Opt-in book

Build explicitly with `scripts/build_probability_book.py --study G` and the
usual required `--from` / `--to` dates and optional source, data and books
paths. The book adds `session_va`
to the Probability Book envelope. Its `provenance` records source,
`nearest_midpoints_v1`, profile input quality and close-stamped five-minute
OHLC quality. The envelope carries study version, symbol, range, deterministic
built-at, code and feature hashes. Its data fingerprint covers the full detail
and prior VP. Klines VP uses a typical-price approximation; cache mode may
fall back to klines, and klines+flow may mix sources. These labels do not
certify individual days as tick-exact. A prior profile without a final UTC
boundary is unavailable, except for the existing VP-only cache fallback.

A first live sample collected midday is not the UTC open; the current zone
must remain unknown without genuine opening evidence. The in-process research
API accepts G: `GET /api/research/books/latest?study_id=G` returns the full
book object, including `book_id`, `session_va` and `disclaimer`, not an index
envelope. It selects the most recently built book without a freshness gate;
consumers must inspect `data_range` and provenance. Missing books return 404.
`GET /api/research/books/{book_id}` returns the same book plus `pagination`,
with only `cells` paginated (default 50); `session_va` remains complete.
Neither response needs a filesystem path. Unknown study IDs with no book return
404; missing `study_id` returns 422. A future public adapter must explicitly
bound the raw response separately from the 65,536-byte public snapshot limit:
yearly detail can grow, and no maximum raw book size is guaranteed here.
