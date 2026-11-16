# RTB-Flow Public: approval-ready v1 plan

**Status: PROPOSED — planning authorized; implementation and publication NOT authorized.**
Drafted on 2026-09-30 by PI under Codex supervision. Local source baseline:
`3fee18f59c33cc0b545fbd719fbe0c4dd3c47378`. Skill resolution: `paths-injected`.

## 1. Decision requested

Approve or revise a separate anonymous, educational BTC market-context product at
proposed `flow.ramtraderbook.com`, with a demo-only first implementation slice.
Approval of this plan is not approval to expose real data, access the VPS, change
Hostinger, create a repository, or deploy. Each later gate requires its own evidence.
The future PI brief is [RTB_FLOW_PUBLIC_PI_HANDOFF.md](RTB_FLOW_PUBLIC_PI_HANDOFF.md).

### Outcome and audience

Spanish-speaking self-directed BTC traders should understand a concise market read,
its definitions and its age on a phone, without mistaking it for trading advice.
Private RTB-Flow remains the calculation authority and always wins resource contention.
Public v1 is non-scalping context, not a real-time trading terminal.

| Initial module | Proposed content | Admission condition |
|---|---|---|
| Quick context | Instrument identity, perpetual mark price, freshness and factual description | Valid source time and price meaning |
| Market structure | Selected existing VWAP and VP levels | Validated anchor/window, seed provenance and per-metric age |
| Flow / participation | Small set of existing delta or OI facts | Verified units, interval, observation time and missing-data meaning |

Definitions, exchange/instrument, spot-versus-perpetual label, units, window,
measurement time and age remain visible. Proposed public UI copy is Spanish;
technical documents and identifiers remain English. Use European/Latin number
formatting. Deterministic factual descriptions require validated semantics first;
no AI-generated thesis, confidence-as-probability or directional entry/exit guidance.

### Absolute exclusions

Until separate explicit user instruction: no accounts, registration, newsletter or
email capture, subscriptions/memberships, billing/payments, advertising/affiliations,
or trading signals/orders. No internal dashboard copy, strategy/session/account data,
execution controls, private API URLs or browser secrets. No tracker or paid service
installation. Analytics, if later requested, is privacy-reviewed anonymous aggregate
only; the conservative proposed v1 default is **no analytics**, pending approval.

## 2. Ownership and authority

| Owner | Responsibility | Boundary |
|---|---|---|
| Ramiro | Product, metric meaning, redistribution and publication approval | Human release decision; no implied approval |
| Codex | Architecture, security review, coordination and gate assessment | Does not invent missing evidence |
| PI | Future bounded implementation and tests under Codex guidance | No implementation now; exact paths must be authorized later |
| Codex, separately authorized | Hostinger/subdomain/SSL/CDN/transport changes | No hosting changes in this planning task |
| Private-system operator, separately authorized | VPS read-only capacity preflight and later publisher operation | No remote access, restart or deployment now |

This draft changed only the two new planning documents. It did not create an
implementation tracker, SDD pipeline, repository, branch, commit or workflow switch.
Existing unrelated `RTB_FLOW_ARCHITECTURE*` and architecture task artifacts are preserved.
Repository instructions in [CLAUDE.md](../CLAUDE.md) remain binding, including no
builds after changes and the explicit authorization gate for hashed cache surfaces.
At implementation start resolve actual configured TDD mode, source and runner;
installed tests alone do not establish TDD mode.

## 3. Evidence register: what is known versus blocked

