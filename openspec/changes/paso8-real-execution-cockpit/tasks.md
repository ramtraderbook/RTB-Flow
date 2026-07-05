# Tasks: Paso 8 — Real Execution (Mainnet) Cockpit, Complete-but-Gated

> Specs: `mainnet-execution-safety` (new) · `execution` (modified) ·
> `testnet-execution-safety` (modified) · `paper-session-control` (modified) ·
> `ui-operator-contract` (modified)
> Design ADR-1..5 · Strict TDD (RED before GREEN in each WU)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~950 (gate+evidence ~180, gate tests ~220, runner wiring ~160, reconciliation ~90, FastAPI ~140, frontend ~220, docs ~40) |
| 400-line budget risk | High — split into chained PRs |
| Chained PRs recommended | Yes |
| Suggested split | WU1+WU2+WU3 (backend safety/runner) → WU4 (FastAPI) → WU5 (frontend) → WU6 (docs) |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main |

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| WU1 | Mainnet safety primitives (gate + evidence + env separation) | PR 1 | Pure functions, no network, foundation for WU2/WU3 |
| WU2 | Runner mainnet lane (`--real`/`--mainnet-exec`) | PR 1 or 2 | Depends on WU1 |
| WU3 | Real position reconciliation | PR 1 or 2 | Depends on WU2 |
| WU4 | FastAPI operator endpoints | PR 3 | Depends on WU1 (gate-status shape) |
| WU5 | Frontend cockpit | PR 4 | Depends on WU4 (hooks consume new endpoints) |
| WU6 | Docs + fidelity confirmation | PR 4 or 5 | Depends on WU1-WU5 landing |

---

## WU1: Mainnet Safety Primitives (execution_gate + config)

> Spec: `mainnet-execution-safety` — Real-Capital Block, MAINNET_*/TESTNET_* Separation,
> Mainnet ExecutionGate Tighter Caps, RiskEngine Backstop
> Spec: `testnet-execution-safety` — Mainnet path never reads TESTNET_* vars (mirror)

### Phase 1.1 — RED: gate + evidence unit tests

- [x] 1.1.1 Create `backend_nautilus/tests/test_mainnet_execution_gate.py` with all CI-runnable unit tests (no network):
  - `test_assert_mainnet_safe_exits_on_non_mainnet_env` — env=TESTNET or None → `sys.exit(2)`, no `TradingNode` reference touched
  - `test_assert_mainnet_safe_exits_when_enabled_flag_false` — env=LIVE, `MAINNET_EXEC_ENABLED` unset/false → exit 2
  - `test_assert_mainnet_safe_exits_on_missing_evidence` — env=LIVE, enabled=true, evidence file absent → exit 2
  - `test_assert_mainnet_safe_exits_on_invalid_evidence` — evidence exists but fails schema/threshold → exit 2
  - `test_assert_mainnet_safe_passes_all_three_gates` — env=LIVE, enabled=true, valid evidence → returns normally (no exit)
  - `test_assert_mainnet_safe_never_logs_key_values` — capture logs/stdout across all above scenarios, assert no substring matches injected fake key values
  - `test_validate_mainnet_evidence_missing_file` — path does not exist → False
  - `test_validate_mainnet_evidence_malformed_json` — unparseable JSON → False
  - `test_validate_mainnet_evidence_insufficient_sessions` — valid JSON, `sessions[]` count < `min_sessions` → False
  - `test_validate_mainnet_evidence_valid_sufficient_sessions` — valid JSON, count >= `min_sessions` → True
  - `test_mainnet_gate_defaults_block_all_submission` — `ExecutionGate(enabled=False, dry_run=True)` mainnet-capped instance → `allow_entry`/`allow_exit` behavior matches testnet gate contract
  - `test_mainnet_caps_tighter_than_testnet_defaults` — compare `MAINNET_MAX_POSITION_USDT`/`MAINNET_MAX_DAILY_LOSS_USDT`/`MAINNET_MAX_LEVERAGE` resolved defaults against testnet defaults (500/50/5) — each mainnet default <= testnet default
  - `test_mainnet_kill_switch_latches_on_daily_loss` — cumulative loss >= `max_daily_loss_usdt` → `enabled=False`, `allow_exit` still True
  - `test_mainnet_env_defaults_guarantee_zero_orders` — fresh env (no `MAINNET_*` set) → `enabled=false`, `dry_run=true` resolved
  - `test_testnet_var_cannot_arm_mainnet` — monkeypatch `TESTNET_EXEC_ENABLED=true`, no `MAINNET_*` set → mainnet config resolves `enabled=False` (testnet value never consulted)
  - `test_mainnet_var_cannot_arm_testnet` — monkeypatch `MAINNET_EXEC_ENABLED=true`, no `TESTNET_*` set → testnet config resolves `enabled=False`
