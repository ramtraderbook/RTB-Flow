# Campaign Out-Of-Sample One-Look Specification

## Purpose

The out-of-sample (OOS) window is the single most valuable piece of
evidence a campaign can spend — it MUST be looked at exactly once, at the
very end of the ladder, and never before. This is a NEW capability — full
spec, no prior behavior to modify (no OOS-one-look artifact exists
anywhere in RTB-Flow today, per exploration.md). It governs window
freezing at campaign creation, the OOS budget's single-use semantics, and
the structural inability of every in-sample stage to touch the OOS window
at all.

**Owner ruling, reconciled against `design.md` (obs #3725, D-4):** the
look is spent ONCE PER CAMPAIGN, not once per candidate. Rationale (the
owner's, restated): if every candidate in a campaign got its own look, a
campaign that mints 50 candidates has looked at the out-of-sample window
50 times — the exact multiple-comparison / data-snooping problem the
one-look rule exists to prevent would be fully back, just laundered
through "candidates" instead of "attempts." A second candidate minted in
the same campaign, however unrelated its YAML, is refused the OOS look
entirely; the owner must open a new campaign (with its own frozen OOS
window) to get a second genuine look.

## Requirements

### Requirement: Both Windows Are Declared By The Owner And Frozen At
  Creation

Campaign creation MUST accept both an in-sample (IS) window and an
out-of-sample (OOS) window from the `StrategyBrief` §6, and MUST persist
both as immutable fields of the campaign row at creation time — before any
candidate exists. Once persisted, neither window MAY be altered by any
later operation for the lifetime of the campaign.

#### Scenario: Campaign creation freezes both windows

- GIVEN a `StrategyBrief` with an IS window `[2026-01-01, 2026-04-30]` and
  an OOS window `[2026-05-01, 2026-05-31]`
- WHEN the campaign is created
- THEN the campaign row persists both windows exactly as declared, marked
  immutable

#### Scenario: No later operation can widen or shift either window

- GIVEN an existing campaign with frozen IS/OOS windows
- WHEN any gate, the authoring pipeline, or an administrative call attempts
  to modify either window
- THEN the attempt is refused and the persisted windows are unchanged

### Requirement: Campaign Creation Echoes Both Windows Back To The Owner

The campaign-creation call MUST return both frozen windows in its
response/output so the owner can confirm which dates ended up on which
side before any work begins.

#### Scenario: Creation response contains both windows verbatim

- GIVEN a successful campaign-creation call with the windows from the
  scenario above
- WHEN the response is inspected
- THEN it contains both the IS window and the OOS window, matching the
  persisted values exactly

### Requirement: The OOS Budget Is Scoped To The Campaign, Not The
  Candidate

The system MUST track OOS-look consumption keyed by `campaign_id` alone —
there is no per-candidate OOS budget. Once any candidate belonging to a
campaign has revealed (see below) that campaign's OOS window, EVERY OTHER
candidate in the same campaign, including candidates minted afterward,
MUST be refused a look of their own.

#### Scenario: A second candidate in the same campaign is refused the
  look entirely

- GIVEN a campaign whose OOS window was already revealed (and, in this
  scenario, consumed with a verdict) for candidate A
- WHEN a different, later-minted candidate B in the SAME campaign attempts
  to reveal that campaign's OOS window
- THEN the attempt is refused with `OosAlreadySpentError` and no window
  dates are returned to candidate B — B can never look at that campaign's
  out-of-sample data

#### Scenario: A rejected first candidate does not free the budget for a
  second candidate

- GIVEN a campaign whose first candidate revealed and consumed the OOS
  look (verdict `FAIL`, now `CANDIDATE_REJECTED`)
- WHEN a second candidate is minted in the same campaign and attempts to
  reveal the OOS window
- THEN the attempt is refused with `OosAlreadySpentError` — the owner must
  open a new campaign (with its own frozen OOS window) to get a genuinely
  fresh look

#### Scenario: A different campaign has its own independent budget

- GIVEN two distinct campaigns, each with its own frozen OOS window
- WHEN candidates in each campaign independently reveal and consume their
  respective campaign's OOS look
- THEN both succeed independently — one campaign's consumption has no
  effect on the other's budget

### Requirement: Reveal Is Reading, And Reading Is The Only Way To
  Consume The Look's Existence

The system MUST expose exactly ONE accessor that returns the OOS window's
dates: a reveal call taking `campaign_id`, `candidate_id`,
`yaml_sha256` (the candidate's minted hash), and the caller-supplied
timestamp. Calling it IS the act of revealing — it MUST record that the
reveal happened (keyed by `campaign_id`) as an unavoidable side effect of
returning the dates. There MUST be no alternate accessor, admin query, or
peek operation that can return the OOS window's dates without also
recording that the campaign's look has been revealed.

#### Scenario: First reveal returns the dates and records the reveal

- GIVEN a campaign whose OOS budget has not yet been touched
- WHEN a `MINTED`-or-later candidate calls the reveal accessor with its
  own `candidate_id` and `yaml_sha256`
- THEN it receives `(oos_from, oos_to)` and the campaign's budget record
  now exists, attributed to that candidate

#### Scenario: No accessor can return the dates without a trace

- GIVEN the full set of read accessors exposed by the persistence layer
- WHEN they are enumerated
- THEN exactly one of them can return `(oos_from, oos_to)`, and that one
  is the reveal accessor described above — none of the others expose
  those fields

### Requirement: "OOS Closed" Is Derived From Row Existence And Verdict,
  Never Persisted As A State

The system MUST NOT introduce a persisted boolean/flag/state column
meaning "OOS has been spent." Whether the campaign's OOS budget is
revealed and/or consumed MUST be computed, at read time, from the
existence of the campaign's OOS-budget row (revealed) and whether its
`verdict` field is non-`NULL` (consumed). There is no `OOS_CLOSED` state
in the frozen table (`campaign-state-machine`) and none may be added by
this capability.

#### Scenario: A campaign with no OOS activity reads as neither revealed
  nor consumed

- GIVEN a campaign whose OOS budget row does not yet exist
- WHEN the OOS-status predicate is evaluated
- THEN it derives `revealed=False, consumed=False` from the absence of
  the row — no stored flag is consulted

#### Scenario: A revealed-but-not-yet-verdicted campaign reads as
  revealed, not consumed

- GIVEN a campaign whose OOS budget row exists (a candidate revealed it)
  but whose `verdict` is still `NULL` (the OOS gate has not yet completed)
- WHEN the OOS-status predicate is evaluated
- THEN it derives `revealed=True, consumed=False`

#### Scenario: A verdicted campaign reads as consumed

- GIVEN a campaign whose OOS budget row has a non-`NULL` `verdict`
- WHEN the OOS-status predicate is evaluated
- THEN it derives `revealed=True, consumed=True`, purely from the row's
  own fields

### Requirement: Consume Is A One-Shot Verdict Bind

The OOS budget row's `verdict` MUST be born `NULL` at reveal time. The OOS
gate MUST bind the verdict exactly once, conditioned on the verdict still
being `NULL` at bind time (an atomic conditional update scoped to the
campaign's row); if the row's verdict is already non-`NULL` when the bind
is attempted, the bind MUST be refused — the look was already consumed.

#### Scenario: First verdict bind succeeds

- GIVEN a campaign's OOS budget row with `verdict IS NULL`
- WHEN the OOS gate produces a `PASS` or `FAIL` verdict and attempts to
  bind it
- THEN the bind succeeds and the row's `verdict` is now set

#### Scenario: A second bind attempt on an already-verdicted row is
  refused

- GIVEN a campaign's OOS budget row whose `verdict` is already set
- WHEN any subsequent bind attempt is made (regardless of which candidate
  or gate invocation initiates it)
- THEN the bind is refused — the row's existing `verdict` is unchanged

### Requirement: `ENGINE_ERROR` Does Not Burn The Look — But A Retry Is
  Bound To The Identical Candidate And YAML Hash

An `ENGINE_ERROR` OOS-gate outcome (the backtest process crashed, or its
artifact was absent/corrupt — never a genuine `PASS`/`FAIL`/
`INCONCLUSIVE`) MUST leave the campaign's OOS budget row's `verdict`
`NULL` — the look is NOT consumed. The reveal accessor MUST permit a
retry against an already-revealed-but-unconsumed row ONLY when the
retry's `candidate_id` AND `yaml_sha256` are IDENTICAL to the values
recorded at the original reveal. A retry naming a different
`candidate_id`, or the same candidate with a different `yaml_sha256`
(which cannot legitimately occur post-mint, since the YAML is frozen, but
MUST be rejected defensively if ever observed), MUST be refused exactly
like any other second-candidate attempt.

#### Scenario: Engine crash during the OOS gate leaves the look
  unconsumed

- GIVEN a campaign whose OOS window was revealed by candidate A, and
  candidate A's OOS backtest run then crashes before producing a
  parseable artifact
- WHEN the OOS gate's outcome is recorded
- THEN the campaign's OOS budget row's `verdict` remains `NULL` — the
  look has been revealed but not consumed

#### Scenario: The same candidate can retry after an engine crash

- GIVEN the state above (revealed by candidate A, verdict still `NULL`
  after an `ENGINE_ERROR`)
- WHEN candidate A calls the reveal accessor again with its OWN
  `candidate_id` and its OWN (unchanged, since YAML is frozen post-mint)
  `yaml_sha256`
- THEN the reveal succeeds again (no `OosAlreadySpentError`), returning
  the same `(oos_from, oos_to)`, and a fresh OOS gate run may proceed

#### Scenario: A different candidate cannot piggyback on an unconsumed
  reveal via "retry"

- GIVEN the same unconsumed state (revealed by candidate A, verdict
  `NULL` after an `ENGINE_ERROR`)
- WHEN a DIFFERENT candidate B in the same campaign calls the reveal
  accessor
- THEN it is refused with `OosAlreadySpentError` — candidate identity is
  checked, not merely "is the verdict still NULL"

### Requirement: In-Sample Stages Are Structurally Unable To Read The
  OOS Window

Every gate and every authoring-pipeline step that runs BEFORE the OOS gate
(everything from `GENERATED` through `LATENCY_PASSED`) MUST receive only
the frozen IS window from a dedicated in-sample accessor. The OOS window
MUST NOT be exposed through that accessor, or through any config object or
artifact path reachable by those stages — only the reveal accessor
described above, invoked from within the OOS gate's own code path, may
return it. In addition, every in-sample backtest gate (smoke, Cribado,
Replay, WFO, sensitivity, scenarios) MUST validate that its artifact's own
backtest window does not overlap the campaign's frozen OOS window before
accepting that artifact's verdict.

#### Scenario: An in-sample gate cannot construct an OOS-window run

- GIVEN the Replay gate (`REPLAY_PASSED`) for a candidate whose campaign
  has both windows frozen
- WHEN that gate resolves its backtest date range
- THEN it resolves to the IS window only, from the dedicated in-sample
  accessor; the campaign's OOS window is not present in any accessor
  available to that gate's code path

#### Scenario: An in-sample gate's artifact overlapping the OOS window is
  refused

- GIVEN a Replay-gate artifact whose recorded backtest window extends
  past the frozen IS window into the frozen OOS window
- WHEN the gate validates the artifact's window against the campaign's
  reserved OOS window
- THEN it refuses the artifact (window-overlap error) rather than
  accepting a verdict that was computed partly over reserved data

#### Scenario: Every WFO/robustness/scenario fold stays within the IS
  window

- GIVEN the WFO gate (`WFO_PASSED`) running purged folds over a
  candidate's declared window
- WHEN the fold boundaries are inspected
- THEN every fold's date range falls entirely within the frozen IS window,
  never touching or overlapping the frozen OOS window
