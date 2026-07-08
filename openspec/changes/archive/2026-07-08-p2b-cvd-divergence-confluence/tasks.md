# Tasks: CVD Divergence Multi-TF Confluence

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~130-200 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full change (pure fn, dual wiring, catalog, tests, docs) | PR 1 | Small aggregation-only diff, single logical unit, no split needed |

## Phase 1: Pure Function (Foundation)

- [x] 1.1 In `backend/indicators/orderflow/cvd.py`, add `CONFLUENCE_TFS = ("15m", "1h", "4h")` and pure `divergence_confluence(regular: dict, hidden: dict, tfs=CONFLUENCE_TFS) -> tuple[bool, bool]` per design Interfaces/Contracts (OR per TF, `None` contributes to neither, `>= 2` threshold, returns `(bullish, bearish)`).
- [x] 1.2 In `backend_nautilus/indicators/orderflow/cvd.py`, add the byte-identical `CONFLUENCE_TFS` + `divergence_confluence()` (parity twin — copy verbatim from 1.1).

## Phase 2: Wiring (Legacy + Nautilus)

- [x] 2.1 In `backend/indicators/orderflow/module.py`, inside `_update_period_indicators`, right after the existing `if need_cvd:` publish block (~L655-659): read `cvd_divergence_{tf}` / `cvd_divergence_hidden_{tf}` for `CONFLUENCE_TFS` from `self.registry.get("orderflow", ...)` (precedent `module.py:614-625`), call `divergence_confluence()`, then `self._set("cvd_divergence_bullish_confluence", bullish)` and `self._set("cvd_divergence_bearish_confluence", bearish)` — global scalars, no `timeframe=` kwarg. Gate under `need_cvd`.
- [x] 2.2 In `backend_nautilus/indicators/orderflow/cvd_actor.py`, in `on_bar` right after `self._registry.set_snapshot(tf, snapshot)` (~L436): read the 6 per-TF regular/hidden keys via `self._registry.get(...)` for `CONFLUENCE_TFS`, call `divergence_confluence()`, then `self._registry.set("cvd_divergence_bullish_confluence", bullish)` and `self._registry.set("cvd_divergence_bearish_confluence", bearish)`. No `CVDSnapshot` field, no `adapter.py` edit.

## Phase 3: Family Validity Check

- [x] 3.1 In `backend/signals/semantic_validator.py`, verify `orderflow_event` is present in `VALID_FAMILIES` (confirmed present at line 52 — no code change required). Verify no archetype selector requires `orderflow_event` to be absent or auto-selects it into a directional thesis (grep archetype definitions for `orderflow_event` usage; confirm neutral/manual-only).

## Phase 4: Catalog

- [x] 4.1 In `backend/llm/semantic_catalog.yaml`, add entry for `cvd_divergence_bullish_confluence`: `family: orderflow_event`, `role_hint: filter`, `data_type: bool`, `requires_context` listing the 6 source keys (`cvd_divergence_15m`, `cvd_divergence_hidden_15m`, `cvd_divergence_1h`, `cvd_divergence_hidden_1h`, `cvd_divergence_4h`, `cvd_divergence_hidden_4h`).
- [x] 4.2 Add mirrored entry for `cvd_divergence_bearish_confluence` (same family/role_hint/data_type/requires_context).

## Phase 5: Reference Strategy (documented in design, not core logic)

- [x] 5.1 Create `backend/signals/strategies/p2b_cvd_confluence_reference.yaml` with `enabled: false`, one `required_conditions` entry referencing `cvd_divergence_bullish_confluence`, and a comment noting "not tuned / not backtested — reference only."

## Phase 6: Testing

- [x] 6.1 Add unit tests for `divergence_confluence()` (both cvd.py copies, or a shared parity test file): exactly-2-TFs mixed regular/hidden → `(True, ...)`; only 1 TF → `False`; all 6 inputs `None` → `(False, False)`; one TF with BOTH regular AND hidden `"BULLISH"` counts once (alone → `False`); bearish mirror of each bullish case; determinism (calling twice with same input returns identical tuple).
- [x] 6.2 Extend `backend_nautilus/tests/test_cvd_parity.py`: add the 2 new keys to the cross-engine parity assertions (Legacy `module.cvd` output vs Nautilus `cvd_actor` registry output) so equal per-TF inputs produce equal confluence outputs on both engines.
- [x] 6.3 Add/extend a parity-matrix test that imports both `divergence_confluence` implementations (Legacy + Nautilus) and asserts identical outputs over a matrix of representative regular/hidden input combinations (0, 1, 2, 3 matching TFs; mixed regular/hidden; all-None).
- [x] 6.4 Run existing `backend/tests/test_backtest_determinism.py` and confirm it stays green (no wall-clock/timer introduced by this change).
- [x] 6.5 Confirm per-TF `cvd_divergence_{tf}` / `cvd_divergence_hidden_{tf}` and their `_strength`/`_bars_ago` fields are present, unchanged in value and type, in `get_all_indicators()` output after wiring (spec scenario "Per-TF keys unchanged after confluence is added").

## Phase 7: Docs / Cleanup

- [x] 7.1 Add a note (in this change's proposal/README or `docs/NAUTILUS_BACKTESTER_USAGE.md` Cribado section, whichever the repo convention favors) that the Cribado cache must be rebuilt post-merge via `scripts/build_cache_nautilus.py` because the `cvd.py` edit changes `code_hash`.
