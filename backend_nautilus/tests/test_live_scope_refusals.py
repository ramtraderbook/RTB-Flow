"""Refusal text of live_scope: says what is refused and what lifts it (T3)."""
from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.live import live_scope


def _strategy(*, mode="bar_close", entry_order="market", name="probe"):
    return SimpleNamespace(
        name=name,
        evaluation=SimpleNamespace(mode=mode, interval_seconds=0.5),
        execution=SimpleNamespace(entry_order=entry_order),
    )


def test_testnet_exec_refusal_names_refused_modes_and_what_lifts_it():
    loaded = SimpleNamespace(
        strategies={
            "a": _strategy(mode="interval", name="probe_interval"),
            "b": _strategy(mode="on_change", entry_order="limit_fok", name="probe_tif"),
        }
    )
    # Present rule: supervised testnet accepts these modes with native brackets.
    assert live_scope.testnet_exec_unsupported_reason(loaded) is None
    assert live_scope.testnet_exec_unsupported_reason(loaded, native_brackets=True) is None
    # Without native brackets testnet refuses them and names modes and the lift.
    reason = live_scope.testnet_exec_unsupported_reason(
        loaded, native_brackets=False,
    )
    assert reason is not None
    assert "probe_interval" in reason
    assert "probe_tif" in reason
    assert "real order submission on TESTNET (--testnet-exec)" in reason
    assert "intrabar evaluation" in reason
    assert "taker LIMIT FOK/IOC entries" in reason
    assert "native bracket exits" in reason
    assert "--native-brackets" in reason
    assert "T8" not in reason


def test_mainnet_refusal_names_refused_modes_and_what_lifts_it():
    loaded = SimpleNamespace(
        strategies={
            "a": _strategy(mode="on_change", name="probe_on_change"),
            "b": _strategy(mode="bar_close", entry_order="limit_ioc", name="probe_ioc"),
        }
    )
    reason = live_scope.mainnet_unsupported_reason(loaded)
    assert reason is not None
    assert "probe_on_change" in reason
    assert "probe_ioc" in reason
    assert "not supported on MAINNET" in reason
    assert "intrabar evaluation" in reason
    assert "taker LIMIT FOK/IOC entries" in reason
    assert "supervised testnet session" in reason


def test_bar_close_market_is_still_accepted_by_both_scope_checks():
    loaded = SimpleNamespace(
        strategies={"a": _strategy(mode="bar_close", entry_order="market")}
    )
    assert live_scope.mainnet_unsupported_reason(loaded) is None
    assert live_scope.testnet_exec_unsupported_reason(loaded) is None