| Evidence | Origin / date | What it proves | What it does not prove |
|---|---|---|---|
| Local code references below | PI static read, 2026-09-30, baseline above | Candidate semantics and unsafe surfaces | Runtime values, capacity or deployment readiness |
| Premium Web Hosting active; expiry displayed 2027-01-07 | Codex account inspection, 2026-09-30; relayed evidence, not repeated by PI | Existing subscription and displayed limits | Renewal price, future entitlement or load headroom |
| Disk 100 GB / 0.79 used; RAM 2048 MB; 1 CPU; inodes 400000 / 20875 used | Same account inspection | Point-in-time account resource labels | VPS capacity or measured concurrent load |
| 100 websites / 1 used; 80 processes; 40 PHP workers; bandwidth labeled unlimited | Same account inspection | Displayed quotas | Infinite compute or unrestricted usage |
| Main-domain SSL and CDN active; subdomain form available; flow not created | Same account inspection | Existing domain state / creation capability | Subdomain SSL, CDN or response headers |
| SSH explicitly INACTIVE, never enabled | Same account inspection | No SSH provisioning performed | Restricted SFTP destination identity |
| Static hosting / access / cache / SSL support documents | Official links below, provided by Codex | Documented service capabilities | Actual account isolation or tested atomic rename |
| Exchange redistribution rights | No completed evidence | Nothing yet | Legal right to public real-data redistribution: BLOCKED |
| VPS capacity, load, safe local extraction transport | No remote inspection or measurement | Nothing yet | Public publisher safe to operate: BLOCKED |

No required hosting upgrade is indicated for this scoped static MVP. Estimated zero
incremental **hosting** fee is not a promise that development, renewals, VPS costs,
transport provisioning or data licensing are free.

### Re-verified local source map

Line references are navigation aids at the recorded baseline, not permanent APIs.
All candidates require a future side-effect and timestamp audit before real-data use.

| Candidate / exclusion | File and lines | Verified meaning / extraction point | v1 disposition |
|---|---|---|---|
| Perpetual mark price | [main.py](../backend/main.py):592-597; [stream_parser.py](../backend/binance/stream_parser.py):46-59 | AppState `last_mark_price` paired with `price_timestamp`; parser uses mark-stream `E` event time | Smallest candidate; pair consistency, symbol and runtime validity still BLOCKED |
| Mixed `/price` response | [routes.py](../backend/api/routes.py):375-386; main.py:451-456 | `last_price` comes from trades, response timestamp comes from mark stream | Do not pair last trade price with mark timestamp; omit trade price initially |
| Named registry read | [base.py](../backend/indicators/base.py):122-127,190-193 | `get_indicator` retrieves value wrapper without setter invocation | Candidate in-process read only; mutable wrapper is not a coherent snapshot or cross-process interface |
| Registry timestamps | base.py:61-79,85-118 | Live default uses wall clock; unchanged values can refresh timestamp | NOT exchange observation proof; never blindly map to `observed_at` |
| VWAP values | [general/module.py](../backend/indicators/general/module.py):484-488,719-727 | `vwap_session`, `vwap_weekly` candidates; multiperiod calculator outputs already published | Anchors, seeds and metric observation provenance need deeper audit; session key also written at period close |
| Weekly anchor example | [vwap_multiperiod.py](../backend/indicators/general/vwap_multiperiod.py):591-646 | Trade-time updates and weekly reset / cumulative value | Not proof of full seed fidelity or synchronized read; candidate weekly value only |
| Selected VP | general/module.py:502-504,877-885 | Named `vpoc_1D`, `vah_1D`, `val_1D` and 1W keys | Existing levels only; exact windows, bucket method and provenance BLOCKED |
| Closed / current delta | [orderflow/module.py](../backend/indicators/orderflow/module.py):552-556,656-675 | `delta_current_*` updated separately; closed delta and CVD published on period logic | Do not conflate closed and current windows; units / bar-end time / seed coverage BLOCKED |
| OI percentile names | [open_interest.py](../backend/indicators/general/open_interest.py):266-281 | Min-max range position, not empirical percentile rank | EXCLUDE; no silent rename, source fix or semantic reinterpretation |
| CVD direction | [cvd.py](../backend/indicators/orderflow/cvd.py):175-195 | Compares up to three closed bars; fewer than two returns FLAT | EXCLUDE directional claim; FLAT is not evidence of adequate history |
| Stateful GET | routes.py:1313-1328,1819-1824 | Passive preset calls `set_preset`; signals route calls `evaluate` | EXCLUDE; GET does not establish read-only behavior |
| Private cockpit | [App.tsx](../frontend/src/App.tsx):23-28,52-63 | Starts WS/detectors and exposes private routes | Do not copy App or use frontend store as authority |
| Filtered snapshots | base.py:201-210 | `get_snapshot` / frontend variant return values without individual wrappers | Not a timestamp-preserving public contract; stale-store merge behavior not independently audited here |
| Nautilus session JSON | [run_live_nautilus.py](../scripts/run_live_nautilus.py):2765-2777,3428-3475 | Private strategy/account/execution/session/gate fields mixed with indicators | NOT a drop-in public source; no passthrough |

