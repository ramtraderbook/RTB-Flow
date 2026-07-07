"""Unit tests — mainnet execution-lane hardening (paso8-mainnet-hardening).

Covers three fidelity/safety items in `scripts/run_live_nautilus.py`, all
FAIL-CLOSED + HONEST (never show confident/live values that aren't real):

  Item 2 — REAL venue account balance vs internal ledger. `account_status`
           gains an explicit `source` field ("venue" | "internal_ledger").
           NOTE (JD honesty fix): the original Item 2 design ALSO seeded the
           ExecutionGate kill-switch baseline (`session_start_equity`) from
           real venue equity — that part was a no-op (the pre-`node.run()`
           call site never has a populated portfolio) and was corrected:
           `_resolve_session_start_equity` now always returns
           `initial_capital`. Real-equity-anchored kill-switch is a tracked
           deferred follow-up, see that function's docstring and
           `TestSessionStartEquityBaseline` below.
  Item 3 — `connected` reflects real data-feed freshness (FreshnessTracker),
           not just kernel liveness. New `data_stale`/`last_data_ts` fields.
  Item 5 — `_FlattenFileWatcherThread` surfaces `flatten_retry_count` /
           `flatten_last_attempt_ts` (scheduling failures) AND
           `flatten_execution_failure_count` (execution/rejection failures)
           so "failed once" is distinguishable from "stuck retrying for
           minutes", and a stuck `os.remove()` never causes an unbounded
           close_all_positions() resubmission loop.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_mainnet_hardening.py -v
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

# Resolve project root DYNAMICALLY from this file's own location — this file
# lives at <repo-root>/backend_nautilus/tests/test_mainnet_hardening.py, so
# parents[2] is always the repo root of WHATEVER checkout/worktree this test
# is running from (W2 fix, judgment-day WARNING). A hardcoded absolute path
# to the main checkout would import the wrong scripts.run_live_nautilus when
# this test runs inside a worktree on a different branch — and worse, once
# the wrong 'scripts' package is cached in sys.modules, later imports of
# 'scripts.run_live_nautilus' resolve against that stale package's __path__
# regardless of sys.path order, causing confusing order-dependent failures.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Defense-in-depth: if an earlier-collected test module already imported a
# 'scripts' package from a DIFFERENT root (e.g. another hardcoded-path test
# file collected first), sys.modules caching would silently keep serving
# that stale package here even with the correct sys.path above. Detect and
# evict it so this test always binds to ITS OWN checkout's runner.
_cached_scripts = sys.modules.get("scripts")
if _cached_scripts is not None:
    _cached_root = str(Path(getattr(_cached_scripts, "__file__", "") or _cached_scripts.__path__[0]).resolve())
    if not _cached_root.startswith(str(Path(_PROJECT_ROOT).resolve())):
        for _mod_name in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
            del sys.modules[_mod_name]

import scripts.run_live_nautilus as runner  # noqa: E402
from scripts.run_live_nautilus import (  # noqa: E402
    _PublisherThread,
    _derive_connection_status,
    _read_real_account_status,
    _resolve_session_start_equity,
)

assert str(Path(sys.modules["scripts.run_live_nautilus"].__file__).resolve()) == str(
    (Path(_PROJECT_ROOT) / "scripts" / "run_live_nautilus.py").resolve()
), "test_mainnet_hardening imported scripts.run_live_nautilus from the WRONG root"


def _make_args(testnet: bool = False, mainnet_exec: bool = False, testnet_exec: bool = False) -> argparse.Namespace:
    ns = argparse.Namespace()
    ns.strategy = "test_mainnet_hardening"
    ns.testnet = testnet
    ns.mainnet_exec = mainnet_exec
    ns.testnet_exec = testnet_exec
    return ns


def _make_mock_strategy(
    *,
    initial_capital: float = 10_000.0,
    native_equity: float = 10_000.0,
    freshness_tracker: Any = None,
    portfolio: Any = None,
) -> Any:
    return SimpleNamespace(
        _sim=None,
        _native_current_equity=native_equity,
        native_trades_for_metrics=lambda: [],
        _current_position=None,
        signals=[],
        _freshness_tracker=freshness_tracker,
        portfolio=portfolio,
    )


def _make_publisher(strategy: Any, args: argparse.Namespace, node: Any = None, instrument_id: Any = None) -> _PublisherThread:
    registry = MagicMock()
    registry.get.return_value = None
    return _PublisherThread(
        strategy=strategy,
        registry=registry,
        args=args,
        start_ts=time.time(),
        initial_capital=10_000.0,
        snapshot_file="test_snapshot.json",
        snapshot_file_tmp="test_snapshot.json.tmp",
        node=node,
        instrument_id=instrument_id,
    )


# ── Item 2 — real venue account balance vs internal ledger ────────────────


def _make_money(value: float) -> Any:
    return SimpleNamespace(as_double=lambda: value)


def _make_portfolio(balance: float = 10_500.0, equity: float = 10_450.0, raise_on_account: bool = False) -> Any:
    account = SimpleNamespace(
        base_currency="USDT",
        balance_total=lambda currency: _make_money(balance),
    )

    def _account(venue):
        if raise_on_account:
            raise RuntimeError("account read failed")
        return account

    return SimpleNamespace(account=_account, equity=lambda venue: _make_money(equity))


class TestReadRealAccountStatus:
    def test_returns_balance_and_equity_on_success(self) -> None:
        portfolio = _make_portfolio(balance=10_500.0, equity=10_450.0)
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        result = _read_real_account_status(strategy, instrument_id)

        assert result == {"balance": 10_500.0, "equity": 10_450.0}

    def test_returns_none_when_portfolio_missing(self) -> None:
        strategy = SimpleNamespace(portfolio=None)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_returns_none_when_account_read_raises(self) -> None:
        portfolio = _make_portfolio(raise_on_account=True)
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_returns_none_when_instrument_id_is_none(self) -> None:
        portfolio = _make_portfolio()
        strategy = SimpleNamespace(portfolio=portfolio)

        assert _read_real_account_status(strategy, None) is None

    def test_falls_back_to_balance_when_equity_read_raises(self) -> None:
        account = SimpleNamespace(
            base_currency="USDT",
            balance_total=lambda currency: _make_money(9_000.0),
        )

        def _equity(venue):
            raise RuntimeError("equity unavailable")

        portfolio = SimpleNamespace(account=lambda venue: account, equity=_equity)
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        result = _read_real_account_status(strategy, instrument_id)

        assert result == {"balance": 9_000.0, "equity": 9_000.0}

    def test_returns_none_when_balance_total_returns_none(self) -> None:
        """balance_total(...) returning None means "no balance in that
        currency yet" — must fall back cleanly, never fabricate a value."""
        account = SimpleNamespace(
            base_currency="USDT",
            balance_total=lambda currency: None,
        )
        portfolio = SimpleNamespace(account=lambda venue: account, equity=lambda venue: _make_money(0.0))
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_returns_none_when_balance_is_nan(self) -> None:
        account = SimpleNamespace(
            base_currency="USDT",
            balance_total=lambda currency: _make_money(float("nan")),
        )
        portfolio = SimpleNamespace(account=lambda venue: account, equity=lambda venue: _make_money(100.0))
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_returns_none_when_equity_is_infinite(self) -> None:
        account = SimpleNamespace(
            base_currency="USDT",
            balance_total=lambda currency: _make_money(100.0),
        )
        portfolio = SimpleNamespace(account=lambda venue: account, equity=lambda venue: _make_money(float("inf")))
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_returns_none_when_base_currency_is_none_multi_currency_account(self) -> None:
        """A multi-currency/ambiguous account (base_currency=None) must not
        fabricate a value — balance_total(None) returning None is the
        expected "cannot resolve a single balance" outcome here."""
        account = SimpleNamespace(
            base_currency=None,
            balance_total=lambda currency: None,
        )
        portfolio = SimpleNamespace(account=lambda venue: account, equity=lambda venue: _make_money(0.0))
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        assert _read_real_account_status(strategy, instrument_id) is None

    def test_zero_balance_is_a_real_venue_value_not_the_none_sentinel(self) -> None:
        """A genuine zero-balance account must return balance=0.0/source=venue
        — NOT be conflated with the "unavailable" None sentinel."""
        portfolio = _make_portfolio(balance=0.0, equity=0.0)
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        result = _read_real_account_status(strategy, instrument_id)

        assert result == {"balance": 0.0, "equity": 0.0}
        assert result is not None


