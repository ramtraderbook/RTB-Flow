# Design: Gate 6C — Extract Robustness-Receipt Gate + Generator Server-Side Wiring

## Technical Approach

Extract the pure receipt discovery/validation/verdict logic of Gate 6C from
`scripts/run_live_nautilus.py::_check_robustness_receipt` into a new stdlib-only
shared module `backend_nautilus/live/robustness_gate.py` (sibling of
`execution_gate.py`, the established home for promotion gates). The launcher keeps a
thin wrapper with the same name/signature and its CLI contract
(`RobustnessReceiptError(SystemExit, code=2)`, stderr print, `--allow-robustness-unvalidated`)
byte-identical. Then wire the shared gate into
`backend/api/generator_routes.py::save_strategy_to_production` as belt-and-braces.

**Ladder-ordering fact that shapes the route policy:** the Fase C sweep
(`run_scenarios_nautilus.py`) resolves the YAML from `backend/signals/strategies`
(default `--strategies-dir`) — which, for Generator strategies, only exists AFTER
production save. Additionally, `storage.save_strategy_to_production` writes the YAML
in text mode (CRLF on Windows), so a pre-save receipt's `strategy_yaml_sha256` would
mismatch the launcher's post-save hash anyway. Therefore a strict
fail-closed-on-absence route gate would deadlock the documented flow
(promote → save → sweep 2b/2c → paper). The route instead enforces
**strict-on-evidence, defer-on-absence**: it hard-blocks when current, content-bound
evidence says THIS YAML failed Fase C, and defers absence to the launcher — which
remains the fail-closed authority (identical to how the Step-2b latency receipt is
launcher-only today).

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|---|---|---|---|
| 1 | Shared module home | `backend_nautilus/live/robustness_gate.py`, **stdlib-only** (no nautilus_trader import) | `backend/` (legacy, in retiro); `scripts/` (not importable as package) | Mirrors `execution_gate.py` (same family, stdlib-only, already imported by the launcher); importable from the legacy backend venv; NOT in the Cribado `code_hash` set |
| 2 | What moves | `_ROBUSTNESS_*` constants, `_resolve_robustness_receipt_max_age_days`, `_resolve_robustness_accept_caution`, the full discovery/validation loop + refusal-message builder → public `check_robustness_receipt(...)`. Shared helpers `_parse_receipt_generated_at`, `_sha256_file`, `_ENV_TRUTHY_VALUES` also move; launcher re-imports them (latency gate unaffected) | Duplicating helpers | Pure move, one canonical implementation, zero drift |
| 3 | What stays in launcher | `RobustnessReceiptError(SystemExit)`, argparse flag, thin `_check_robustness_receipt` wrapper (same signature) that catches the neutral exception, prints `exc.message` to stderr, raises `RobustnessReceiptError(exc.message)` | Moving the SystemExit subclass | CLI glue is launcher-specific; existing tests load the script and must stay green untouched (pure-move proof) |
| 4 | Neutral exception | `RobustnessReceiptRejected(Exception)` raised by the shared function | Reusing SystemExit; returning status enums only | Transport-agnostic; each caller maps it (see contract below) |
| 5 | Content-bind for non-file callers | New optional kwarg `strategy_yaml_sha256s: frozenset[str]` (alternative to `strategy_yaml_path`); match = `stored_hash in set`. Launcher keeps passing the path (internally a singleton set — behavior identical) | Path-only API | The route's source of truth is DB `yaml_content`, not a file; the set absorbs the LF-vs-CRLF (text-mode write) ambiguity |
| 6 | Route wiring point | `save_strategy_to_production` ONLY, inserted after the Change-3 lineage gate, before the storage write | `record_fresh_promotion` (named in memory #2763's initial sketch) | Save is the last server transition before the launcher-loadable dir ("about to become live-eligible"). Gating promote inverts Step 2c's own prerequisite (VALIDATED lineage), double-blocks (save's existing gate fails too), and a promoted-but-unsaved row is not live-eligible |
| 7 | Route policy | Map exception two ways: `bound_fresh_verdicts` non-empty → 422 `PROMOTION_ROBUSTNESS_REJECTED`; absence/stale/hash-mismatch-only → save proceeds, response `"robustness": "unvalidated"` + warning log. No exception → `"robustness": "validated"` | Fail-closed on absence | Absence is the NORMAL pre-sweep state (deadlock otherwise, see approach); stale/mismatched receipts are evidence about a different YAML. Known-bad current evidence must never reach the production dir |
| 8 | Server-side escape hatch | NONE (no env/flag bypass in the route) | Mirroring `--allow-robustness-unvalidated` | The defer-on-absence policy already covers the legitimate ordering case; diagnostics belong to the launcher hatch. `ROBUSTNESS_GATE_ACCEPT_CAUTION` (verdict policy, not a bypass) is honored via the shared resolver |
| 9 | Receipt strategy name | New helper `production_yaml_stem(name)` in `backend/generator/storage.py` (extracts the existing `safe_name` sanitization), used by both save and the gate | Raw `strategy_name` | `meta.strategy` = filename stem; sanitized name is what the sweep sees |
| 10 | Gate-module ImportError in route | Save proceeds + warning log | 422 (as `NAUTILUS_ENGINE_UNAVAILABLE` does) | Same class as "no evidence"; the launcher still enforces. The promote route's import gate is mandatory because its whole purpose needs it; this one is belt-and-braces |

## Exception Contract

```python
class RobustnessReceiptRejected(Exception):
    message: str                 # exact current CLI refusal text (lane-parameterized)
    strategy: str
    lane: str
    best_verdict: str | None     # existing best_verdict_seen semantics (pre-filter capture)
    bound_fresh_verdicts: tuple[str, ...]  # NEW: verdicts of receipts that passed
                                 # meta-match + content-bind + expiry but failed verdict policy
    max_age_days: float
    rerun_cmd: str
```

- Launcher: `except RobustnessReceiptRejected as e: print(e.message, file=sys.stderr); raise RobustnessReceiptError(e.message)` — exit code 2, message, stderr, env handling all unchanged.
- Route: `if e.bound_fresh_verdicts: raise HTTPException(422, detail={"error": "PROMOTION_ROBUSTNESS_REJECTED", "message": ..., "strategy_id": ..., "best_verdict": e.best_verdict, "bound_verdicts": list(e.bound_fresh_verdicts), "action_required": "Run scripts/run_scenarios_nautilus.py ... until promotion_gate=ROBUST, then retry."})` — same structured shape as the existing `PROMOTION_*` errors. Else: warn + `"robustness": "unvalidated"` in the success payload.
- Route hash set: `{sha256(yaml_content.encode()), sha256(yaml_content.replace("\n", os.linesep).encode())}` (DB form + text-mode-written form -- translate `"\n"` only, do NOT pre-collapse `"\r\n"`, to replicate Python text-mode write exactly, including the `"\r\r\n"` disk bytes produced when the DB content already contains CRLF).

## Data Flow

    run_scenarios_nautilus.py ──▶ results/scenarios_<run>/scenarios.json (receipt)
    backend_nautilus/live/robustness_gate.py::check_robustness_receipt  (canonical logic)
        ├─ scripts/run_live_nautilus.py::_check_robustness_receipt (wrapper)
        │      └─ RobustnessReceiptRejected → RobustnessReceiptError (SystemExit 2)  [unchanged behavior]
        └─ generator_routes.py::save_strategy_to_production
               └─ RobustnessReceiptRejected → 422 PROMOTION_ROBUSTNESS_REJECTED (bound fresh bad verdict)
                                            → warn + robustness:"unvalidated" (absence/stale)

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/live/robustness_gate.py` | Create | Shared gate: constants, resolvers, helpers, `check_robustness_receipt`, `RobustnessReceiptRejected`. Stdlib-only |
| `scripts/run_live_nautilus.py` | Modify | Delete moved bodies; re-import helpers; thin wrapper keeps name/signature/CLI contract. `RobustnessReceiptError` + flag stay |
| `backend/api/generator_routes.py` | Modify | Wire gate into `save_strategy_to_production` (after Change-3 gate); exception mapping per contract |
| `backend/generator/storage.py` | Modify | Extract `production_yaml_stem()` helper (reused by save + gate) |
| `backend_nautilus/tests/test_robustness_gate_module.py` | Create | Module-level tests (see below) |
| `backend/tests/generator/test_save_robustness_gate.py` | Create | Route-level tests (see below) |
| `docs/STRATEGY_PROMOTION_WORKFLOW.md`, `docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md` | Modify | Step 2c "NOT wired into generator_routes" → new semantics; resolve design open question #4 (server wiring) |

## Testing Strategy

| File / suite | Cases |
|---|---|
| `backend_nautilus/tests/test_robustness_receipt_gate.py` (existing, default pytest) | **UNCHANGED — must stay green.** Loads the launcher script; proves the extraction is a pure move (all 13 launcher cases incl. bypass, prefix collision, expiry, hash mismatch) |
| `backend_nautilus/tests/test_robustness_gate_module.py` (new) | Mirror the full existing matrix against the shared function directly; plus: `strategy_yaml_sha256s` set matching (LF and CRLF variants), `bound_fresh_verdicts` populated only for content-bound+fresh bad verdicts (not for stale/mismatched), exception field contract, module imports without `nautilus_trader` |
| `backend/tests/generator/test_save_robustness_gate.py` (new, mirrors `test_promote_validated_gate.py` harness) | 422 `PROMOTION_ROBUSTNESS_REJECTED` on fresh bound REJECT/INCONCLUSIVE; CAUTION blocked by default / passes with `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`; no receipt → save succeeds with `robustness:"unvalidated"`; ROBUST receipt → `robustness:"validated"`; CRLF-written receipt hash matches DB content; gate ImportError → save proceeds with warning; existing Change-3 gate still fires first |
| Suites to run | `pytest` (backend + backend_nautilus default scope) AND `pytest tests` (LLM-Generator zone touched: `generator_routes.py`, `generator/storage.py`) |

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or new process-integration boundary. The gate reads JSON files; the
route change is in-process; the scenarios CLI's subprocess seam is untouched.

## Fidelity / Cache-Safety

No file in `_compute_hash_for_backend_nautilus`'s input set is touched:
no `backend_nautilus/indicators/{general,orderflow,technical}/**`, none of the
listed backtest/registry/data files, no `config.py` cache field, no
`CACHE_SCHEMA_VERSION`. `backend_nautilus/live/`, `scripts/`, `backend/api/`,
`backend/generator/` and both test trees are outside the hash — **safe while the
Cribado cache build runs.** The gate never feeds indicators/signals/backtest
metrics; its wall-clock use stays promotion-gate-only (accepted M1/6C argument).

## Migration / Rollout

No data migration. Existing receipts and launcher behavior unchanged. Route change
is additive (new 422 only on known-bad evidence; new response field otherwise).

## Rollback

- Route wiring: delete the inserted gate block in `save_strategy_to_production` (self-contained).
- Extraction: `git revert` restores the inlined launcher functions; no artifact or env changes to undo.

## Open Questions

None blocking. Deviation from memory #2763 (which sketched `record_fresh_promotion`
as the wiring point) is deliberate and documented in Decision #6.