**Extraction gap:** AppState and IndicatorRegistry are in-process objects. A separate
publisher cannot assume it can read them from another process. No fully approved,
coherent, side-effect-free cross-process export was established in this audit.
WP-P01 must identify an existing safe local source or stop and request an explicitly
bounded integration decision; do not start backend code or refactor the motor to fill it.
Prefer named direct backend fields over API/frontend bulk responses, but that preference
is not a claim that the integration already exists.

## 4. Proposed architecture and failure boundaries

```text
Private Windows VPS: existing RTB-Flow calculation authority
  -> audited side-effect-free LOCAL source (interface still unproven)
  -> independent low-priority bounded publisher (serialize/filter/validate/format)
  -> outbound sanitized versioned JSON artifacts
  -> existing Hostinger static files + compiled independent React/Vite frontend
  -> anonymous browser reads Hostinger only
```

No duplicate indicator logic, public VPS API, inbound port, reverse proxy or tunnel.
Hostinger serves compiled files; compilation happens outside hosting under later
explicit build authorization in the separate product context. No Node server is
required by this design; nothing is compiled in the current task.
Publisher must not call signal evaluation or alter private presets/configuration.
Polling: proposed 60 s publication, one attempt at a time, strict timeouts, backoff,
bounded queue (proposed one latest pending snapshot), circuit breaker and bounded
retention. Enforced limits and overload thresholds require WP-P06 measurements;
if private operation degrades, public publication stops, never the private motor.

### Transport and artifact integrity

SFTP is only a candidate after proof of a destination identity restricted to public
artifacts. Do not enable SSH or assume a shared-hosting account key is directory-scoped.
Full-account credentials may expose existing WordPress; a subdomain is not a security
isolation boundary. If restricted identity is unsupported, **STOP this deployment
choice and return to Codex/Ramiro**; no full-account privilege fallback.

Create a complete temporary/immutable snapshot, validate it, then atomically switch
a latest reference. Test actual transfer/rename semantics before promising atomicity.
A proposed latest pointer carries snapshot ID, immutable relative path and digest;
reader checks schema, identity and digest before display. A checksum detects mismatch,
not a malicious authorized publisher. Strict path allowlist excludes traversal.
Bound snapshot sizes, count and retention; initial caps require approval and staging
measurement. Interrupted writes must leave last good complete data explicitly aged.
Rollback disables public publication or restores prior static assets/reference without
restarting or reconfiguring the private engine.

## 5. Candidate v1 data contract (not an approved schema)

| Field | Meaning / constraint |
|---|---|
| `schema_version`, `snapshot_id` | Versioned strict schema; unique immutable snapshot identity |
| `source` | Explicit exchange=Binance, instrument=BTCUSDT, market=USDT-M perpetual; never ambiguous spot label |
| `generated_at`, `published_at` | UTC generation and successful publication instants; distinct from measurement |
| `metrics.<allowlisted_name>.value` | Finite typed numeric value or null; no fabricated zero |
| `unit`, `window` | Approved unit and exact rolling/anchored/closed interval definition; applicable start/end |
| `observed_at`, `time_basis` | Valid measured source time and documented event/bar/observation basis, or null with reason |
| `expected_cadence_s`, `max_live_age_s` | Per-metric policy constants approved from source semantics |
| `quality`, `reason` | Explicit valid/missing/invalid/insufficient-history and bounded reason enum |
| `intentional_delay_s` | Explicit configured delay, separate from failure-induced lateness |
| `demo` | Required true for synthetic prototype; unmistakable demo banner |

Initial candidate names: `mark_price`, `vwap_weekly`, `vpoc_1D`, `vah_1D`, `val_1D`;
flow additions are optional pending WP-P01. This is an allowlist proposal, not permission
to publish all listed metrics. Unknown fields are rejected recursively. No raw dict
passthrough, metadata dump, log, key, config, route, PID, account or execution state.
Read a stable bounded copy; incomplete/raced reads must fail closed, not merge old keys.
Do not create a synthetic coherent market timestamp for independently updated metrics.