class TestAccountStatusSource:
    """account_status.source must never present the internal ledger as a
    confirmed venue balance."""

    def test_source_venue_when_real_read_succeeds_on_mainnet_lane(self) -> None:
        portfolio = _make_portfolio(balance=20_000.0, equity=19_800.0)
        strategy = _make_mock_strategy(portfolio=portfolio)
        args = _make_args(mainnet_exec=True)
        instrument_id = SimpleNamespace(venue="BINANCE")
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True), instrument_id=instrument_id)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["source"] == "venue"
        assert snapshot["account_status"]["balance"] == 20_000.0
        assert snapshot["account_status"]["equity"] == 19_800.0

    def test_source_internal_ledger_when_real_read_fails_on_mainnet_lane(self) -> None:
        strategy = _make_mock_strategy(portfolio=None)  # no portfolio yet (pre node.run())
        args = _make_args(mainnet_exec=True)
        instrument_id = SimpleNamespace(venue="BINANCE")
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True), instrument_id=instrument_id)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["source"] == "internal_ledger"
        # Internal ledger capital (native equity), never the real venue's.
        assert snapshot["account_status"]["balance"] == 10_000.0

    def test_source_internal_ledger_on_paper_lane_even_with_portfolio_present(self) -> None:
        """Paper Sandbox lane must NEVER attempt the real-venue read — the
        internal ledger IS the paper account."""
        portfolio = _make_portfolio(balance=99_999.0, equity=99_999.0)
        strategy = _make_mock_strategy(portfolio=portfolio)
        args = _make_args()  # no testnet_exec/mainnet_exec
        instrument_id = SimpleNamespace(venue="BINANCE")
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True), instrument_id=instrument_id)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["source"] == "internal_ledger"
        assert snapshot["account_status"]["balance"] != 99_999.0

    def test_source_internal_ledger_when_instrument_id_absent(self) -> None:
        portfolio = _make_portfolio()
        strategy = _make_mock_strategy(portfolio=portfolio)
        args = _make_args(mainnet_exec=True)
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True), instrument_id=None)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["source"] == "internal_ledger"

    def test_source_venue_for_genuine_zero_balance_account(self) -> None:
        """A genuine zero-balance venue read must still surface source="venue"
        — never fall back to internal_ledger just because balance is 0.0."""
        portfolio = _make_portfolio(balance=0.0, equity=0.0)
        strategy = _make_mock_strategy(portfolio=portfolio)
        args = _make_args(mainnet_exec=True)
        instrument_id = SimpleNamespace(venue="BINANCE")
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True), instrument_id=instrument_id)

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["source"] == "venue"
        assert snapshot["account_status"]["balance"] == 0.0


