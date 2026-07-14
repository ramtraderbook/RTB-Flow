"""Tests for the PROMPT 9 audit RONDA 3 fixes.

Covers:
  M-1  changepoint_*_1D silent-dead (BOCPD converge=250 bars → 250d@1D > 60d cache)
       blocked by the gate; lower TFs (converge within the cache) stay allowed.
  M-2  numeric indicator compared with null (existence check `!= null`) no longer
       fails catalog validation — the repo's sweep_continuation_*.yaml validate again.
  L-4  validate_strategy_semantics emits a WARNING (R00) for catalog-unknown indicators.
"""
from __future__ import annotations

from backend.generator.nautilus_indicator_gate import is_cribado_supported


# ── M-1: changepoint_*_1D masked ─────────────────────────────────────────────

def test_changepoint_1d_blocked_lower_tfs_allowed():
    for k in ["changepoint_prob_1D", "changepoint_detected_1D", "changepoint_run_length_1D"]:
        assert is_cribado_supported("orderflow", k) is False, f"{k} (1D masked) must be blocked"
        assert is_cribado_supported("general", k) is False, f"{k} mislabel must be blocked"
    # lower TFs converge within the 60d cache → allowed
    for k in ["changepoint_prob_5m", "changepoint_prob_1h", "changepoint_prob_4h",
              "changepoint_detected_15m", "changepoint_run_length_1h"]:
        assert is_cribado_supported("orderflow", k) is True, f"{k} must stay allowed"


# ── M-2: null existence check on a numeric indicator ─────────────────────────

def test_numeric_indicator_null_existence_check_allowed():
    from backend.signals.strategy_validator import _validate_catalog_value_type
    # != null / == null on a float indicator = existence check → no error
    assert _validate_catalog_value_type(None, "float", "ctx", "nearest_bid_wall", None, "!=") is None
    assert _validate_catalog_value_type(None, "float", "ctx", "nearest_bid_wall", None, "==") is None
    # null with a numeric operator is still a type error (nonsensical)
    assert _validate_catalog_value_type(None, "float", "ctx", "x", None, ">") is not None
    # a real numeric value still validates
    assert _validate_catalog_value_type(1.5, "float", "ctx", "x", None, ">") is None
    assert _validate_catalog_value_type("nope", "float", "ctx", "x", None, ">") is not None


def test_repo_sweep_strategies_pass_catalog_validation():
    import glob, yaml
    from backend.signals.semantic_validator import load_semantic_catalog
    from backend.signals.strategy_validator import validate_strategy_dict_with_catalog
    import os
    cat = load_semantic_catalog()
    names = set(cat.keys())
    # cwd-independent glob rooted at the repo (this test file is 3 levels under root)
    _root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    paths = glob.glob(os.path.join(_root, "backend", "signals", "strategies", "sweep_continuation_*.yaml"))
    assert paths, "expected at least one sweep_continuation_*.yaml fixture (test must not vacuously pass)"
    for path in paths:
        yd = yaml.safe_load(open(path, encoding="utf-8").read())
        errs = validate_strategy_dict_with_catalog(yd, allowed_names=names, catalog=cat)
        assert errs == [], f"{path} should validate now (existence-check null allowed): {errs}"


# ── L-4: unresolved-name WARNING ─────────────────────────────────────────────

def test_semantic_validator_warns_on_unknown_indicators():
    from backend.signals.semantic_validator import validate_strategy_semantics, Severity, load_semantic_catalog
    strat = {
        "name": "t", "direction": "LONG",
        "required_conditions": [
            {"module": "orderflow", "indicator": "totally_invented_indicator_xyz",
             "operator": ">", "value": 0}
        ],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }
    res = validate_strategy_semantics(strat, catalog=load_semantic_catalog())
    r00 = [i for i in res.issues if i.rule_id == "R00" and i.severity == Severity.WARNING]
    assert r00, "unknown indicator must surface an R00 WARNING (defense-in-depth)"
    assert "totally_invented_indicator_xyz" in r00[0].message


def test_semantic_validator_warns_on_unknown_in_optional_and_exit():
    """The R00 WARNING must also cover optional_conditions and exit_conditions."""
    from backend.signals.semantic_validator import validate_strategy_semantics, Severity, load_semantic_catalog
    cat = load_semantic_catalog()
    strat = {
        "name": "t", "direction": "LONG",
        "required_conditions": [{"module": "orderflow", "indicator": "delta_5m",
                                 "timeframe": "5m", "operator": ">", "value": 0}],
        "optional_conditions": {"min_required": 1, "conditions": [
            {"module": "orderflow", "indicator": "invented_optional_key", "operator": ">", "value": 0}]},
        "exit_conditions": [
            {"module": "orderflow", "indicator": "invented_exit_key", "operator": "==", "value": True}],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }
    res = validate_strategy_semantics(strat, catalog=cat)
    r00 = [i for i in res.issues if i.rule_id == "R00" and i.severity == Severity.WARNING]
    assert r00, "unknown indicators in optional/exit must surface an R00 WARNING"
    msg = r00[0].message
    assert "invented_optional_key" in msg and "invented_exit_key" in msg


def test_semantic_validator_no_crash_on_scalar_exit_conditions():
    """A malformed `exit_conditions: true` (truthy non-iterable) must not raise
    (the L-4 extra-block scan uses list += ...; a scalar would TypeError)."""
    from backend.signals.semantic_validator import validate_strategy_semantics, load_semantic_catalog
    cat = load_semantic_catalog()
    for bad in (True, 1, "oops"):
        strat = {
            "name": "t", "direction": "LONG",
            "required_conditions": [{"module": "orderflow", "indicator": "delta_5m",
                                     "timeframe": "5m", "operator": ">", "value": 0}],
            "exit_conditions": bad,
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
        }
        # Must not raise — malformed exit_conditions is skipped, not fatal.
        validate_strategy_semantics(strat, catalog=cat)
