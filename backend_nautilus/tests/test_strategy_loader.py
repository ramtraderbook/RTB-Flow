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


def test_duplicate_strategy_name_logs_warning(monkeypatch, caplog):
    """Two YAML files declaring the same `name:` must not silently overwrite —
    a warning must be logged before the second one replaces the first."""
    import logging

    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "a_first.yaml").write_text(
            _MINIMAL_YAML.format(name="dup")
        )
        (Path(tmpdir) / "b_second.yaml").write_text(
            _MINIMAL_YAML.format(name="dup")
        )

        # get_logger() sets propagate=False, so caplog's root-logger handler
        # never sees these records unless we attach it directly.
        target_logger = logging.getLogger("signals.strategy_loader")
        target_logger.addHandler(caplog.handler)
        try:
            with caplog.at_level(logging.WARNING, logger="signals.strategy_loader"):
                strategies = load_strategies(tmpdir)
        finally:
            target_logger.removeHandler(caplog.handler)

        assert len(strategies) == 1
        assert "dup" in strategies
        assert any(
            "dup" in record.getMessage() and "duplicad" in record.getMessage().lower()
            for record in caplog.records
        )