- [x] 1.1.2 Confirm tests are COLLECTED but FAIL: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_mainnet_execution_gate.py -v --tb=no` — expect `ImportError`/`AttributeError` for `assert_mainnet_safe`/`validate_mainnet_evidence`.

### Phase 1.2 — GREEN: implement gate + evidence validator + env separation

- [x] 1.2.1 In `backend_nautilus/live/execution_gate.py` add module-level pure function `validate_mainnet_evidence(evidence_path: str | Path, min_sessions: int) -> bool` — reads JSON at `evidence_path`, expects `{"sessions": [{"net_pnl_usdt": float, "ended_at": str, "mode": "testnet"}, ...]}`; returns `False` on missing file, malformed JSON, missing `sessions` key, or `len([s for s in sessions if s.get("net_pnl_usdt", 0) > 0]) < min_sessions`; returns `True` otherwise. Never raises — all error paths return `False`.
- [x] 1.2.2 In `backend_nautilus/live/execution_gate.py` add module-level pure function `assert_mainnet_safe(environment: object, evidence_path: str | Path, min_sessions: int) -> None` — inverse of `assert_testnet_safe` (~line 184): gate 1 env resolves LIVE/mainnet (else log + `sys.exit(2)`), gate 2 `MAINNET_EXEC_ENABLED == "true"` (else log + exit 2), gate 3 `validate_mainnet_evidence(...)` is True (else log + exit 2). Error messages identify which gate failed, never include key values.
- [x] 1.2.3 Add `backend_nautilus/live/__init__.py` export for `assert_mainnet_safe`/`validate_mainnet_evidence` alongside existing `ExecutionGate`/`assert_testnet_safe` exports.
- [x] 1.2.4 In `backend_nautilus/live/config.py` (~line 87-100, sibling of `testnet_exec`/`exec_enabled` fields) add: `mainnet_exec: bool = False`, `mainnet_exec_enabled: bool = False` (env `MAINNET_EXEC_ENABLED`), `mainnet_exec_dry_run: bool = True` (env `MAINNET_EXEC_DRY_RUN`), `mainnet_max_position_usdt: float = 100.0` (env `MAINNET_MAX_POSITION_USDT`, tighter than testnet's 500.0), `mainnet_max_daily_loss_usdt: float = 25.0` (env `MAINNET_MAX_DAILY_LOSS_USDT`, tighter than testnet's 50.0), `mainnet_max_leverage: int = 3` (env `MAINNET_MAX_LEVERAGE`, tighter than testnet's 20), `mainnet_use_reduce_only: bool = True`, `mainnet_evidence_path: str = "logs/mainnet_evidence.json"` (env `MAINNET_EVIDENCE_PATH`), `mainnet_min_testnet_sessions: int = 20` (env `MAINNET_MIN_TESTNET_SESSIONS`). Each field reads ONLY its own `MAINNET_*` env var with its own hardcoded default — no fallback to any `TESTNET_*` field or env var.
- [x] 1.2.5 Run gate+evidence+separation tests GREEN: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_mainnet_execution_gate.py -v` — all tests must pass, zero network calls.

---

## WU2: Runner Mainnet Lane (`--real`/`--mainnet-exec`)

> Spec: `execution` — `--real`/`--mainnet-exec` Runner Flag Contract, Nautilus Order
> Submission (mainnet reuses identical code path)
> Spec: `mainnet-execution-safety` — RiskEngine Backstop, Mainnet Arming Is CLI-Only
> Design: ADR "Exec-client factory", ADR "HTTP arming"

### Phase 2.1 — RED: flag parsing + additive-no-op tests

- [x] 2.1.1 Append to `backend_nautilus/tests/test_mainnet_execution_gate.py` (or new `backend_nautilus/tests/test_run_live_mainnet_flag.py`):
  - `test_real_and_testnet_exec_together_rejected` — invoke `run_live_nautilus.py` arg parser with `--real --testnet-exec` → `SystemExit` (parser error or early hard-exit) before any client-build helper is called
  - `test_real_flag_alias_mainnet_exec_equivalent` — `--real` and `--mainnet-exec` parse to the same internal flag state
  - `test_real_absent_paths_unchanged` — parsing without `--real`/`--mainnet-exec` leaves existing paper/testnet arg resolution byte-identical (snapshot comparison of resolved `args` namespace pre/post this change for a fixed paper/testnet argv)
