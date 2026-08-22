## Exploration: P0-5 — Screening-bounded natural-language milestone

### Current State
The repository already contains most primitives, but they are not composed into the requested productive lifecycle.

The real request-aware API path can accept a fully formed `StrategyRequest`, seal it as an immutable `StrategyIntent`, atomically persist the run plus intent, reload and integrity-check it in the worker, inject the bounded intent into the prompt, generate one YAML per iteration, run structural and R01-R08+RA01 semantic validation, and evaluate each valid YAML through a Nautilus Cribado batch-of-one subprocess. Iterations and strategy rows are persisted in SQLite.

That path is optional rather than authoritative. The Generator UI and CLI submit only `strategy_brief` plus runtime fields; neither constructs `strategy_request`. Therefore the normal operator path persists no `StrategyIntent`. Also, `StrategyIntent.seal()` does not interpret natural language: it copies an already-structured client request and adds identity, hash, and timestamp. A server-owned assembler is still required if the product promise is “natural language plus explicit controls becomes a persisted intent.”

Multiple YAML generation and semantic validation are productive. Screening is productive when a valid local cache and Nautilus environment exist. The dedicated worktree has no ignored market data, while the main checkout currently has 359 cache files and 181 aggTrades files; verification must explicitly bind the worktree run to a real data root rather than silently using fixtures.

Ranking and shortlist semantics are unsafe today. `FitnessEvaluator` computes and filters on approximate Cribado PnL, Profit Factor, drawdown, win rate, stagnation, and return/drawdown, and both `get_top_strategies()` and the UI default sort rank by `fitness_score`. This directly conflicts with the current repository rule: Cribado may answer only “does it generate signals?” and MUST NOT rank by Cribado PnL/WR. The existing `nautilus-generator-screening` spec still requires FitnessEvaluator ranking, so the change needs an explicit delta that replaces that stale contract for SCREENING results.

“Validate fresh” exists only as a UI-owned manual composition. It selects the current table’s top-N SCREENING rows, launches sequential no-cache `nautilus_trade_fill` replays, polls an in-memory run registry, and calls a promotion endpoint. The endpoint correctly fails closed on terminal status, cache mode, execution mode, VALIDATED classification, YAML fingerprint, and date window. However:
- the shortlist is ephemeral and can be sorted by prohibited approximate metrics;
- economics are not bound: the UI hardcodes slippage and fees, and the gate deliberately checks neither economics nor fee units;
- the validation authority disappears after backend restart because `get_run_validation_state()` depends on in-memory `_RUNS`;
- the success record stores only `promoted_to_nautilus_run_id` inside `fitness_json`;
- the original Generator row remains `result_class=SCREENING`; there is no durable candidate lifecycle/status that becomes `VALIDATED`;
- frontend batch tests mock every fetch, backend promotion tests mock the validation accessor, and worker tests mock the cache evaluator. There is no end-to-end test proving the real NL → intent → generated YAMLs → cache → shortlist → fresh replay → durable VALIDATED candidate path.

The current Generator does not automatically call Campaign, Paper, Testnet, or Mainnet. It does expose a manual Save action after fresh lineage, and the broader repository contains separate Campaign and live execution ladders. There is no persisted milestone policy that makes VALIDATED terminal, so the requested safety boundary is absence of a caller rather than an explicit, test-backed invariant.

#### Vertical feasibility matrix

| Requirement | Real producer | Persistence/binding | Independent verifier | Test or observation | Fixture/mock/seam status |
|---|---|---|---|---|---|
| Natural-language input | Operator in Generator UI; CLI `--strategy-brief`; API body | Brief in `generator_runs.config_json` | Pydantic length/non-blank validation and escaped prompt boundary | UI/hook, CLI, API and prompt tests | Tests are local; no real provider is required |
| Persisted StrategyIntent | API only when caller supplies `strategy_request`; server seals it | Atomic `generator_runs` + `strategy_intents`, request/admission hashes, idempotency key | Worker `get_strategy_intent()` reconstructs and checks all duplicated identities/hashes/timestamps | Real temporary SQLite storage tests; API spawn is mocked | **Gap:** UI/CLI productive callers do not supply it; no NL interpreter/assembler |
| Multiple YAMLs | Real configured LLM provider through `StrategyIterator`, one candidate per iteration until stop criteria | `llm_iterations` and `generator_strategies` | Response parser plus later validators | Iterator/provider tests and persisted iteration tests | Provider is normally injected/mocked in tests; real provider needs configured credentials |
| Semantic validation | Iterator structural validator, semantic catalog, R01-R08+RA01 validator, repair retry | Outcome/rejection layer/details and final YAML in SQLite | Nautilus worker re-parses through canonical loader/validator before cache evaluation | Semantic pipeline and worker tests | Most tests use generated/synthetic YAML; this is acceptable for validator proof |
| Cribado | `nautilus_batch_worker` calling real cache evaluator in Nautilus venv | SCREENING strategy row, metrics and audit fields in SQLite; ephemeral micro-run cleaned | Cache contract/integrity checks and result-class demotion | Worker/cache/determinism suites; real ignored cache exists in main checkout | Worker unit tests patch evaluator; real bounded cache smoke still required |
| Ranking | SQLite/API/UI currently use `fitness_score` derived from approximate financial metrics | No separate screening-rank contract | None independent of the same FitnessEvaluator | Storage/UI sort tests | **Safety blocker:** violates current Cribado doctrine |
| Shortlist | UI slices current sorted SCREENING rows | React state only | None | Batch UI test | Fully fetch-mocked; **no durable shortlist or server authority** |
| Validate Fresh | UI calls real Nautilus API, polls, then calls Generator promotion gate | Fresh result files plus one run-id key in original row’s `fitness_json` | Promotion route re-reads result class and checks YAML fingerprint/window | Route tests cover fail-closed cases | Accessor is mocked in tests; in production authority is in-memory and economics are unbound |
| Candidate VALIDATED | Fresh replay’s metrics can be classified VALIDATED | Fresh metrics file; linked original row remains SCREENING | Promotion gate | Classifier and promotion tests | **Gap:** no durable candidate status/receipt; no full real-path proof |
| Stop before Paper/Testnet/Mainnet | No current automatic caller | Not persisted as policy | None | Manual code inspection only | **Gap:** safety relies on missing orchestration, not a hard terminal contract |

