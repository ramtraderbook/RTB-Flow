# RTB-Flow Public: future PI implementation handoff

**INERT DRAFT — do not execute this brief now.** Planning alone is authorized.
Prepared by PI under Codex supervision on 2026-09-30; `skill_resolution: paths-injected`.
Authority, dependency gates and source evidence are in
[RTB_FLOW_PUBLIC_PLAN.md](RTB_FLOW_PUBLIC_PLAN.md).

## Activation checklist for Codex

Before dispatching implementation, obtain and record:
- Ramiro's explicit plan approval/revisions and WP-P01 demo metric/meaning approval.
- Exact repository/worktree and narrow allowed edit paths; a separate future product
  repository is proposed, not created or authorized by this document.
- Whether the first slice is prototype-only; contract/publisher work stays WP-P03.
- Actual configured TDD mode, its configuration source and exact permitted runner;
  installed tests do not establish mode. Resolve install/build permissions separately.
- Acceptance criteria and evidence destination for this single slice.

No local source integration, VPS/Hostinger access, deployment, monetization or repository
creation is included in activation of a UI prototype. These need separate authorization.
Do not assume all work packages become authorized when the plan is approved.

## First narrow slice proposed: WP-P02 synthetic local prototype

Owner: PI implementation/tests later; Codex architecture/security guidance and review;
Ramiro product/content approval. Dependency: WP-P01's approved demo meaning only.

Build the smallest independent mobile-first read-only educational view using synthetic
fixtures: quick BTC perpetual context, selected market-structure fields and an optional
flow/participation shell that clearly says unavailable where meaning is unapproved.
No live fetch, private WS, calculation module, internal dashboard copy or remote sink.
Three module shells do not require three real-data sources. Do not calculate missing
indicators to make the demo look complete.

### Allowed edit surfaces — must be confirmed before writes

Proposed surfaces **inside the later confirmed public-product repository**, not paths
in the current private checkout:
- `src/components/PublicMarketContext*` and their explicitly named local tests.
- `src/fixtures/public-market-demo.*` for synthetic approved contract-shaped data.
- `src/styles/public-market-context.*` if the confirmed frontend needs it.
- The smallest explicit entry-point/test-setup files identified by Codex after mapping.

These are candidate boundaries, not current write permission. If the repository or
entry point does not exist, STOP and return to Codex for a separate setup decision.
No writes to `backend/`, `backend_nautilus/`, existing private `frontend/`, scripts,
credentials, hosting configuration or hashed cache surfaces are authorized by this brief.
No automatic branches, commits, pushes, PRs, agents, SDD runs or workflow switches.

### Required behavior

- Conspicuous synthetic/demo banner; never label demo values as actual LIVE market data.
- Spanish educational labels and definitions, professional tone, European/Latin numbers.
- Instrument/exchange/perpetual identity, source window, unit, measurement time and age.
- Clearly differentiated unavailable, deliberately delayed, stale and offline examples;
  browser age continues to advance when the fixture/reference freezes.
- Keep mark-price freshness separate from VP/flow age; no global timestamp pretending
  all metrics are coherent. Unknown/future time must never pass LIVE.
- No confidence-as-probability, directional entry/exit suggestions or buy/sell signals.
- No accounts/registration, email capture/newsletters, memberships/subscriptions,
  billing/payments, advertising/affiliations or trackers. No monetization wiring.
- No secrets, private route strings, account/execution state or real source payloads.

### Acceptance evidence PI must return later

| Evidence | Required detail |
|---|---|
| Boundary | Confirmed repo/worktree, approved paths and exact changed files |
| TDD / checks | Configuration source, mode, exact runner and observed results; failed/skipped/pending checks explicit |
| Fixtures | Synthetic provenance and cases for missing, stale, deliberate delay, offline and invalid/future time |
| UX | Mobile/desktop and keyboard-accessibility evidence via tools separately permitted; no browser access implied now |
| Time semantics | Demonstrate advancing age during frozen data and separate metric states; no refreshed measurement timestamp |
| Privacy/scope | No live URLs, WS, trackers, credentials or excluded product features |
| Handoff | What this slice proves, what it cannot prove, and next gate without self-deployment |

The prototype proves educational layout and fixture state handling only. It cannot prove
runtime provenance, public redistribution rights, transport isolation, VPS capacity,
atomic upload, CDN freshness or production readiness.

## Inert prompt template for later dispatch

> Implement only the explicitly approved WP-P02 demo slice from the Public plan.
> First verify the approved repository, allowed paths and configured TDD mode/runner;
> stop if any authority or setup requirement is unresolved. Use only synthetic fixtures
> and no source/API/WS integration. Produce the approved Spanish mobile-first educational
> view with clear demo identity, field definitions and per-metric freshness states.
> Keep the private engine untouched and preserve all absolute exclusions. Return exact
> file/check evidence and blocked items to Codex; do not deploy, create accounts, monetize,
> access remote systems or treat this prompt as approval of later work packages.

This quoted template is documentation, not an instruction to start work in this session.

## Later gates — never automatic

After approved prototype: WP-P03 fixture-based strict contract/publisher tests, then
WP-P04 separately authorized restricted transport staging. WP-P05 is a separately
authorized **read-only** VPS capacity preflight; WP-P06 needs its own integration/load
permissions plus all dependencies. WP-P07 requires Ramiro's explicit real-data release
approval and cleared redistribution rights. Unsupported destination restriction means
STOP, not a full-account SFTP/SSH fallback. Rollback must not restart the private engine.

## Current evidence and next action

Local static source audit found timestamp-provenance and cross-process export gaps;
registry refresh timestamps are not exchange measurement times. Mark price/event-time
pair is the smallest candidate, but coherent extraction and capacity remain unproven.
OI percentile names and CVD direction are excluded as described in the plan.

Current work packages: **NOT STARTED**. No tests/builds, remote/account access, service
changes or deployment were performed by PI for this planning task.
**next_recommended: awaiting plan approval** through Codex/Ramiro, then confirm the
single synthetic slice and its exact edit boundary before any implementation write.
