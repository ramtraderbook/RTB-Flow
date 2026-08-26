# Design: Robustness Promotion Gate 6C (`promotion_gate` wiring)

Status: IMPLEMENTED — `_check_robustness_receipt` shipped in `scripts/run_live_nautilus.py` (branch `feat/robustness-promotion-gate-6c`). Extended `2026-07-17`
(`openspec/changes/archive/2026-07-17-robustness-gate-6c-generator-wiring/design.md`): the
receipt discovery/validation/verdict logic was extracted into a shared, stdlib-only
module (`backend_nautilus/live/robustness_gate.py::check_robustness_receipt`) —
the launcher keeps a byte-identical-behavior thin wrapper — and wired
server-side (belt-and-braces, strict-on-evidence / defer-on-absence) into
`POST /strategies/{id}/save` (`generator_routes.py::save_strategy_to_production`).
See "Server-side wiring (resolved)" below.

## Technical Approach

Wire the Fase C stress-scenario verdict (`ScenarioReport.promotion_gate`:
ROBUST / CAUTION / REJECT / INCONCLUSIVE, emitted by
`scripts/run_scenarios_nautilus.py` into `results/scenarios_<run_id>/scenarios.json`)
as a **fail-closed launch-time gate** for the paper and `--testnet-exec` lanes,
architecturally identical to the existing latency-receipt gate M1
(`run_live_nautilus.py::_check_latency_receipt`). The scenarios artifact
becomes the receipt; a new `_check_robustness_receipt` refuses to start the
lane unless a non-expired, content-bound receipt with an acceptable verdict
exists for the strategy.

## Architecture Decisions

