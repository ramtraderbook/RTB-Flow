# Tasks: p2a-cvd-hidden-divergence

Spec: `specs/cvd-hidden-divergence/spec.md` · Design: `design.md` (authoritative)

## Review Workload Forecast

Design estimates ~350-420 changed lines (both engines + `CVDSnapshot` wiring tax + full
parity suite + all-5-TF catalog). This likely exceeds the 400-line default review budget.
**Default to `size:exception` for a single PR** rather than trimming TF coverage — TF
coverage is explicitly LOCKED in the design (mirrors regular's 5m/15m/1h/4h/1D) and must
NOT be reduced to fit a size budget. If actual diff comes in under 400 lines, drop the
exception label at PR time; do not pre-emptively split work in a way that risks
`check_divergence()` and `check_divergence_hidden()` landing in different PRs (parity spec
requires both together).

---

## 1. Extract `_find_pivots()` helper (both engines, byte-identical)

- [x] 1.1 In `backend/indicators/orderflow/cvd.py`, extract the existing min/max pivot-scan
      list comprehensions from `check_divergence()` (~lines 70-74) into a new method
      `_find_pivots(prices) -> (min_indices, max_indices)`. Verbatim move — no logic
      change. Update `check_divergence()` to call `_find_pivots()` and use the returned
      tuples in place of its inline scans.
      — Satisfies spec: "Regular divergence outputs remain byte-for-byte unchanged".
- [x] 1.2 Apply the **identical** edit to `backend_nautilus/indicators/orderflow/cvd.py`
      (~lines 73-77). The two files are byte-for-byte mirrors today — diff the two
      `_find_pivots()` additions and the two updated `check_divergence()` bodies to confirm
      they match exactly.
- [x] 1.3 Regression test: capture `check_divergence()` output (all 5 TFs, on the existing
      test fixtures already used for regular divergence in each engine's test suite)
      **before** the extract, then assert identical output **after** the extract. Do this
      for both `backend/tests/` and `backend_nautilus/tests/`.
      — Satisfies spec scenario: "Regular divergence regression — identical output
      before/after refactor". Blocks all downstream tasks — do not proceed to hidden logic
      until this passes.

*Sequential — 1.2 and 1.3 depend on 1.1's exact shape (identical edit target).*

## 2. Add `check_divergence_hidden()` (both engines)

- [x] 2.1 In `backend/indicators/orderflow/cvd.py`, add `check_divergence_hidden(timeframe)`
      after `check_divergence()` (~line 97), reusing `_find_pivots()` from task 1:
      - BULLISH: last two `min_indices` `i1 < i2` where `prices[i2] > prices[i1]` (price
        Higher Low) AND `cvds[i2] < cvds[i1]` (CVD Lower Low).
      - BEARISH (checked only when bullish branch returned `None`): last two `max_indices`
        `i1 < i2` where `prices[i2] < prices[i1]` (price Lower High) AND
        `cvds[i2] > cvds[i1]` (CVD Higher High).
      - `bars_ago = len(last_10) - 1 - i2` when a direction is found; `strength = "STRONG"`
        if `bars_ago <= 2` else `"WEAK"`.
      - Warmup (`len(bars) < 10`) → `{divergence: None, bars_ago: 0, strength: None}`.
      - Insufficient pivots (`< 2` in the relevant list) → `divergence: None`,
        `strength: None`, `bars_ago: 0`.
      - Return shape mirrors `check_divergence()`: `{"divergence", "bars_ago", "strength"}`.
      — Satisfies spec: "Hidden bullish divergence detection", "Hidden bearish divergence
      detection", "Hidden divergence is the mirror of regular, not its negation",
      "Strength and bars_ago mirror regular semantics exactly", "Warmup and
      insufficient-pivot contract".
- [x] 2.2 Apply the **identical** `check_divergence_hidden()` addition to
      `backend_nautilus/indicators/orderflow/cvd.py` (~after line 100).
- [x] 2.3 No `time.monotonic()` / `datetime.now()` introduced; method reads only the
      existing bar-close `_history` deque (same source `check_divergence()` reads).
      — Satisfies spec: "Sim-time determinism, no wall-clock".

*Sequential after Section 1. 2.1/2.2 are the identical-edit pair — do together, diff to confirm parity.*

## 3. Publish 3 new keys per TF, both engines (all 5 TFs: 5m/15m/1h/4h/1D)

- [x] 3.1 `backend/indicators/orderflow/cvd.py` — in `get_all_indicators()` (~lines
      211-213), for each TF in `TIMEFRAMES`, call `check_divergence_hidden(tf)` and add
      `cvd_divergence_hidden_{tf}`, `cvd_divergence_hidden_{tf}_strength`,
      `cvd_divergence_hidden_{tf}_bars_ago` to the returned dict (mirroring how regular's 3
      keys are added).
- [x] 3.2 Verify only, no edit: `backend/indicators/orderflow/module.py` (~lines 657-659)
      dict-loop (`for k, v in cvd_indicators.items(): self._set(...)`) auto-publishes the 3
      new keys with no extra wiring. Confirm by reading the loop and confirming it iterates
      the full dict without a hardcoded key allowlist.
- [x] 3.3 `backend_nautilus/indicators/orderflow/cvd.py` — identical `get_all_indicators()`
      edit as 3.1 (~lines 214-216).
- [x] 3.4 `backend_nautilus/indicators/orderflow/cvd_actor.py` — add 3 new fields to
      `CVDSnapshot.__new__` (~lines 173-199): `cvd_divergence_hidden_{tf}`,
      `_strength`, `_bars_ago` per TF (or the per-TF field pattern the existing snapshot
      already uses for regular divergence — mirror it exactly). Wire the 3 new
      `instance.*` assignments and, in `on_bar` (~lines 411-424), pass the 3 new kwargs
      pulled from `all_ind[f"cvd_divergence_hidden_{tf}..."]` for every TF.
      **Do not skip this file** — omitting it is the exact defect the spec's "CVDSnapshot
      omission in one Nautilus file is caught" scenario targets.
- [x] 3.5 `backend_nautilus/registry/adapter.py` — in `set_snapshot()` (~lines 20-35), add
      the 3 new `self._store[...] = snapshot.*` lines per TF forwarding the new
      `CVDSnapshot` fields into the flat registry. Update the docstring/comment counting
      published keys ("8" → "11 keys" per TF, or the equivalent count already documented).
      **Do not skip this file** — same defect risk as 3.4.
      — Satisfies spec: "Both engines publish identical hidden divergence keys",
      "Publication scope mirrors regular's timeframe coverage".

*3.1+3.2 sequential (Legacy pair). 3.3, then 3.4, then 3.5 are strictly sequential — each Nautilus file depends on the previous one's field/kwarg names existing. Legacy (3.1-3.2) and Nautilus (3.3-3.5) chains can run in parallel with each other since they touch disjoint files.*

## 4. Tests

- [x] 4.1 Regular-unchanged regression test (both engines) — already covered by task 1.3;
      confirm it stays green after tasks 2-3 land (no incidental behavior change to
      `check_divergence()` from adding the hidden sibling).
- [x] 4.2 Hidden BULLISH/BEARISH unit tests, both engines: synthetic pivot fixtures where
      **regular returns `None`** (price HL + CVD LL, or price LH + CVD HH) to prove hidden
      fires independently of regular. Cover both the bullish-first-checked and
      bearish-only-when-bullish-None precedence order.
      — Satisfies spec scenario: "Same bar window can independently satisfy regular and
      hidden checks".
- [x] 4.3 Strength/bars_ago unit tests: `bars_ago <= 2` → `STRONG`; `bars_ago > 2` → `WEAK`;
      no-hidden-divergence-found → `bars_ago == 0` and `strength is None`.
- [x] 4.4 Warmup/insufficient-pivot unit tests: `< 10` closed bars → all 3 hidden keys at
      their `None`/`0` defaults; `< 2` local minima AND `< 2` local maxima with `>= 10` bars
      → `cvd_divergence_hidden_{tf} is None`.
- [x] 4.5 Cross-engine parity: extend `test_cvd_parity.py` to assert Legacy
      `get_all_indicators()` keys == Nautilus `RegistryAdapter._store` keys+values,
      including the 3 new keys × 5 TFs (presence AND value equality), on identical replay
      input. This test is the enforcement mechanism for task 3.4/3.5 completeness — a
      missing Nautilus wiring site must fail this test, not just be caught by review.
      — Satisfies spec scenario: "CVDSnapshot omission in one Nautilus file is caught".
- [x] 4.6 Confirm `test_backtest_determinism.py` (or the Nautilus-side determinism
      equivalent) stays green with hidden divergence keys included — same aggTrades
      replayed twice produces bit-exact hidden key values.
      — Satisfies spec: "Identical replay produces identical hidden divergence output".
      NOTE: added a scoped determinism unit test (`TestHiddenDivergenceDeterminism` in
      `backend_nautilus/tests/test_cvd_divergence_hidden.py`) rather than editing the heavy
      full-backtest `test_backtest_determinism.py` (subprocess-based, strategy-file-driven,
      not CVD-key-specific) — same sim-time-only guarantee, narrower/faster scope. No new
      time source was introduced in `cvd.py`/`cvd_actor.py`, so the existing determinism
      suite's assumptions are structurally unaffected.

*4.2/4.3/4.4 can be written in parallel (independent fixtures) once Section 2 lands. 4.5 depends on Section 3 fully landing (both engines wired). 4.6 depends on 4.5.*

## 5. Catalog

- [x] 5.1 Add hidden-family entries to `backend/llm/semantic_catalog.yaml` mirroring the
      existing regular `cvd_divergence` entries at all 5 TF blocks (lines ~783, 851, 919,
      987, 1055 per design), with `requires_context: [cvd_{tf}]`. Full 5-TF catalog
      coverage per spec ("Catalog exposure ... MAY be scoped to a TF subset if needed to
      respect the 400-line review budget" — but design LOCKS full coverage; prefer
      `size:exception` over trimming, per Review Workload Forecast above).

## 6. Docs

- [x] 6.1 Add a Cribado cache rebuild note (in this change's notes or the relevant doc
      section referenced by `docs/NAUTILUS_BACKTESTER_USAGE.md:619-623`) stating that
      editing `backend_nautilus/.../cvd.py` + `cvd_actor.py` changes `code_hash`, so
      `scripts/build_cache_nautilus.py` must be re-run before trusting Cribado screening
      runs that reference the new `cvd_divergence_hidden_*` keys.

## 7. Reference YAML (design-listed artifact)

- [x] 7.1 Create `backend/signals/strategies/p2_cvd_hidden_divergence_reference.yaml` as a
      disabled reference strategy (`enabled: false`, comment noting "not tuned/backtested")
      demonstrating the new keys, per design's File Changes table.

---

## Dependency Summary

- Section 1 blocks Section 2 blocks Section 3.
- Section 3's Legacy chain (3.1-3.2) and Nautilus chain (3.3-3.5) are parallel-safe with
  each other, not internally.
- Section 4 tests depend on their corresponding implementation sections (4.1→1, 4.2-4.4→2,
  4.5-4.6→3 complete on both engines).
- Sections 5, 6, 7 are independent of each other and of Section 4; may run in parallel once
  Section 3 lands.
