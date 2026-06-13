# Tasks: nautilus-paper-native-same-path (Paper Native Execution — Same Path as Backtest)

**Inputs (per sdd-tasks protocol)**: proposal `sdd/nautilus-paper-native-same-path/proposal`, spec `sdd/nautilus-paper-native-same-path/spec`, design `sdd/nautilus-paper-native-same-path/design` (engram primary via mem_search+mem_get_observation; hybrid openspec sidecar + tmp files).

**Upstream sub-agents**: sdd-propose, sdd-spec, sdd-design (topics as above). References their success criteria 1:1.

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 60-90 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | single PR |
| Delivery strategy | exception-ok |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | LiveConfig + CLI/routes pass-through (execution_mode=nautilus_trade_fill default for paper) + doc cleanup + roadmap mark + replay gate verification (verify-only, no new tests) | PR 1 (single, base main) | <100 lines; autonomous slice with clear start/finish/verify; tests/docs included; fits 400 budget |

## Phase 1: Foundation — LiveConfig as canonical carrier (spec: "LiveConfig + CLI + Routes Declare and Enforce Native Default"; "LiveConfig default + docstring" scenario)

- [x] 1.1 Add `execution_mode: str = "nautilus_trade_fill"` and `live_mode: bool = True` to `LiveConfig` dataclass in `backend_nautilus/live/config.py`. Rewrite module docstring (top) + class docstring: state paper default is native (`nautilus_trade_fill` via Sandbox/SimulatedExchange); `TradeSimulator` is legacy compat bridge for backtest regression only. (Directly satisfies LiveConfig scenario + language purge ADDED req)

  **Files touched**: `backend_nautilus/live/config.py`

  **Acceptance (tied to spec)**: `LiveConfig()` instance has `execution_mode == 'nautilus_trade_fill' and live_mode is True`; docstring contains "native canonical for paper" phrasing and "TradeSimulator legacy/compat only" (matches spec scenario verbatim).

  **Dependencies**: none (foundation)

  **Test/verification steps**: `python -c "
from backend_nautilus.live.config import LiveConfig
c = LiveConfig()
assert c.execution_mode == 'nautilus_trade_fill'
assert c.live_mode is True
print('LiveConfig defaults OK')
" ` (pure Python, no Nautilus venv required). Grep for stale "via TradeSimulator" in paper context inside the file.

  **Effort estimate**: S (5-8 lines + doc rewrite)

## Phase 2: Core Implementation — CLI threading + builder pass-through (spec: "Paper Fills Come From Native Execution Path..."; "Paper launch logs native mode and _sim=None" + "Snapshot uses native ledger only" scenarios; "LiveConfig + CLI + Routes..." req)

- [x] 2.1 Extend `_build_actors_and_strategy` def and docstring (`scripts/run_live_nautilus.py:1355`) to accept `execution_mode: str = "nautilus_trade_fill", live_mode: bool = True`. Replace the two hardcoded values inside `YAMLSignalStrategyConfig(..., live_mode=..., execution_mode=...)` with the parameters. (Enables explicit threading; satisfies "mode MUST log", "_sim MUST be None", native ledger in snapshot paths)

  **Files touched**: `scripts/run_live_nautilus.py`

  **Acceptance (tied to spec)**: `_build_actors_and_strategy(..., execution_mode="nautilus_trade_fill")` produces `strat_config.execution_mode == "nautilus_trade_fill"` and strategy with `_sim is None`; default preserves native for paper path.

  **Dependencies**: 1.1 (LiveConfig fields exist for construction in 2.2)

  **Test/verification steps**: After edit, under `.venv-nautilus`: run a paper invocation (short); use `python -c 'import ...; ...'` or temp debug print / pdb to assert the config values and `getattr(strategy, "_sim", "MISSING") is None`. Existing `test_paper_smoke.py` assertions on native path must still hold.

  **Effort estimate**: S

