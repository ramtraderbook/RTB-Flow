# NautilusTrader 1.231.0 upgrade

Upgrade the canonical Nautilus engine from 1.227.0 to 1.231.0 (last 1.x line) on branch `chore/nautilus-1231` from master `cc33e356`, keeping backtest/cache results identical and making the Nautilus version part of the Cribado cache identity. The operational Lab environment is not changed by this work.

## Specs

- **S1 — Pins.** `requirements-nautilus.txt` pins `nautilus_trader==1.231.0` and the minimum dependency bumps it requires (`pyarrow==25.0.0`, `tzdata==2026.3`, `click==8.4.1`); pandas 2.3.3 and numpy 2.5.1 unchanged.
- **S2 — L2 lane guard.** The experimental `nautilus_l2_fill` lane currently fails with `RuntimeError: nautilus_l2_fill requires NautilusTrader 1.227.0, found 1.231.0`; update the pinned version and re-establish its determinism/verification evidence on 1.231.0 (all `test_l2_*` and `test_verify_l2_replay.py` green), without weakening its fail-closed checks.
- **S3 — Live adapter contract.** `test_live_adapter_contract_probe.py` fails with `Failed: DID NOT RAISE ValidationError`; find what changed in the 1.231 Binance config and keep the contract fail-closed for the case it protects.
- **S4 — Overfill regression.** `test_native_bracket_latency_sl_overfill_real_engine.py` reproduced an upstream overfill (`scenario did not reproduce the overfill: net never crossed below flat on an SL slice (samples=[0.005, 0.002, 0.0])`); on 1.231 the overfill no longer occurs. Rewrite it to assert the fixed behaviour (net never crosses below flat) and document which of our workarounds remain needed.
- **S5 — Cache identity.** The Cribado cache key must include the installed NautilusTrader version so a future engine upgrade can never reuse stale cache silently (owner-approved; changes the cache identity; rebuild is paused anyway).
- **S6 — Evidence.** Isolated trial already showed: Replay 2026-08-01/02/04 metrics/trades/equity byte-identical 1.231 vs 1.227; Cribado 2026-08-01 288/288 snapshots identical; engine speed unchanged. Final branch: full Nautilus suite green, fidelity gates PR pass, independent verification.

## Tasks

- T1 (S1–S5) Writer: pins, L2 guard + revalidation, adapter contract, overfill test, cache version key, docs mentioning 1.227.0 as the current pin. Commit: —
- T2 (S6) Parent: suite, gates, A/B rerun, independent verification, PR, merge on approval already given. Commit: —

## Log

- L1 (owner, 2026-12-02): "Mira que corrigieron, mira que mejoraron. Y recomiéndame si algo de esas mejoras, algo de esas correcciones implementamos en nuestro motor de Neutrilustrader."
- L2 (owner decision): "Sí, PR de actualización a 1.231 (Recomendado)".
- L3 (evidence): trial results in results/nautilus_1231/ (run_trial.out, suite.log: 8,643 passed, 29 failed = 27 L2 version guard, 1 adapter contract, 1 overfill reproduction).