### Freshness and state policy: proposed, testable

Browser polls every 60 s with bounded jitter; recomputes age locally between polls,
even when latest JSON freezes. Proposed mark-price live-age ceiling: 120 s; other
ceilings remain BLOCKED until cadence/window audit. Values are provisional for approval,
not measured SLAs. Browser clock uncertainty must prevent an unsupported LIVE claim.

| State | Required behavior |
|---|---|
| LIVE | Valid metric/source time and age within its approved ceiling; means recent, NOT tick real time |
| DELAYED | Explicit deliberate delay; show delay and actual source age; failure is not relabeled as deliberate |
| STALE | Last good metric outside allowed age, frozen feed, or invalid timing; no current thesis |
| OFFLINE | No usable validated snapshot / sustained fetch or publication failure; show unavailable status |

Unknown/invalid source time, zero sentinel or future timestamp cannot pass LIVE.
Define future-skew tolerance and offline grace explicitly in WP-P03; default reject
future times rather than silently clamp age. Delayed data beyond its approved delayed
age limit becomes STALE. Fetch failure is visible immediately even if last good values
remain within age; do not hide connection health behind LIVE. Missing metrics display
unavailable with reason, not a misleading zero. Module state follows its required
metrics; a fresh mark price cannot make stale VP/delta appear live.
Publishing does not rewrite `observed_at`. A last good snapshot may remain visible for
context only, with clear stale labels and no current interpretation.

## 6. Cache and browser delivery

Long-cache content-hashed frontend assets; bounded immutable snapshots can be cached
by immutable path. Latest pointer/current JSON requires short bounded cache and
revalidation compatible with freshness ceilings; exact TTL is a staging decision.
Do not append timestamp queries on every request as a fake cache strategy.
Hostinger CDN default static cache can be two hours: default behavior is insufficient
proof of freshness. Verify actual `Cache-Control`, `Age`, `ETag`, 304 revalidation,
CDN propagation and browser/service-worker behavior (no service worker proposed).
If headers cannot meet the age contract, stop release and redesign public delivery.
Validate frozen snapshots, connection failure and source failure both in browser and
through CDN. Never show stale cached content as live because the HTTP fetch succeeded.

## 7. Dependency-ordered work packages

All packages are **NOT STARTED**. These are planning units, not an active task tracker.
Relative effort: S=bounded fixture/document work, M=multi-component behavior,
L=high uncertainty/coordination. No delivery dates or guaranteed durations implied.

### WP-P01 — Approve data and meaning (M)
- Owner: Codex audit; Ramiro approval; PI assists only after authorization.
- Dependencies/input: human plan approval, local source map and redistribution inquiry.
- Deliverable: minimal metric allowlist, definitions, windows/units, seed and timing
  provenance, proven side-effect-free local interface; rights decision/evidence.
- Acceptance: each metric has source/path, timing basis and missing-data rule;
  OI percentile/CVD direction excluded; no private source fields exposed.
- Gate: GO for approved demo schema; real-data gate BLOCKED until rights and safe
  interface proven. Unknowns remove metrics or return to human, never fabricate readiness.

### WP-P02 — Demo-only mobile prototype (M)
- Owner: PI future implementation; Codex guides; Ramiro reviews content.
- Dependencies/input: WP-P01 demo scope; explicit repository/path authorization.
- Deliverable: independent static prototype with synthetic fixture, three module
  shells, educational definitions and conspicuous demo status; no source integration.
- Acceptance: mobile/desktop readability, keyboard access, Spanish labels and numeric
  format, source/window/unit/age visibility; exclusions remain absent.
- Gate: local synthetic demo only; no automatic repo creation, installs or deployment.

### WP-P03 — Fixture-based contract and publisher tests (M)
- Owner: PI future implementation; Codex schema/security review.
- Dependencies/input: WP-P01 approved draft; implementation TDD configuration resolved.
- Deliverable: strict contract validator, pure serialization adapter and fake sink,
  schema fixtures and freshness policy; no private processes or real credentials.
