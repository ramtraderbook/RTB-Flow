# Exploration — p2a-cvd-hidden-divergence

> Persisted from the SHARED P2 engram exploration (`sdd/p2-orderflow-context/explore`,
> obs #2767). The explore agent had no Write tool. This file keeps ONLY the
> CVD-hidden-divergence-relevant slice. Confluence booleans (p2b) and profile-shape
> regime (p2c) are separate later changes and are intentionally trimmed to their
> boundary notes.

Worktree: `C:/Users/ramir/p2wt` (branch `feat/p2a-cvd-hidden-divergence`, based on
origin/master with P0 + P1 merged). Read/write ONLY in this worktree.

## 1. `check_divergence()` structure (reusable)

`backend/indicators/orderflow/cvd.py:55-97`, byte-identical mirror
`backend_nautilus/indicators/orderflow/cvd.py:58-100`. Over `last_10 = bars[-10:]`
(bars = closed-bar history, deque `CVD_HISTORY_BARS[tf]`-sized):

- `min_indices` / `max_indices`: strict local pivots
  (`prices[i] < prices[i-1] and prices[i] < prices[i+1]`, mirror for max),
  scanned once, index range `1..len-2`.
- Regular BULLISH: last two minima, `prices[i2] < prices[i1] and cvds[i2] > cvds[i1]`
  (price LL, CVD HL).
- Regular BEARISH: last two maxima, `prices[i2] > prices[i1] and cvds[i2] < cvds[i1]`
  (price HH, CVD LH).
- `bars_ago = len(last_10) - 1 - i2`; `strength = "STRONG" if bars_ago <= 2 else "WEAK"`.
- Warmup / `len(bars) < 10`: returns `{"divergence": None, "bars_ago": 0, "strength": None}`
  (NOTE the exact shape — `bars_ago` defaults to `0`, not `None`; `strength` to `None`).

**Hidden divergence is the mirrored comparison on the SAME pivot lists**:
- Hidden BULLISH (uptrend continuation): price Higher Low while CVD Lower Low →
  same `min_indices`, condition `prices[i2] > prices[i1] and cvds[i2] < cvds[i1]`.
- Hidden BEARISH (downtrend continuation): price Lower High while CVD Higher High →
  same `max_indices`, condition `prices[i2] < prices[i1] and cvds[i2] > cvds[i1]`.

Recommendation: factor pivot-finding into a small shared helper
(`_find_pivots(prices) -> (min_indices, max_indices)`) reused by BOTH
`check_divergence()` (unchanged output, zero regression risk) and a NEW sibling
method `check_divergence_hidden(timeframe) -> dict` returning the SAME shape
(`{"divergence": "BULLISH"|"BEARISH"|None, "bars_ago": int, "strength": "STRONG"|"WEAK"|None}`).
Extending, not modifying, `check_divergence`'s return contract avoids any risk to
existing regular-divergence consumers (YAML `cvd_divergence_reversal_long.yaml`,
catalog entries at `semantic_catalog.yaml:783-883`). Same 10-bar warmup guard
applies (reuse via the shared helper, don't duplicate guard logic).

## 2. CVD both-engine parity — DIVERGENCE FROM P1's dict-loop pattern

Unlike VWAP/VP (auto-publish via generic `for key, val in all_ind.items(): registry.set(...)`
loop, e.g. `volume_profile_actor.py:183-185`), **CVD uses an explicit named-field
snapshot class** (`CVDSnapshot` in
`backend_nautilus/indicators/orderflow/cvd_actor.py:166-205`), constructed field-by-field
in `CVDActor.on_bar` (`cvd_actor.py:394-431`) and exploded key-by-key in
`RegistryAdapter.set_snapshot` (`backend_nautilus/registry/adapter.py:20-35`, currently
8 flat keys per TF).

**Adding `cvd_divergence_hidden_{tf}` (+`_bars_ago` +`_strength`) requires editing
THREE Nautilus-side files, not zero:**
1. `cvd.py` (both engines) — new `check_divergence_hidden` method + 3 new keys in
   `get_all_indicators()`.
2. `cvd_actor.py` — `CVDSnapshot` signature +3 params, `on_bar` +3 kwargs sourced from
   `all_ind[f"cvd_divergence_hidden_{tf}"]` etc.
3. `registry/adapter.py` — `set_snapshot()` +3 explicit `self._store[...] = snapshot....`
   lines.

Plus the Legacy path: `backend/indicators/orderflow/cvd.py` + the
`backend/indicators/orderflow/module.py` publish site. Legacy and Nautilus MUST publish
IDENTICAL flat keys (cross-engine parity test).

## 3. Warmup / None discipline

- Hidden divergence: `None` divergence direction (not `0`/`False`) until the
  `len(bars) < 10` guard passes — identical guard to regular, same shared helper.
  `bars_ago`/`strength` mirror regular's defaults exactly (`bars_ago=0`, `strength=None`
  when no divergence).
- Sim-time only: no new timers/wall-clock touched — hidden divergence reads the SAME
  bar-close-driven history state regular divergence already reads (sim-time via
  `_last_ts_s` chain, unchanged). No `MissingSimTimeError` surface expands.

## 4. Catalog + reference YAML (P0/P1 precedent)

`backend/llm/semantic_catalog.yaml` has an existing `cvd_divergence_{tf}` family per TF
(`orderflow_reversal`, e.g. `:783-883`). New hidden keys extend this SAME family with
matching `name`/`horizon`/`family`/`role_hint`/`requires_context` blocks (hidden
divergence sets `requires_context: [cvd_{tf}]`, same as regular). P0 fixed a
description-precedence rule for catalog entries — follow it.

Reference/disabled-YAML precedent: `p1b_vwap_session_reclaim_reference.yaml`
(`enabled: false`, single `required_conditions` block demonstrating ONE new key,
explicit "not tuned, not backtested for edge" description) — same shape recommended for
a `p2_cvd_hidden_divergence_reference.yaml`.

## 5. Cribado cache rebuild implication

Touching `backend_nautilus/indicators/orderflow/cvd.py` + `cvd_actor.py` changes
`code_hash` (`docs/NAUTILUS_BACKTESTER_USAGE.md:619-623`). Any Cribado cache built before
this change must be rebuilt via `scripts/build_cache_nautilus.py` before trusting
screening runs referencing the new keys — documented follow-up, not a blocker (same
posture as P1b).

## 6. Scope judgment — p2a boundary

From the shared exploration's estimate, CVD hidden divergence ALONE:

| Piece | Calculator (x2 engines) | Actor/adapter wiring | Tests | Catalog + ref YAML | Total |
|---|---|---|---|---|---|
| CVD hidden divergence | ~150-180 | ~30-40 (CVDSnapshot+on_bar+adapter + legacy module.py) | ~150-200 | ~60-100 (subset of TFs) | **~350-420** |

CVD hidden divergence risks brushing/exceeding the 400-line review budget once the
snapshot-class wiring tax (absent for VWAP/VP) and full parity-test suite are counted.
Mitigation: scope catalog to the highest-value TFs, not all 5, and be ready to declare a
`size:exception` if catalog coverage pushes over.

**OUT OF SCOPE here (separate changes):**
- p2b `cvd-divergence-confluence`: confluence booleans, hard sequencing dependency on the
  `cvd_divergence_hidden_{tf}` keys this change introduces.
- p2c `profile-shape-regime`: independent (different module/actor pattern).
