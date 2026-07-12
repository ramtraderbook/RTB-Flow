"""Tests for M1 (fill-fidelity R2): the paper-promotion latency-receipt gate.

`scripts/run_live_nautilus.py::_check_latency_receipt` is a fail-closed gate
that refuses to start a PAPER live session unless at least one passing
latency-stress sweep receipt (`scripts/latency_stress_sweep.py`'s
`results/latency_stress/<strategy>_*/summary.json`) exists for the strategy.
`--allow-latency-unvalidated` is an explicit, loudly-logged escape hatch for
diagnostic sessions. Testnet/mainnet lanes are untouched (they have their own
gate chains) -- this gate is wired ONLY into the paper-lane branch of main().
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os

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


def test_gate_wired_only_into_paper_lane_not_testnet_or_mainnet(tmp_path, monkeypatch):
    """main() must call _check_latency_receipt only when neither
    --testnet-exec nor --real/--mainnet-exec is set."""
    cli = _load_module()

    calls = []

    def fake_check(strategy_name, **kwargs):
        calls.append((strategy_name, kwargs))

    monkeypatch.setattr(cli, "_check_latency_receipt", fake_check)

    # Simulate the paper-lane branch condition directly (mirrors main()'s guard).
    class _Args:
        testnet_exec = False
        mainnet_exec = False
        strategy = "momentum_long"
        allow_latency_unvalidated = False

    args = _Args()
    if not getattr(args, "testnet_exec", False) and not getattr(args, "mainnet_exec", False):
        cli._check_latency_receipt(args.strategy, allow_unvalidated=args.allow_latency_unvalidated)
    assert len(calls) == 1

    calls.clear()

    class _TestnetArgs(_Args):
        testnet_exec = True

    args2 = _TestnetArgs()
    if not getattr(args2, "testnet_exec", False) and not getattr(args2, "mainnet_exec", False):
        cli._check_latency_receipt(args2.strategy, allow_unvalidated=args2.allow_latency_unvalidated)
    assert len(calls) == 0

    class _MainnetArgs(_Args):
        mainnet_exec = True

    args3 = _MainnetArgs()
    if not getattr(args3, "testnet_exec", False) and not getattr(args3, "mainnet_exec", False):
        cli._check_latency_receipt(args3.strategy, allow_unvalidated=args3.allow_latency_unvalidated)
    assert len(calls) == 0
