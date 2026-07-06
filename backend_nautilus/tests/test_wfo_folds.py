"""Tests de `wfo/purged_folds.py` — matematica de fechas pura, determinista.

Mirror de estilo de `test_robustness_determinism.py`. Sin I/O, sin RNG.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date, timedelta

import pytest

from backend_nautilus.analysis.wfo.contracts import WfoError
from backend_nautilus.analysis.wfo.purged_folds import generate_folds


def _known_case_kwargs():
    return dict(
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=3,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
    )


def test_determinism_byte_identical():
    kwargs = _known_case_kwargs()
    folds_a = generate_folds(**kwargs)
    folds_b = generate_folds(**kwargs)
    json_a = json.dumps([dataclasses.asdict(f) for f in folds_a], sort_keys=True, default=str)
    json_b = json.dumps([dataclasses.asdict(f) for f in folds_b], sort_keys=True, default=str)
    assert json_a == json_b


def test_known_case_exact_windows():
    folds = generate_folds(**_known_case_kwargs())
    assert len(folds) == 3

    origin0 = date(2026, 2, 13)
    for k, fold in enumerate(folds):
        fold_origin = origin0 + timedelta(days=5 * k)
        expected_is_from = fold_origin
        expected_is_to_raw = fold_origin + timedelta(days=10 - 1)
        expected_is_to_purged = expected_is_to_raw - timedelta(days=1)
        expected_oos_from = fold_origin + timedelta(days=10 + 1)
        expected_oos_to = expected_oos_from + timedelta(days=5 - 1)

        assert fold.fold_id == k
        assert fold.is_from == expected_is_from.isoformat()
        assert fold.is_to == expected_is_to_purged.isoformat()
        assert fold.oos_from == expected_oos_from.isoformat()
        assert fold.oos_to == expected_oos_to.isoformat()
        assert fold.purge_days == 1
        assert fold.embargo_days == 1
        assert fold.gap_days == 1 + 1 + 1


def test_purge_embargo_invariant_and_gap_days():
    folds = generate_folds(**_known_case_kwargs())
    for fold in folds:
        is_to = date.fromisoformat(fold.is_to)
        oos_from = date.fromisoformat(fold.oos_from)
        assert is_to + timedelta(days=fold.embargo_days) < oos_from
        assert fold.gap_days == fold.purge_days + fold.embargo_days + 1


def test_rolling_stride_between_folds():
    folds = generate_folds(**_known_case_kwargs())
    for k in range(len(folds) - 1):
        origin_k = date.fromisoformat(folds[k].is_from)
        origin_k1 = date.fromisoformat(folds[k + 1].is_from)
        assert (origin_k1 - origin_k).days == 5  # oos_days stride


def test_overflow_raises_wfo_error():
    kwargs = _known_case_kwargs()
    kwargs["date_to"] = "2026-02-28"  # window too short for k=3
    with pytest.raises(WfoError):
        generate_folds(**kwargs)


def test_edge_zero_purge_zero_embargo_still_strict():
    kwargs = _known_case_kwargs()
    kwargs["purge_days"] = 0
    kwargs["embargo_days"] = 0
    folds = generate_folds(**kwargs)
    for fold in folds:
        is_to = date.fromisoformat(fold.is_to)
        oos_from = date.fromisoformat(fold.oos_from)
        assert is_to < oos_from
        assert fold.gap_days == 1


def test_negative_embargo_days_raises():
    kwargs = _known_case_kwargs()
    kwargs["embargo_days"] = -1
    with pytest.raises(WfoError, match="embargo_days"):
        generate_folds(**kwargs)


def test_negative_purge_days_raises():
    kwargs = _known_case_kwargs()
    kwargs["purge_days"] = -1
    with pytest.raises(WfoError, match="purge_days"):
        generate_folds(**kwargs)


def test_purge_days_gte_is_days_raises():
    kwargs = _known_case_kwargs()
    kwargs["purge_days"] = kwargs["is_days"]  # purge == is_days -> IS window empty
    with pytest.raises(WfoError, match="purge_days"):
        generate_folds(**kwargs)


def test_zero_is_days_raises():
    kwargs = _known_case_kwargs()
    kwargs["is_days"] = 0
    with pytest.raises(WfoError, match="is_days"):
        generate_folds(**kwargs)


def test_zero_oos_days_raises():
    kwargs = _known_case_kwargs()
    kwargs["oos_days"] = 0
    with pytest.raises(WfoError, match="oos_days"):
        generate_folds(**kwargs)


def test_zero_k_folds_raises():
    kwargs = _known_case_kwargs()
    kwargs["k_folds"] = 0
    with pytest.raises(WfoError, match="k_folds"):
        generate_folds(**kwargs)


# ── GROUP G (judgment-day round 3) — independent post-construction guard ────
#
# The inline "Guardrail #3" check during construction algebraically reduces
# to `purge_days >= -1` given how is_to_purged/oos_from share the same
# fold_origin/is_days derivation (tautological, always true given the
# purge_days>=0 guard already enforced earlier) — it gives false confidence.
# `_validate_fold_geometry` is an INDEPENDENT check: it re-parses a
# `FoldSpec`'s OWN emitted is_to/oos_from/embargo_days fields, with no
# knowledge of (or dependency on) how those strings were derived. A
# hand-constructed, deliberately-overlapping FoldSpec (NOT reachable via
# generate_folds's own formula) must still be caught.


def test_validate_fold_geometry_catches_hand_constructed_overlap():
    from backend_nautilus.analysis.wfo.contracts import FoldSpec
    from backend_nautilus.analysis.wfo.purged_folds import _validate_fold_geometry

    overlapping_spec = FoldSpec(
        fold_id=0,
        is_from="2026-02-13",
        is_to="2026-02-25",  # deliberately overlaps oos_from below
        oos_from="2026-02-20",
        oos_to="2026-02-27",
        purge_days=1,
        embargo_days=1,
        gap_days=0,
    )
    with pytest.raises(WfoError, match="purge/embargo overlap"):
        _validate_fold_geometry(overlapping_spec)


def test_validate_fold_geometry_accepts_valid_non_overlapping_spec():
    from backend_nautilus.analysis.wfo.contracts import FoldSpec
    from backend_nautilus.analysis.wfo.purged_folds import _validate_fold_geometry

    valid_spec = FoldSpec(
        fold_id=0,
        is_from="2026-02-13",
        is_to="2026-02-20",
        oos_from="2026-02-23",
        oos_to="2026-02-27",
        purge_days=1,
        embargo_days=1,
        gap_days=3,
    )
    _validate_fold_geometry(valid_spec)  # must not raise


def test_generate_folds_still_calls_the_independent_guard(monkeypatch):
    """Sanity: generate_folds's own emitted folds must also pass through
    `_validate_fold_geometry` (not just the tautological inline check)."""
    import backend_nautilus.analysis.wfo.purged_folds as purged_folds_mod

    calls = []
    original = purged_folds_mod._validate_fold_geometry

    def spy(spec):
        calls.append(spec)
        return original(spec)

    monkeypatch.setattr(purged_folds_mod, "_validate_fold_geometry", spy)

    folds = generate_folds(**_known_case_kwargs())
    assert len(calls) == len(folds) == 3
