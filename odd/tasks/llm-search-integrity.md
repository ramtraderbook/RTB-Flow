Branch: fix/llm-search-integrity
Base: 096c0788

## Specs

S1: “ok continúa y resuelve todo para que el generator LLM funcione correctamente y cumpla su objetivo”
S2: “el objetivo ya no es probar el funcionamiento.  el objetivo es encontrar estrategias con rentabilidad,  con edge.... y claro necesito ver que todo el didtema de generator LLM funcione bien. que se utilicen variedades de indicadores...”
S3: “El siguiente objetivo es que el Generator produzca hipótesis más coherentes, diversas y
 operables, sin aumentar el gasto ni relajar los filtros de rentabilidad.... esto va en general? sin importar que sea classic o milestone?”

## Tasks

- [x] T1 S1/S2 — Integrate prior worker commits for catalog and planned BOTH only, not UI. (b8d03cb2, 2f2e2a97, d4c5c661, 69c6ee47)
- [x] T2 S1 — Worker: rejection direction and historical read projection, limited to storage. (94ab0139)
- [x] T3 S1/S2 — Worker: technical diversity constraints. (local 6093f25f)
- [x] T4 S1 — Worker: actual Cribado equity and trades for new LLM searches without altering metrics. (39833a41, 0cfce476, 40e9de77)
- [x] T5 S1 — Rejected Replay evidence projection: T5a done (local d36f318c); T5b fixed safe rejection explanation (0b56877f); foreign receipt binding and Infinity PF follow-up done (UI 9ed5a453, API b37127cf). No approval changes.
- [x] T7 S1 — Worker: prevent paid milestone launch with a nonvalidatable historical holdout at preflight and admission, preserving validation rules and classic. Implementation 572db5f6; fixture verification at 8555830a; relative-root fix b33ed528 and test commit b87c5430. Independent recheck remains T6.
- [x] T6 S1/S2 — Independent verifier and regression. (local verification done; evidence commit e46df355)
- [x] T8 S3 — Worker: shared prompt quality plus docs and tests. (local implementation 0c50177d)
- [ ] T9 S3 — Verification. (job115 and independent review pending)

## Constraints

No historical writes, cache hash changes, relaxations, real orders, services, deployment, or UI redesign. Companion A–E operational searches are separately tracked. T2/T3/T5 were planned as parallel disjoint work; T2 is limited to storage so the T4 producer can proceed in parallel, and the T4 consumer follows T2. Technical modules allow-list is not a quota; preserve semantic rules and measure actual YAML separately.

## Risk

Items 1, 3, 4. Item 3: shared paths and shared prompt. Item 1: persistence if applicable.

## Log

