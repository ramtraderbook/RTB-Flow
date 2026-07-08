"""Unit tests for strategy_loader.load_strategies filter."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from backend_nautilus.signals.strategy_loader import load_strategies


_MINIMAL_YAML = """\
name: {name}
version: "2.0"
description: "Test strategy"
direction: LONG
required_conditions:
  - module: general
    indicator: price_above_vwap
    operator: ">"
    value: true
    description: "price > vwap"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""


@pytest.fixture
def temp_strategies_dir():
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "alpha.yaml").write_text(
            _MINIMAL_YAML.format(name="alpha")
        )
        (Path(tmpdir) / "beta.yaml").write_text(
            _MINIMAL_YAML.format(name="beta")
        )
        (Path(tmpdir) / "gamma.yml").write_text(
            _MINIMAL_YAML.format(name="gamma")
        )
        yield tmpdir


def test_load_all_strategies(temp_strategies_dir):
    strategies = load_strategies(temp_strategies_dir)
    assert len(strategies) == 3
    assert "alpha" in strategies
    assert "beta" in strategies
    assert "gamma" in strategies


def test_load_filtered_by_name(temp_strategies_dir):
    strategies = load_strategies(temp_strategies_dir, strategy_name="alpha")
    assert len(strategies) == 1
    assert "alpha" in strategies


def test_load_filtered_by_name_no_match(temp_strategies_dir):
    strategies = load_strategies(temp_strategies_dir, strategy_name="nonexistent")
    assert len(strategies) == 0


def test_load_filtered_by_name_yml_extension(temp_strategies_dir):
    strategies = load_strategies(temp_strategies_dir, strategy_name="gamma")
    assert len(strategies) == 1
    assert "gamma" in strategies


def test_load_filtered_from_real_dir():
    """Smoke: filter from real strategies directory works."""
    real_dir = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend/signals/strategies"
    all_strats = load_strategies(real_dir)
    filtered = load_strategies(real_dir, strategy_name="momentum_long")
    assert len(filtered) == 1, f"Expected 1, got {len(filtered)}: {list(filtered.keys())}"
    assert list(filtered.values())[0].direction == "LONG"
    assert len(all_strats) > 10  # sanity


def test_empty_directory():
    with tempfile.TemporaryDirectory() as tmpdir:
        strategies = load_strategies(tmpdir, strategy_name="x")
        assert len(strategies) == 0


def test_nonexistent_directory():
    strategies = load_strategies("/nonexistent/path/xyz")
    assert len(strategies) == 0


def test_strategy_load_order_is_deterministic(temp_strategies_dir, monkeypatch):
    """os.listdir() order is not guaranteed cross-platform. load_strategies must
    always iterate sorted(os.listdir(...)) so the resulting dict (and thus its
    iteration order, relied on for "first match wins" evaluation) is identical
    regardless of the underlying filesystem's listdir order."""
    import os

    real_listdir = os.listdir
    original_order = real_listdir(temp_strategies_dir)

    strategies_first = load_strategies(temp_strategies_dir)
    order_first = list(strategies_first.keys())

    reversed_order = list(reversed(original_order))

    def fake_listdir(path):
        if path == temp_strategies_dir:
            return reversed_order
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", fake_listdir)
    strategies_second = load_strategies(temp_strategies_dir)
    order_second = list(strategies_second.keys())

    assert order_first == order_second == ["alpha", "beta", "gamma"]


def test_duplicate_strategy_name_raises():
    """Two YAML files declaring the same `name:` are an ambiguous config — the
    loader must FAIL CLOSED (raise) rather than silently pick one. A trading
    system must not start when it can't tell which strategy is which."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "a_first.yaml").write_text(
            _MINIMAL_YAML.format(name="dup")
        )
        (Path(tmpdir) / "b_second.yaml").write_text(
            _MINIMAL_YAML.format(name="dup")
        )

        with pytest.raises(ValueError) as excinfo:
            load_strategies(tmpdir)

        msg = str(excinfo.value)
        # Names both conflicting files and the duplicated strategy name.
        assert "dup" in msg
        assert "a_first.yaml" in msg and "b_second.yaml" in msg
