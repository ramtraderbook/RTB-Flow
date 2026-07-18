"""Tests for the shared Gate 6C module: `backend_nautilus/live/robustness_gate.py`.

Mirrors the full existing matrix in `test_robustness_receipt_gate.py` (which
loads `scripts/run_live_nautilus.py` and proves the extraction is a pure move)
directly against the canonical `check_robustness_receipt` function, plus new
coverage specific to the extraction:

  - `strategy_yaml_sha256s` (the non-file content-bind entry point used by
    `generator_routes.py::save_strategy_to_production`) including LF/CRLF
    hash-set matching.
  - `bound_fresh_verdicts` population rules (only for receipts that passed
    meta-match + content-bind + expiry but failed the verdict policy).
  - The `RobustnessReceiptRejected` exception field contract.
  - The module imports without `nautilus_trader` ever entering `sys.modules`
    as a transitive dependency (stdlib-only requirement, Decision #1).

See `docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md` and
`openspec/changes/2026-07-17-robustness-gate-6c-generator-wiring/design.md`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from backend_nautilus.live.robustness_gate import (
    RobustnessReceiptRejected,
    check_robustness_receipt,
)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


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
    missing_root = tmp_path / "does_not_exist"
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(missing_root))


def test_no_matching_strategy_receipts_refuses(tmp_path):
    _write_receipt(tmp_path, "scenarios_other_strategy_2026-01-01_2026-01-31", strategy="other_strategy")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_malformed_json_refuses_fail_closed(tmp_path):
    run_dir = tmp_path / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "scenarios.json").write_text("{not valid json::", encoding="utf-8")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_non_dict_json_receipt_skipped_fail_closed_no_crash(tmp_path):
    """A receipt whose top-level JSON is well-formed but not an object (e.g.
    a bare list) must be skipped fail-closed exactly like malformed JSON --
    never reach `data.get("meta")` and raise AttributeError."""
    run_dir = tmp_path / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "scenarios.json").write_text(json.dumps([1, 2]), encoding="utf-8")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_non_string_top_level_json_receipt_skipped_fail_closed_no_crash(tmp_path):
    run_dir = tmp_path / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    (run_dir / "scenarios.json").write_text(json.dumps("x"), encoding="utf-8")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_missing_meta_block_refuses_no_grandfathering(tmp_path):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", include_meta=False)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_expired_receipt_refuses(tmp_path):
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=old_ts)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_fresh_receipt_within_max_age_passes(tmp_path, monkeypatch):
    monkeypatch.delenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", raising=False)
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31")
    check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_future_dated_receipt_refuses_fail_closed(tmp_path):
    future_ts = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=future_ts)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_custom_max_age_days_is_respected(tmp_path):
    ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=ts)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path), max_age_days=1.0)


def test_env_var_max_age_days_is_respected(tmp_path, monkeypatch):
    ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", generated_at=ts)
    monkeypatch.setenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", "1")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Verdict policy ────────────────────────────────────────────────────────


def test_robust_verdict_passes(tmp_path, monkeypatch):
    monkeypatch.delenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", raising=False)
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="ROBUST")
    check_robustness_receipt("momentum_long", results_root=str(tmp_path))


@pytest.mark.parametrize("verdict", ["REJECT", "INCONCLUSIVE"])
def test_reject_and_inconclusive_verdicts_block(tmp_path, verdict):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict=verdict)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_caution_blocks_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


@pytest.mark.parametrize("falsy_raw", ["0", "false", "no", ""])
def test_caution_blocks_for_falsy_env_values_not_just_unset(tmp_path, monkeypatch, falsy_raw):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")
    monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", falsy_raw)
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


def test_caution_passes_with_env_opt_in(tmp_path, monkeypatch, caplog):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")
    monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", "1")
    with caplog.at_level(logging.WARNING):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert any("CAUTION" in record.message for record in caplog.records)


def test_caution_passes_with_injectable_accept_caution_flag(tmp_path):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="CAUTION")
    check_robustness_receipt("momentum_long", results_root=str(tmp_path), accept_caution=True)


def test_refusal_message_names_best_verdict_found(tmp_path):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="REJECT")
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert "REJECT" in excinfo.value.message


# ── Prefix collision ─────────────────────────────────────────────────────────


def test_prefix_collision_receipt_refuses_fail_closed(tmp_path):
    _write_receipt(
        tmp_path, "scenarios_momentum_long_v2_2026-01-01_2026-01-31",
        strategy="momentum_long_v2", verdict="ROBUST",
    )
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Escape hatch ──────────────────────────────────────────────────────────


def test_allow_robustness_unvalidated_bypasses_gate_with_warning(tmp_path, caplog):
    missing_root = tmp_path / "does_not_exist"
    with caplog.at_level(logging.WARNING):
        check_robustness_receipt(
            "momentum_long", results_root=str(missing_root), allow_unvalidated=True,
        )
    assert any(
        "BYPASSED" in record.message or "bypassed" in record.message.lower()
        for record in caplog.records
    )


def test_allow_robustness_unvalidated_bypasses_expiry_and_verdict_too(tmp_path):
    old_ts = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="REJECT", generated_at=old_ts,
    )
    check_robustness_receipt("momentum_long", results_root=str(tmp_path), allow_unvalidated=True)


# ── Content-bind (strategy YAML sha256 -- path form) ─────────────────────────


def test_yaml_hash_mismatch_rejects_receipt(tmp_path):
    from backend_nautilus.live.robustness_gate import _sha256_file  # noqa: F401 (sanity only)

    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_match_accepts_receipt(tmp_path):
    from backend_nautilus.live.robustness_gate import _sha256_file

    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    current_hash = _sha256_file(str(yaml_path))
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256=current_hash,
    )
    check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
    )


def test_yaml_hash_absent_rejects_when_yaml_path_given_no_grandfathering(tmp_path):
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31")  # no yaml_sha256
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_compute_failure_rejects_receipt_fail_closed(tmp_path, monkeypatch):
    """A `strategy_yaml_path` whose current sha256 cannot be computed (e.g.
    unreadable file) must fail-closed -- never silently skip content-bind."""
    import backend_nautilus.live.robustness_gate as gate_module

    monkeypatch.delenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", raising=False)
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    yaml_path = tmp_path / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")
    stored_hash = gate_module._sha256_file(str(yaml_path))
    assert stored_hash is not None

    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="ROBUST", yaml_sha256=stored_hash,
    )

    monkeypatch.setattr(gate_module, "_sha256_file", lambda path: None)

    with pytest.raises(RobustnessReceiptRejected):
        gate_module.check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path), strategy_yaml_path=str(yaml_path),
        )


def test_yaml_hash_check_skipped_when_no_strategy_yaml_path_or_sha256s_given(tmp_path):
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )
    check_robustness_receipt("momentum_long", results_root=str(tmp_path))


# ── Content-bind (strategy_yaml_sha256s -- the non-file entry point) ────────


def test_yaml_sha256s_set_match_accepts_receipt(tmp_path):
    content = "entry: original\n"
    current_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256=current_hash,
    )
    check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path),
        strategy_yaml_sha256s=frozenset({current_hash}),
    )


def test_yaml_sha256s_set_mismatch_rejects_receipt(tmp_path):
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path),
            strategy_yaml_sha256s=frozenset({"c0ffee" * 10}),
        )


def test_yaml_sha256s_lf_and_crlf_variants_both_match(tmp_path):
    """The Windows text-mode write means the on-disk (sweep-hashed) content
    may differ from the DB's raw form only by line endings. A caller (the
    route) passing BOTH the raw and the line-ending-normalized hash must
    match a receipt earned against EITHER form."""
    lf_content = "entry: original\nexit: original\n"
    crlf_content = lf_content.replace("\n", "\r\n")
    lf_hash = hashlib.sha256(lf_content.encode("utf-8")).hexdigest()
    crlf_hash = hashlib.sha256(crlf_content.encode("utf-8")).hexdigest()
    assert lf_hash != crlf_hash

    # Receipt earned against the CRLF (on-disk, Windows-written) form.
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256=crlf_hash,
    )
    check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path),
        strategy_yaml_sha256s=frozenset({lf_hash, crlf_hash}),
    )


def test_yaml_sha256s_empty_set_rejects_fail_closed(tmp_path):
    """An explicitly empty `strategy_yaml_sha256s` (the caller requested a
    content-bind check but has no valid hash to offer) must fail-closed, not
    be treated as 'no check requested'."""
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256="deadbeef" * 8,
    )
    with pytest.raises(RobustnessReceiptRejected):
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path),
            strategy_yaml_sha256s=frozenset(),
        )


def test_yaml_sha256s_takes_priority_over_strategy_yaml_path(tmp_path):
    """When both are given, `strategy_yaml_sha256s` is used AS-IS and never
    recomputed from `strategy_yaml_path` -- the path-derived hash of a
    deliberately WRONG file must not override a correct precomputed set."""
    content = "entry: original\n"
    current_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        yaml_sha256=current_hash,
    )

    wrong_yaml_path = tmp_path / "unrelated.yaml"
    wrong_yaml_path.write_text("entry: totally_different\n", encoding="utf-8")

    check_robustness_receipt(
        "momentum_long", results_root=str(tmp_path),
        strategy_yaml_path=str(wrong_yaml_path),
        strategy_yaml_sha256s=frozenset({current_hash}),
    )


# ── bound_fresh_verdicts population rules ────────────────────────────────────


def test_bound_fresh_verdicts_populated_for_fresh_bound_bad_verdict(tmp_path):
    _write_receipt(tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31", verdict="REJECT")
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert excinfo.value.bound_fresh_verdicts == ("REJECT",)


def test_bound_fresh_verdicts_empty_for_expired_receipt(tmp_path):
    """A receipt that never got past the EXPIRY check must not contribute to
    bound_fresh_verdicts, even if its verdict is a known-bad one -- an
    expired receipt is not CURRENT evidence."""
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="REJECT", generated_at=old_ts,
    )
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert excinfo.value.bound_fresh_verdicts == ()


def test_bound_fresh_verdicts_empty_for_hash_mismatched_receipt(tmp_path):
    """A receipt that never got past CONTENT-BIND must not contribute to
    bound_fresh_verdicts -- it is evidence about a DIFFERENT YAML."""
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="REJECT", yaml_sha256="deadbeef" * 8,
    )
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path),
            strategy_yaml_sha256s=frozenset({"c0ffee" * 10}),
        )
    assert excinfo.value.bound_fresh_verdicts == ()


def test_bound_fresh_verdicts_empty_when_no_receipt_at_all(tmp_path):
    missing_root = tmp_path / "does_not_exist"
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(missing_root))
    assert excinfo.value.bound_fresh_verdicts == ()


def test_bound_fresh_verdicts_accumulates_across_multiple_bound_bad_candidates(tmp_path):
    ts1 = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    ts2 = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-15",
        verdict="REJECT", generated_at=ts1,
    )
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-16_2026-01-31",
        verdict="INCONCLUSIVE", generated_at=ts2,
    )
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(tmp_path))
    assert set(excinfo.value.bound_fresh_verdicts) == {"REJECT", "INCONCLUSIVE"}


# ── Exception field contract ─────────────────────────────────────────────────


def test_exception_field_contract_on_absence(tmp_path, monkeypatch):
    monkeypatch.delenv("ROBUSTNESS_RECEIPT_MAX_AGE_DAYS", raising=False)
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    missing_root = tmp_path / "does_not_exist"
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt(
            "momentum_long", results_root=str(missing_root), lane="production-save",
        )
    exc = excinfo.value
    assert exc.strategy == "momentum_long"
    assert exc.lane == "production-save"
    assert exc.best_verdict is None
    assert exc.bound_fresh_verdicts == ()
    assert exc.max_age_days == pytest.approx(30.0)
    assert "run_scenarios_nautilus.py" in exc.rerun_cmd
    assert "momentum_long" in exc.message
    assert str(exc) == exc.message


def test_exception_best_verdict_captured_even_when_content_bind_fails(tmp_path):
    """`best_verdict` is a pre-filter capture (any promotion_gate value seen
    for a meta-matched candidate) -- unlike bound_fresh_verdicts, it is NOT
    gated by content-bind/expiry passing."""
    _write_receipt(
        tmp_path, "scenarios_momentum_long_2026-01-01_2026-01-31",
        verdict="CAUTION", yaml_sha256="deadbeef" * 8,
    )
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt(
            "momentum_long", results_root=str(tmp_path),
            strategy_yaml_sha256s=frozenset({"c0ffee" * 10}),
        )
    assert excinfo.value.best_verdict == "CAUTION"
    assert excinfo.value.bound_fresh_verdicts == ()


# ── Refusal-message lane-conditional escape hatch ────────────────────────────


@pytest.mark.parametrize("lane", ["paper", "testnet-exec"])
def test_launcher_lane_refusal_message_still_mentions_allow_flag(tmp_path, lane):
    """`--allow-robustness-unvalidated` is a real CLI flag on the launcher
    (scripts/run_live_nautilus.py) for the paper/testnet-exec lanes -- the
    refusal message for those lanes must stay byte-identical (still mention
    it), proving Fix 3 does not regress the launcher's existing contract."""
    missing_root = tmp_path / "does_not_exist"
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt("momentum_long", results_root=str(missing_root), lane=lane)
    assert "--allow-robustness-unvalidated" in excinfo.value.message


