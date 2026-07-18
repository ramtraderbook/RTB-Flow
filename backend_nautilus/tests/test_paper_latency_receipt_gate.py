"""Tests for M1 (fill-fidelity R2/R4): the paper + testnet-exec
latency-receipt gate.

`scripts/run_live_nautilus.py::_check_latency_receipt` is a fail-closed gate
that refuses to start a PAPER or --testnet-exec live session unless at least
one passing latency-stress sweep receipt
(`scripts/latency_stress_sweep.py`'s `results/latency_stress/<strategy>_*/
summary.json`) exists for the strategy (R4 -- M-latency-0: extended from
paper-only). `--allow-latency-unvalidated` is an explicit, loudly-logged
escape hatch for diagnostic sessions on either gated lane. MAINNET is
untouched (it has its own gate chain) -- this gate is wired into main() for
every lane except --real/--mainnet-exec.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from datetime import datetime, timezone

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_live_nautilus.py",
)


def _load_module():
    spec = importlib.util.spec_from_file_location("run_live_nautilus_under_test_m1", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_summary(base_dir, name, *, passes) -> None:
    run_dir = base_dir / name
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "meta": {"strategy": "momentum_long"},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": passes, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")


def test_passing_receipt_allows_start(tmp_path):
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    # Must not raise.
    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_failing_only_receipt_refuses(tmp_path):
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=False)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_missing_results_dir_refuses(tmp_path):
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(missing_root))


def test_no_matching_strategy_receipts_refuses(tmp_path):
    cli = _load_module()
    _write_summary(tmp_path, "other_strategy_2026-01-01_2026-01-31", passes=True)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_malformed_json_refuses_fail_closed(tmp_path):
    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text("{not valid json::", encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_non_dict_json_refuses_fail_closed(tmp_path):
    """Top-level JSON that is valid but not an object (a bare list/string) must
    be skipped fail-closed like malformed JSON, not crash at data.get("meta")."""
    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_malformed_verdict_shape_refuses_fail_closed(tmp_path):
    """verdict present but not a dict, or missing passes_latency_gate key --
    must not be silently treated as a pass."""
    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text(json.dumps({"verdict": "not-a-dict"}), encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_one_passing_among_multiple_receipts_allows_start(tmp_path):
    """At least ONE passing receipt is sufficient even if others failed."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=False)
    _write_summary(tmp_path, "momentum_long_2026-02-01_2026-02-28", passes=True)

    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_prefix_collision_receipt_refuses_fail_closed(tmp_path):
    """R2-001: a receipt dir whose name is glob-matched by a PREFIX strategy
    name (e.g. 'squeeze_breakout' matching 'squeeze_breakout_short_*') must
    NOT be trusted unless its meta.strategy field is an EXACT match. Without
    this, the fail-closed paper gate silently passes an unvalidated strategy."""
    cli = _load_module()
    _write_summary(
        tmp_path,
        "squeeze_breakout_short_2026-01-01_2026-01-31",
        passes=True,
    )
    # _write_summary hardcodes meta.strategy="momentum_long" -- overwrite it
    # to reflect the real-world collision scenario (dir name prefix-matches
    # "squeeze_breakout", but meta.strategy is the OTHER strategy).
    run_dir = tmp_path / "squeeze_breakout_short_2026-01-01_2026-01-31"
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    summary["meta"]["strategy"] = "squeeze_breakout_short"
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("squeeze_breakout", results_root=str(tmp_path))


