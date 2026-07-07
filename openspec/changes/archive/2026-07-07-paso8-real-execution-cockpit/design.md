# Design: Paso 8 — Real Execution (Mainnet) Cockpit, Complete-but-Gated

## Technical Approach

Mainnet execution is the mirror-image of the existing testnet slice (`--testnet-exec`),
inverted into a **fail-closed, multi-gate** lane that is fully additive. Without the new
`--real`/`--mainnet-exec` flag every existing code path (paper Sandbox, `--testnet-exec`)
is byte-for-byte unchanged: the flag gates a brand-new `elif` branch, new env reads, a new
`assert_mainnet_safe`, and a new reconciliation sibling. No shared state, no shared vars, no
shared defaults. The strategy native-order path (`YAMLSignalStrategy`) is untouched; only the
exec-client wiring and the gate caps differ. HTTP can monitor + flatten but can NEVER arm
mainnet (arming stays CLI + confirm-token). This preserves the inviolable fidelity rule: no
real order without sustained-testnet evidence AND explicit separate enable.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|----------|--------|----------|-----------|
| Gate class | **Reuse `ExecutionGate` dataclass**, instantiated with mainnet caps + a new `assert_mainnet_safe` module fn | `MainnetExecutionGate` subclass | The gate's ADR-1 `allow_entry`/`allow_exit` logic is identical for testnet/mainnet; only the *values* (caps) and the *pre-build assertion* differ. A subclass would fork battle-tested logic with zero behavioral gain and double the test surface. Separation is enforced at the call site (which env vars feed the caps), not in the class. |
| Evidence artifact | **JSON at `logs/mainnet_evidence.json`** (path from `MAINNET_EVIDENCE_PATH`, default documented), read by a pure `validate_mainnet_evidence(evidence, min_sessions)` | Hard-code N sessions; DB table | Operator owns the threshold (`MAINNET_MIN_TESTNET_SESSIONS`, default high e.g. 20). Gate reads `sessions[]` (each `{net_pnl_usdt, ended_at, mode:"testnet"}`), counts net-positive sustained sessions, compares `>= min_sessions`. Gate NEVER pins N in code. Missing/malformed/insufficient → fail-closed. |
| Exec-client factory | **Stock `BinanceLiveExecClientFactory` + `BinanceEnvironment.LIVE`** (same as testnet path, different enum) | Project-owned wrapper | The testnet lane already uses the stock factory; only `environment` differs. A wrapper adds a maintenance seam with no safety value — safety lives in `assert_mainnet_safe` + gate + `LiveRiskEngineConfig`, not the factory. |
| Reconciliation | **New `_reconcile_real_state`** sibling of `_reconcile_paper_state`, FAIL-CLOSED (JD round-1 fix F1) | Extend `_reconcile_paper_state` with a `real` flag; auto-resume on portfolio match | `_reconcile_paper_state` documents Sandbox-always-FLAT as an invariant; overloading it would blur that contract. The sibling's `portfolio_position` read happens BEFORE `node.run()` — at that point Nautilus has not yet run venue/account reconciliation, so the read is provably untrustworthy (it can report flat even when a real position is genuinely open). Given that, auto-resume-on-match would be trusting an unreliable signal with real capital. **Actual policy**: ANY persisted open position on restart (Cases 2/3 collapsed) → refuse to arm (`RealReconciliationRefusedError`, `sys.exit(2)`, diagnostic snapshot), regardless of what the pre-run portfolio read reports. The anomaly case (no persisted state, portfolio pre-run reports OPEN) also refuses. Only a genuinely clean fresh start (no persisted position, portfolio pre-run flat) arms automatically. Real mid-trade resume via a trustworthy POST-`node.run()` venue reconciliation is an explicit **Step-5 follow-up / non-goal for this change**. |
| HTTP arming | **HTTP physically cannot append `--real`** (extends the existing `/start` SAFETY BOUNDARY) | Allow mode=real with server-side token | Keeps the one-place-builds-cmd invariant. `/start` gains a `mode` param accepting only `paper`; `testnet`/`real` → HTTP 400. Mainnet launch is CLI-only. |