class TestSessionStartEquityBaseline:
    """DEFERRED (mainnet hardening JD honesty fix): `_resolve_session_start_equity`
    used to attempt a REAL venue equity read before falling back to
    `initial_capital`. That read is a GUARANTEED no-op at this call site (it
    runs BEFORE `node.run()`, so the Nautilus portfolio/account is never
    populated yet) — AND even a correct baseline would not anchor the
    kill-switch to real equity anyway, since `YAMLSignalStrategy.allow_entry`
    compares against `_native_current_equity` (the internal ledger), not a
    venue read. The function now always returns `initial_capital` directly.
    Real-equity-anchored kill-switch is a tracked follow-up (see the
    function's docstring), not built here — these tests document the
    corrected, honest behavior rather than a passing "real equity" feature.
    """

    def test_baseline_is_initial_capital_even_when_real_equity_is_available(self) -> None:
        portfolio = _make_portfolio(balance=5_000.0, equity=4_950.0)
        strategy = SimpleNamespace(portfolio=portfolio)
        instrument_id = SimpleNamespace(venue="BINANCE")

        result = _resolve_session_start_equity(strategy, instrument_id, 1_000.0, "MAINNET")

        assert result == 1_000.0

    def test_baseline_is_initial_capital_when_real_read_unavailable(self) -> None:
        strategy = SimpleNamespace(portfolio=None)
        instrument_id = SimpleNamespace(venue="BINANCE")

        result = _resolve_session_start_equity(strategy, instrument_id, 1_000.0, "MAINNET")

        assert result == 1_000.0


