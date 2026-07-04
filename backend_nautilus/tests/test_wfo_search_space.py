"""Tests de `wfo/search_space.py` — extractor deterministico + `suggest()`.

Pure/no-I/O. NO real optuna import at runtime in `search_space.py` (only under
TYPE_CHECKING) — verified via a static-AST-inspection test.
"""

from __future__ import annotations

import ast
import pathlib

from backend_nautilus.analysis.wfo.search_space import ParamSpec, build_space, suggest

_SEARCH_SPACE_PATH = pathlib.Path(__file__).resolve().parents[1] / "analysis" / "wfo" / "search_space.py"


def _strategy_dict() -> dict:
    return {
        "name": "test_strategy",
        "direction": "LONG",
        "required_conditions": [
            {"module": "orderflow", "indicator": "delta", "operator": ">", "value": 100, "description": "d"},
            {"module": "orderflow", "indicator": "delta_neg", "operator": "<", "value": -50, "description": "d"},
            {"module": "depth", "indicator": "zero_thresh", "operator": ">", "value": 0, "description": "d"},
            {"module": "orderflow", "indicator": "absorb", "operator": "==", "value": True, "description": "d"},
        ],
        "optional_conditions": {
            "min_required": 1,
            "conditions": [
                {"module": "general", "indicator": "vwap", "operator": "==", "value": True, "description": "d"},
                {"module": "depth", "indicator": "sat", "operator": ">", "value": 40, "description": "d"},
            ],
        },
        "stop_loss": {"type": "below_indicator", "value": 0.1, "offset_pct": 0.1},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "take_profit_2": {"type": "rr_ratio", "value": 3.0},
        "exit_config": {
            "trailing": {"enabled": True, "pct": 0.3, "activation_rr": 1.0, "offset_pct": 0.05},
            "tp1_close_pct": 50,
            "max_hold_seconds": 1800,
        },
    }


def test_only_allow_listed_numeric_fields_extracted():
    space = build_space(_strategy_dict())
    field_paths = {p.field_path for p in space}

    # bool condition + base==0 numeric condition excluded
    assert "required_conditions[2].value" not in field_paths  # base==0 -> skip
    assert "required_conditions[3].value" not in field_paths  # bool -> skip

    # numeric required conditions included
    assert "required_conditions[0].value" in field_paths
    assert "required_conditions[1].value" in field_paths

    # optional conditions
    assert "optional_conditions.conditions[0].value" not in field_paths  # bool -> skip
    assert "optional_conditions.conditions[1].value" in field_paths
    assert "optional_conditions.min_required" in field_paths

    # exit_config / stop_loss / take_profit
    assert "stop_loss.value" in field_paths
    assert "stop_loss.offset_pct" in field_paths
    assert "take_profit.value" in field_paths
    assert "take_profit_2.value" in field_paths
    assert "exit_config.trailing.pct" in field_paths
    assert "exit_config.trailing.activation_rr" in field_paths
    assert "exit_config.trailing.offset_pct" in field_paths
    assert "exit_config.tp1_close_pct" in field_paths
    assert "exit_config.max_hold_seconds" in field_paths

    # never emit indicator/module/operator/timeframe
    for p in space:
        assert "indicator" not in p.field_path
        assert "module" not in p.field_path
        assert "operator" not in p.field_path
        assert "timeframe" not in p.field_path


def test_base_zero_numeric_condition_excluded():
    space = build_space(_strategy_dict())
    field_paths = {p.field_path for p in space}
    assert "required_conditions[2].value" not in field_paths


def test_bounds_heuristic_positive_and_negative_base():
    space = build_space(_strategy_dict())
    by_path = {p.field_path: p for p in space}

    positive = by_path["required_conditions[0].value"]  # base=100
    assert positive.low == 50.0
    assert positive.high == 150.0

    negative = by_path["required_conditions[1].value"]  # base=-50
    assert negative.low == -75.0
    assert negative.high == -25.0


