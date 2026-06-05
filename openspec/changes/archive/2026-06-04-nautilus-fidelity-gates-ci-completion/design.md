# Design: Nautilus Fidelity Gates & CI Completion

## Technical Approach

Complete Phase 2 by making the existing Nautilus tests executable as explicit gates, not scattered assurances. The implementation stays in `backend_nautilus/` and `scripts/`, preserves `compat_fixed_slippage` as default, and only adds metadata/gate checks around `nautilus_trade_fill`; no cache, paper/live, or L2 work is included.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Unified wall-clock gate | Keep `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` as the authoritative static AST gate and add one runtime monkeypatch test in the same file. | Keep per-indicator wall-clock tests as the main gate. | Current file already scans `backend_nautilus/signals`, `indicators`, and `backtest` with an allowlist. Consolidating here avoids duplicate ownership while existing per-indicator tests remain regression coverage. |
| Runtime wall-clock scope | Patch `time.time`, `time.monotonic`, and module-level `datetime.now` where reachable, then run a bounded Nautilus replay through signal, indicator, and execution paths. | Shell out to the CLI. | In-process pytest can monkeypatch reliably and inspect failures directly; CLI shelling would miss imported aliases and be slower. |
| Signal parity gate | Extend/rename `test_actor_planner_parity.py` into the `signal_parity` gate and compare normalized signal records plus trade history for dependency plan vs full plan. | Compare metrics only. | Metrics can match while signal timestamps/convergence differ; signal parity must prove no actor dependency was dropped. |
| CI/pre-commit grouping | Add one gate script command and wire it to pre-push + GitHub Actions. | Large multi-job CI matrix. | Repo has only `.github/workflows/version.yml`; keep a small workflow that follows existing style and avoids CI architecture expansion. |
| Execution three-state metadata | Add explicit helper metadata for `untested`, `failed`, `passed`; tests assert warning+allow, hard-reject, and promotion labels without changing fill economics. | Change native fill behavior. | The spec asks for testable guardrails, not new economics. Existing native metrics are annotations around the same event ledger. |

## Data Flow

```text
pytest gate command
  ├─ wall_clock: AST allowlist + monkeypatched bounded replay
  ├─ signal_parity: full_actor_plan replay ⇄ dependency plan replay
  └─ execution metadata: gate-state helper tests for native mode labels/rejects

pre-push / GitHub Actions ──→ same command ──→ merge blocked on failure
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` | Modify | Expand banned-call scanning where needed and add runtime monkeypatch gate over a bounded replay. Keep every allowlist entry documented with reason. |
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modify | Mark/name as `signal_parity`; compare normalized `type`, `timestamp`, `convergence_score`, `market_mode`, and strategy name from signal objects, plus `trade_history` equality. Use `05152026_diagnostic_vwap_tap_fidelity` on `2026-03-10`, `head(50_000)`, and add a synthetic missing-dependency test that fails before `run_replay_loop`. |
| `scripts/run_fidelity_gates.py` | Create | Runs the canonical command with the Nautilus venv: `python -m pytest backend_nautilus/tests -k "wall_clock or determinism or signal_parity"`. Prints failed gate group. |
| `.pre-commit-config.yaml` | Create | Local `pre-push` hook invoking `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py`. |
| `.github/workflows/fidelity-gates.yml` | Create | Simple PR/push workflow installing requirements/using Python, then running `python scripts/run_fidelity_gates.py`; no matrix. |
| `scripts/run_backtest_nautilus.py` | Modify | Add gate-state metadata helper for native execution: warning+allow when unknown, hard-reject when failed, no experimental warning when passed. Preserve existing metrics and event-ledger economics. |
| `backend_nautilus/tests/test_run_backtest_nautilus.py` | Modify | Add unit tests for the three execution metadata states and report/metrics fields. |

## Interfaces / Contracts

`run_fidelity_gates.py` exposes one stable contract for hooks and CI:

```text
python scripts/run_fidelity_gates.py [--pytest-args "..."]
```

Native metadata contract in `metrics.json`:

```json
{"reconciliation": {"gate_status": "untested|failed|passed", "failed_gates": [], "untested_gates": []}}
```

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Actor planner unsupported/missing dependencies; native gate-state metadata. | Existing synthetic planner tests + new helper tests in `test_run_backtest_nautilus.py`. |
| Integration | Wall-clock runtime path and dependency-vs-full signal parity. | Bounded `2026-03-10` replay, `50_000` ticks, skip if parquet missing. |
| CI/Hook | One authoritative command. | `python scripts/run_fidelity_gates.py`; hook and workflow call the same script. |

## Migration / Rollout

No data migration required. Roll out in three PR slices under 400 reviewed lines: (1) wall-clock gate, (2) signal parity gate, (3) gate script + hook/CI + execution metadata tests.

## Open Questions

- [ ] GitHub Actions runner availability for Nautilus dependencies may need a project secret/cache later; keep workflow minimal until verified.