# ── Item 3 — connected reflects real data-feed freshness ──────────────────


class _FakeFreshnessTracker:
    def __init__(self, age_seconds: float | None, fresh: bool) -> None:
        self._age_seconds = age_seconds
        self._fresh = fresh

    def get_age_seconds(self, source: str, now_ms: float) -> float | None:
        return self._age_seconds

    def is_fresh(self, source: str, now_ms: float) -> bool:
        return self._fresh


class TestDeriveConnectionStatus:
    def test_running_and_fresh_data_is_connected(self) -> None:
        node = SimpleNamespace(is_running=True)
        tracker = _FakeFreshnessTracker(age_seconds=1.0, fresh=True)

        connected, data_stale, last_data_ts = _derive_connection_status(node, tracker, now_ms=1_700_000_000_000)

        assert connected is True
        assert data_stale is False
        assert last_data_ts == 1_700_000_000_000 - 1000.0

    def test_running_but_stale_data_is_not_connected(self) -> None:
        node = SimpleNamespace(is_running=True)
        tracker = _FakeFreshnessTracker(age_seconds=120.0, fresh=False)

        connected, data_stale, last_data_ts = _derive_connection_status(node, tracker, now_ms=1_700_000_000_000)

        assert connected is False
        assert data_stale is True
        assert last_data_ts == 1_700_000_000_000 - 120_000.0

    def test_not_running_is_never_connected_even_with_fresh_data(self) -> None:
        node = SimpleNamespace(is_running=False)
        tracker = _FakeFreshnessTracker(age_seconds=1.0, fresh=True)

        connected, data_stale, _ = _derive_connection_status(node, tracker, now_ms=1_700_000_000_000)

        assert connected is False

    def test_no_tracker_falls_back_to_is_running_only(self) -> None:
        node = SimpleNamespace(is_running=True)

        connected, data_stale, last_data_ts = _derive_connection_status(node, None, now_ms=1_700_000_000_000)

        assert connected is True
        assert data_stale is False
        assert last_data_ts is None

    def test_no_node_fails_closed(self) -> None:
        tracker = _FakeFreshnessTracker(age_seconds=1.0, fresh=True)

        connected, _, _ = _derive_connection_status(None, tracker, now_ms=1_700_000_000_000)

        assert connected is False

    def test_tracker_read_error_fails_closed_on_staleness_not_connectivity(self) -> None:
        node = SimpleNamespace(is_running=True)

        class _RaisingTracker:
            def get_age_seconds(self, source, now_ms):
                raise RuntimeError("boom")

        connected, data_stale, last_data_ts = _derive_connection_status(node, _RaisingTracker(), now_ms=1_700_000_000_000)

        assert data_stale is False
        assert last_data_ts is None
        assert connected is True  # running + no stale signal (error swallowed, not fabricated stale)


class TestAccountStatusConnectedIntegration:
    def test_stale_freshness_flips_connected_false_in_snapshot(self) -> None:
        strategy = _make_mock_strategy(freshness_tracker=_FakeFreshnessTracker(age_seconds=999.0, fresh=False))
        args = _make_args()
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True))

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is False
        assert snapshot["account_status"]["data_stale"] is True
        assert snapshot["account_status"]["last_data_ts"] is not None

    def test_fresh_freshness_keeps_connected_true_in_snapshot(self) -> None:
        strategy = _make_mock_strategy(freshness_tracker=_FakeFreshnessTracker(age_seconds=1.0, fresh=True))
        args = _make_args()
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True))

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is True
        assert snapshot["account_status"]["data_stale"] is False

    def test_no_freshness_tracker_preserves_prior_is_running_only_behavior(self) -> None:
        """Regression net: existing test_paper_smoke.py TestPublisherAccountStatusConnected
        assumed connected == node.is_running when no tracker is present."""
        strategy = _make_mock_strategy(freshness_tracker=None)
        args = _make_args()
        publisher = _make_publisher(strategy, args, node=SimpleNamespace(is_running=True))

        snapshot = publisher._build_snapshot()

        assert snapshot["account_status"]["connected"] is True
        assert snapshot["account_status"]["data_stale"] is False
        assert snapshot["account_status"]["last_data_ts"] is None


