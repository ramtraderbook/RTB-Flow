# Session live states (study H)

Study H is an opt-in, offline historical table; it does not generate trading signals. Build it with `--study H` using `scripts/build_probability_book.py`. The daily refresh excludes H from its default and `all` selections; use `--studies H` explicitly.

For each complete UTC day, the engine compares the 00:00 minute open and completed 5-minute closes with the finalized prior-day Value Area. VAL and VAH themselves are inside; the levels must be finite with VAL < VAH and VAL ≤ VPOC ≤ VAH (VPOC may sit on VAL or VAH when the value area expanded from the POC in one direction only; studies G and I use the same rule, and G gives a shared VAL/VPOC or VPOC/VAH anchor to VPOC). The key is `opening|current|visited`, with visited locations ordered above, inside, below. A wick or a transient 1-minute close is not a break.

The opening-state cell `<o>|<o>|<o>` in block 0 is sampled at the first 5-minute close. Between 00:00 and 00:05 UTC, the public page therefore shows frequencies of days whose first close stayed in the opening location; this is a known approximation.

The first bar in each state and six-hour block is sampled once per day. Blocks use the bar close: 05:50 closes at 05:55 in block 0, while 05:55 closes at 06:00 in block 1. The final 23:55 bar is never a sample. Outcomes use only later bars: reach each location by close, touch VPOC by bar range, and close in each location. Missing minutes or invalid context are reported, never filled.

The typed `session_states` book field contains provenance, coverage counts and state/block cells, with yearly sample counts and Wilson 95% intervals. Below `min_n`, probability and interval are unavailable. The book also retains `live_prior_day_vp` as in study G. Frequencies are historical descriptions, not trading recommendations.
