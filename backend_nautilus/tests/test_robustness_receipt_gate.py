"""Tests for Gate 6C: the paper + testnet-exec robustness-receipt gate.

`scripts/run_live_nautilus.py::_check_robustness_receipt` is a fail-closed
gate that refuses to start a PAPER or --testnet-exec live session unless at
least one ACCEPTABLE Fase C stress-scenarios receipt
(`scripts/run_scenarios_nautilus.py`'s `results/scenarios_<strategy>_*/
scenarios.json`, `promotion_gate` verdict) exists for the strategy.
`--allow-robustness-unvalidated` is an explicit, loudly-logged escape hatch
for diagnostic sessions on either gated lane. MAINNET is untouched (it has
its own gate chain) -- this gate is wired into main() for every lane except
--real/--mainnet-exec, immediately after the M1 latency-receipt gate.

See docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md for the full design and
verdict policy table.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_live_nautilus.py",
)


def _load_module():
    spec = importlib.util.spec_from_file_location("run_live_nautilus_under_test_6c", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_receipt(
    base_dir,
    name,
    *,
    strategy="momentum_long",
    verdict="ROBUST",
    generated_at=None,
    yaml_sha256=None,
    include_meta=True,
):
    run_dir = base_dir / name
    run_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "promotion_gate": verdict,
        "run": {"strategy": strategy},
    }
    if include_meta:
        meta = {"strategy": strategy}
        if generated_at is not None:
            meta["generated_at"] = generated_at
        else:
            meta["generated_at"] = datetime.now(timezone.utc).isoformat()
        if yaml_sha256 is not None:
            meta["strategy_yaml_sha256"] = yaml_sha256
        data["meta"] = meta
    (run_dir / "scenarios.json").write_text(json.dumps(data), encoding="utf-8")
    return run_dir / "scenarios.json"


# ── Missing / malformed / expiry ─────────────────────────────────────────────


def test_missing_results_dir_refuses(tmp_path):
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(missing_root))


def test_no_matching_strategy_receipts_refuses(tmp_path):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_other_strategy_2026-01-01_2026-01-31", strategy="other_strategy")

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_malformed_json_refuses_fail_closed(tmp_path):
    cli = _load_module()
    run_dir = tmp_path / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "scenarios.json").write_text("{not valid json::", encoding="utf-8")

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_missing_meta_block_refuses_no_grandfathering(tmp_path):
    """Gate 6C: unlike the latency gate, a pre-stamp receipt (no `meta` at
    all) is NEVER grandfathered -- it must be refused outright."""
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", include_meta=False)

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_expired_receipt_refuses(tmp_path):
    cli = _load_module()
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=old_ts)

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_fresh_receipt_within_max_age_passes(tmp_path):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31")

    cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_future_dated_receipt_refuses_fail_closed(tmp_path):
    cli = _load_module()
    future_ts = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=future_ts)

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_custom_max_age_days_is_respected(tmp_path):
    cli = _load_module()
    ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=ts)

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), max_age_days=1.0,
        )


def test_env_var_max_age_days_is_respected(tmp_path, monkeypatch):
    cli = _load_module()
    ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=ts)
    monkeypatch.setenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", "1")

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Verdict policy ────────────────────────────────────────────────────────


def test_robust_verdict_passes(tmp_path):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="ROBUST")

    cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


@pytest.mark.parametrize("verdict", ["REJECT", "INCONCLUSIVE"])
def test_reject_and_inconclusive_verdicts_block(tmp_path, verdict):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict=verdict)

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_caution_blocks_by_default(tmp_path):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_caution_passes_with_env_opt_in(tmp_path, monkeypatch, caplog):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")
    monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", "1")

    with caplog.at_level(logging.WARNING):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))

    assert any("CAUTION" in record.message for record in caplog.records)


def test_caution_passes_with_injectable_accept_caution_flag(tmp_path):
    """Same as the env-opt-in case but via the injectable kwarg (deterministic,
    no monkeypatch needed)."""
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")

    cli._check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path), accept_caution=True,
    )


def test_refusal_message_names_best_verdict_found(tmp_path):
    cli = _load_module()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="REJECT")

    with pytest.raises(cli.RobustnessReceiptError) as excinfo:
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert "REJECT" in str(excinfo.value.message)


# ── Prefix collision ─────────────────────────────────────────────────────────


def test_prefix_collision_receipt_refuses_fail_closed(tmp_path):
    """A receipt dir whose name is glob-matched by a PREFIX strategy name
    (e.g. 'momentum_long' matching 'momentum_long_v2_*') must NOT be trusted
    unless its meta.strategy field is an EXACT match."""
    cli = _load_module()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_v2_2026-01-01_2026-01-31",
        strategy="momentum_long_v2", verdict="ROBUST",
    )

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Escape hatch ──────────────────────────────────────────────────────────


def test_allow_robustness_unvalidated_bypasses_gate_with_warning(tmp_path, caplog):
    cli = _load_module()
    missing_root = tmp_path / "does_not_exist"

    with caplog.at_level(logging.WARNING):
        cli._check_robustness_receipt(
            "momentum_long", results_root=str(missing_root), allow_unvalidated=True,
        )

    assert any(
        "BYPASSED" in record.message or "bypassed" in record.message.lower()
        for record in caplog.records
    )


def test_allow_robustness_unvalidated_bypasses_expiry_and_verdict_too(tmp_path):
    cli = _load_module()
    old_ts = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="REJECT", generated_at=old_ts,
    )

    cli._check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path), allow_unvalidated=True,
    )


# ── Content-bind (strategy YAML sha256) ─────────────────────────────────────


def test_yaml_hash_mismatch_rejects_receipt(tmp_path):
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_match_accepts_receipt(tmp_path):
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    current_hash = cli._sha256_file(str(yaml_path))

    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256=current_hash,
    )

    cli._check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
    )


def test_yaml_hash_absent_rejects_when_yaml_path_given_no_grandfathering(tmp_path):
    """Gate 6C: unlike the latency gate's back-compat, a receipt missing
    strategy_yaml_sha256 (but WITH a meta block) is still rejected when the
    caller passes strategy_yaml_path -- no grandfathering."""
    cli = _load_module()
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31")  # no yaml_sha256

    with pytest.raises(cli.RobustnessReceiptError):
        cli._check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_check_skipped_when_no_strategy_yaml_path_given(tmp_path):
    """When the caller doesn't pass strategy_yaml_path at all, the content-
    bind check is skipped entirely."""
    cli = _load_module()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )

    cli._check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Producer -> consumer round-trip (integration) ────────────────────────────


def test_stamped_scenarios_json_from_cli_is_accepted_by_gate(tmp_path):
    """Integration: the exact `meta` shape stamped by
    `run_scenarios_nautilus.py::_build_receipt_meta` must be accepted by the
    gate -- not just a hand-written test fixture."""
    import argparse
    import importlib.util as _ilu

    scenarios_script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "scripts", "run_scenarios_nautilus.py",
    )
    spec = _ilu.spec_from_file_location("run_scenarios_nautilus_under_test", scenarios_script)
    scenarios_cli = _ilu.module_from_spec(spec)
    spec.loader.exec_module(scenarios_cli)

    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    yaml_path = strategies_dir / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    args = argparse.Namespace(strategy="momentum_long", strategies_dir=str(strategies_dir))
    meta = scenarios_cli._build_receipt_meta(args)

    live_cli = _load_module()
    run_dir = tmp_path / "results" / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    report_dict = {"promotion_gate": "ROBUST", "run": {"strategy": "momentum_long"}, "meta": meta}
    (run_dir / "scenarios.json").write_text(json.dumps(report_dict), encoding="utf-8")

    live_cli._check_robustness_receipt(
        "momentum_long",
        results_root=str(tmp_path / "results"),
        strategy_yaml_path=str(yaml_path),
    )