## Data Flow

    CLI --real ──► resolve env=LIVE ──► read MAINNET_* vars (never TESTNET_*)
       │
       ▼
    assert_mainnet_safe(env, evidence)   ◄── validate_mainnet_evidence(logs/mainnet_evidence.json)
       │  (5 gates; any fail → sys.exit(2), no node, no keys logged)
       ▼
    BinanceExecClientConfig(env=LIVE) + LiveRiskEngineConfig(backstop)
       │
       ▼
    TradingNode.build() ──► _reconcile_real_state(pre-run portfolio read,       ──► ExecutionGate(mainnet caps)
                             UNRELIABLE before node.run() — see below)                │
       │  any persisted-open / anomaly ⇒ RealReconciliationRefusedError    allow_entry/allow_exit
       │  ⇒ diagnostic snapshot + sys.exit(2), BEFORE node.run()
       ▼  (only fresh-start reaches this point)
    YAMLSignalStrategy (unchanged native-order path)

NOTE: `node.portfolio` is populated by Nautilus's venue/account reconciliation only
AFTER `node.run()` starts the engine and connects — so `_reconcile_real_state`'s
pre-run read can never be trusted to prove "flat" when a persisted position exists.
Real mid-trade resume needs a POST-`node.run()` venue reconciliation, which is a
documented Step-5 follow-up, not part of this change.

    FastAPI (read: gate/account/balance/conn status) ─── mutate: flatten-all/kill-switch
       └── /start mode=real → HTTP 400 (cannot arm mainnet)

### Canonical 5-gate fail-closed chain — WHERE each gate lives (do not assume all 5 are inside `assert_mainnet_safe`)

`assert_mainnet_safe(environment, evidence_path, min_sessions)` (same module as
`assert_testnet_safe`) enforces ONLY the first 3, pure-config gates:

1. env resolves to LIVE/mainnet (None or TESTNET → `sys.exit(2)`; inverse of testnet guard).
2. `MAINNET_EXEC_ENABLED == "true"` (else exit 2).
3. `validate_mainnet_evidence(evidence_path, min_sessions)` returns True (missing/invalid/
   insufficient, or a counted session with `mode != "testnet"`, or
   `min_sessions <= 0` → exit 2 — never auto-passes).

Gates 4-5 are enforced at the runner call site (`scripts/run_live_nautilus.py`), AFTER
`assert_mainnet_safe` returns, NOT inside that function:

4. `check_mainnet_confirm_token(args.confirm_mainnet, MAINNET_CONFIRM_TOKEN)` — constant-time
   compare (`hmac.compare_digest`); missing/mismatched token → exit 2.
5. `MAINNET_EXEC_DRY_RUN` handling: if not explicitly `"false"`, gate stays `dry_run=True`
   (zero orders) — safe pass-through, not an exit. Only `MAINNET_EXEC_DRY_RUN=false` arms
   live submission.

This is the canonical framing for the whole codebase: "5-gate chain" = 3 (inside
`assert_mainnet_safe`) + 2 (at the call site). Any doc/comment/UI string describing "4
gates" or implying the confirm-token check lives inside `assert_mainnet_safe` is stale —
the `execution_gate.py` module docstring is the code-level source of truth for gate count
and location.

