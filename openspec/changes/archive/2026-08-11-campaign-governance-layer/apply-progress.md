# Apply Progress: Campaign Governance Layer

## Priority-0 Verification Remediation

**Scope:** Priority-0 only. This record does not claim historical RED/GREEN evidence for phases 1–9. P0-A was genuinely redone under Strict TDD; P0-B/P0-C retain only their actual native-attempt evidence.

### Completed Tasks

- [x] P0-A.1 through P0-A.3 — exact loaded-byte identity, snapshot provenance, and paired candidate preflight.
- [x] P0-B.1 through P0-B.4 — candidate evidence, Testnet gate, approval links, and driver dispatch.
- [x] P0-C.1 through P0-C.4 — recursive report integrity, documentation, and focused verification.

### TDD Cycle Evidence

| Task | Test File / Layer | Safety Net | RED | GREEN | REFACTOR |
|---|---|---|---|---|---|
| P0-A.1 | `test_live_shutdown_persistence.py` / integration | 22 passed, 2 warnings; SHA `9d8dd617918d18b36363f0883f2530c033f3e087a8e53121b6d008a9ba77ba0a` | Genuine: 5 failed, 17 passed, 2 warnings after P0-A production revert; SHA `f072c18b4afbfc51004c72b59583e83324904c3a70a8138aecc359e8c988ef24` | 22 passed, 2 warnings; SHA `0053110ce776dd26aab125b284ee02333e65a710d745a134d84287aaa357ad0a` | No further source change needed; rerun 22 passed, 2 warnings; SHA `a4eb5f3e7cb5dcca2099ea72cb4401ca32a032ee27a615da92c9684b57872047` |
| P0-A.2 | `test_live_shutdown_persistence.py` / integration | Same P0-A safety net | Same genuine P0-A RED: loader and live consumer symbols absent | Same P0-A GREEN: immutable loader/threading behavior exercised by 22 passing tests | Same P0-A refactor verification |
| P0-A.3 | `test_live_shutdown_persistence.py` / integration | Same P0-A safety net | Same genuine P0-A RED: preflight symbol absent and call ordering assertion failed | Same P0-A GREEN: ownership/hash refusal and pre-`node.run()` ordering pass | Same P0-A refactor verification |
| P0-B.1 | `test_derive_mainnet_evidence.py` / unit | Native attempt recorded before P0-B implementation | Native RED coverage was authored and executed in the P0-B attempt; no synthetic/reconstructed hash claimed | 29 passed; current runtime SHA `21f2ddd6f6e4aa137bc5b8807273b3e429ce3cad741f4d26fea3bea39279a88f` | No refactor beyond native attempt; current focused rerun passed |
| P0-B.2 | `test_derive_mainnet_evidence.py` / unit | Same P0-B attempt | Native RED coverage recorded; no retrospective hash claimed | 29 passed; SHA `21f2ddd6f6e4aa137bc5b8807273b3e429ce3cad741f4d26fea3bea39279a88f` | Current focused rerun passed |
| P0-B.3 | `test_campaign_gate_verdicts.py` / integration | Native attempt recorded | Native RED preceded `ApprovedForRealGate` availability; historical output hash was not retained and is not fabricated | 25 passed, 93 deselected, 1 existing warning; SHA `9751d5f3279c5359f2e02a696dc61ca6812eba03c69df5f3be47b67840113e60` | Current focused rerun passed |
| P0-B.4 | `test_campaign_driver.py` / integration | Native attempt recorded | Actual native correction attempt; no RED hash claimed after prior memory-pressure timeout | 77 passed; SHA `7ad99d12b794e56e4715430495d6fb7e6b0e3df0a2ee95b60a0f855dc02b19fd` | Current focused rerun passed |
| P0-C.1 | `test_campaign_reporting.py` / integration | Native attempt recorded | Actual RED exposed missing Testnet reporting re-derivation; later parameterized drift RED exposed a misplaced helper block | 79 passed; SHA `9de280de9e337b1a1bfceb7a151a7d7ea1a632edcfe0973f17471d3db95006d4` | Current focused rerun passed |
| P0-C.2 | `test_campaign_reporting.py` / integration | Same P0-C attempt | Same native RED sequence; no historical output hash claimed | 79 passed; SHA `9de280de9e337b1a1bfceb7a151a7d7ea1a632edcfe0973f17471d3db95006d4` | Current focused rerun passed |
| P0-C.3 | reporting/gate tests + documentation / integration | Native attempt recorded | Native documentation/evidence tests were added with P0-C; no synthetic historical RED claimed | Reporting 79 passed; gate selector 25 passed, 93 deselected, 1 existing warning; SHA `9751d5f3279c5359f2e02a696dc61ca6812eba03c69df5f3be47b67840113e60` | No production refactor in this remediation |
| P0-C.4 | focused P0 suites / integration | Current sequential runtime evidence | Verification task; no new production RED applicable | P0-A 22, derive 29, gates 25/93 deselected, driver 77, reporting 79 all passed | N/A — verification-only task |

### Work Unit Evidence

| Work unit | Focused test command and result | Runtime harness | Rollback boundary |
|---|---|---|---|
| P0-A strict redo | `...python.exe -m pytest backend_nautilus/tests/test_live_shutdown_persistence.py -q` → RED: 5 failed/17 passed; GREEN and refactor: 22 passed/2 warnings | N/A — deterministic loader/snapshot fixtures; no live node, venue, order, or mainnet boundary was invoked | Revert only `backend_nautilus/signals/strategy_loader.py`, `backend_nautilus/signals/yaml_signal_strategy.py`, and `scripts/run_live_nautilus.py`; retain all P0-B/P0-C paths/tests/artifacts |
| P0-B retained evidence | derive → 29 passed; gate selector → 25 passed/93 deselected/1 warning; driver → 77 passed | N/A — offline fixtures only | Revert P0-B evidence/gate/driver paths without P0-A/P0-C changes |
| P0-C retained evidence | reporting → 79 passed | N/A — report artifact mutation fixtures only | Revert P0-C reporting/docs/tests without P0-A/P0-B changes |

### Exact P0-A Remediation Inputs

- Saved preimage patch: `C:/Users/Administrator/AppData/Local/Temp/2/opencode/p0-a-strict-redo-preimage.patch`
- Preimage SHA-256: `713ccec0143f6ccc442890769740214e91c4304bea26040b41b5ff1b903eea44`
- Production paths reverted to `HEAD` before RED: `backend_nautilus/signals/strategy_loader.py`, `backend_nautilus/signals/yaml_signal_strategy.py`, `scripts/run_live_nautilus.py`. The requested `backend_nautilus/signals/engine_runner.py` path does not exist; the actual tracked file is `backend_nautilus/backtest/engine_runner.py` and had no P0-A diff, so it was preserved.
- Reimplemented/reapplied paths: the same three production paths only. P0-B/P0-C code, tests, and artifacts were preserved.
- No lifecycle, build, mainnet, credentials, orders, migration, cache, delivery, or review command was run.