# ── Item 5 — richer flatten-stuck signal ───────────────────────────────────


def _make_flatten_strategy(has_position: bool = True):
    calls = {"close_all_positions": []}

    def close_all_positions(instrument_id):
        calls["close_all_positions"].append(instrument_id)

    return SimpleNamespace(
        _config=SimpleNamespace(live_mode=True),
        _current_position=(object() if has_position else None),
        close_all_positions=close_all_positions,
        _calls=calls,
    )


def _make_failing_node() -> Any:
    node = MagicMock()
    node.kernel.loop.call_soon_threadsafe.side_effect = RuntimeError("loop closed")
    return node


def _make_ok_node() -> Any:
    node = MagicMock()

    def call_soon_threadsafe(fn, *args):
        fn(*args)

    node.kernel.loop.call_soon_threadsafe.side_effect = call_soon_threadsafe
    return node


class TestFlattenRetryCount:
    def test_repeated_scheduling_failure_increments_retry_count_and_updates_ts(self, tmp_path) -> None:
        strategy = _make_flatten_strategy(has_position=True)
        node = _make_failing_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )

        assert watcher.flatten_retry_count == 0
        assert watcher.flatten_last_attempt_ts is None

        watcher.check_once()
        assert watcher.flatten_retry_count == 1
        first_ts = watcher.flatten_last_attempt_ts
        assert first_ts is not None

        # The file was NOT consumed (fail-closed), so it is still there for the next poll.
        flatten_file.write_text("flatten")
        time.sleep(0.01)
        watcher.check_once()
        assert watcher.flatten_retry_count == 2
        assert watcher.flatten_last_attempt_ts >= first_ts

        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.flatten_retry_count == 3

    def test_success_after_failures_resets_retry_count_and_consumes_file(self, tmp_path) -> None:
        strategy = _make_flatten_strategy(has_position=True)
        failing_node = _make_failing_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            failing_node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()
        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.flatten_retry_count >= 1

        # Swap in a node whose scheduling succeeds.
        watcher._node = _make_ok_node()
        flatten_file.write_text("flatten")
        triggered = watcher.check_once()

        assert triggered is True
        assert watcher.flatten_retry_count == 0
        assert not flatten_file.exists()
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]

    def test_scheduling_failure_never_touches_position(self, tmp_path) -> None:
        """Fail-closed semantics unchanged: repeated failures never call
        close_all_positions() and never consume the request file."""
        strategy = _make_flatten_strategy(has_position=True)
        node = _make_failing_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        watcher.check_once()

        assert strategy._calls["close_all_positions"] == []
        assert flatten_file.exists()
        assert watcher.last_result == "schedule_failed"


class TestFlattenExecutionFailureCount:
    """Item 5 richer signal (mainnet hardening JD fix): distinguishes
    consecutive close-EXECUTION failures/rejections from scheduling failures
    — a venue that repeatedly rejects the close must not look like
    flatten_retry_count == 0 ("no problem")."""

    def _make_rejecting_strategy(self):
        calls = {"close_all_positions": []}

        def close_all_positions(instrument_id):
            calls["close_all_positions"].append(instrument_id)
            raise RuntimeError("venue rejected reduce-only close")

        return SimpleNamespace(
            _config=SimpleNamespace(live_mode=True),
            _current_position=object(),
            close_all_positions=close_all_positions,
            _calls=calls,
        )

    def test_repeated_execution_rejection_increments_execution_failure_count(self, tmp_path) -> None:
        strategy = self._make_rejecting_strategy()
        node = _make_ok_node()  # scheduling succeeds; execution itself fails
        flatten_file = tmp_path / "flatten.request"

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )

        assert watcher.flatten_execution_failure_count == 0

        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.last_result == "error"
        assert watcher.flatten_retry_count == 0  # scheduling succeeded
        assert watcher.flatten_execution_failure_count == 1

        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.flatten_execution_failure_count == 2

    def test_execution_success_resets_execution_failure_count(self, tmp_path) -> None:
        strategy = self._make_rejecting_strategy()
        node = _make_ok_node()
        flatten_file = tmp_path / "flatten.request"
        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )
        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.flatten_execution_failure_count == 1

        # Swap in a strategy whose close_all_positions() now succeeds.
        watcher._strategy = _make_flatten_strategy(has_position=True)
        flatten_file.write_text("flatten")
        watcher.check_once()
        assert watcher.flatten_execution_failure_count == 0