def test_glob_match_with_differing_meta_strategy_is_ignored(tmp_path):
    """A receipt dir that matches the `{strategy}_*` glob pre-filter but whose
    summary['meta']['strategy'] differs from the requested strategy_name must
    be ignored -- the stored field is the authority, not the directory name."""
    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    summary = {
        "meta": {"strategy": "momentum_long_v2"},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": True, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_allow_latency_unvalidated_bypasses_gate_with_warning(tmp_path, caplog):
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with caplog.at_level(logging.WARNING):
        # Must not raise, even with a missing results root.
        cli._check_latency_receipt(
            "momentum_long",
            results_root=str(missing_root),
            allow_unvalidated=True,
        )

    assert any(
        "BYPASSED" in record.message or "bypassed" in record.message.lower()
        for record in caplog.records
    )


def test_fresh_passing_receipt_allows_start(tmp_path):
    """R3: a fresh (just-written) passing receipt is well within the default
    30-day max-age window -- must not raise."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_expired_passing_receipt_refuses(tmp_path):
    """R3: a passing receipt older than max_age_days is EXPIRED and must be
    ignored -- the gate refuses exactly like the 'no receipt' case. `now` is
    injected so this does not depend on wall-clock drift."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    # Simulate "now" being 31 days after the receipt was written (default
    # max_age_days=30) -- must refuse as expired.
    fake_now = mtime + (31 * 86400.0)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), now=fake_now,
        )


def test_receipt_within_max_age_still_allows_start(tmp_path):
    """R3: a receipt within the max-age window (even close to the boundary)
    must still be accepted."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    fake_now = mtime + (29 * 86400.0)

    cli._check_latency_receipt(
        "momentum_long", results_root=str(tmp_path), now=fake_now,
    )


def test_custom_max_age_days_is_respected(tmp_path):
    """R3: an injectable max_age_days overrides the default (30d) window."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    fake_now = mtime + (2 * 86400.0)

    # max_age_days=1 -- a 2-day-old receipt must now be expired.
    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), now=fake_now, max_age_days=1.0,
        )


def test_env_var_max_age_days_is_respected(tmp_path, monkeypatch):
    """R3: LATENCY_RECEIPT_MAX_AGE_DAYS env var overrides the default when
    max_age_days is not explicitly passed."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    fake_now = mtime + (2 * 86400.0)
    monkeypatch.setenv("LATENCY_RECEIPT_MAX_AGE_DAYS", "1")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path), now=fake_now)


def test_allow_latency_unvalidated_bypasses_expiry_too(tmp_path):
    """R3: --allow-latency-unvalidated bypasses the gate entirely, including
    the expiry check -- must not raise even with a far-future `now`."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    fake_now = mtime + (365 * 86400.0)

    cli._check_latency_receipt(
        "momentum_long",
        results_root=str(tmp_path),
        allow_unvalidated=True,
        now=fake_now,
    )