| # | Decision | Choice | Alternatives rejected | Rationale |
|---|---|---|---|---|
| 1 | Integration point | New `_check_robustness_receipt` in `scripts/run_live_nautilus.py`, called immediately after `_check_latency_receipt` (~line 2909) inside the existing `if not args.mainnet_exec` block, same lanes (paper + testnet-exec) | (a) Server-side in `generator_routes.py` — deferred this cycle (this doc's original scope was launcher-only; the parallel `2026-07-17-robustness-gate-6c-generator-wiring` change later implemented it as a SEPARATE belt-and-braces layer via extraction — see "Server-side wiring (resolved)" below, the launcher remains the sole fail-closed authority). (b) Inside `TradingNode` setup — too deep, gate is a CLI promotion concern | The live launcher is the real choke point of the ladder (Step 1 → paper); M1 already proved the pattern there. Mainnet is untouched — its own gate chain (`assert_mainnet_safe`) stays as-is, and testnet evidence can only be earned through this gated lane anyway |
| 2 | Receipt = existing artifact, stamped | `run_scenarios_nautilus.py` adds a CLI-layer `meta` block to the `scenarios.json` dict after `dataclasses.asdict(report)`: `{"strategy": ..., "strategy_yaml_sha256": sha256(<resolved YAML bytes>), "generated_at": <ISO-8601 UTC>}` — exact mirror of the `meta` block `latency_stress_sweep.py` writes | (a) Separate `receipt.json` sidecar — two files to keep consistent, no precedent. (b) Adding fields to the `ScenarioReport` dataclass — forces a `SCHEMA_VERSION` bump (precedent FIX 4) and couples pure report math to CLI concerns | `scenarios.json` already carries `promotion_gate`, `run.strategy`, `generated_at`. Only the YAML content-bind hash is missing. CLI-layer `meta` keeps `contracts.py`/`report.py` untouched. Whether this still warrants `scenarios/3` bump is flagged below (Open Questions) |
| 3 | Discovery | Gate globs `results/scenarios_{strategy}_*/scenarios.json`; authority is `meta.strategy` exact-match (never the dir-name prefix — same prefix-collision guard as latency gate) | Trusting dir names | `momentum_long` vs `momentum_long_v2` prefix collision, identical to the documented latency-gate bug class |
| 4 | Expiry | `meta.generated_at` is the ONLY age source -- mandatory, NO file-mtime fallback (unlike the latency gate); unparseable/missing `generated_at` is treated as EXPIRED/invalid (fail-closed); `ROBUSTNESS_RECEIPT_MAX_AGE_DAYS` env (default 30.0); future-timestamp skew rejection | File mtime fallback (rejected -- `meta` is mandatory here, so there is no legitimate case where `generated_at` is present-but-unusable and mtime would be trustworthy); reusing `LATENCY_RECEIPT_*` envs | Independent knobs per gate; mirrors `validate_mainnet_evidence` recency semantics. Pre-stamp receipts (no `meta`) are NOT grandfathered — they lack the content-bind; operator reruns Step 2c (cheap relative to promotion stakes). This is stricter than latency's back-compat — deliberate, flagged as owner decision |
| 5 | Content-bind | Receipt `meta.strategy_yaml_sha256` vs current sha256 of the resolved strategy YAML (`_find_strategy_file` + existing `_sha256_file`); mismatch ⇒ EXPIRED/invalid (fail-closed) | Trusting name-only binding | R-05 precedent: a receipt earned against an edited YAML is worthless |
| 6 | Escape hatch | `--allow-robustness-unvalidated` CLI flag, diagnostic only, loudly logged, bypasses the whole check; never affects mainnet chain | Env-var bypass | Exact mirror of `--allow-latency-unvalidated` |
| 7 | Failure type | `RobustnessReceiptError(SystemExit)` with `code=2`, mirroring `LatencyReceiptError` | Plain `sys.exit` | Distinct catchable type for tests, same CLI contract |

## Verdict Policy (OWNER decisions — proposed fail-closed defaults)

| Verdict | Proposed default | Needs owner confirmation? |
|---|---|---|
| ROBUST | PASS | No |
| REJECT | HARD BLOCK | No (obvious) |
| INCONCLUSIVE | BLOCK (fail-closed — no evidence is not a pass, matches E5 precedent in `report.py`) | Low — confirm |
| CAUTION | **BLOCK by default**, opt-in acceptance via `ROBUSTNESS_GATE_ACCEPT_CAUTION=1` (truthy env, loudly logged when a CAUTION receipt is accepted) | **YES — key owner call.** CAUTION means the edge bleeds 20–50% under stressed costs; arguable either way |

Implementation: acceptable set = `{"ROBUST"}` (+ `"CAUTION"` when env opt-in). Any
receipt whose `promotion_gate` is outside the set is skipped like an expired one; if
no acceptable receipt survives, the refusal message names the best verdict found
(e.g. "found REJECT receipt — rerun after fixing the strategy"), the rerun command,
and the escape hatch.

## Data Flow

    run_scenarios_nautilus.py ──writes──▶ results/scenarios_<run_id>/scenarios.json
                                          (report + NEW meta{strategy, yaml_sha256, generated_at})
    run_live_nautilus.py (paper|testnet-exec startup)
        └─ _check_latency_receipt  (existing M1)
        └─ _check_robustness_receipt (NEW 6C)  ── no acceptable receipt ──▶ RobustnessReceiptError (refuse start)

## File Changes

| File | Action | Description |
|---|---|---|
| `scripts/run_scenarios_nautilus.py` | Modify | Stamp `meta` block into `scenarios.json` dict before `json.dump` (CLI layer, report math untouched) |
| `scripts/run_live_nautilus.py` | Modify | `RobustnessReceiptError`, `_check_robustness_receipt`, env resolvers, `--allow-robustness-unvalidated` flag, one call site after M1 |
| `backend_nautilus/tests/test_robustness_receipt_gate.py` | Create | Mirrors `test_paper_latency_receipt_gate.py` |
| `docs/STRATEGY_PROMOTION_WORKFLOW.md`, `docs/PASO6_ROBUSTNESS_PLAN.md` | Modify | Step 2c: "NOT server-enforced" → launch-enforced; mark 6C gate done |

NOT touched (at the time this design was originally implemented): `backend/generator/`,
`backend/llm/`, `backend/api/generator_routes.py` (parallel agent),
`backend_nautilus/analysis/scenarios/*` (just stabilized; no schema change).
`backend/generator/storage.py` and `backend/api/generator_routes.py` WERE
subsequently touched by the `2026-07-17-robustness-gate-6c-generator-wiring`
change — see "Server-side wiring (resolved)" below.

## Server-side wiring (resolved)

Resolves the "server-side in `generator_routes.py`" question left open by
Decision #1 above. Implemented by
`openspec/changes/archive/2026-07-17-robustness-gate-6c-generator-wiring/design.md`:

- The receipt discovery/validation/verdict logic of `_check_robustness_receipt`
  was extracted (pure move, no behavior change) into a shared, stdlib-only
  module `backend_nautilus/live/robustness_gate.py::check_robustness_receipt`,
  raising a neutral `RobustnessReceiptRejected` exception instead of exiting.
  `scripts/run_live_nautilus.py::_check_robustness_receipt` became a thin
  wrapper that calls the shared function and maps the exception back to
  `RobustnessReceiptError` (`SystemExit`, exit code 2) — CLI contract,
  refusal text, and env-var handling are byte-identical to before (proved by
  the existing `test_robustness_receipt_gate.py`, unchanged and green).
- `backend/api/generator_routes.py::save_strategy_to_production` (POST
  `/strategies/{id}/save`) now calls the same shared function as
  belt-and-braces, inserted right after the pre-existing Change-3
  `SCREENING_PRODUCTION_GATE` and before the YAML is written to the
  production strategies directory.
- Policy is **strict-on-evidence, defer-on-absence**, NOT a route-side mirror
  of the launcher's full fail-closed-on-absence gate: Step 2c's sweep
  (`run_scenarios_nautilus.py`) resolves the YAML from
  `backend/signals/strategies` (its default `--strategies-dir`), which for a
  Generator strategy only exists AFTER this very save — a receipt CANNOT
  exist yet on a strategy's first save, so a strict absence gate here would
  deadlock the documented promote → save → sweep 2b/2c → paper ladder.
  - A FRESH, content-bound receipt with a known-bad verdict (REJECT/
    INCONCLUSIVE always; CAUTION unless `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`)
    → `422 PROMOTION_ROBUSTNESS_REJECTED` (hard block).
  - Absence / staleness / hash-mismatch (the normal pre-sweep state) → the
    save proceeds, response carries `"robustness": "unvalidated"`, warning
    logged.
  - Acceptable receipt → save proceeds, `"robustness": "validated"`.
  - No server-side escape hatch — the launcher remains the sole fail-closed
    authority for the paper/testnet-exec lanes.
- Content-bind against the DB's `yaml_content` uses a new
  `strategy_yaml_sha256s: frozenset[str]` kwarg (alternative to
  `strategy_yaml_path`) carrying BOTH the raw hash and the `os.linesep`-
  normalized hash, because `save_strategy_to_production` writes the YAML in
  TEXT MODE (CRLF on Windows) while a receipt is earned against the ON-DISK
  bytes. Receipt lookup uses the sanitized filename stem
  (`backend/generator/storage.py::production_yaml_stem`, extracted from the
  existing save-path sanitization), matching `meta.strategy` in the receipt.
- Tests: `backend_nautilus/tests/test_robustness_gate_module.py` (shared
  module matrix) and `backend/tests/generator/test_save_robustness_gate.py`
  (route mapping, mirrors `test_promote_validated_gate.py`).

This does NOT resolve the separate mainnet-revalidation question in Open
Questions below (still out of scope; the mainnet gate chain is untouched).

## Fidelity

Gate runs once at live-process start against the wall clock; it never feeds
indicators, signals, or backtest metrics — same determinism argument already
accepted for M1 (documented in `_check_latency_receipt`). The only backtest-path
touch is write-time metadata in the scenarios CLI (no math, no replay behavior).
No wall-clock leak into the canonical pipeline.

## Testing Strategy (mirror `test_paper_latency_receipt_gate.py`)

| Case | Expect |
|---|---|
| No results root / no receipt | `RobustnessReceiptError` |
| ROBUST receipt, fresh, hash match | passes silently |
| REJECT / INCONCLUSIVE receipt only | refuses |
| CAUTION receipt, env unset | refuses |
| CAUTION receipt + `ROBUSTNESS_GATE_ACCEPT_CAUTION=1` | passes with warning |
| Expired `generated_at` (injectable `now`) | refuses |
| Future-dated receipt beyond skew tolerance | refuses |
| `strategy_yaml_sha256` mismatch | refuses |
| Missing `meta` (pre-stamp artifact) | refuses (no grandfathering) |
| `meta.strategy` prefix collision (`x` vs `x_v2` dirs) | refuses |
| `--allow-robustness-unvalidated` | bypass + loud log |
| Malformed JSON receipt | skipped, refuses |
| Integration: stamped `scenarios.json` from CLI → gate accepts | round-trip (producer test, not just consumer) |

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or new process-integration boundary (the gate only reads JSON
files at startup; the scenarios CLI's existing subprocess seam is unchanged).

## Migration / Rollout

Existing `scenarios.json` artifacts lack `meta` ⇒ invalid receipts; operators
rerun Step 2c per strategy before the next paper/testnet launch. No data
migration. Rollback = escape hatch or revert the call site.

## Open Questions

- [ ] OWNER: CAUTION policy — block by default with env opt-in (proposed) or warn-and-pass?
- [ ] OWNER: no grandfathering of pre-stamp receipts (proposed strict) — acceptable?
- [ ] Bump `SCHEMA_VERSION` to `scenarios/3` for the CLI-layer `meta` block, or document it as additive envelope outside the dataclass contract? (Precedent FIX 4 bumped for a dataclass field; `meta` is not a dataclass field — proposal: document, no bump.)
- [ ] Future: should mainnet arming ALSO revalidate the robustness receipt (belt-and-braces), or is testnet-lane enforcement sufficient? (Out of scope here; mainnet chain untouched.)
