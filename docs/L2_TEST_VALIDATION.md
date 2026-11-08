# Reproducible isolated L2 test validation

Run validation from a public-code checkout with its own home, temporary files and logs. Do not copy operating data, operator inputs, private configuration or installed dependencies into it. Reference the approved installed Nautilus environment instead. Keep the cache-build/other-suite guard enabled.

## Public prerequisites

The positive payload needs Python sources, committed fixtures, referenced documentation and strategy files, plus **`backend/llm/semantic_catalog.yaml`**. Catalog-dependent failures in a copy missing that public file are preparation failures, not evidence of a trading defect.

The staging collision test creates its own directory and sentinel under `tmp_path`. It must not depend on a pre-existing operator staging directory. Parity tests silence their harness loggers only during execution and restore their previous levels; collection must not alter another test's logging.

Warning tests capture their emitting logger explicitly at WARNING and preserve the exact warning count under both WARNING and CRITICAL parent levels. Non-verbose engine logging is unchanged. Funding-audit subprocess output is decoded explicitly as UTF-8 while preserving exact exit/stdout/stderr and input-integrity assertions.

Preserve generated scratch outputs separately before repeating a broad check; an empty directory left by a previous test must not be mistaken for historical market inputs. Never move operating data or committed fixtures to achieve this separation.

## Focused checks

In the prepared checkout, use its approved Nautilus Python:

```text
.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/test_actor_planner_walls.py backend_nautilus/tests/test_cache_l2_depth_exit_parity.py backend_nautilus/tests/test_l2_documentation.py backend_nautilus/tests/test_prepare_l2_replay_bundle.py backend_nautilus/tests/test_l2_production_aggtrade_strategy.py backend_nautilus/tests/test_funding_proxy_audit.py backend_nautilus/tests/test_trade_parity.py backend_nautilus/tests/test_refreshing_registration.py -m "not slow" -ra
```

Collect the parity module together with refreshing registration: running only the warning assertion would miss import-time logger pollution. The import-configuration regression also pins that boundary directly. Run broader coverage only when the change warrants it, not as a routine four-suite obligation. Preserve failed and successful logs, JUnit, source identity and exclusions separately.

## Operator-input check: pending by default

`test_operator_authority_binds_complete_immutable_execution_identity` is skipped unless **`RTB_RUN_OPERATOR_INPUT_TESTS=1`**. The default skip does not inspect the operator directory and **does not validate operator authority or captured inputs**. Other production-source-policy tests in that module still run.

Only an operator who separately authorizes access to the required inputs should enable the variable for that single test. Opt-in keeps all existing identity/hash/scope assertions; missing or invalid inputs fail rather than silently skip. The variable grants no application authority, capture certification, trading permission or promotion.

An isolated negative probe with opt-in enabled and an empty synthetic home may verify that missing inputs fail closed. It is not a successful check of real operator inputs and must not be reported as one.

## Recorded closure and open follow-up

The isolated software-validation scope is **closed**: the applicable Legacy/L2 checks passed **113 unique cases**, and the final Nautilus non-slow run passed **6,322 cases, zero failures**, with **56 skips and 39 slow cases deselected**. The direct raw-L2 boundary/delivery checks account for 27 cases inside that result, not additional passes. Cache code hash remained `1f15e06d72896c4a`; this does not certify existing cache coverage.

The implementation and software-validation record are held by commit `9aa2500afcf60a0c4c1dcbd4c77fc9af36642d90` (`test(l2): make isolated validation reproducible`).

**Deferred real-input validation remains OPEN**, separate from this software closure:

| Unverified coverage | Recorded result | Prerequisite to reopen |
| --- | --- | --- |
| Operator-owned input authority | 1 opt-in case skipped | Separately authorized operator inputs; retain identity/hash/scope checks without manufacturing authority |
| Historical market/OI-dependent checks | 48 skipped | Suitable inputs for the probed windows and an explicitly scoped validation plan; no automatic cache reconstruction |
| Testnet integration | 6 skipped | Operator-authorized integration environment; no credential copying or automatic arming |
| Local result-artifact smoke | 1 skipped | A suitable preserved result artifact; no inference from an empty directory |
| Slow checks | 39 deselected | Explicitly selected scope and execution budget, not a routine whole-repository rerun |

These omissions are missing verification, not demonstrated trading defects. They do not grant paper/real promotion. No schedule, deadline, automatic download, cache rebuild or live operation is authorized by recording them.

Local detailed evidence is preserved under `results/l2_broad_validation_bcb2248/` (`maintenance_disposition.json`, final JUnit/log/snapshot and prior failed receipts); those ignored artifacts are not shipped as part of the code commit. The repository task record is `odd/tasks/l2-broad-validation.md`.

## Interpret results narrowly

- SCREENING is a trust tier, not Cribado execution. Ported depth exits require fresh Replay Nautilus; single and batch Cribado calls reject before cache access without changing input/cache files.
- Report slow exclusions, missing market/OI/result inputs and testnet opt-ins as unexecuted, never passed.
- A green isolated software test run does not certify PnL, profitability, live parity, operator-owned captured data or promotion readiness.
