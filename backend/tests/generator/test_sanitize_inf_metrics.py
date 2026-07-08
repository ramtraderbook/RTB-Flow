"""FIX 4 / FIX 6 — unit tests for generator_routes._sanitize_inf_metrics.

Pure function tests (no DB / no HTTP): the sanitizer maps non-finite
profit_factor/sortino to a finite sentinel so the API->UI JSON stays valid and the
frontend renders "∞" green instead of null/red. NaN is coerced to None (missing),
NOT to -sentinel. The input dict must never be mutated.
"""

from __future__ import annotations

import json
import math

from backend.api.generator_routes import _INF_METRIC_SENTINEL, _sanitize_inf_metrics


def test_top_level_inf_becomes_sentinel():
    out = _sanitize_inf_metrics({"profit_factor": float("inf")})
    assert out["profit_factor"] == _INF_METRIC_SENTINEL


def test_top_level_negative_inf_becomes_negative_sentinel():
    out = _sanitize_inf_metrics({"sortino": float("-inf")})
    assert out["sortino"] == -_INF_METRIC_SENTINEL


def test_nested_dict_fitness_json_inf_becomes_sentinel():
    out = _sanitize_inf_metrics({"fitness_json": {"profit_factor": float("inf")}})
    assert out["fitness_json"]["profit_factor"] == _INF_METRIC_SENTINEL


def test_raw_string_fitness_json_infinity_token_reserialized_to_strict_json():
    # A raw JSON string carrying the bare `Infinity` token is invalid strict JSON —
    # the frontend JSON.parse would throw. It must be re-serialized with the sentinel.
    raw = '{"profit_factor": Infinity, "liquidated": true}'
    out = _sanitize_inf_metrics({"fitness_json": raw})
    reparsed = json.loads(out["fitness_json"])  # must be strict-valid now
    assert reparsed["profit_factor"] == _INF_METRIC_SENTINEL
    assert reparsed["liquidated"] is True


def test_nan_profit_factor_becomes_none_not_negative_sentinel():
    # FIX 6a: NaN is an upstream computation error → None (missing), never -sentinel.
    out = _sanitize_inf_metrics({"profit_factor": float("nan")})
    assert out["profit_factor"] is None


def test_raw_string_stray_infinity_in_other_field_is_sanitized():
    # FIX 6b: a stray Infinity in a NON-metric field must also be coerced so the whole
    # blob (incl. the liquidated flag) survives JSON.parse on the frontend.
    raw = '{"profit_factor": 1.5, "some_other": Infinity, "liquidated": true}'
    out = _sanitize_inf_metrics({"fitness_json": raw})
    reparsed = json.loads(out["fitness_json"])
    assert reparsed["some_other"] == _INF_METRIC_SENTINEL
    assert reparsed["liquidated"] is True
    assert reparsed["profit_factor"] == 1.5


def test_bool_value_passes_through_untouched():
    out = _sanitize_inf_metrics({"profit_factor": 1.2, "fitness_json": {"liquidated": True}})
    assert out["fitness_json"]["liquidated"] is True
    assert out["profit_factor"] == 1.2


def test_input_dict_not_mutated():
    src = {"profit_factor": float("inf"), "fitness_json": {"sortino": float("inf")}}
    _sanitize_inf_metrics(src)
    assert math.isinf(src["profit_factor"])
    assert math.isinf(src["fitness_json"]["sortino"])


def test_finite_values_unchanged():
    src = {"profit_factor": 2.5, "sortino": -0.3, "fitness_json": {"profit_factor": 1.1}}
    out = _sanitize_inf_metrics(src)
    assert out["profit_factor"] == 2.5
    assert out["sortino"] == -0.3
    assert out["fitness_json"]["profit_factor"] == 1.1