- [x] 2.1.2 Confirm RED: run the new test file, expect failure (flag not yet defined).

### Phase 2.2 — GREEN: argparse + mainnet branch wiring

- [x] 2.2.1 In `scripts/run_live_nautilus.py` argparse section, add `--real` (`action="store_true"`) with `--mainnet-exec` as an alias (`dest="mainnet_exec"`, both flags map to the same dest), plus `--confirm-mainnet` (`type=str`, default `None`) per design's gate 4. Add `parser.error(...)` (or equivalent) when both `args.mainnet_exec` and `args.testnet_exec` are truthy — fail fast before any client build.
- [x] 2.2.2 Add a new `elif args.mainnet_exec:` branch (sibling of the existing `--testnet-exec` branch) that: reads `MAINNET_API_KEY = os.getenv("BINANCE_API_KEY")` / `MAINNET_API_SECRET = os.getenv("BINANCE_API_SECRET")` explicitly (only in this branch, never falling back to `BINANCE_FUTURES_TESTNET_*`); resolves `environment = BinanceEnvironment.LIVE`; hard-exits if either key env var is `None`.
- [x] 2.2.3 Add the env-var-separation startup assertion (design ADR (b)): in the mainnet branch, before building any client, assert that no `BINANCE_FUTURES_TESTNET_*` env value equals the resolved mainnet key/secret — raise/exit if a collision is detected (mis-provisioning guard).
- [x] 2.2.4 Call `assert_mainnet_safe(environment, live_config.mainnet_evidence_path, live_config.mainnet_min_testnet_sessions)` immediately before `TradingNode(...)` build in the mainnet branch (mirrors `assert_testnet_safe` call site, ~line 1589 in the testnet branch), and additionally check `args.confirm_mainnet == os.getenv("MAINNET_CONFIRM_TOKEN")` (gate 4) — mismatch or missing token → `sys.exit(2)` before any client is built, no key values logged.
- [x] 2.2.5 In the mainnet branch, build `BinanceExecClientConfig(account_type=BinanceAccountType.USDT_FUTURES, environment=BinanceEnvironment.LIVE, api_key=MAINNET_API_KEY, api_secret=MAINNET_API_SECRET, futures_leverages={"BTCUSDT": args.leverage}, use_reduce_only=live_config.mainnet_use_reduce_only)` and set the exec client factory to the stock `BinanceLiveExecClientFactory` (same factory class as testnet, only `environment` differs).
- [x] 2.2.6 Add `LiveRiskEngineConfig(bypass=False, max_order_submit_rate="5/00:00:01", max_notional_per_order={"BTCUSDT-PERP.BINANCE": int(live_config.mainnet_max_position_usdt)})` to `TradingNodeConfig.risk_engine` ONLY in the mainnet branch — configured independently from the testnet `LiveRiskEngineConfig` instance (no shared object/values).
- [x] 2.2.7 Build `ExecutionGate(enabled=live_config.mainnet_exec_enabled, dry_run=live_config.mainnet_exec_dry_run, max_position_usdt=live_config.mainnet_max_position_usdt, max_daily_loss_usdt=live_config.mainnet_max_daily_loss_usdt, max_leverage=live_config.mainnet_max_leverage)` and inject it into `YAMLSignalStrategyConfig.execution_gate` in the mainnet branch — confirm this is the SAME `execution_gate` field already consumed by `_submit_native_entry`/`_submit_native_exit` (no seam changes needed; those methods stay untouched per Hard Constraint 1).
- [x] 2.2.8 Run flag-parsing tests GREEN: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_run_live_mainnet_flag.py -v` (or wherever 2.1.1 tests live) — all pass.

---

## WU3: Real Position Reconciliation

> Spec: `execution` — Real Position Reconciliation On Restart (Live Mainnet Path)
> Spec: `mainnet-execution-safety` — Real Position Reconciliation On Restart

### Phase 3.1 — RED: reconciliation matrix tests

> **Superseded by JD round-1 fix F1**: the original plan below called for a Case-2
> "persisted matches portfolio → resume" branch. Implementation revealed the pre-run
> portfolio read (`_read_real_portfolio_position`, called before `node.run()`) is
> provably untrustworthy — Nautilus only populates `node.portfolio` from the real
> venue AFTER `node.run()` connects — so trusting it to decide "resume" would risk
> real capital on a stale/incorrect read. The shipped policy is **fail-closed**: ANY
> persisted open position (match, mismatch, or unknown) refuses to arm; only a
> genuinely clean fresh start proceeds. Real mid-trade RESUME is deferred to a
> documented Step-5 follow-up (post-`node.run()` venue reconciliation). The actual
> test names below (`backend_nautilus/tests/test_reconcile_real_state.py`) reflect
> this fail-closed contract, not the original resume-on-match plan.

- [x] 3.1.1 Create `backend_nautilus/tests/test_reconcile_real_state.py` covering the fail-closed decision table (mirrors `_reconcile_paper_state` test structure, mocked real-portfolio reads, no network):
  - `test_no_persisted_no_portfolio_position_noop` — clean restart, no state either side → strategy stays flat, arms normally, no refusal
  - `test_persisted_open_refuses_to_arm_even_when_portfolio_matches` — persisted OPEN and the (unreliable) pre-run portfolio read reports a matching OPEN position → still refuses to arm (`RealReconciliationRefusedError`); the read is never trusted, match or not
  - `test_persisted_open_portfolio_mismatch_refuses_to_arm` — persisted OPEN, portfolio read reports a mismatched OPEN position → refuses to arm
  - `test_persisted_open_portfolio_flat_refuses_to_arm` — persisted OPEN, portfolio read reports flat → refuses to arm (the flat read is not trusted either — it could be the same pre-run blind spot)
  - `test_no_persisted_portfolio_open_anomaly_refuses_to_arm` — no persisted state, portfolio read reports OPEN (anomaly) → refuses to arm, never silently adopted
  - `test_ac_invariant_violation_raises_runtime_error_on_fresh_start` — A+C reconciliation invariant backstop (defense-in-depth `RuntimeError`, not a bare `assert`, survives `python -O`)
  - `test_paper_and_testnet_paths_never_call_real_reconciliation` — assert `_reconcile_real_state` is not imported/invoked when running the paper or testnet-exec code path (module-level guard or call-site assertion)
  - `test_refusal_exits_2_writes_snapshot_and_never_touches_node_run` / `test_anomaly_refusal_also_exits_2` / `test_fresh_start_returns_normally_no_exit` — `_handle_mainnet_reconciliation` wrapper: refusal writes a `status: "reconciliation_refused"` diagnostic snapshot and `sys.exit(2)` strictly BEFORE `node.run()`; fresh start returns normally with no exit
- [x] 3.1.2 Confirm RED: run the file, expect `ImportError`/`AttributeError` for `_reconcile_real_state` (not yet defined).

### Phase 3.2 — GREEN: implement `_reconcile_real_state` (fail-closed)

- [x] 3.2.1 In `scripts/run_live_nautilus.py`, add `_reconcile_real_state(...)` as a sibling function of `_reconcile_paper_state` (~line 488) — sources `portfolio_position` from a real exchange portfolio read (`node.portfolio` / mainnet exec-client account query) instead of the local paper snapshot, but treats that read as UNRELIABLE pre-`node.run()`. Any persisted open position (regardless of what the read reports) raises `RealReconciliationRefusedError`; the anomaly case (no persisted state, portfolio reports OPEN) also raises. Only a genuinely clean fresh start proceeds. Implemented via `_handle_mainnet_reconciliation`, which catches the refusal, logs CRITICAL, writes a best-effort diagnostic snapshot, and hard-exits `sys.exit(2)` — strictly before `node.run()`.
- [x] 3.2.2 Wire the call site: invoke `_handle_mainnet_reconciliation(...)` (which wraps `_reconcile_real_state`) in the mainnet branch only, strictly BEFORE `node.run()` is called — never after, since the refusal must prevent the engine from ever starting.
- [x] 3.2.3 Run reconciliation tests GREEN: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_reconcile_real_state.py -v` — all tests pass, Sandbox/testnet paths untouched (confirm via existing `_reconcile_paper_state` tests remain green: `pytest backend_nautilus/tests/ -k reconcile -v`).