#### Consolidated blockers and gaps
1. **Missing productive intent caller:** normal UI/CLI runs bypass `StrategyIntent`.
2. **Unsafe ranking authority:** current SCREENING ranking/filtering consumes approximate PnL/WR and contradicts the repository’s critical rule.
3. **No durable shortlist:** top-N is a browser-local view, not a server-owned, reproducible selection.
4. **Incomplete fresh-validation binding:** economics and fee units are not bound to the intent/screening run.
5. **Non-durable verifier authority:** fresh validation lookup is lost on restart/eviction.
6. **No durable VALIDATED candidate:** only a run-id key is added; the source row remains SCREENING.
7. **No explicit terminal milestone invariant:** nothing server-side states that this workflow MUST stop at VALIDATED and MUST NOT call Save, Campaign, Paper, Testnet, or Mainnet.
8. **No productive vertical test:** existing coverage proves primitives with mocks/seams, not the composed real path.
9. **Canonical spec conflict:** `openspec/specs/nautilus-generator-screening/spec.md` still mandates financial FitnessEvaluator ranking for SCREENING, while current project doctrine forbids it.
10. **Environment isolation:** ignored cache/aggTrades data is absent from the worktree; a real smoke needs an explicit external data-root/cache binding.

All architecture gaps are solvable inside the declared milestone. No new Paper/Testnet/Mainnet capability or requirement change is needed.

### Affected Areas
- `backend/api/generator_routes.py` — make request-aware admission authoritative and expose/read a server-owned milestone lifecycle rather than relying on UI composition.
- `backend/generator/strategy_intent.py` — retain immutable contracts; add or support a deterministic assembler boundary without pretending the seal operation interprets prose.
- `backend/generator/storage.py` — persist shortlist rank/reasons, fresh-validation attempts, immutable evidence, and a derived candidate lifecycle separately from the original SCREENING evaluation class.
- `backend/generator/llm_designer/iterator.py` — preserve multi-YAML generation and semantic validation while removing SCREENING financial fitness from eligibility/stop feedback used as edge evidence.
- `backend/generator/fitness.py` — keep financial fitness for faithful replay lanes, but do not use it as SCREENING ranking or pass authority.
- `backend_nautilus/generator/nautilus_batch_worker.py` — emit screening-safe facts such as clean evaluation and signal-entry count independently of approximate PnL.
- `backend_nautilus/api/backtest_routes.py` — persist or expose durable fresh-run evidence, including exact economics, execution configuration, YAML identity, window, gate state, and result class.
- `scripts/run_backtest_nautilus.py` — remains the independent classifier authority for SCREENING versus VALIDATED.
- `frontend/src/hooks/useGenerator.ts` and `frontend/src/components/generator/ConfigPanel.tsx` — submit the exact raw instruction plus explicit controls through the request-aware contract.
- `frontend/src/components/generator/ResultsTable.tsx` — display the persisted shortlist and validation lifecycle; stop owning orchestration and prohibited financial sorting for shortlist selection.
- `openspec/specs/nautilus-generator-screening/spec.md` — requires a delta replacing SCREENING financial ranking semantics.
- New Generator milestone spec/tests — define terminal VALIDATED behavior and prove no automatic downstream invocation.

### Approaches
1. **Server-owned bounded Generator milestone (recommended)** — Add a dedicated Generator workflow that deterministically assembles and persists the StrategyIntent, reuses the existing iterator/validators/Cribado primitives, persists a screening-safe shortlist, validates shortlisted candidates sequentially until the first durable VALIDATED candidate (or exhaustion), then enters a terminal milestone state.
   - Pros: completes the requested productive path; makes authority durable and auditable; preserves the Generator/Campaign separation; creates a testable hard stop before operational ladders.
   - Cons: needs a new lifecycle/evidence contract and a migration; must replace stale SCREENING ranking semantics rather than merely wiring existing “top” behavior.
   - Effort: High