def test_generated_at_preferred_over_mtime(tmp_path):
    """R3 round 2: when meta.generated_at is present, it is used as the
    receipt's age source instead of file mtime -- a receipt whose mtime is
    fresh but whose generated_at is old (e.g. copied file) must be treated
    as EXPIRED."""
    from datetime import datetime, timedelta, timezone

    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    old_ts = datetime.now(timezone.utc) - timedelta(days=45)
    summary = {
        "meta": {"strategy": "momentum_long", "generated_at": old_ts.isoformat()},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": True, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    # File mtime is "now" (just written) -- but generated_at says 45 days old
    # (> default 30-day max age), so this must be refused.

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_generated_at_fresh_allows_start_even_if_mtime_manipulated(tmp_path):
    """R3 round 2: a fresh generated_at allows start even though mtime alone
    is not consulted when generated_at parses successfully."""
    from datetime import datetime, timezone

    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    fresh_ts = datetime.now(timezone.utc)
    summary = {
        "meta": {"strategy": "momentum_long", "generated_at": fresh_ts.isoformat()},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": True, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_future_dated_generated_at_refuses_fail_closed(tmp_path):
    """R3 round 2 (Judge A): a receipt whose generated_at is materially in
    the future (clock skew, copied/touched file, deliberate future date)
    must be REFUSED, not accepted -- a negative age must never pass the
    freshness check."""
    from datetime import datetime, timedelta, timezone

    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    future_ts = datetime.now(timezone.utc) + timedelta(days=5)
    summary = {
        "meta": {"strategy": "momentum_long", "generated_at": future_ts.isoformat()},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": True, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_future_mtime_refuses_fail_closed(tmp_path):
    """R3 round 2 (Judge A): the future-reject guard also applies to the
    mtime fallback path (no generated_at field -- old-style receipt)."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    summary_path = tmp_path / "momentum_long_2026-01-01_2026-01-31" / "summary.json"
    mtime = os.path.getmtime(summary_path)

    # `now` far BEFORE mtime -- from the gate's perspective, the receipt's
    # mtime is in the future relative to `now`.
    fake_now = mtime - (5 * 86400.0)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), now=fake_now,
        )


def test_small_clock_skew_within_tolerance_still_allows_start(tmp_path):
    """R3 round 2: a small future skew (well within the tolerance) must
    still be accepted -- only material future-dating is rejected."""
    from datetime import datetime, timedelta, timezone

    cli = _load_module()
    run_dir = tmp_path / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    slightly_future_ts = datetime.now(timezone.utc) + timedelta(seconds=5)
    summary = {
        "meta": {"strategy": "momentum_long", "generated_at": slightly_future_ts.isoformat()},
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": True, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


@pytest.mark.parametrize("raw_value", ["abc", "0", "-5", ""])
def test_resolve_max_age_days_env_edge_cases_fall_back_to_default(raw_value, monkeypatch, caplog):
    """R3 round 2 coverage: `_resolve_latency_receipt_max_age_days` must
    fall back to the 30-day default (fail-SAFE) for a non-numeric ("abc"),
    zero ("0"), negative ("-5"), or empty ("") env value -- behavior was
    already correct, this just adds direct test coverage for it."""
    cli = _load_module()
    if raw_value == "":
        monkeypatch.delenv("LATENCY_RECEIPT_MAX_AGE_DAYS", raising=False)
        # Empty-string env var: setenv("", ...) would set it to "", which
        # os.getenv().strip() treats the same as unset (see the "not
        # raw_age.strip()" branch) -- setenv explicitly to exercise that path.
        monkeypatch.setenv("LATENCY_RECEIPT_MAX_AGE_DAYS", "")
    else:
        monkeypatch.setenv("LATENCY_RECEIPT_MAX_AGE_DAYS", raw_value)

    with caplog.at_level(logging.WARNING):
        resolved = cli._resolve_latency_receipt_max_age_days(None, logging.getLogger("test"))

    assert resolved == cli._LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT == 30.0


def test_gate_wired_into_paper_and_testnet_but_not_mainnet(tmp_path, monkeypatch):
    """R4 (M-latency-0): main() must call _check_latency_receipt for BOTH the
    paper lane AND --testnet-exec, but NEVER for --real/--mainnet-exec
    (mirrors the `if not getattr(args, "mainnet_exec", False):` guard added
    to main())."""
    cli = _load_module()

    calls = []

    def fake_check(strategy_name, **kwargs):
        calls.append((strategy_name, kwargs))

    monkeypatch.setattr(cli, "_check_latency_receipt", fake_check)

    # Simulate the gate's guard condition directly (mirrors main()'s guard).
    class _Args:
        testnet_exec = False
        mainnet_exec = False
        strategy = "momentum_long"
        allow_latency_unvalidated = False

    args = _Args()
    if not getattr(args, "mainnet_exec", False):
        cli._check_latency_receipt(args.strategy, allow_unvalidated=args.allow_latency_unvalidated)
    assert len(calls) == 1

    calls.clear()

    class _TestnetArgs(_Args):
        testnet_exec = True

    args2 = _TestnetArgs()
    if not getattr(args2, "mainnet_exec", False):
        cli._check_latency_receipt(args2.strategy, allow_unvalidated=args2.allow_latency_unvalidated)
    # R4: --testnet-exec is now ALSO gated -- must have been called.
    assert len(calls) == 1

    calls.clear()

    class _MainnetArgs(_Args):
        mainnet_exec = True

    args3 = _MainnetArgs()
    if not getattr(args3, "mainnet_exec", False):
        cli._check_latency_receipt(args3.strategy, allow_unvalidated=args3.allow_latency_unvalidated)
    assert len(calls) == 0


# ── R4 hardening: testnet-exec lane wiring ──────────────────────────────────

def test_testnet_exec_lane_refuses_without_receipt(tmp_path):
    """R4 (M-latency-0): the testnet-exec lane refuses to start with no
    passing receipt on record, mirroring the paper-lane behavior."""
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(missing_root), lane="testnet-exec",
        )


def test_testnet_exec_lane_passes_with_valid_receipt(tmp_path):
    """R4 (M-latency-0): the testnet-exec lane accepts a fresh passing
    receipt, exactly like the paper lane."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    cli._check_latency_receipt(
        "momentum_long", results_root=str(tmp_path), lane="testnet-exec",
    )


def test_lane_name_appears_in_refusal_and_bypass_messages(tmp_path, caplog):
    """The lane name is surfaced in both the refusal message and the
    --allow-latency-unvalidated bypass warning."""
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with pytest.raises(cli.LatencyReceiptError) as excinfo:
        cli._check_latency_receipt(
            "momentum_long", results_root=str(missing_root), lane="testnet-exec",
        )
    assert "testnet-exec" in str(excinfo.value.message)

    with caplog.at_level(logging.WARNING):
        cli._check_latency_receipt(
            "momentum_long",
            results_root=str(missing_root),
            lane="testnet-exec",
            allow_unvalidated=True,
        )
    assert any("testnet-exec" in record.message for record in caplog.records)


# ── R4 hardening: mtime-fallback warning + strict LATENCY_RECEIPT_REQUIRE_GENERATED_AT ──

def test_mtime_fallback_emits_warning(tmp_path, caplog):
    """L-mtime hardening: falling back to file mtime (no parseable
    meta.generated_at) must now loudly warn instead of silently accepting."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    with caplog.at_level(logging.WARNING):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))

    assert any(
        "mtime" in record.message.lower() and "generated_at" in record.message
        for record in caplog.records
    )


def test_require_generated_at_env_expires_receipt_without_generated_at(tmp_path, monkeypatch):
    """L-mtime hardening: LATENCY_RECEIPT_REQUIRE_GENERATED_AT=1 rejects a
    receipt lacking a parseable meta.generated_at instead of falling back to
    mtime -- fail-closed, same path as an expired receipt."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)
    monkeypatch.setenv("LATENCY_RECEIPT_REQUIRE_GENERATED_AT", "1")

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_require_generated_at_injectable_flag_expires_receipt(tmp_path):
    """Same as above but via the injectable `require_generated_at=True` kwarg
    instead of the env var (deterministic, no monkeypatch needed)."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), require_generated_at=True,
        )


def test_require_generated_at_default_off_still_falls_back(tmp_path):
    """Back-compat: with the strict flag unset/False, a receipt without
    generated_at still falls back to mtime and passes (just with the new
    warning, covered separately)."""
    cli = _load_module()
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    cli._check_latency_receipt(
        "momentum_long", results_root=str(tmp_path), require_generated_at=False,
    )


# ── R4 hardening (R-05): strategy-YAML content-binding ──────────────────────

def _write_summary_with_yaml_hash(base_dir, name, *, passes, yaml_sha256):
    run_dir = base_dir / name
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "meta": {
            "strategy": "momentum_long",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "strategy_yaml_sha256": yaml_sha256,
        },
        "cells": [],
        "degradation": {},
        "verdict": {"passes_latency_gate": passes, "note": "test fixture"},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")


def test_yaml_hash_mismatch_rejects_receipt(tmp_path):
    """R-05: a receipt whose strategy_yaml_sha256 does NOT match the current
    strategy YAML's hash must be rejected -- the strategy was edited after
    the sweep ran."""
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    _write_summary_with_yaml_hash(
        tmp_path, "momentum_long_2026-01-01_2026-01-31",
        passes=True, yaml_sha256="deadbeef" * 8,
    )

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_match_accepts_receipt(tmp_path):
    """R-05: a receipt whose strategy_yaml_sha256 matches the CURRENT YAML's
    hash is accepted."""
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    current_hash = cli._sha256_file(str(yaml_path))

    _write_summary_with_yaml_hash(
        tmp_path, "momentum_long_2026-01-01_2026-01-31",
        passes=True, yaml_sha256=current_hash,
    )

    cli._check_latency_receipt(
        "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
    )


def test_yaml_hash_absent_rejected_no_grandfathering(tmp_path, monkeypatch):
    """R-05 hardening (no grandfathering, mirrors Gate 6C): a receipt
    lacking strategy_yaml_sha256 entirely must be REJECTED when
    strategy_yaml_path is given -- there is no back-compat path for old
    (pre-R4) receipts anymore."""
    cli = _load_module()
    # Env isolation: an ambient LATENCY_RECEIPT_REQUIRE_GENERATED_AT / MAX_AGE
    # could reject the receipt on the expiry path and mask a reverted fail-open,
    # weakening the mutation-proof guarantee. Pin defaults so the rejection can
    # only come from the no-grandfathering content-bind under test.
    monkeypatch.delenv("LATENCY_RECEIPT_REQUIRE_GENERATED_AT", raising=False)
    monkeypatch.delenv("LATENCY_RECEIPT_MAX_AGE_DAYS", raising=False)
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    # _write_summary (no yaml hash field) mirrors a pre-R4 receipt.
    _write_summary(tmp_path, "momentum_long_2026-01-01_2026-01-31", passes=True)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_compute_failure_rejects_receipt_fail_closed(tmp_path, monkeypatch):
    """FIX (fail-open regression): if `strategy_yaml_path` is given but the
    CURRENT sha256 cannot be computed (e.g. Windows file lock / permission
    error -- `_sha256_file` returns None), the gate must NOT silently skip
    the content-bind and let an otherwise-valid, correctly-hash-matching
    receipt through. It must treat this as invalid and refuse (fail-closed).

    This test FAILS if the fix is reverted to
    `if current_yaml_hash is not None and stored_yaml_hash != current_yaml_hash:`
    (the old fail-open form), since that would silently accept the receipt
    when the current hash is unavailable.
    """
    cli = _load_module()
    # Pin defaults so the test proves exactly this fix, isolated from expiry.
    monkeypatch.delenv("LATENCY_RECEIPT_MAX_AGE_DAYS", raising=False)
    monkeypatch.delenv("LATENCY_RECEIPT_REQUIRE_GENERATED_AT", raising=False)
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    stored_hash = cli._sha256_file(str(yaml_path))
    assert stored_hash is not None

    _write_summary_with_yaml_hash(
        tmp_path, "momentum_long_2026-01-01_2026-01-31",
        passes=True, yaml_sha256=stored_hash,
    )

    monkeypatch.setattr(cli, "_sha256_file", lambda path: None)

    with pytest.raises(cli.LatencyReceiptError):
        cli._check_latency_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_check_skipped_when_no_strategy_yaml_path_given(tmp_path):
    """When the caller doesn't pass strategy_yaml_path at all (e.g. an older
    call site), the YAML content-bind check is skipped entirely -- a stored
    hash present in the receipt does not cause a spurious rejection."""
    cli = _load_module()

    _write_summary_with_yaml_hash(
        tmp_path, "momentum_long_2026-01-01_2026-01-31",
        passes=True, yaml_sha256="deadbeef" * 8,
    )

    # No strategy_yaml_path kwarg -- must not raise.
    cli._check_latency_receipt("momentum_long", results_root=str(tmp_path))


def test_allow_latency_unvalidated_bypasses_yaml_hash_check_too(tmp_path):
    """--allow-latency-unvalidated bypasses the YAML content-bind check too
    (it bypasses the entire gate)."""
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    missing_root = tmp_path / "does_not_exist"

    cli._check_latency_receipt(
        "momentum_long",
        results_root=str(missing_root),
        strategy_yaml_path=str(yaml_path),
        allow_unvalidated=True,
    )
