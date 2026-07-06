# Apply Progress: Module 3.0 Forensic Audit + Hardening

Status: complete (pre-JD).

## Files changed

- `backend/llm/semantic_catalog.yaml` — removed 14 `funding_*`/`net_*` entries (141 lines) + breadcrumb.
- `tests/test_funding_net_removed_from_catalog.py` — new (finding #1 lock).
- `tests/test_role_hint_audit.py` — dropped removed `net_divergence` from the reclassified list.
- `backend_nautilus/tests/test_oi_polling_live.py` — corrected trend enum (`up/down`→`rising/falling`).
- `backend_nautilus/tests/test_vwap_cross_engine_parity.py` — new (finding #2, VWAP).
- `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` — new (finding #2, VP).
- `openspec/changes/module-30-audit-hardening/`.

## Notes

- No production indicator logic changed. Slice 1 is a catalog-honesty removal
  (funding/net were already dead — this stops advertising them). Slice 2 is
  test-only (locks the previously-unverified Legacy↔Nautilus invariant); both
  cross-engine tests PASS byte-identical, proving no numeric drift in the core
  VWAP/VP paths (the drift the audit flagged was a Legacy `datetime.now()`
  fallback reachable only at `ts=0`, not a value divergence).
- The cross-engine tests set `BINANCE_API_KEY/SECRET` via `os.environ.setdefault`
  at import time (Legacy imports pull `backend.config` Settings).

## Test evidence

```text
pytest test_funding_net_removed_from_catalog.py test_catalog_serialize.py \
       test_role_hint_audit.py test_oi_polling_live.py \
       test_vwap_cross_engine_parity.py test_volume_profile_cross_engine_parity.py -q
-> all pass (funding/net removal + OI fix + 2 cross-engine parity)
```

## Judgment Day (2 blind judges + risk)

All three: catalog removal correct + cross-engine tests rigorous (Sonnet mutation-
tested the VWAP one — ×1.1 on Legacy variance → failed correctly). But the removal
was **incomplete** — the silent-dead surface was reachable via other generator
consumers the catalog removal didn't touch:
- **prompt_builder.py:1725** — LLM coaching text recommended `net_ls_ratio`. Removed.
- **archetypes.py:513** — `net_percentile_7d` few-shot example (broke `test_archetypes`,
  Fable C1). Removed.
- **combinator.py:70,713-729,787-790** — AUTO/Manual generator hardcoded
  `net_divergence.signal` (required!) + net_trend/ls_ratio/percentile + funding_direction.
  Removed.
- **coverage_matrix.py:39-40** — marked funding/net `"ready"`, contradicting the finding.
  Notes clarified (feed NOT wired → None; status left `"ready"` = port-accurate, the
  2 port-status tests assert it).
- **Framing (risk WARNING)**: corrected the "None everywhere" claim — funding/net are
  dead in the CANONICAL NAUTILUS engine (Legacy feeds them, but the Generator screens
  on Nautilus Cribado). Scoped in proposal + catalog breadcrumb + test docstring.
- MINOR: added `next_funding_` to the regression-lock prefixes; fixed the fixture date
  comment (2026-02-26, not 03-10); trimmed the stale role_hint docstring.

Post-JD: 82 passed (catalog + archetypes + coverage_matrix + OI + 2 cross-engine + role_hint).

## Backlog persisted

The remaining ~10 findings (VWAP variance cancellation, emit_bars exception
swallow, OI 24h warmup divergence, naked_vpocs_daily 4h/1D conflation, OHLCV
warmup-seed unpublished, Legacy wall-clock fallbacks, funding/net feed wiring)
are recorded in Engram (`indicators/module-30-audit`) for prioritized follow-up.
