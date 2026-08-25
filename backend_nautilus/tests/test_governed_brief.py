from decimal import Decimal

import pytest

from backend_nautilus.approval.governed_brief import GovernedBrief, canonical_bytes


def _brief():
    return {
        "symbol": " btcusdt ", "timeframe": "5M", "directions": "BOTH",
        "reference_capital": Decimal("5000.00"),
        "sizing": {"mode": "convergence", "base_pct": Decimal("2.0"), "max_pct": 3},
        "execution": {"leverage": 2, "taker_fee": Decimal("0.0005500"), "enabled": True},
        "is_from": "2026-01-01", "is_to": "2026-06-15",
        "oos_from": "2026-06-16", "oos_to": "2026-06-30",
        "parameters": {"labels": ["cafe\u0301", " x  y "]},
        "logic": " absorption  continuation ",
    }


def test_governed_brief_is_canonical_and_subtree_bound():
    first = GovernedBrief.project(_brief(), optional_cvd=True, optional_open_interest=True)
    reordered = dict(reversed(list(_brief().items())))
    second = GovernedBrief.project(reordered, optional_cvd=True, optional_open_interest=True)

    assert first.sha256 == second.sha256
    assert first.canonical_json.startswith('{"directions":"both","economics":')
    assert '"reference_capital":5000' in first.canonical_json
    assert '"labels":["caf\\u00e9"," x  y "]' in first.canonical_json
    assert first.economics_sha256 == second.economics_sha256
    assert first.windows_sha256 == second.windows_sha256


def test_optional_policy_changes_only_governed_hash():
    strict = GovernedBrief.project(_brief(), optional_cvd=True, optional_open_interest=True)
    revised = GovernedBrief.project(_brief(), optional_cvd=False, optional_open_interest=False)

    assert strict.sha256 != revised.sha256
    assert strict.economics_sha256 == revised.economics_sha256
    assert strict.windows_sha256 == revised.windows_sha256
    assert revised.value["signal_policy"]["mandatory"]["delta"] == {"enabled": True, "timeframe": "5m"}


def test_canonical_numbers_preserve_bool_int_and_normalize_negative_zero():
    assert canonical_bytes({"b": True, "i": 2, "z": Decimal("-0.00"), "f": Decimal("1.2300")}) == b'{"b":true,"f":1.23,"i":2,"z":0}'
    with pytest.raises(ValueError, match="finite"):
        canonical_bytes({"bad": float("inf")})
    with pytest.raises(TypeError, match="string keys"):
        canonical_bytes({1: "bad"})