def test_hardcoded_bounds_for_exit_fields():
    space = build_space(_strategy_dict())
    by_path = {p.field_path: p for p in space}

    assert by_path["stop_loss.value"].low == 0.1
    assert by_path["stop_loss.value"].high == 5.0
    assert by_path["stop_loss.offset_pct"].low == 0.0
    assert by_path["stop_loss.offset_pct"].high == 1.0
    assert by_path["take_profit.value"].low == 0.5
    assert by_path["take_profit.value"].high == 5.0
    assert by_path["take_profit_2.value"].low == 0.5
    assert by_path["take_profit_2.value"].high == 5.0
    assert by_path["exit_config.trailing.pct"].low == 0.05
    assert by_path["exit_config.trailing.pct"].high == 2.0
    assert by_path["exit_config.trailing.activation_rr"].low == 0.5
    assert by_path["exit_config.trailing.activation_rr"].high == 3.0
    assert by_path["exit_config.trailing.offset_pct"].low == 0.0
    assert by_path["exit_config.trailing.offset_pct"].high == 1.0
    assert by_path["exit_config.tp1_close_pct"].low == 10.0
    assert by_path["exit_config.tp1_close_pct"].high == 100.0
    assert by_path["exit_config.max_hold_seconds"].kind == "int"
    assert by_path["exit_config.max_hold_seconds"].low == 300
    assert by_path["exit_config.max_hold_seconds"].high == 7200

    min_required = by_path["optional_conditions.min_required"]
    assert min_required.kind == "int"
    assert min_required.low == 1
    assert min_required.high == 2  # len(conditions) == 2


def test_extraction_is_deterministic_and_sorted():
    d = _strategy_dict()
    space_a = build_space(d)
    space_b = build_space(d)
    paths_a = [p.field_path for p in space_a]
    paths_b = [p.field_path for p in space_b]
    assert paths_a == paths_b
    assert paths_a == sorted(paths_a)


def test_field_absent_from_base_dict_is_skipped():
    d = {
        "name": "minimal",
        "direction": "LONG",
        "required_conditions": [],
    }
    space = build_space(d)
    assert space == []


class _FakeTrial:
    """Stub trial exposing only suggest_float/suggest_int, fixed return values."""

    def __init__(self, values: dict):
        self._values = values

    def suggest_float(self, name, low, high):
        return self._values[name]

    def suggest_int(self, name, low, high):
        return self._values[name]


def test_suggest_clamps_tp2_to_tp1_when_sampled_below():
    space = [
        ParamSpec(field_path="take_profit.value", kind="float", low=0.5, high=5.0),
        ParamSpec(field_path="take_profit_2.value", kind="float", low=0.5, high=5.0),
    ]
    trial = _FakeTrial({"take_profit.value": 3.0, "take_profit_2.value": 1.0})
    params = suggest(trial, space)
    assert params["take_profit_2.value"] >= params["take_profit.value"]
    assert params["take_profit_2.value"] == 3.0


def test_suggest_returns_all_sampled_values():
    space = [
        ParamSpec(field_path="stop_loss.value", kind="float", low=0.1, high=5.0),
        ParamSpec(field_path="exit_config.max_hold_seconds", kind="int", low=300, high=7200),
    ]
    trial = _FakeTrial({"stop_loss.value": 1.8, "exit_config.max_hold_seconds": 1200})
    params = suggest(trial, space)
    assert params == {"stop_loss.value": 1.8, "exit_config.max_hold_seconds": 1200}


def test_no_runtime_optuna_import_at_module_top_level():
    tree = ast.parse(_SEARCH_SPACE_PATH.read_text(encoding="utf-8"))

    def _is_type_checking_guard(node: ast.If) -> bool:
        test = node.test
        if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
            return True
        return False

    def _walk_non_guarded(nodes, inside_guard=False):
        for node in nodes:
            if isinstance(node, ast.If) and _is_type_checking_guard(node):
                continue  # skip entire TYPE_CHECKING block (body allowed to import optuna)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [n.name for n in node.names] if isinstance(node, ast.Import) else [node.module]
                if any(n and "optuna" in n for n in names):
                    yield node
            if hasattr(node, "body"):
                yield from _walk_non_guarded(node.body)

    violations = list(_walk_non_guarded(tree.body))
    assert violations == [], f"optuna imported outside TYPE_CHECKING: {violations}"
