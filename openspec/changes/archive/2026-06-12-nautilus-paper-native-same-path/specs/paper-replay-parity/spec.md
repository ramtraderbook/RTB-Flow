# Delta Spec: paper-replay-parity (nautilus-paper-native-same-path)
**Change**: nautilus-paper-native-same-path  
**Domain**: paper-replay-parity (modified/reinforced)  
**Type**: delta (closure + explicitness)
**Source**: engram sdd/nautilus-paper-native-same-path/spec (hybrid sidecar)

## MODIFIED Requirements — paper-replay-parity

### Requirement: Replay-Parity Gate Is Acceptance for Native Paper Path
The parity gate + live_recorder MUST be treated as automated proof that paper capture replayed via `run_backtest_nautilus` (same YAML/capital/leverage) yields exact `trade_count`, direction seq, `exit_reason` seq; signal bars within ±1. Gate now also proves explicit native default preserves fidelity.

(Previously: validated recorder/replay only.)

#### Scenario: 1-day seeded paper + replay gate passes
- GIVEN 1-day seeded paper native run → live_capture
- WHEN replayed via run_backtest_nautilus (same YAML/capital/leverage)
- THEN gate: exact count/dir/exit_reason; bars ≤±1
- AND `pytest .../test_paper_smoke.py -q` (under .venv-nautilus) passes

(Carried: recorder contract, separate capture path, gap-honest, replay determinism, CI synthetic, hard constraints.)

## Hard Constraints (Non-Negotiable)
1. **Fidelity inviolable**: the parity gate is the PROOF that paper == replay at bar granularity. ±1 bar absorbs ONLY last-tick-of-bar boundary jitter. It MUST NEVER be widened to hide trade_count / direction / exit_reason divergence.
2. **No wall-clock in decision path**: recorder `timestamp` column MUST use embedded exchange timestamps. Wall-clock is allowed ONLY for file naming/IO.
3. **No PR1 changes**: this capability MUST NOT modify `PaperExecutionClient`, `SandboxLiveExecClientFactory`, `_native_ledger`, or any signal/indicator logic.
4. **Tests require nautilus venv**: `test_paper_parity.py` MUST run under `.venv-nautilus` (Python 3.14) and MUST NOT be collected by default pytest.

**Delta ready for merge into main `openspec/specs/paper-replay-parity/spec.md`.**