L1: ok continúa y resuelve todo para que el generator LLM funcione correctamente y cumpla su objetivo
L2: A: 15 YAML SHORT but 3 pre-screen rejects had LONG history; B: 0/15 required technical.
L3: Previous worker-authored commits integrated without design; first foreground run timed out at 30s, background run passed 35 tests, and `git diff --exit-code` against d786ccb0 on `llm_designer` was identical. B had 0/15 with technical required. Rejected milestone metrics under `verified_receipt.metrics` gap confirmed.
L4: Serialized public prompts for compatible complementary technical + flow, only when both rendered. Original 69c6ee47 on the same final test set: 2 expected failures, 11 passes; candidate: 13 passed including preservation, parent confirmed. Soft guidance, not a quota; no YAML adoption or edge claim. T2/T5 checks remain pending.
L5: After prior test setup fixes, behavioral RED on base: 2 failed, 1 passed; corrected: 3 passed. Parent exact preservation: 2 tests, both identical exit 0, stdout and stderr with pytest isolation after temporary directory unavailable and timestamp/log and cross-tree conftest differences in first attempts. T4a producer only at HEAD 39833a41: RED 5 failed, 36 passed; GREEN parent 41 passed, base 32 preserved. T4b consumer pending.
L6: Backend failures involved malformed haircut/attempt selection and wrong foreign rejection in UI. Final GREEN rerun: 37 API and 42 UI passed. Baseline: 56 Python, 38 frontend; candidate on same selectors: 56 Python (DTO includes 3 expected new keys), 42 UI. No claim of eligibility. T4b in progress; T6 pending.
L7: Production evidence: llm_eb4b6a3cf79c #3221 actually returned REJECTED receipt {accepted:false,error:ArtifactVerificationError,message:"fresh result is not VALIDATED"} with NO verified metrics; public result separately EXPERIMENTAL, parity pass. Reject remains authoritative; display a safe fixed explanation, no arbitrary exception or promotion. No change to runs.
L8: B /result gate passed, parity pass, but historical_feed_coverage_validation_status WARNING: all 7 oi_history missing 2026-05-01..07; address without weakening class. Job-99 full frontend: 1531/1531 passed, 168 files, exit 0 on T5a; jsdom relative URL noise.
L9: T5b RED 4/38, GREEN 42 parent rerun, versus 37 on T5a and 56 broad prior in base. T4b/c consumer + SQLite 0cfce476: parent 24 + 1 passed after correcting test delete KeyError contract; docs staged later alongside shared T7 docs. T4 remains open: job101 heartbeat 1 failed (4-arg call broken), 69 passed; baseline heartbeat 11 passed. T7 in progress. Operational default Desktop root filename coverage: C 7 missing OI; D 07-24 missing; E zero OI gaps. No modified operational data.
L10: Before fix heartbeat 10 passed, one failed; baseline 11 passed. Preserved noncapture call; parent 52 passed; job102 71 passed across both determinism suites plus worker + SQLite. T7 still pending. D holdout moved to July 25–31 solely for OI coverage (design June 20–July 24). Desktop default root Parquet metadata for D/E: 7 OI files each, 288 rows each day, and 7 nonempty aggTrades each. Neither checks content nor proves actual process root.
L11: Baseline 69c6ee47 job103: 2738 passed, 1 skipped, 1 warning. T7 differential: absent preflight errors 1 and 7 missing; staged missing spawned mocked worker versus expected 400; complete/legacy/active/classic passed on base. New launch missing test on base reached missing venv instead of expected reason, not proof it spawned. Candidate 26/26; no hash paths or deployment. T6 awaits broad job104 result.
L12: T7 fixtures verified by worker at HEAD 8555830a. Job104: 29 failed, 2743 passed, 1 skipped, 1 warning; missing fixture OI files. Base job105: 153 passed; worker RED 29 failed, 124 passed, then GREEN 153 passed with unchanged assertions. Parent repeat job106 pending. T6 independent verification starting in parallel; whole work remains incomplete.
L13: T6 preliminary frozen e459c06c probes: 33 + 10 passed but three issues. A foreign nested verified_receipt contradicting attempt expected_binding_sha256 showed PF3 and trades2; valid loss-free 'Infinity' PF was dropped in a rejected short sample. Resolve relative data root against Replay subprocess repo cwd rather than Lab cwd. Scope remains S1 with no approval changes; T6 awaits resolution.
L14: Job106 parent rerun: 153 passed; broad 2772 passed, 1 existing R02 skip (test_semantic_validator.py:551), 1 pytest fixture deprecation. Frozen T6 final: S1 unmet; 33 + 10 passed and synthetic actual simulator SHORT prices, fees, curve and filtering correct (baseline empty), production save 422 unchanged. Four independent probes failed across L13 issues, including actual admission with mocked worker spawned. S2 conditional guidance met; actual YAML adoption and profitability unproven. T5, T6 and T7 remain open. No UI deployment.
L15: Prior frozen e459c06c: six new failures, 2 relative roots and 4 milestone_relative admission cases; existing 20 passed, test harness anyio warning. Parent corrected run 32/32 passed, including positive single spawn. Independent recheck remains T6; T5 pending.
L16: RED foreign, missing digest, Infinity on prior e459c06c: 3 failed, 14 passed; 2 UI failures. One positive fixture missing digest corrected without changing assertions. Parent confirms 47 backend and 44 UI passed. Three existing real original rejected receipts matched expected_binding_sha256 and canonical YAML via read-only checks. T6 awaits renewed independent verification and jobs107/108.
L17: Independent recheck frozen e46df355 versus e459c06c: four probes changed from 4 failed to 4 passed using genuine Fresh finalizer; 73 tests passed. S1 scoped code met; S2 prompt guidance only, no guarantee of model adoption and no profitable edge shown. Job107 frontend: 1533 passed across 168 files, act warnings; no browser recheck. Job108 backend/tests/generator + backend/tests/test_generator_nautilus_preflight.py + tests: 2783 passed, 1 existing R02 skipped (test_semantic_validator.py:551), 1 deprecated pytest fixture warning. Prior 71 determinism/worker passed. git diff --check versus 096c0788 and b7597214 clean. No deployment or paid test of local patch. Separate A–E ongoing.
L18: “ok acepto, continua!” then “El siguiente objetivo es que el Generator produzca hipótesis más coherentes, diversas y
 operables, sin aumentar el gasto ni relajar los filtros de rentabilidad.... esto va en general? sin importar que sea classic o milestone?” then “ok continua”. Decision: shared LLM guidance across providers, Classic & Milestone; explicit question preserved across iterations, autonomous exploration for open input, feasibility/novelty, costs and feedback under current constraints. No hard gate or claim generation empirically improved.
L19: S3 previous 40 baseline tests passed (probe e459c06c identical generator/llm/tests files versus d449bb5e); 8 new tests failed on old code. Initial request measurement grew 102–119 tokens; subsequent catalog precedence regression job114: 1 failed, 47 passed; restored exact catalog precedence, parent 14 passed. Preflight estimate chars//4 synthetic two-key catalog (Classic/Milestone windows, v1/v2, open/explicit, first and PF<1, with/without novelty + audit) reduced first by 66 and iterations by 17–23; same system IDs. No additional calls. Not real billed amounts nor proof of output quality. T9 pending job115 and independent review. Risk item 3.
