import hashlib
import json
from datetime import date

import pytest

from backend.generator.fresh_window import (
    select_bounded_fresh_window,
    verify_sealed_window,
)

IS_START = date(2026, 1, 1)
IS_END = date(2026, 2, 1)
COVERAGE_START = date(2026, 1, 13)
COVERAGE_END = date(2026, 1, 20)


def _verify(sealed, ledger):
    return verify_sealed_window(
        sealed,
        ledger,
        is_start=IS_START,
        is_exclusive_end=IS_END,
        coverage_start=COVERAGE_START,
        coverage_exclusive_end=COVERAGE_END,
    )


def _ledger(*timestamps):
    return {
        "schema_version": "2.0",
        "strategy_yaml_sha256": "a" * 64,
        "observations": [
            {"side": "LONG", "timestamp_ms": ts, "observed_price": "80000.0"}
            for ts in timestamps
        ],
    }


def test_selector_anchors_latest_signal_and_caps_at_seven_days():
    # 2026-01-19 15:00 UTC -> exclusive end 2026-01-20.
    sealed = select_bounded_fresh_window(
        ledger=_ledger(1768834800000),
        is_start=date(2026, 1, 1),
        is_exclusive_end=date(2026, 2, 1),
        coverage_start=COVERAGE_START,
        coverage_exclusive_end=COVERAGE_END,
    )
    assert sealed["date_from"] == "2026-01-13"
    assert sealed["date_to"] == "2026-01-20"
    assert sealed["selector"] == "screening-signal-trailing-7d/v1"
    assert _verify(sealed, _ledger(1768834800000)) is True


def test_selector_fails_without_signal_or_authoritative_overlap():
    with pytest.raises(ValueError, match="accepted signal"):
        select_bounded_fresh_window(
            ledger=_ledger(),
            is_start=date(2026, 1, 1),
            is_exclusive_end=date(2026, 2, 1),
            coverage_start=date(2026, 1, 1),
            coverage_exclusive_end=date(2026, 2, 1),
        )


def test_selector_rejects_early_anchor_that_cannot_supply_seven_is_days():
    # 2026-01-03 UTC leaves only three IS days; shortening the Fresh window is unsafe.
    with pytest.raises(ValueError, match="exactly seven"):
        select_bounded_fresh_window(
            ledger=_ledger(1767441600000),
            is_start=date(2026, 1, 1),
            is_exclusive_end=date(2026, 2, 1),
            coverage_start=date(2026, 1, 1),
            coverage_exclusive_end=date(2026, 2, 1),
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("date_from", "2026-01-14", "rule"),
        ("coverage_from", "2026-01-14", "coverage"),
        ("is_from", "2026-01-14", "IS"),
    ],
)
def test_verifier_rederives_duration_rule_and_authority(field, value, message):
    ledger = _ledger(1768834800000)
    sealed = select_bounded_fresh_window(
        ledger=ledger,
        is_start=date(2026, 1, 1),
        is_exclusive_end=date(2026, 2, 1),
        coverage_start=COVERAGE_START,
        coverage_exclusive_end=COVERAGE_END,
    )
    sealed[field] = value
    body = {key: item for key, item in sealed.items() if key != "sealed_window_sha256"}
    sealed["sealed_window_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    with pytest.raises(ValueError, match=message):
        _verify(sealed, ledger)


def test_verifier_rejects_forged_wider_authority_even_with_valid_seal_hash():
    ledger = _ledger(1768834800000)
    sealed = select_bounded_fresh_window(
        ledger=ledger,
        is_start=IS_START,
        is_exclusive_end=IS_END,
        coverage_start=COVERAGE_START,
        coverage_exclusive_end=COVERAGE_END,
    )
    sealed["coverage_from"] = "2026-01-01"
    sealed["coverage_to"] = "2026-02-01"
    body = {key: item for key, item in sealed.items() if key != "sealed_window_sha256"}
    sealed["sealed_window_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(ValueError, match="authority mismatch"):
        _verify(sealed, ledger)
    with pytest.raises(ValueError, match="coverage"):
        select_bounded_fresh_window(
            ledger=_ledger(1768834800000),
            is_start=date(2026, 1, 1),
            is_exclusive_end=date(2026, 2, 1),
            coverage_start=date(2026, 1, 20),
            coverage_exclusive_end=date(2026, 2, 1),
        )