---

## WU4: FastAPI Operator Endpoints

> Spec: `paper-session-control` — mode param + allow-list refusal, Kill-Switch/Flatten-All,
> ExecutionGate/Account/Balance/Connection Status Endpoints

### Phase 4.1 — RED: HTTP contract tests

- [x] 4.1.1 Append to `backend_nautilus/tests/` (new `test_live_routes_mainnet_refusal.py` or extend existing live_routes test file):
  - `test_start_mode_paper_default_no_flags` — POST `/start` with no `mode` field → cmd built (per existing `_start_paper_session_locked`) contains neither `--testnet-exec` nor `--real`/`--mainnet-exec`; response `mode: "paper"`
  - `test_start_mode_testnet_appends_flag` — POST `/start` with `{"mode": "testnet", ...}` → cmd contains `--testnet-exec`, NOT `--real`/`--mainnet-exec`; response `mode: "testnet"`
  - `test_start_mode_real_refused_400` — POST `/start` with `{"mode": "real", ...}` → HTTP 400/403, no subprocess spawned (assert `Popen`/equivalent not called)
  - `test_start_mode_mainnet_refused_400` — POST `/start` with `{"mode": "mainnet", ...}` → HTTP 400/403, no subprocess spawned
  - `test_start_no_field_combination_injects_real` — parametrized over several body field combinations (extra/unknown fields) → constructed argv never contains `--real`/`--mainnet-exec`
  - `test_flatten_all_while_session_running` — POST `/flatten` with a running (mocked) session → signals flatten to the process, returns ack quickly, does not block on position closure
  - `test_flatten_all_while_no_session_idempotent` — POST `/flatten` with no session running → HTTP 200/404, no error
  - `test_flatten_all_bypasses_gate_kill_switch` — mocked session with gate `enabled=False` (kill-switch tripped) → flatten signal still reaches the process (no gate re-arm required)
  - `test_gate_status_readonly` — GET `/gate-status` returns `enabled`/`dry_run`/caps/kill-switch state; POST body/query attempting to set `enabled=true` is ignored (still a GET, or explicitly rejected if endpoint only supports GET)
  - `test_account_status_readonly` — GET `/account-status` returns balance/equity snapshot sourced from the (mocked) exec client, not a fabricated/mutated value