Never logs key values (reason strings only), mirroring `assert_testnet_safe`.

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/live/execution_gate.py` | Modify | Add `assert_mainnet_safe(env, evidence)`, `validate_mainnet_evidence(evidence, min_sessions)`; reuse `ExecutionGate`. |
| `backend_nautilus/live/config.py` | Modify | Add `mainnet_exec`, `mainnet_exec_enabled`, `mainnet_exec_dry_run`, `mainnet_max_position_usdt`, `mainnet_max_daily_loss_usdt`, `mainnet_max_leverage`, `mainnet_use_reduce_only` (tighter defaults). |
| `scripts/run_live_nautilus.py` | Modify | `--real`/`--mainnet-exec` + `--confirm-mainnet` argparse; new `elif args.mainnet_exec:` branch (MAINNET_* env reads, `assert_mainnet_safe` before build ~mirroring 1589, `BinanceLiveExecClientFactory` LIVE, `LiveRiskEngineConfig`, `_reconcile_real_state`). |
| `backend_nautilus/api/live_routes.py` | Modify | `mode` param on `/start` (paper-only; else 400); new read endpoints (gate/account/balance/conn status); `flatten-all`/kill-switch mutating endpoints. |
| `frontend/src/components/nautilus/*`, `pages/NautilusLivePage.tsx` | Modify | Cockpit components (below). |
| `frontend/src/hooks/useNautilus*.ts` | Modify | Add `useExecutionGate`, `useAccountStatus`, `useFlattenAll`. |
| `backend_nautilus/tests/*`, `frontend/src/**/*.test.tsx` | New | Gate/refusal/reconciliation + cockpit tests. |

## Env-Var Separation Invariant

MAINNET path reads ONLY `MAINNET_*` + `BINANCE_API_KEY/_SECRET`; testnet path reads ONLY
`TESTNET_*` + `BINANCE_FUTURES_TESTNET_*`. **No fallback between them.** Enforced by: (a) each
`elif` branch calls its own `os.getenv` with no cross default; (b) a startup assertion in the
mainnet branch that raises if any `BINANCE_FUTURES_TESTNET_*` value equals the resolved mainnet
key (detects mis-provisioning); (c) a unit test that monkeypatches `TESTNET_*` and asserts they
are invisible to the mainnet gate build. Defaults are tighter than testnet (e.g. position 100
vs 500 USDT, daily-loss 25 vs 50, leverage 3 vs 20, `use_reduce_only=True`).

## Frontend Cockpit

| Component | New/Extend | Consumes | Notes |
|-----------|-----------|----------|-------|
| `ModeSelector` | New | `/start` (paper only) | Segmented paper/testnet/real. Selecting `real` → `ConfirmModal` requiring typed `CONFIRM`; danger-red visual. Real launch is **display-only guidance** (CLI-armed) — UI never POSTs mainnet. |
| `ExecutionGatePanel` | New | `useExecutionGate` (gate status), disarm/dry-run POST | Shows enabled/dry_run/caps/kill-switch latch. Arm is read-only for mainnet; disarm + dry-run toggle allowed. |
| `FlattenAllButton` | New | `useFlattenAll` → flatten-all endpoint | Panic button, danger-red, typed-confirm. Works all modes. |
| `RiskLimitConfig` | New | gate caps read (config surfaced read-only for mainnet) | Displays caps; editable only for paper/testnet. |
| `AccountStatusPanel` | New | `useAccountStatus` (balance/connection) | Balance, connection health, per-session mode. |
| `ControlBar`/`StatusBar` | Extend | — | `StatusBar` currently paints MAINNET green (line ~86) — **change to danger-red `#ef4444`/`#f43f5e`** per style guide (SHORT/negative = red). TESTNET stays amber `#f59e0b`. |

State-machine: mode selector is a controlled segment; `real` transitions gate the CONFIRM
modal before any action; panic/flatten has its own confirm. Follows dark-trading palette:
danger backgrounds `#7f1d1d`/`#450a0a`, danger text `#f87171`/`#ef4444`, amber warn `#f59e0b`.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit (py) | `assert_mainnet_safe` fail-closed matrix (each of 5 gates blocks; exit code 2; no keys logged) | Parametrized, stub env enums, capture `sys.exit`. |
| Unit (py) | `validate_mainnet_evidence` (missing/malformed/insufficient/valid, N operator-configurable) | Temp JSON fixtures, varied `min_sessions`. |
| Unit (py) | Var separation (TESTNET_* invisible to mainnet gate build) | monkeypatch env, assert caps. |
| Unit (py) | `_reconcile_real_state` fail-closed matrix: fresh-start arms, ANY persisted-open refuses (match or mismatch alike), portfolio-open anomaly refuses, refusal writes diagnostic snapshot + `sys.exit(2)` before `node.run()` | Fake portfolio dicts, assert strategy state + A+C invariants + exit code. |
| Integration (py) | HTTP cannot launch mainnet (`/start mode=real` → 400; cmd never contains `--real`) | FastAPI TestClient + cmd introspection. |
| Frontend (Vitest) | ModeSelector CONFIRM guard blocks until typed; FlattenAll confirm; MAINNET danger color | Testing Library + user-event. |

