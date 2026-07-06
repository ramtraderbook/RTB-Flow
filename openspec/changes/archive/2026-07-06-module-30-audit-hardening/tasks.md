# Tasks: Module 3.0 Forensic Audit + Hardening

## Slice 1 — funding/net silent-dead (finding #1)

- [x] 1.1 Audit: map all 10 Module 3.0 actors both engines + OSS checklist (5 agents).
- [x] 1.2 Confirm `seed_mark_events()/seed_events()` has no caller; keys advertised in catalog.
- [x] 1.3 Remove all `funding_*`/`net_*` catalog entries (+ breadcrumb).
- [x] 1.4 Regression test: `funding_*`/`net_*` absent from catalog; OI keys retained.
- [x] 1.5 Fix `test_role_hint_audit` (drop the now-removed `net_divergence`).
- [x] 1.6 Fix OI trend-enum false-green test (`up/down` → `rising/falling`).

## Slice 2 — cross-engine parity (finding #2 / systemic #1)

- [x] 2.1 Cross-engine parity test: VWAP session `VWAPMultiPeriod` (Legacy vs Nautilus, incl. bands).
- [x] 2.2 Cross-engine parity test: Volume Profile core (VPOC/VAH/VAL, Legacy vs Nautilus).
- [x] 2.3 Confirm both pass byte-identical (no numeric drift in core paths).

## Verification

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  tests/test_funding_net_removed_from_catalog.py \
  tests/test_catalog_serialize.py tests/test_role_hint_audit.py \
  backend_nautilus/tests/test_oi_polling_live.py \
  backend_nautilus/tests/test_vwap_cross_engine_parity.py \
  backend_nautilus/tests/test_volume_profile_cross_engine_parity.py -q
```