- [x] 2.2 In `main()` (`scripts/run_live_nautilus.py`), always construct `LiveConfig` for the paper path (move `live_config = LiveConfig(execution_mode=args.execution_mode, live_mode=True, ...)` outside the `if testnet_exec` — testnet branch continues to add its exec_* fields or pass-through). Thread `execution_mode=args.execution_mode, live_mode=True` into the `_build_actors_and_strategy` call site (~996). Update the builder log line ("Instantiating YAMLSignalStrategy (live_mode=..., execution_mode=...)") and any paper-path comments that still reference TradeSimulator as current. Parser already exposes `--execution-mode` (default native); ensure help text stays accurate. Update module docstring top if "via TradeSimulator" language for paper remains. (Satisfies "logs show execution_mode=nautilus_trade_fill", "LiveConfig construction for paper", visible in CLI, declare/enforce)

  **Files touched**: `scripts/run_live_nautilus.py`

  **Acceptance (tied to spec)**: Paper startup INFO logs contain `execution_mode=nautilus_trade_fill` + "YAMLSignalStrategy started"; `LiveConfig` instance exists for paper with correct fields; snapshot/heartbeat paths (already guarded on `_sim is None`) read `_native_current_equity` / `native_trades_for_metrics()`.

  **Dependencies**: 2.1

  **Test/verification steps**: `.venv-nautilus python scripts/run_live_nautilus.py --strategy <known-good> --capital 1000 --leverage 5` (allow startup, SIGINT); `cat logs/live_paper_session.log | grep -E "(execution_mode|started|YAMLSignalStrategy)"`; confirm native mode and no TradeSimulator-for-paper in recent logs. Cross-check `getattr` on strategy.

  **Effort estimate**: S/M

## Phase 3: Integration — Routes explicit pass-through (spec: "API paper start forces native (no testnet leak)" scenario + "LiveConfig + CLI + Routes Declare..." req)

- [x] 3.1 In `start_paper_session` (`backend_nautilus/api/live_routes.py:275` cmd list), after leverage append `["--execution-mode", "nautilus_trade_fill"]`. Update module docstring (top) to document that paper `/start` always emits the native flag (safety boundary comments already present). (Makes flag visible in `ps`, session.log, operator view; routes is single source for UI paper launches)

  **Files touched**: `backend_nautilus/api/live_routes.py`

  **Acceptance (tied to spec)**: Built `cmd` for paper contains `--execution-mode nautilus_trade_fill`; zero `--testnet*` tokens (existing invariant holds).

  **Dependencies**: none (routes independent of runner internals; can ship after or with 2.x)

  **Test/verification steps**: With backend running, `curl -X POST .../api/nautilus/live/start -d '{"strategy":"..."}'`; immediately `cat logs/live_paper_session.log | head -5` (argv) or `ps -ef | grep run_live_nautilus` shows the flag in command line. No testnet leak.

  **Effort estimate**: S

## Phase 4: Cleanup / Documentation (spec: "Roadmap Phase 4 Complete; TradeSimulator Language Purged for Paper" + "No stale paper-TradeSimulator language" scenario; design "doc cleanup")

- [x] 4.1 Update `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`: 
  - Change status matrix row "Paper/live same-path gate (Phase 4) | **PENDING** ..." → **DONE** (this change).
  - Add annotation under Phase 4 or matrix: "Closed by nautilus-paper-native-same-path (LiveConfig + `--execution-mode nautilus_trade_fill` default + routes pass-through; `test_paper_parity` + LiveTradeRecorder is the structural gate)".
  - In "What works today" / "What blocks" / live bullets, remove or legacy-annotate "Paper uses `TradeSimulator`" (mark "legacy compat bridge — not used for paper; native is canonical").
  - Any other "paper via TradeSimulator" phrasing updated. (Satisfies ADDED req + purge scenario)

  **Files touched**: `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`

  **Acceptance (tied to spec)**: Post-edit, `grep -i "tradesimulator\|via TradeSimulator" docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` near paper yields 0 matches or only legacy-annotated; Phase 4 row is DONE; last-updated reflects this change.

  **Dependencies**: Can run in parallel with impl phases (pure doc); best after 2/3 so "this change" description is accurate.

  **Test/verification steps**: Manual grep + visual review of matrix / Phase 4 section. Cross-ref with proposal success "all 'paper via TradeSimulator' language is gone ... or explicitly marked legacy".

  **Effort estimate**: S