2. **Keep UI-owned manual composition** — Make the frontend send `StrategyRequest`, retain current top-N button, and improve the promotion record.
   - Pros: smaller change; reuses all visible UI behavior.
   - Cons: does not deliver an end-to-end server-owned milestone; shortlist remains non-reproducible; restart recovery and boundary enforcement remain weak; browser logic remains the orchestration authority.
   - Effort: Medium

3. **Route Generator output into Campaign governance** — Mint shortlisted Generator YAMLs as campaign candidates and stop that state machine at an early state.
   - Pros: reuses durable candidate states and evidence machinery.
   - Cons: violates the existing explicit separation between campaign authoring and the LLM Generator, drags in owner checkpoints and later-stage semantics, and materially expands the MVP.
   - Effort: High

### Recommendation
Use Approach 1 with these concrete boundaries:

1. **Authoritative admission:** a new request-aware milestone endpoint accepts the exact raw natural-language instruction plus explicit Generator controls. The server deterministically builds the structured `StrategyRequest`; it does not ask another LLM to “interpret” safety-critical economics or execution fields. Automatic mode refuses unresolved required fields/ambiguities. The exact raw instruction remains hashable; the normalized brief remains the only free-form prompt channel.
2. **Generation stops at SCREENING:** the existing iterator produces and persists multiple YAMLs and runs both validation layers plus Nautilus Cribado. The generation subsystem never performs fresh replay itself.
3. **Screening-safe rank:** define a distinct `screening_priority`, not `fitness_score`. Eligibility MUST require a clean SCREENING evaluation, supported indicators, semantic pass, and a configured minimum entry-signal count. Priority should optimize validation utility only (for example: eligible first, then deterministic hypothesis diversity/novelty, then stable candidate identity); approximate PnL, PF, WR, drawdown, payout, stagnation, and return/DD MUST NOT affect rank or shortlist membership. If diversity scoring is deferred, use a stable non-financial order and label it explicitly rather than inventing edge.
4. **Persisted shortlist:** store rank, selection reasons, candidate/YAML hash, intent/run identity, and shortlist version server-side before any fresh replay. The shortlist is immutable for a milestone attempt.
5. **Fresh validation authority:** validate shortlisted candidates sequentially to avoid Nautilus contention. Bind the fresh replay to the exact YAML hash, date window, capital, leverage, slippage, maker/taker fees with normalized units, execution mode, planner/coverage state, and fresh fidelity-gate receipt. Persist an append-only validation attempt/receipt so restart recovery does not depend on `_RUNS`.
6. **Preserve evidence classes:** keep the original cache evaluation as `result_class=SCREENING`; derive a separate candidate lifecycle `VALIDATED` only when a linked fresh receipt re-verifies. Do not rewrite history by relabeling the SCREENING row.
7. **Terminal safety boundary:** after the first candidate reaches durable `VALIDATED`, set the milestone to a terminal state and stop. If all shortlisted candidates fail, terminate as `COMPLETED_NO_VALIDATED_CANDIDATE`. The milestone orchestrator MUST have no call/import path to production Save, Campaign mint/advance, Paper, Testnet, or Mainnet. Manual capabilities may remain separate but are not invoked by this workflow.
8. **Verification:** add unit tests for assembly/rank/boundary; real-SQLite integration for admission, shortlist, receipts, restart recovery, and terminal state; subprocess contract tests; and one bounded productive smoke using the real Nautilus cache plus real aggTrades for fresh replay. A provider seam may make the smoke deterministic, but the report must label that NL-generation evidence as injected. A separate configured-provider smoke is needed before claiming the LLM producer itself was proven in production conditions.

This preserves the intended statement precisely: **the generator generates only through SCREENING; a separate bounded milestone coordinator shortlists and performs fresh validation; the workflow terminates at one durable VALIDATED candidate.**

### Risks
- A screening-safe rank can easily become an unlabeled proxy for edge. The spec must prohibit every approximate financial metric and define the rank as validation priority only.
- Persisting “VALIDATED” without immutable, re-verifiable evidence would repeat the current run-id-only weakness.
- Fee/slippage unit mismatches (fraction versus percent) can validate different economics unless normalized at one server boundary.
- Existing active memory accepted approximate Cribado PF ranking as a prior tradeoff, but current `CLAUDE.md` explicitly forbids ranking by Cribado PnL/WR. Current repository policy must win; the delta spec should make the supersession explicit.
- Real vertical verification may be blocked by provider credentials or by worktree-local absence of ignored market data; injected evidence must not be reported as productive evidence.
- Existing `strategy-authoring-frontend` campaign semantics must remain untouched; reusing its state machine would silently expand scope.

### Ready for Proposal
Yes. Proceed with a full SDD proposal/spec/design/tasks for a server-owned, terminal-at-VALIDATED Generator milestone. The proposal must explicitly replace SCREENING financial ranking, define durable validation evidence and exact economic binding, and state that automatic Save/Campaign/Paper/Testnet/Mainnet transitions are non-goals and forbidden calls for this workflow.
