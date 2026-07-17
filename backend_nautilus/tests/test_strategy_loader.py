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
    real_dir = str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies")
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


# ── GROUP B — loader fail-open silent-skip fixes ─────────────────────────────

_YAML_NULL_EXIT_FIELD = """\
name: null_exit_field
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
exit_config:
  max_hold_seconds:
  tp1_close_pct:
  trailing:
    pct:
    activation_rr:
"""


def test_null_exit_config_field_loads_with_default():
    """GROUP B — a PRESENT-but-null numeric exit_config field (`max_hold_seconds:`
    with no value) must LOAD with the default, not silently vanish. `.get(k, d)`
    returns None for a present-null key, and int(None)/float(None) would raise →
    swallowed by the generic except → strategy silently dropped."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "null_exit_field.yaml").write_text(_YAML_NULL_EXIT_FIELD)
        strategies = load_strategies(tmpdir, strategy_name="null_exit_field")
        assert "null_exit_field" in strategies, (
            "strategy with a present-null exit_config field must NOT be dropped"
        )
        ec = strategies["null_exit_field"].exit_config
        # Present-None coerced to the same defaults as absent.
        assert ec.max_hold_seconds == 0
        assert ec.tp1_close_pct == 50.0
        assert ec.trailing_pct == 0.3
        assert ec.trailing_activation_rr == 1.0


def test_broken_single_strategy_request_raises_with_strict():
    """GROUP B / FIX 1 — a genuinely broken-YAML SINGLE-strategy request under
    strict=True (the single-run CLI mode) must RAISE ValueError, not return {} (a
    0-signal 'success' indistinguishable from 'no edge')."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Invalid YAML syntax (unclosed bracket) → yaml.safe_load raises.
        (Path(tmpdir) / "broken.yaml").write_text("name: broken\nrequired_conditions: [\n")
        # pin the contract to ValueError specifically (not the catch-all Exception).
        with pytest.raises(ValueError) as excinfo:
            load_strategies(tmpdir, strategy_name="broken", strict=True)
        assert "broken" in str(excinfo.value)


def test_broken_single_strategy_request_tolerant_by_default():
    """FIX 1 — the DEFAULT (strict=False) named request is TOLERANT: a broken file
    is skipped-with-log and yields {} (no raise). This is the behavior the Cribado
    BATCH evaluator loop depends on — one malformed candidate must NOT abort a
    100-1000 strategy screen with an unhandled traceback."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "broken.yaml").write_text("name: broken\nrequired_conditions: [\n")
        strategies = load_strategies(tmpdir, strategy_name="broken")  # default strict=False
        assert strategies == {}


def test_broken_yaml_in_directory_load_is_tolerated():
    """GROUP B — the WHOLE-directory load (no strategy_name) keeps its
    skip-with-error-log tolerance: one bad file must not abort loading the rest."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "good.yaml").write_text(_MINIMAL_YAML.format(name="good"))
        (Path(tmpdir) / "broken.yaml").write_text("name: broken\nrequired_conditions: [\n")
        strategies = load_strategies(tmpdir)  # no strategy_name → tolerant
        assert "good" in strategies
        assert "broken" not in strategies


def test_batch_loop_tolerates_one_broken_candidate():
    """FIX 1 (regression) — simulate the nautilus_cache_evaluator batch pattern:
    load_strategies(dir, strategy_name=name) called in a LOOP over candidates with
    the tolerant default. One malformed candidate must be skipped (no raise) while
    every good candidate still loads."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "alpha.yaml").write_text(_MINIMAL_YAML.format(name="alpha"))
        (Path(tmpdir) / "beta.yaml").write_text(_MINIMAL_YAML.format(name="beta"))
        (Path(tmpdir) / "gamma.yaml").write_text(_MINIMAL_YAML.format(name="gamma"))
        (Path(tmpdir) / "broken.yaml").write_text("name: broken\nrequired_conditions: [\n")

        candidate_names = ["alpha", "beta", "broken", "gamma"]
        loaded_names: list[str] = []
        for name in candidate_names:
            # Mirrors _raise_if_depth_actors_required / _build_strategy_context:
            # default strict=False — must never raise on the broken candidate.
            loaded = load_strategies(tmpdir, strategy_name=name)
            loaded_names.extend(loaded.keys())

        assert sorted(loaded_names) == ["alpha", "beta", "gamma"]
        assert "broken" not in loaded_names


# ── FIX 1 (residual CRITICAL) — StrategyValidationError must ALSO honor `strict` ──
# The YAML-syntax broken file above is caught by the GENERIC except. Group E's
# position_size / fixed_usd validation raises StrategyValidationError on inputs
# that previously loaded (base_pct<=0, bad fixed_usd_amount, NaN/Inf). That is a
# DIFFERENT exception channel — these tests pin that the batch/tolerant default
# skips-with-log for a STRUCTURALLY-INVALID candidate (no raise), while the
# single-run strict path still fails closed.

# A structurally-invalid strategy: base_pct: -1 is caught by validate_and_normalize
# (a non-positive convergence base_pct is a sizing error), raising
# StrategyValidationError — NOT a YAML syntax error.
_YAML_STRUCTURALLY_INVALID = """\
name: {name}
version: "2.0"
description: "Structurally invalid: negative base_pct"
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
position_size:
  base_pct: -1
"""


def test_structurally_invalid_candidate_skipped_under_tolerant_default():
    """FIX 1 — a StructurallyInvalid candidate (position_size.base_pct: -1 →
    StrategyValidationError, NOT a YAML syntax error) must be SKIPPED under the
    tolerant default (strict=False), exactly like a generic build error. Proves
    the batch cannot be aborted through the validation-exception channel."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "alpha.yaml").write_text(_MINIMAL_YAML.format(name="alpha"))
        (Path(tmpdir) / "beta.yaml").write_text(_MINIMAL_YAML.format(name="beta"))
        (Path(tmpdir) / "invalid.yaml").write_text(
            _YAML_STRUCTURALLY_INVALID.format(name="invalid")
        )

        candidate_names = ["alpha", "invalid", "beta"]
        loaded_names: list[str] = []
        for name in candidate_names:
            # Tolerant default — must NOT raise on the structurally-invalid one.
            loaded = load_strategies(tmpdir, strategy_name=name)
            loaded_names.extend(loaded.keys())

        assert sorted(loaded_names) == ["alpha", "beta"]
        assert "invalid" not in loaded_names


def test_structurally_invalid_candidate_skipped_in_directory_load():
    """FIX 1 — the WHOLE-directory load (no strategy_name) also tolerates a
    structurally-invalid file: good ones load, the invalid one is skipped, no
    raise."""
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "good.yaml").write_text(_MINIMAL_YAML.format(name="good"))
        (Path(tmpdir) / "invalid.yaml").write_text(
            _YAML_STRUCTURALLY_INVALID.format(name="invalid")
        )
        strategies = load_strategies(tmpdir)  # tolerant default
        assert "good" in strategies
        assert "invalid" not in strategies


def test_structurally_invalid_candidate_raises_under_strict():
    """FIX 1 — the SAME structurally-invalid file, requested by name under
    strict=True (single-run CLI), MUST fail closed (raise). The single-run path
    must never resolve a malformed requested strategy to {} and run 0 signals."""
    from backend_nautilus.signals.strategy_validator import StrategyValidationError

    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "invalid.yaml").write_text(
            _YAML_STRUCTURALLY_INVALID.format(name="invalid")
        )
        with pytest.raises(StrategyValidationError):
            load_strategies(tmpdir, strategy_name="invalid", strict=True)