- [x] 4.2 Doc-only pass in `backend_nautilus/signals/yaml_signal_strategy.py`: update `YAMLSignalStrategyConfig` docstring / comments (around lines 33-36, 104-108, 117, 245-247) to clarify "default 'compat_fixed_slippage' is the backtest regression bridge; live/paper paths (CLI, routes, this SDD) explicitly pass `execution_mode=nautilus_trade_fill` so paper uses native Sandbox path". No behavior change. (Ties to language purge across "4 files")

  **Files touched**: `backend_nautilus/signals/yaml_signal_strategy.py`

  **Acceptance (tied to spec)**: "current behavior" / default language now accurate for paper vs backtest split; no claim that paper defaults to TradeSimulator.

  **Dependencies**: none

  **Test/verification steps**: Grep the phrases; spot-check that comments match the "native is canonical for paper" contract from spec/design.

  **Effort estimate**: S (comments only)

## Phase 5: Verification — Replay gate + existing tests (spec: "Replay-Parity Gate Is Acceptance for Native Paper Path"; "1-day seeded paper + replay gate passes"; "pytest ... passes"; all acceptance criteria)

- [x] 5.1 Run existing Nautilus tests under venv (verify-only, per design "no new tests unless gap"): 
  `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_paper_smoke.py -q --tb=line`
  (also `test_paper_parity.py` / `test_paper_*` if present). Must pass with no new failures from the threading. (Ties directly to spec acceptance "pytest ... passes" + "gate passes")

  **Files touched**: (read-only verification) `backend_nautilus/tests/test_paper_smoke.py` (and siblings)

  **Acceptance (tied to spec)**: All tests exit 0; output shows the native expectations (e.g. _sim=None paths, native ledger) still hold.

  **Dependencies**: 2.1, 2.2, 3.1 (wiring must be active)

  **Test/verification steps**: As listed; capture output for PR.

  **Effort estimate**: S (run time + review)

- [x] 5.2 Execute the replay-parity gate (the structural acceptance per proposal/spec/design): 
  1. Launch paper via CLI or `/start` with a seeded strategy (e.g. one used in prior parity), small capital, let it process some signals (or use pre-existing live_capture if recent + matching window).
  2. Stop gracefully (`/stop` or SIGINT).
  3. Identify the live_capture parquet for the session.
  4. Replay via `C:/.../.venv-nautilus/... python scripts/run_backtest_nautilus.py --strategy <same> --from <date> --to <date> --capital <X> --leverage <Y>` (same params as paper run).
  5. Assert gate output: trade_count match, direction sequence identical, exit_reason sequence identical, signal bars within ±1 tolerance.
  (Reinforces "replay-parity gate is the acceptance for native paper path"; satisfies "1-day seeded paper + stop → live_capture; replay ... → structural match")

  **Files touched**: (verification) live_capture artifacts, `scripts/run_backtest_nautilus.py` (no edit), `backend_nautilus/live/live_recorder.py` (read-only)

  **Acceptance (tied to spec)**: Gate passes cleanly for the seeded run (exact seqs + bar tolerance); logs from step 1 showed `execution_mode=nautilus_trade_fill`.

  **Dependencies**: 5.1 + all prior (must have explicit native in the paper run that produced the capture)

  **Test/verification steps**: Document the exact command lines + gate result in PR description or run log. If no fresh live_capture, note "re-ran existing test_paper_parity assumptions + smoke".

  **Effort estimate**: M (includes wall time for a paper slice + replay)

**Tasks ready.**

**Total**: 7 checklist items (1.1 + 2.1-2.2 + 3.1 + 4.1-4.2 + 5.1-5.2). 1 suggested work unit.  Phases 1-2 sequential (config before threading); Phase 3 can overlap with 2; Phase 4 docs can be parallel to impl (low risk); Phase 5 strictly after code (depends on wiring). All tasks S or S/M, fit single autonomous PR under 400-line budget. Strictly scoped to design (LiveConfig + CLI/routes pass-through for `execution_mode=nautilus_trade_fill` default for paper, doc cleanup, replay gate reinforcement). No new code/tests outside the 5 listed files/areas. Strict TDD note (from openspec/config.yaml): nautilus verification uses the venv pytest; this phase re-executes existing gates (design explicitly says "verify only", "no new tests unless gap").

**Persisted**: `openspec/changes/nautilus-paper-native-same-path/tasks.md` (hybrid visibility) + engram `sdd/nautilus-paper-native-same-path/tasks` (via binary below; authoritative per contract).