**Determinism/fidelity**: mainnet lane is a no-op in backtest (never imported/instantiated
there), exactly like the testnet exit-rejection mechanism. `native_bracket_exits` stays pinned
False for live (unchanged). No indicator/signal/replay path touched → determinism tests unaffected.

## Migration / Rollout

Default OFF everywhere: no `--real` flag → identical behavior; `MAINNET_EXEC_ENABLED` absent,
`MAINNET_EXEC_DRY_RUN` defaults on, no evidence → zero orders even if partially applied.
Reviewer verifies "nothing changed for paper/testnet" by confirming the paper Sandbox branch
and `--testnet-exec` branch diffs are additive-only (new `elif`, new fns, new env reads) and
that no existing line in those branches is modified. Rollback = revert PR (no schema/data migration).

## Alternatives Considered

- **`MainnetExecutionGate` subclass** — rejected (forks tested logic; see decisions table).
- **HTTP arming with server confirm-token** — rejected; violates one-place-builds-cmd + real-leak risk.
- **Single reconciliation fn with `real` flag** — rejected; blurs Sandbox-always-FLAT contract.
- **Shared `EXEC_*` env vars with a mode discriminator** — rejected; cross-wiring risk is the #1 High risk.

## Risks

- Real-capital leak → mitigated by the canonical 5-gate chain (3 inside `assert_mainnet_safe` + 2 at call site) + dry_run default + HTTP-cannot-arm + exit-2 on any gap.
- Var cross-wiring → strict separation + startup assertion + dedicated test.
- Stale/ambiguous mid-trade position on restart → `_reconcile_real_state`'s pre-run portfolio read is provably unreliable (Nautilus venue reconciliation only runs after `node.run()`); mitigated by refusing to arm on ANY persisted open position or portfolio-open anomaly, never silently resuming or flattening.
- UI accidental launch → typed CONFIRM + danger visual + UI never POSTs mainnet.
- Evidence-file tampering (out of scope to fully solve) → gate validates shape + `mode=="testnet"` + counts; operator owns file integrity (documented; programmatic derivation from `logs/sessions/*/snapshot.json` is a recommended future hardening, not implemented).
- No API auth on the live FastAPI surface → mitigated for mainnet (HTTP physically cannot arm mainnet); NOT mitigated for `mode=testnet` (still HTTP-reachable) — operator must never bind beyond loopback.
- `account_status.connected`/`balance` honesty → `connected` reflects Nautilus kernel liveness (`node.is_running`), not per-socket venue health; `balance`/`equity` are the strategy's internal ledger, not a real-account query — both documented as known limitations in `docs/STRATEGY_PROMOTION_WORKFLOW.md` Step 5, not blockers for this gated-off change.

## Open Questions

- [x] Confirm-token delivery: env var `MAINNET_CONFIRM_TOKEN` vs one-time file — **resolved: env var**, checked via `check_mainnet_confirm_token` (constant-time compare) at the runner call site, for parity with existing secrets handling.
- [x] Mismatch-on-resume policy: auto flat-restart vs hard refuse-to-arm — **resolved: hard refuse-to-arm for ANY persisted open position** (not just a mismatch), because the pre-`node.run()` portfolio read cannot distinguish "genuinely flat" from "stale/unreliable read" — see `_reconcile_real_state` fail-closed policy above. Full real mid-trade resume (post-run venue reconciliation) is deferred to Step 5 as a follow-up.