- [x] 4.1.2 Confirm RED: run the new test file — expect failures for missing `mode` field validation, missing `/flatten`, `/gate-status`, `/account-status` endpoints.

### Phase 4.2 — GREEN: implement mode param + new endpoints

- [x] 4.2.1 In `backend_nautilus/api/live_routes.py`, extend `StartPaperBody` (~line 113) with `mode: str = "paper"` plus a `@field_validator("mode")` that raises `ValueError` unless `v in {"paper", "testnet"}` (Pydantic validation error surfaces as HTTP 422; explicitly branch `real`/`mainnet` values to a clear rejection — confirm 422 satisfies the spec's "400/403" intent, or add an explicit pre-check in `_start_paper_session_locked` that raises `HTTPException(400, ...)` for any `mode` not in the allow-list before Pydantic validation runs, to guarantee no ambiguity).
- [x] 4.2.2 In `_start_paper_session_locked` (~line 526, step "4. Build subprocess args"), branch on `body.mode`: `mode == "testnet"` → append `--testnet-exec` (NOT `--real`/`--mainnet-exec`); `mode == "paper"` → append neither. Update the SAFETY BOUNDARY docstring/comment (~line 501, 529, 574) to state this endpoint additionally NEVER appends `--real`/`--mainnet-exec` under any body field combination. Response payload includes resolved `mode`.
- [x] 4.2.3 Add `POST /api/nautilus/live/flatten` — resolves the currently tracked session process (any mode/session-id), sends a flatten-all signal (e.g. writes a flatten-request file analogous to the existing stop-file mechanism, or sends a dedicated signal the runner polls) and returns immediately with an acknowledgement; idempotent no-op (200/404) when no session is running. Document that this is independent of and faster than the graceful stop-file path (existing `/stop`).
- [x] 4.2.4 Add `GET /api/nautilus/live/gate-status` — read-only, returns the current session's gate `enabled`/`dry_run`/`max_position_usdt`/`max_daily_loss_usdt`/`allowed_symbols`/`max_leverage`/kill-switch-tripped state (sourced from the session status/snapshot surface written by the runner, not by directly poking a live gate object over IPC).
- [x] 4.2.5 Add `GET /api/nautilus/live/account-status` — read-only, returns latest known account balance/equity snapshot as published by the runner's status/snapshot channel.
- [x] 4.2.6 Ensure the runner (`scripts/run_live_nautilus.py`) publishes gate-status and account-status fields into its existing session-state/snapshot output (paper, testnet, and mainnet sessions all populate these fields) so the new endpoints have a real source to read from — extend the existing state-snapshot writer, do not fabricate values.
- [x] 4.2.7 Run HTTP contract tests GREEN: `pytest backend_nautilus/tests/test_live_routes_mainnet_refusal.py -v` (adjust filename to match 4.1.1) — all pass. Also re-run existing `/start`/`/stop` tests to confirm no regression: `pytest backend_nautilus/tests/ -k live_routes -v`.

---

## WU5: Frontend Cockpit

> Spec: `ui-operator-contract` — Cockpit Mode Selector With Real-Mode Hard Guard,
> Danger State Styling, Kill-Switch/Flatten-All Panic Button, Risk-Limit/Status Panels

### Phase 5.1 — RED: Vitest specs

- [x] 5.1.1 Create/extend `frontend/src/components/nautilus/ModeSelector.test.tsx`:
  - `paper/testnet selection requires no CONFIRM input`
  - `selecting real shows CONFIRM input and disables launch until exact match`
  - `typed CONFIRM (case-sensitive) enables the launch action`
  - `selecting real never triggers a POST to /api/nautilus/live/start with mode: "real"` (mock fetch/axios, assert never called with that body) — instead surfaces CLI instructional copy
  - `switching from real back to paper/testnet clears CONFIRM input and danger styling`
- [x] 5.1.2 Create/extend a danger-styling test (co-located or in `NautilusLivePanel.test.tsx`): `real mode selection applies distinct danger (red/warning) styling, different from paper/testnet neutral styling`.
- [x] 5.1.3 Create `frontend/src/components/nautilus/FlattenAllButton.test.tsx`:
  - `button visible+enabled while any session is running`
  - `button disabled/hidden when no session is running`
  - `click immediately POSTs /api/nautilus/live/flatten with no intermediate confirmation dialog`
  - `shows an acknowledgement toast after the request resolves`
- [x] 5.1.4 Create `frontend/src/components/nautilus/ExecutionGatePanel.test.tsx` / `AccountStatusPanel.test.tsx`:
  - `gate panel renders enabled/dry_run/caps from useExecutionGate hook data`
  - `gate panel shows a "kill switch tripped" indicator when enabled=false and a trip flag is present`
  - `account panel renders balance/equity from useAccountStatus hook data`
  - `status panels render no input/toggle/button that issues a mutating request`
- [x] 5.1.5 Extend the existing `NautilusLivePanel` test file to add: `StatusBar/mode indicator renders MAINNET in danger-red (#ef4444/#f43f5e), not green` — this is a regression test for the ~line 86 color fix.
- [x] 5.1.6 Confirm RED: `cd frontend && npm test` — new test files fail (components/hooks not yet implemented); existing tests still pass except the intentionally-red 5.1.5 case.

### Phase 5.2 — GREEN: implement hooks + components

- [x] 5.2.1 Add `frontend/src/hooks/useExecutionGate.ts` (polls/consumes `GET /api/nautilus/live/gate-status`), `frontend/src/hooks/useAccountStatus.ts` (consumes `GET /api/nautilus/live/account-status`), and `frontend/src/hooks/useFlattenAll.ts` (exposes a `flattenAll()` action calling `POST /api/nautilus/live/flatten`) — follow the existing `useNautilusLive.ts`/`useNautilusSessionState.ts` polling/WS cadence conventions.
- [x] 5.2.2 In `frontend/src/components/nautilus/NautilusLivePanel.tsx` (~line 86), fix `modeColor` to render mainnet as danger-red (`#ef4444` or `#f43f5e`) instead of `#22c55e`; keep testnet amber (`#f59e0b`) unchanged.
- [x] 5.2.3 Create `frontend/src/components/nautilus/ModeSelector.tsx` — segmented `paper`/`testnet`/`real` control. Selecting `real` reveals a `ConfirmModal`/inline input requiring the exact typed string `CONFIRM` (case-sensitive) before enabling any launch-adjacent action; selecting `real` NEVER constructs or sends a POST with `mode: "real"` — instead renders CLI instructional copy (command template + required `MAINNET_*`/`BINANCE_API_KEY` env var names, no example secret values) directing the operator to the CLI mainnet path. Apply danger background/text tokens (`#7f1d1d`/`#450a0a` bg, `#f87171`/`#ef4444` text) per `docs/FRONTEND_STYLE_GUIDE.md` while `real` is selected; clear on switch-away.
- [x] 5.2.4 Create `frontend/src/components/nautilus/FlattenAllButton.tsx` — always-visible panic button, danger-red styling, single-click (no confirm dialog) calling `useFlattenAll().flattenAll()`, shows a toast acknowledgement, disabled/hidden when no session is running (reuse existing session-state hook to gate visibility).
- [x] 5.2.5 Create `frontend/src/components/nautilus/ExecutionGatePanel.tsx` (read-only: enabled/dry_run/caps/kill-switch-tripped from `useExecutionGate`) and `frontend/src/components/nautilus/AccountStatusPanel.tsx` (read-only: balance/equity from `useAccountStatus`); reuse existing `DataAgeBadge` conventions for the connection/freshness indicator sourced from existing session state.
- [x] 5.2.6 Create `frontend/src/components/nautilus/RiskLimitConfig.tsx` — read-only display of gate caps for mainnet; editable inputs allowed only when the selected mode is `paper`/`testnet` (mainnet caps always render as read-only text, matching the "Arm is read-only for mainnet" design decision).
- [x] 5.2.7 Wire `ModeSelector`, `FlattenAllButton`, `ExecutionGatePanel`, `AccountStatusPanel`, `RiskLimitConfig` into `frontend/src/pages/NautilusLivePage.tsx` (or the panel container it renders), preserving existing layout/style-guide conventions.
- [x] 5.2.8 Run all frontend tests GREEN: `cd frontend && npm test` — all new + existing Vitest suites pass, including the ~line 86 color regression test.

---

## WU6: Docs + Fidelity Confirmation

> Spec: cross-cutting Hard Constraints (fidelity inviolable, secrets never logged)

- [x] 6.1 Update `docs/NAUTILUS_STATUS.md` — Step 5 (mainnet execution) matrix entry moves from "⛔ B5 capital real" to "✅ built, complete-but-gated (default OFF + dry_run; 5-gate chain; HTTP cannot arm)"; note the operator evidence-artifact + confirm-token prerequisites.
- [x] 6.2 Update `docs/STRATEGY_PROMOTION_WORKFLOW.md` — Step 5 (real capital) section: describe the 5-gate arming sequence (env, `MAINNET_EXEC_ENABLED`, evidence artifact, confirm token, dry_run=false), the CLI-only arming invariant, and the operator runbook (build `logs/mainnet_evidence.json`, set `MAINNET_*` env vars, run `run_live_nautilus.py --real --confirm-mainnet <token>`).
- [ ] 6.3 Add a `.env.example` (or extend existing template) section: `MAINNET_EXEC_ENABLED=false`, `MAINNET_EXEC_DRY_RUN=true`, `MAINNET_MAX_POSITION_USDT=100`, `MAINNET_MAX_DAILY_LOSS_USDT=25`, `MAINNET_MAX_LEVERAGE=3`, `MAINNET_EVIDENCE_PATH=logs/mainnet_evidence.json`, `MAINNET_MIN_TESTNET_SESSIONS=20`, `MAINNET_CONFIRM_TOKEN=`, `BINANCE_API_KEY=`, `BINANCE_API_SECRET=` — all commented/blank by default, with an inline comment stating these are strictly separate from `TESTNET_*` vars and reused mainnet keys must never be committed.
- [x] 6.4 Update `CLAUDE.md` project-status table: Paso 8 moves from `⏳` to `✅ built, gated` (mirroring the phrasing used for Nautilus live's paper/testnet rows), with a one-line caveat that real capital requires operator-completed evidence + confirm-token arming.
- [x] 6.5 Add/confirm a determinism/fidelity note (in `docs/NAUTILUS_STATUS.md` or a short comment block near the mainnet branch in `run_live_nautilus.py`): the mainnet lane is never imported/instantiated during backtest; run the existing determinism suite to confirm no regression: `pytest backend/tests/test_backtest_determinism.py -v`.
- [ ] 6.6 Full backend_nautilus regression pass: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -v` — all green (WU1-WU4 new tests + no regressions in existing paper/testnet/reconciliation suites).
- [x] 6.7 Full frontend regression pass: `cd frontend && npm test` — all green (WU5 new tests + no regressions).
