# Proposal: Complete Nautilus Professional Backtester Foundation

**Change ID:** `complete-nautilus-professional-backtester-foundation`
**Date:** 2026-06-05
**Mode:** SDD interactive, OpenSpec + Engram
**Owner:** RTB-Flow v1.0 / Nautilus canonical backend

---

## 1. Intent

Establish the professional foundation required to finish the NautilusTrader migration without ambiguity or plan drift.

This change does **not** attempt to finish every remaining migration area. Instead, it hardens the current Nautilus backtester so future phases can safely continue toward paper/live/real parity:

- make status/docs truthful;
- prevent invalid fidelity gate summaries from blocking or misleading native mode;
- classify every result as screening, experimental, validated, or blocked;
- make cache semantics explicit in CLI/API/UI/docs;
- define repeatable benchmark and verification commands.

---

## 2. Problem

The codebase is ahead of several roadmap docs. Native execution, event-ledger metrics, fidelity gates, and CI fixture provisioning were implemented and archived, but some docs still describe them as pending. At the same time, the migration is still not complete because paper/live same-path, L2 fills, and final native promotion remain pending.

This creates operational risk:

1. A human can mistake cache screening output for validation-grade edge evidence.
2. A stale `fidelity_gates_summary.json` generated under the wrong Python can hard-block native mode as if real gates failed.
3. UI/API labels can imply stronger confidence than the backend guarantees.
4. Future agents can drift into paper/live/L2 work before the foundation is honest and testable.

---

## 3. Scope

### In scope

#### 3.1 Documentation truth alignment

Update the Nautilus status docs so they match current code and archived SDD evidence:

- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`
- `docs/NAUTILUS_BACKTESTER_USAGE.md`
- relevant short status block in `CLAUDE.md` if needed

The docs must clearly state:

- `nautilus_trade_fill` is functional and event-ledger-backed;
- `compat_fixed_slippage` remains default/backward-compatible for now;
- cache results are screening unless promoted by fresh replay;
- paper/live same-path is still pending;
- `nautilus_l2_fill` remains blocked until L2/depth fill modeling exists.

#### 3.2 Fidelity gate summary hardening

Improve `scripts/run_fidelity_gates.py` and `scripts/run_backtest_nautilus.py` gate-status handling so a wrong-environment summary cannot masquerade as a valid failed fidelity gate.

The summary should include enough metadata to determine whether it came from a valid Nautilus-capable environment:

- `python_executable`
- `python_version`
- `nautilus_trader_available`
- `nautilus_trader_version` when available
- `generated_at_utc`
- `cwd`
- command and return code

`get_gate_status()` should treat summaries without valid Nautilus metadata as `untested` with a warning field, not as authoritative failed gates.

#### 3.3 Result classification

Introduce a consistent result classification contract for Nautilus backtests:

| Class | Meaning |
|-------|---------|
| `VALIDATED` | Fresh Nautilus replay with acceptable gates for final candidate validation |
| `SCREENING` | Cache-based or accelerated run; useful for candidate discovery, not final edge proof |
| `EXPERIMENTAL` | Native/feature mode allowed but not fully promoted or parity-approved |
| `BLOCKED` | Requested mode/config cannot run safely |

This metadata should flow through:

- `metrics.json`
- API `/result`
- UI result badges/warnings
- reports where practical

#### 3.4 Cache semantics clarity

Clarify cache behavior without rewriting the cache architecture in this slice:

- UI/API should not imply cache equals validation.
- CLI/docs should distinguish:
  - `--use-nautilus-cache` = Nautilus-native screening path;
  - `--use-indicator-cache` = legacy cache bridge compatibility path.
- If UI exposes one generic cache checkbox, backend/result metadata must report the actual cache source and classify as `SCREENING`.

#### 3.5 Benchmark baseline

Add or document reproducible benchmark commands for current performance evaluation:

- compat fresh replay bounded smoke;
- native fresh replay bounded smoke;
- full-day native replay if practical;
- cache build/eval smoke;
- API/UI launch path smoke.

This slice records baseline procedure. It does not require meeting the final mass-screening performance target.

---

## 4. Out of Scope

This change explicitly does **not** implement:

- paper/live same-path rewrite;
- Binance testnet or real execution client;
- `nautilus_l2_fill` or queue-position modeling;
- full Nautilus cache architecture replacement;
- changing default execution mode to `nautilus_trade_fill`;
- multi-strategy portfolio simulation;
- frontend redesign beyond labels/badges/warnings needed for clarity.

These become follow-up SDD changes after this foundation is verified.

---

## 5. Affected Areas

| Area | Expected impact |
|------|-----------------|
| `scripts/run_fidelity_gates.py` | Add environment metadata and summary semantics |
| `scripts/run_backtest_nautilus.py` | Harden `get_gate_status()`, add result classification metadata |
| `backend_nautilus/api/backtest_routes.py` | Pass through/result metadata clarity; possibly cache flag naming/metadata |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Render result class, gate status, cache source warnings |
| `docs/*NAUTILUS*` | Truth/status alignment |
| `backend_nautilus/tests/*` | Tests for gate summary and metadata behavior |
| `CLAUDE.md` | Only if short project status needs correction |

Legacy `backend/` should not be changed except already-existing router integration remains untouched.

---

## 6. Fidelity Impact

This change is fidelity-positive and should not alter trading decisions.

Expected behavior:

- No indicator math changes.
- No strategy evaluation changes.
- No fill model changes.
- No time-source changes in decision paths.
- Metadata/reporting changes only, plus gate status hardening.

Any benchmark code must use wall-clock only for measurement/reporting, never for strategy decisions.

---

## 7. Rollback Plan

Rollback is straightforward:

1. Revert edits to `scripts/run_fidelity_gates.py` and `scripts/run_backtest_nautilus.py`.
2. Revert metadata passthrough/UI badge changes.
3. Revert docs updates if needed.
4. Delete newly added tests if they only target the reverted behavior.

Because this slice should not alter execution math or order/fill logic, rollback should not affect persisted backtest outputs beyond metadata fields.

---

## 8. Acceptance Criteria

| ID | Criterion |
|----|-----------|
| AC1 | Docs contain a current status matrix for Nautilus migration: done/partial/pending/blocked |
| AC2 | Gate summary includes Python/Nautilus environment metadata |
| AC3 | `get_gate_status()` treats wrong-env/no-Nautilus summaries as `untested`, not authoritative failed gates |
| AC4 | Valid failed gates still hard-block native mode |
| AC5 | Missing summary still means `untested` with explicit metadata |
| AC6 | `metrics.json` contains a result classification field for Nautilus runs |
| AC7 | Cache-based runs are classified as `SCREENING` |
| AC8 | Fresh compat/native runs are not mislabeled as cache screening |
| AC9 | API `/result` surfaces result class, execution mode, gate status, actor plan, and cache stats |
| AC10 | UI renders result class/cache/native warnings clearly |
| AC11 | Tests cover gate summary hardening and result metadata behavior |
| AC12 | Existing API tests still pass |
| AC13 | Nautilus fidelity gates pass with the Nautilus venv |

---

## 9. Verification Commands

Minimum expected commands after implementation:

```bash
# API tests
python -m pytest backend_nautilus/tests/test_api_backtest.py -q

# Gate summary and CLI metadata tests
python -m pytest backend_nautilus/tests/test_run_fidelity_gates.py backend_nautilus/tests/test_run_backtest_nautilus.py -q

# Nautilus fidelity gates, correct environment
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py
```

Optional targeted smoke:

```bash
# Compat fresh smoke
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --max-ticks 10000 \
  --execution-mode compat_fixed_slippage \
  --progress

# Native fresh smoke
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --max-ticks 10000 \
  --execution-mode nautilus_trade_fill \
  --force-native \
  --progress
```

No build command should be run.

---

## 10. Follow-up SDD Changes

After this foundation is archived, continue with these separate changes:

1. `complete-nautilus-cache-consolidation-and-screening-benchmarks`
2. `complete-nautilus-paper-live-same-path`
3. `complete-nautilus-ui-e2e-validation`
4. `complete-nautilus-testnet-real-readiness`
5. `complete-nautilus-l2-depth-fill-model`

---

## 11. Recommendation

Proceed to `spec` for this foundation slice.

Keep implementation small and metadata-focused. Do not promote native default, rewrite paper/live, or implement L2 fills in this change.
