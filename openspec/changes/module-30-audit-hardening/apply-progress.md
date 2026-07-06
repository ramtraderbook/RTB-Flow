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

## Backlog persisted

The remaining ~10 findings (VWAP variance cancellation, emit_bars exception
swallow, OI 24h warmup divergence, naked_vpocs_daily 4h/1D conflation, OHLCV
warmup-seed unpublished, Legacy wall-clock fallbacks, funding/net feed wiring)
are recorded in Engram (`indicators/module-30-audit`) for prioritized follow-up.
