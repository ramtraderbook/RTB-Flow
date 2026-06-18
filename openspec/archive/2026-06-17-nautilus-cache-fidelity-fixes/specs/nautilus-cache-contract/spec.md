# Delta for Nautilus Cache Contract

## REMOVED Requirements

### Requirement: Legacy Indicator Bridge Remains Distinct and Available

(Reason: The user has fully migrated to `--use-nautilus-cache`. The legacy bridge (`backend_nautilus/backtest/legacy_cache_bridge.py`) is dead weight in production and a documented fidelity-divergence source — it fabricates higher-TF OHLCV by copying 5m segment values to 15m/1h/4h/1D instead of computing them, and contains a bare `except: pass`. Repo-wide search found no production consumer other than the `--use-indicator-cache` CLI branch in `scripts/run_backtest_nautilus.py` being removed in the same change.)

(Migration: None for production code — the bridge and its CLI flag are deleted outright, not replaced. The OLD indicator cache (`scripts/build_cache_incremental.py`, `data/indicator_cache/`) and `scripts/run_backtest.py`, which serve the separate legacy `backend/` engine, are UNTOUCHED and remain available through that unrelated path. Operators using `--use-indicator-cache` on `run_backtest_nautilus.py` MUST switch to `--use-nautilus-cache`.)

## ADDED Requirements

### Requirement: Legacy Indicator Bridge Is Removed From the Nautilus CLI

`backend_nautilus/backtest/legacy_cache_bridge.py` MUST be deleted in its entirety. The `--use-indicator-cache` argparse option and its handling branch MUST be removed from `scripts/run_backtest_nautilus.py`. Documentation referencing `--use-indicator-cache` MUST be updated to remove the mention.

`scripts/run_backtest_nautilus.py` MUST continue to support `--use-nautilus-cache` and fresh replay (no cache flag) without any behavior change to those paths.

#### Scenario: Bridge file is fully removed

- GIVEN this change has landed
- WHEN the repository is searched for `legacy_cache_bridge.py`
- THEN the file does not exist under `backend_nautilus/backtest/`

#### Scenario: --use-indicator-cache flag no longer parses

- GIVEN this change has landed
- WHEN `scripts/run_backtest_nautilus.py --use-indicator-cache` is invoked
- THEN the CLI rejects the unrecognized argument (argparse error), it does NOT silently fall through to a no-op or default cache mode

#### Scenario: --use-nautilus-cache continues to work unmodified

- GIVEN this change has landed
- WHEN `scripts/run_backtest_nautilus.py --use-nautilus-cache` is invoked with a valid Nautilus-native cache present
- THEN the run behaves exactly as it did before this change — same cache contract, same `result_class: SCREENING`, same metadata fields

#### Scenario: Fresh replay (no cache flag) continues to work unmodified

- GIVEN this change has landed
- WHEN `scripts/run_backtest_nautilus.py` is invoked with neither cache flag
- THEN fresh Nautilus replay runs exactly as it did before this change

#### Scenario: Repo-wide grep finds no live production reference to the removed bridge

- GIVEN this change has landed
- WHEN the repository is searched for `legacy_cache_bridge|LegacyCacheBridge|run_cached_backtest|use-indicator-cache|use_indicator_cache`
- THEN matches are limited to historical openspec archive docs/specs and changelog-style references; no live `backend_nautilus/` or `scripts/` production code matches

#### Scenario: Legacy backend/ engine and old indicator cache remain untouched

- GIVEN this change has landed
- WHEN `scripts/run_backtest.py` and `scripts/build_cache_incremental.py` are inspected
- THEN neither file has been modified by this change, and both continue to operate against `data/indicator_cache/` exactly as before