class TestFlattenRemovalStuckBounded:
    """os.remove() failure after a successful flatten must not resubmit
    close_all_positions() forever — only the removal is retried."""

    def test_removal_failure_does_not_resubmit_close(self, tmp_path, monkeypatch) -> None:
        strategy = _make_flatten_strategy(has_position=True)
        node = _make_ok_node()
        flatten_file = tmp_path / "flatten.request"
        flatten_file.write_text("flatten")

        watcher = runner._FlattenFileWatcherThread(
            node, strategy, instrument_id="BTCUSDT-PERP.BINANCE", flatten_file=str(flatten_file),
        )

        real_remove = os.remove

        def _raise_remove(path):
            raise OSError("file locked")

        monkeypatch.setattr(runner.os, "remove", _raise_remove)
        triggered = watcher.check_once()
        assert triggered is True
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert watcher._removal_stuck is True

        # Next poll tick: file is still present (removal never succeeded),
        # but close_all_positions() must NOT be called again.
        watcher.check_once()
        watcher.check_once()
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]
        assert watcher.flatten_removal_failure_count >= 1

        # Restore real os.remove and let the next tick succeed.
        monkeypatch.setattr(runner.os, "remove", real_remove)
        watcher.check_once()
        assert watcher._removal_stuck is False
        assert not flatten_file.exists()
        assert strategy._calls["close_all_positions"] == ["BTCUSDT-PERP.BINANCE"]


class TestFlattenExecutionFailureCountSurfacedInSnapshot:
    def test_publisher_surfaces_execution_failure_count(self) -> None:
        strategy = _make_mock_strategy()
        args = _make_args()
        flatten_watcher = SimpleNamespace(
            last_result="error",
            last_error="venue rejected",
            flatten_retry_count=0,
            flatten_last_attempt_ts=1_700_000_000.5,
            flatten_execution_failure_count=4,
        )
        registry = MagicMock()
        registry.get.return_value = None
        publisher = _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
            flatten_watcher=flatten_watcher,
        )

        snapshot = publisher._build_snapshot()

        assert snapshot["flatten_execution_failure_count"] == 4

    def test_publisher_defaults_execution_failure_count_when_no_watcher(self) -> None:
        strategy = _make_mock_strategy()
        args = _make_args()
        registry = MagicMock()
        registry.get.return_value = None
        publisher = _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

        snapshot = publisher._build_snapshot()

        assert snapshot["flatten_execution_failure_count"] == 0


class TestFlattenRetrySurfacedInSnapshot:
    def test_publisher_surfaces_retry_count_and_last_attempt_ts(self) -> None:
        strategy = _make_mock_strategy()
        args = _make_args()
        flatten_watcher = SimpleNamespace(
            last_result="schedule_failed",
            last_error="loop closed",
            flatten_retry_count=3,
            flatten_last_attempt_ts=1_700_000_000.5,
        )
        registry = MagicMock()
        registry.get.return_value = None
        publisher = _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
            flatten_watcher=flatten_watcher,
        )

        snapshot = publisher._build_snapshot()

        assert snapshot["flatten_retry_count"] == 3
        assert snapshot["flatten_last_attempt_ts"] == 1_700_000_000.5
        assert snapshot["flatten_last_result"] == "schedule_failed"

    def test_publisher_defaults_when_no_flatten_watcher(self) -> None:
        strategy = _make_mock_strategy()
        args = _make_args()
        registry = MagicMock()
        registry.get.return_value = None
        publisher = _PublisherThread(
            strategy=strategy,
            registry=registry,
            args=args,
            start_ts=time.time(),
            initial_capital=10_000.0,
            snapshot_file="test_snapshot.json",
            snapshot_file_tmp="test_snapshot.json.tmp",
        )

        snapshot = publisher._build_snapshot()

        assert snapshot["flatten_retry_count"] == 0
        assert snapshot["flatten_last_attempt_ts"] is None
