# Exploration — p2b-cvd-divergence-confluence (confluence slice)

> Confluence-relevant slice of the shared P2 exploration (engram
> `sdd/p2-orderflow-context/explore`, #2767). P2a (hidden divergence) has SHIPPED;
> P2c (profile shape) is out of scope. This slice covers ONLY the multi-TF
> confluence aggregation.

## Base state (verified in worktree C:/Users/ramir/p2bwt)

Branch `feat/p2b-cvd-divergence-confluence` off origin/master with P0+P1+p2a merged.
Both per-TF divergence families already published for 5 TFs:
- `cvd_divergence_{tf}` (REGULAR: `"BULLISH"|"BEARISH"|None`) — P0/P1.
- `cvd_divergence_hidden_{tf}` (HIDDEN: same shape) — p2a.

Confirmed present:
- `backend_nautilus/indicators/orderflow/cvd.py:271-276` — `get_all_indicators()`
  emits both regular + hidden divergence keys (+`_bars_ago`/`_strength`).
- `backend_nautilus/registry/adapter.py:34-39` — `set_snapshot()` explodes both
  families into the flat registry store.

## Where to compute confluence

- **No cross-TF aggregation actor exists.** Every Nautilus actor is per-domain/per-TF
  and writes into ONE shared `RegistryAdapter` (flat dict, `adapter.py:5-18`;
  `.get(key)` reachable by any actor holding the reference).
- **Precedent for a producer reading across keys/TFs it already published, within its
  own cycle:** Legacy `backend/indicators/orderflow/module.py:614-625` — `level_rejection`
  reads `naked_vpoc_nearest_*` + `vwap_session` from the same shared registry
  (cross-module, cross-TF read).
- **Recommended home:**
  - Nautilus — inside `CVDActor.on_bar` (`cvd_actor.py:400-440`), immediately AFTER
    `self._registry.set_snapshot(tf, snapshot)` (line 436). Read
    `self._registry.get(f"cvd_divergence_{t}")` and `..._hidden_{t}` for
    `t in [15m,1h,4h]`, compute the 2 booleans, `self._registry.set(<bool_key>, val)`.
  - Legacy — inside `OrderFlowModule._update_period_indicators` (`module.py:627+`),
    after per-TF divergence keys are published (auto dict-loop publish).

## Publish path — SIMPLER than p2a (favorable)

The 2 new keys are **non-timeframe-suffixed scalar booleans** (one each, not per-TF).
They do NOT flow through `CVDSnapshot` / `set_snapshot()`, so — unlike p2a — there is
**no snapshot-class signature edit**. Nautilus publishes them with a direct
`registry.set("cvd_divergence_bullish_confluence", …)` call in `on_bar`. Legacy adds
them to the returned indicator dict (auto-published by the module loop).

Wiring cost: `cvd.py` (both engines, helper + 2 keys) + `cvd_actor.py` (2 `set` calls
after `set_snapshot`). No `adapter.py` `set_snapshot` change required.

## Confluence rule (LOCKED by orchestrator)

For a direction D in {BULLISH, BEARISH}: count a TF `t ∈ [15m,1h,4h]` if
`cvd_divergence_{t} == D` **OR** `cvd_divergence_hidden_{t} == D` (per-TF OR — a TF
counts once even if BOTH regular and hidden fire). Confluence True iff count ≥ 2 of 3.

## Warmup / None discipline (OPEN DECISION — see proposal)

- Steady state, all 3 TFs warmed, < 2 show D → `False` (a real "no confluence").
- Warmup: if a source TF hasn't warmed its own `check_divergence` (10-bar guard),
  `registry.get` returns `None` for it. Exploration recommends the confluence result be
  `None` (indeterminate), NOT a false `False` — mirrors P1b `_reclaim` precedent
  ("None until enough observations, never false-fire on first observation").
- Monotonic reconciliation (recommended): if ≥ 2 non-None reads already match D → True
  regardless of the third; else if any read is None → None; else → False.
- Sim-time only: no new timers/wall-clock. Booleans are a pure function of already
  published bar-close-driven divergence state; deterministic within the eval cycle.
  Staleness = freshness of the LAST of the 3 TFs to close a bar (same class as any
  per-bar snapshot indicator).

## Catalog + reference YAML precedent

- `backend/llm/semantic_catalog.yaml` — extend the `cvd_divergence` / `orderflow_reversal`
  family. Confluence entries are self-referencing scalar booleans (`requires_context`
  should list the per-TF sources `cvd_divergence_{15m,1h,4h}` + hidden).
- Reference/disabled YAML precedent: `p1b_vwap_session_reclaim_reference.yaml`
  (`enabled: false`, one `required_conditions` block, explicit "not tuned / not
  backtested for edge"). Mirror as `p2b_cvd_confluence_reference.yaml`.

## Cribado cache rebuild

Touching `backend_nautilus/indicators/orderflow/cvd.py` (+ `cvd_actor.py`) changes
`code_hash` (`docs/NAUTILUS_BACKTESTER_USAGE.md:619-623`). Any Cribado cache built
before merge must be rebuilt via `scripts/build_cache_nautilus.py` before trusting
screening runs referencing the new keys. Follow-up, not a blocker.

## Size estimate (from shared exploration)

Confluence booleans total ~130-200 changed lines (calc x2 engines ~40-60, actor
wiring ~20-30, tests parity+fidelity+unit ~50-80, catalog + ref YAML ~20-30).
Comfortably under the 400-line review budget.