def test_production_save_lane_refusal_message_omits_allow_flag(tmp_path):
    """The server-side production-save route has no
    `--allow-robustness-unvalidated` flag -- its refusal message must not
    reference a flag the caller cannot pass."""
    missing_root = tmp_path / "does_not_exist"
    with pytest.raises(RobustnessReceiptRejected) as excinfo:
        check_robustness_receipt(
            "momentum_long", results_root=str(missing_root), lane="production-save",
        )
    assert "--allow-robustness-unvalidated" not in excinfo.value.message


# ── Producer -> consumer round-trip (integration) ────────────────────────────


def test_stamped_scenarios_json_from_cli_is_accepted_by_gate(tmp_path):
    """Integration: the exact `meta` shape stamped by
    `run_scenarios_nautilus.py::_build_receipt_meta` must be accepted by the
    shared gate -- not just a hand-written test fixture."""
    import argparse
    import importlib.util as _ilu

    scenarios_script = os.path.join(_PROJECT_ROOT, "scripts", "run_scenarios_nautilus.py")
    spec = _ilu.spec_from_file_location("run_scenarios_nautilus_under_test_module", scenarios_script)
    scenarios_cli = _ilu.module_from_spec(spec)
    spec.loader.exec_module(scenarios_cli)

    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    yaml_path = strategies_dir / "momentum_long.yaml"
    yaml_path.write_text("entry: original\n", encoding="utf-8")

    args = argparse.Namespace(strategy="momentum_long", strategies_dir=str(strategies_dir))
    meta = scenarios_cli._build_receipt_meta(args)

    run_dir = tmp_path / "results" / "scenarios_momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    report_dict = {"promotion_gate": "ROBUST", "run": {"strategy": "momentum_long"}, "meta": meta}
    (run_dir / "scenarios.json").write_text(json.dumps(report_dict), encoding="utf-8")

    check_robustness_receipt(
        "momentum_long",
        results_root=str(tmp_path / "results"),
        strategy_yaml_path=str(yaml_path),
    )


# ── Stdlib-only requirement (Decision #1) ────────────────────────────────────


def test_module_imports_without_pulling_in_nautilus_trader():
    """`backend_nautilus.live.robustness_gate` (and its package __init__
    chain) must never import `nautilus_trader` as a transitive dependency --
    a fresh subprocess proves this regardless of whether nautilus_trader
    happens to be installed in the current interpreter."""
    script = (
        "import sys\n"
        "import backend_nautilus.live.robustness_gate as m\n"
        "assert 'nautilus_trader' not in sys.modules, "
        "'robustness_gate import pulled in nautilus_trader'\n"
        "assert hasattr(m, 'check_robustness_receipt')\n"
        "assert hasattr(m, 'RobustnessReceiptRejected')\n"
        "print('OK')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"subprocess import failed:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "OK" in result.stdout
