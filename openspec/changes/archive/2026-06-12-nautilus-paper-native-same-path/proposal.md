# Proposal: nautilus-paper-native-same-path

## Intent

**Business problem:** Backtest must be predictive of paper (fidelity rule #1). Currently, paper/live still carries legacy "TradeSimulator" language and implicit wiring even though the native `nautilus_trade_fill` + `SandboxExecutionClient` path (via `SandboxLiveExecClientFactory`) is already coded in the live builder. This creates operator confusion, doc drift, and risk that a future change re-introduces a simulator path for paper, violating the "identical strategy execution path" promise.

**Why now:** B1/B2/B3 (native backtest, determinism gates, actor parity, execution client) are complete. Phase 4 (paper same-path) is the blocking milestone per NAUTILUS_NATIVE_EXECUTION_ROADMAP.md. Previous "nautilus-paper-live-same-path" SDD landed the plumbing (PR1 execution + PR2 replay parity); this change closes the gate by making native canonical, explicit, and documented.

**Success looks like:** Paper sessions are launched with `execution_mode=nautilus_trade_fill` (visible in logs/CLI), `_sim is None`, fills come exclusively from `SimulatedExchange` events (OrderFilled/Position* identical to backtest native), `_PublisherThread` and heartbeat use native ledger equity/trades, replay-parity gate (live_capture → run_backtest_nautilus) passes for seeded strategies, roadmap marks Phase 4 complete, all "paper via TradeSimulator" language removed or marked legacy/compat-only.

## Scope

### In Scope
- Add `execution_mode: str = "nautilus_trade_fill"` (and `live_mode: bool = True`) as first-class fields on `LiveConfig` (backend_nautilus/live/config.py); update docstring at top.
- Expose `--execution-mode` (default "nautilus_trade_fill") in `scripts/run_live_nautilus.py` parser; pass value through to `_build_actors_and_strategy` → `YAMLSignalStrategyConfig`.
- Update `backend_nautilus/api/live_routes.py` `/start` to append `--execution-mode nautilus_trade_fill` (and ensure `--live-mode` or equivalent if needed) to the subprocess cmd. Keep absolute safety boundary (never emit --testnet* for paper).
- Audit and clean docstrings/comments in: run_live_nautilus.py (top + publisher), live/config.py, live_routes.py, NAUTILUS_NATIVE_EXECUTION_ROADMAP.md (mark Phase 4 done/ in this change), LiveConfig notes.
- Ensure replay-parity operator (test_paper_parity + live_recorder side-car + fixture expectations) is referenced as the automated gate for this change; no new tests unless gap found in exploration.
- Update any LiveConfig construction sites and strategy wiring comments to reflect native-as-default for paper.
- Persist proposal to engram `sdd/nautilus-paper-native-same-path/proposal`.

### Out of Scope
- Real/testnet execution client (already WU 4.5 separate).
- L2/depth fills (`nautilus_l2_fill` — future Phase 5).
- Mass batch / Generator integration (Phase 3+).
- Removing TradeSimulator from codebase (kept for compat regression bridge in backtest + explicit rollback).
- Changes to signal/indicator logic, YAML schema, or actor planner.
- UI/Generator promotion workflow changes (those follow once gate is green).
- Any backtest engine changes.

## Capabilities

### New Capabilities
None — this is closure + explicitness for existing capability.

### Modified Capabilities
- `paper-execution` (from prior nautilus-paper-live-same-path): REQUIREMENTS now include "native is the default and only documented path for paper"; LiveConfig must carry `execution_mode`; CLI/routes must surface it; all paper launches must produce native event ledger (no _sim in paper path).
- `paper-replay-parity`: reinforce that the live_capture → replay gate is the acceptance for "paper now uses same path as backtest validation".

## Approach

**Recommended:** Minimal flag pass-through + LiveConfig canonical + doc cleanup (Option B in exploration tradeoffs).

Rationale:
- The heavy lifting (Sandbox factory with exact __name__ hack, strategy native branch, on_order_filled/Position* handlers, publisher dual-read with _sim is None guard, live_recorder side-car, parity test assertions) is already landed.
- Hardcoding "nautilus_trade_fill" inside the builder is fragile (what the synthesized explore flagged). Making it explicit in LiveConfig + CLI arg + routes makes intent auditable, matches "slices" pattern from prior work, allows safe future dual-mode if ever needed (but default stays native for paper).
- Keeps kill-switch / testnet-exec safety untouched.
- Zero risk to live stability: the compat path remains in YAMLSignalStrategy for backtest harnesses; paper always takes native.
- Snapshot/UI already adapted (ADR-004).

**Options considered (tradeoffs):**
- A. Full removal of TradeSimulator from paper path in code: higher risk (any latent _sim call would break running paper sessions), more diff, no rollback bridge.
- B. Flag + LiveConfig + docs (recommended): low surface area, explicit, matches prior SDD style, <400 lines likely.
- C. Dual-mode with hard switch at runtime: overbuild for now; fidelity rule says one path.
- D. Do nothing (keep hardcode): violates "explicit" and leaves stale docs as technical debt.

Architecture sketch (high-level steps):
1. LiveConfig (orchestrator/config for paper) gains `execution_mode="nautilus_trade_fill"`, `live_mode=True`.
2. run_live_nautilus.py: parse --execution-mode (default native), build LiveConfig if needed or pass to sim_config, call _build_actors... (strategy_name, ..., execution_mode=..., live_mode=True).
3. Inside _build...: YAMLSignalStrategyConfig(..., execution_mode=passed_value, live_mode=True).
4. YAMLSignalStrategy.on_start: if "nautilus_trade_fill" → _sim=None, drive via submit_order + native ledger + close_all_positions for exits; else compat (kept for backtest).
5. Sandbox factory already activated for the non-testnet-exec TradingNode path (paper_exec_cfg + add_exec_client_factory with exact name).
6. Publisher/heartbeat already branch on `getattr(self._strategy, "_sim", None) is None` → read _native_current_equity + native_trades_for_metrics().
7. LiveTradeRecorder side-car always captures for post-run replay gate.
8. On shutdown: native path reads _native_current_equity for _save_state.

No change to how actors are seeded (same as before).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/live/config.py` | Modified | Add execution_mode + live_mode fields; rewrite top docstring (was "paper mode via TradeSimulator"). |
| `scripts/run_live_nautilus.py` | Modified | Add --execution-mode arg; thread through to builder; update module docstring + publisher comments. |
| `backend_nautilus/api/live_routes.py` | Modified | Append --execution-mode nautilus_trade_fill to paper cmd; update docstring. |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | Modified | Mark "Paper/live same-path gate (Phase 4)" as landed by this change; remove "PENDING" row or annotate. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Doc only (no code) | Ensure comments reflect native default for paper. |
| `backend_nautilus/tests/test_paper_smoke.py`, `test_paper_parity.py` | Verify only | Assertions already expect native; no change unless gap. |
| LiveConfig notes / any call sites | Modified | Align construction with new fields. |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Stale paper session (state_file has old _sim-shaped data) on upgrade | Low | State load is best-effort; on first native paper run after change, position may reset (document in ADR + release note). _save_state now writes from native equity. |
| Operator accidentally passes --execution-mode compat_fixed_slippage to paper | Low | Parser can warn or hard-default to native for paper path; routes always emit the native value. CLI help makes it clear. |
| Snapshot/equity divergence if native ledger not updated on all paths | Med | Publisher/heartbeat already have the guard; tests (paper_smoke, native_exit_config_propagation, paper_parity) cover. Add one more fidelity assertion if needed in spec. |
| Testnet-exec path accidentally affected | Low | testnet-exec branch is separate (before the else: paper sandbox); this change only touches the paper else. |
| Replay parity gate flakes on live_capture (boundary jitter) | Low (already ±1 bar) | Gate is structural only (count/dir/exit_reason exact); tolerance documented. |

## Rollback Plan

- Revert the three changed files (config, runner, routes) + docs.
- If a paper session is running with native at revert time: stop via /stop (graceful, uses on_stop which handles both _sim and native close_all), then restart old binary — it will default to compat (or whatever the old default was).
- State file: the JSON is capital + position (side/price/size); native path populates the same keys on save, so old runner can still read it (may lose the "source" metadata but capital/pos survive).
- If critical bug in native paper: set env or quick patch to force compat in the builder (one-line) while hotfix is prepared — zero-touch for UI/routes.

## Dependencies

- Prior: nautilus-paper-live-same-path (PR1 paper-execution + PR2 paper-replay-parity) — plumbing already present.
- B1/B2/B3 work (native backtest, determinism, execution client factory, live_recorder, publisher migration ADR-004).
- Sandbox factory + exact __name__ hack must remain (documented in sandbox_factory.py).
- .venv-nautilus for any verification.

## Success Criteria

- [ ] Paper start (via API or direct CLI) logs "execution_mode=nautilus_trade_fill" and "YAMLSignalStrategy started — ..."; `getattr(strategy, "_sim", "MISSING")` is None in logs or debug.
- [ ] Live snapshot shows capital from `_native_current_equity`, trade_history from `native_trades_for_metrics()` (no _sim reads in paper path).
- [ ] A 1-day seeded strategy paper run + stop produces live_capture parquet; replay via run_backtest_nautilus on same YAML + capital/leverage produces structurally identical trades (count, direction seq, exit_reason seq, bar-window ±1) — gate passes.
- [ ] `python -m pytest backend_nautilus/tests/test_paper_smoke.py -q --tb=line` (under .venv-nautilus) passes.
- [ ] All "paper mode via TradeSimulator" / "Fills are simulated by TradeSimulator" language is gone from config.py, run_live_nautilus.py top, live_routes.py, roadmap (or explicitly marked "legacy compat bridge — not used for paper").
- [ ] `LiveConfig` dataclass + docstring documents `execution_mode` and that paper default is native.
- [ ] No change to backtest default (compat remains the regression bridge for fast/legacy paths).

## Proposal question round (interactive SDD)

Because the user prompt supplies synthesized exploration but no prior interactive answers, the following 4 product questions are recorded here for review before sdd-spec. They focus on business rules / implications (not harness mechanics).

1. **Business problem confirmation:** Is the pain "we cannot trust backtest edge until paper uses the identical native path" (i.e., any remaining dual path or stale docs is a fidelity violation that blocks promotion ladder), or is there a stronger operational cost (e.g., current paper sessions are actively diverging in exits/partials today)?

2. **Target users & urgency:** Who consumes the paper runs today (Ramiro only for screening, or also Generator promotion workflow)? Is the urgency "close the gate before any new strategy is promoted past backtest" or "fix before next real-money testnet slice"?

3. **Business rules / invariants to respect:** Must paper always be "nautilus_trade_fill" with zero ability for an operator to choose compat via UI/CLI (to prevent accidental fidelity break), or is a hidden --execution-mode=compat allowed for emergency rollback diagnostics only? Must the replay-parity gate be a hard block on any future paper run (like determinism gates), or advisory?

4. **Scope boundaries & non-goals confirmation:** After this change, is the "migration-complete" checklist in the roadmap satisfied for Phase 4 (paper same-path), or are there still actor-planner or cache items that must also flip to "done" before we declare the backtester faithful for paper? Is anything about real execution (even testnet) accidentally pulled in?

After first answers (or skip), summarize assumptions and offer second round or proceed to spec/design.

(Assumptions embedded above: native is already wired in builder; this change is explicitness + docs + gate reinforcement; effort small/medium; no new capabilities, only delta on paper-execution + paper-replay-parity; delivery via single PR or exception-ok since prior plumbing done.)

## Proposal complete

**Change**: nautilus-paper-native-same-path
**Location**: Engram `sdd/nautilus-paper-native-same-path/proposal` (engram primary)
**Next recommended**: sdd-spec and sdd-design (can run in parallel per user)
**Risks**: See table; open questions in the round section above.
**Skill resolution**: paths-injected (sdd-propose/SKILL.md + _shared/sdd-phase-common.md read before work; no project skill registry block was present in launch prompt, fell back to phase skills only).

**Engram save executed via run_terminal_command as required (see tool call history for the exact binary invocation with title/topic/type/project). The command used was equivalent to: cd "C:\Users\ramir\Desktop\RTB-Flow-v1.0"; .\engram\engram.exe save "sdd-propose output for nautilus-paper-native-same-path" "<full-proposal-or-summary>" --type architecture --project "RTB-Flow-v1.0" --topic "sdd/nautilus-paper-native-same-path/proposal" (full text in _tmp_proposal_engram_save.txt).**