- Acceptance: unknown-field/nonfinite rejection, missing/future times, frozen clocks,
  insufficient history, stale retained keys, mixed-age fields, interrupted publication,
  path/digest mismatch and bounded queue/backoff fixtures.
- Gate: all configured checks evidenced; no real source or remote transport yet.

### WP-P04 — Restricted transport staging (L)
- Owner: Codex separately authorized Hostinger actions; PI local adapter later.
- Dependencies/input: WP-P03; fresh transport/subdomain/SSL/staging authorization.
- Deliverable: proven restricted destination identity, synthetic-only staging,
  tested complete-snapshot/latest switch and retention behavior.
- Acceptance: identity cannot access WordPress/outside destination; no browser secret;
  actual permissions, failure/rename behavior and subdomain SSL/CDN recorded safely.
- Gate: unsupported restriction => STOP and return to human; never use full-account key.

### WP-P05 — Explicit VPS read-only capacity preflight (L)
- Owner: Codex coordinates authorized operator; PI has no automatic remote authority.
- Dependencies/input: WP-P01 source design and explicit separate VPS inspection consent.
- Deliverable: non-mutating capacity/source-interface observations and proposed budgets.
- Acceptance: baseline CPU/RAM/disk/IO and private critical-path latency observed with
  bounded inspection; no service restart, process launch or credentials in report.
- Gate: inadequate or unknown headroom => public source integration remains BLOCKED.

### WP-P06 — Bounded integration and end-to-end validation (L)
- Owner: PI local implementation; Codex/operator separately authorized runtime actions.
- Dependencies/input: WP-P02, WP-P03, WP-P04 and WP-P05; explicit integration/load consent.
- Deliverable: publisher with enforced budgets and kill switch; cache/outage/load report.
- Acceptance: private load stays within human-approved budget; stalled source, transport
  failure, CDN stale hit, clock skew, browser suspension and rollback behave honestly;
  no outbound backlog growth or private engine restart; age recomputes between polls.
- Gate: any privacy, freshness, rights or private-performance failure blocks release.

### WP-P07 — Human real-data release approval (S review; risk remains high)
- Owner: Ramiro decides; Codex assembles evidence; PI does not self-release.
- Dependencies/input: WP-P01 rights/meaning clearance and WP-P06 validated evidence.
- Deliverable: explicit real-data publication decision, approved runbook and rollback owner.
- Acceptance: exact public fields/content, hosting scope, data rights, limits, observed
  cache headers and outage behavior reviewed; separate deployment authority recorded.
- Gate: absent approval => remain demo-only/unpublished; approval is not monetization authority.

Effort assumes an independent small frontend, few fields, no backend refactor and a
restricted transport identity actually available. Cross-process export gaps or hosting
isolation limitations may invalidate those assumptions and require a revised plan.
WP-P05 can be scheduled independently after WP-P01, but never bypasses WP-P04 or P06.

## 8. Deferred and next decision

Defer heatmaps, events, probability engine, Content Scout automation, historical paid
features and all monetization. The private AI Analysis Engine and probability books
remain independent; none feed public signals or automated execution.

**Next recommended: await Ramiro's plan approval/revisions, coordinated by Codex.**
The first proposed authorized slice is WP-P02's synthetic local prototype only after
WP-P01 demo meaning is approved and exact repository/edit boundaries are confirmed.
No approval is recorded by this document; it does not start any work package.

## References

- [Private architecture and constraints](../CLAUDE.md)
- [Future PI handoff](RTB_FLOW_PUBLIC_PI_HANDOFF.md)
- [Hostinger file transfer/access](https://www.hostinger.com/support/which-file-transfer-and-server-access-options-are-supported-at-hostinger/)
- [Hostinger CDN eligibility](https://www.hostinger.com/support/which-plans-include-hostinger-cdn/)
- [Hostinger CDN caching](https://www.hostinger.com/support/how-hostinger-cdn-caching-works/)
- [Hostinger SSL](https://www.hostinger.com/support/1583258-how-to-install-lifetime-ssl-at-hostinger/)

Official document URLs are supplied evidence references, not newly browsed or account-tested by PI.
