"""Gap-fix (campaign-governance-layer, Phase 7 follow-up): `run_robustness.py`
never stamped `robustness.json["strategy_yaml_sha256"]`, so `SensitivityGate`
(`backend_nautilus/campaign/gates/analysis_gates.py`) refused every real
artifact with `ContentMismatchError` regardless of the DSR calibration. This
CLI takes `--input <results dir>`, not `--strategy`/`--strategies-dir` — the
fix PROPAGATES the hash the source backtest already stamped into its own
`metrics.json` (`run_backtest_nautilus.py::_save_outputs`), rather than
independently re-hashing a YAML.

Covers:
1. `_strategy_yaml_sha256_from_metrics` in isolation — present/absent/
   non-dict/non-string-field, all fail-soft to `None`. Finding F (judgment
   day round 1 de fix -- SUGGESTION): the function now takes the
   ALREADY-PARSED `metrics` dict (`RunInputs.metrics`, the SINGLE
   `loader.load_run` read) instead of re-reading `metrics.json` from disk a
   second time — closes a swap window where a file replaced on disk between
   two reads could stamp a hash from different content than the identity/
   trades actually analysed.
2. End-to-end via `main()` — a real `robustness.json` on disk carries the
   propagated hash (or `None`, never crashes) depending on the source
   `metrics.json`.

Run: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_run_robustness_strategy_yaml_sha256.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_robustness.py",
)

_HASH = "a" * 64


def _load_cli_module():
    spec = importlib.util.spec_from_file_location(
        "run_robustness_under_test_sha256", _SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── 1. `_strategy_yaml_sha256_from_metrics` in isolation ────────────────────
# Finding F: the function now takes the already-parsed `metrics` dict
# directly (no `tmp_path`/disk I/O needed for these unit cases).


def test_hash_present_in_metrics_is_propagated():
    cli = _load_cli_module()
    metrics = {"capital": 1000.0, "strategy_yaml_sha256": _HASH}
    assert cli._strategy_yaml_sha256_from_metrics(metrics) == _HASH


def test_metrics_lacking_field_omits_field():
    """A `metrics.json` that predates Phase 4 (no `strategy_yaml_sha256` at
    all) fails soft to `None` — the downstream gate then refuses the
    resulting `robustness.json`, which is the intended fail-closed behavior
    for an unbound artifact, not something this CLI hides."""
    cli = _load_cli_module()
    metrics = {"capital": 1000.0}
    assert cli._strategy_yaml_sha256_from_metrics(metrics) is None


def test_metrics_not_a_dict_omits_field():
    cli = _load_cli_module()
    assert cli._strategy_yaml_sha256_from_metrics([1, 2, 3]) is None
    assert cli._strategy_yaml_sha256_from_metrics(None) is None


def test_metrics_field_wrong_type_omits_field():
    cli = _load_cli_module()
    metrics = {"capital": 1000.0, "strategy_yaml_sha256": 12345}
    assert cli._strategy_yaml_sha256_from_metrics(metrics) is None


# ── 2. End-to-end via `main()` ───────────────────────────────────────────────


def _write_minimal_run(input_dir, *, with_hash: bool) -> None:
    """Writes the minimal trades.json/metrics.json/equity.json trio that
    `load_run(require_fidelity=True)` accepts, so `main()` runs the real CLI
    path (not a mocked loader)."""
    trades = [
        {
            "id": i,
            "strategy_name": "synthetic",
            "direction": "LONG",
            "entry_time": i * 1000,
            "exit_time": (i + 300) * 1000,
            "entry_price": 50000.0,
            "exit_price": 50010.0,
            "exit_reason": "max_hold_time",
            "pnl_gross": 11.0,
            "pnl_net": 10.0,
            "pnl_pct": 0.01,
            "duration_seconds": 300.0,
            "max_favorable": 12.0,
            "max_adverse": 1.0,
            "convergence_score": 1,
            "market_mode": "RANGE",
            "position_size_usdt": 1000.0,
            "leverage": 5,
            "entry_fee": 0.5,
            "exit_fee": 0.5,
            "is_partial": False,
        }
        for i in range(3)
    ]
    metrics = {
        "capital": 1000.0,
        "strategy": "synthetic",
        "date_from": "2026-01-01",
        "date_to": "2026-01-02",
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "VALIDATED",
    }
    if with_hash:
        metrics["strategy_yaml_sha256"] = _HASH
    with open(os.path.join(input_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump(trades, fh)
    with open(os.path.join(input_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(input_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


def test_main_stamps_propagated_hash_into_robustness_json(tmp_path):
    cli = _load_cli_module()
    input_dir = str(tmp_path)
    _write_minimal_run(input_dir, with_hash=True)

    exit_code = cli.main(["--input", input_dir, "--analyses", "whatif"])

    assert exit_code == 0
    with open(os.path.join(input_dir, "robustness.json"), encoding="utf-8") as fh:
        report_dict = json.load(fh)
    assert report_dict["strategy_yaml_sha256"] == _HASH


def test_main_omits_hash_without_crashing_when_metrics_lacks_it(tmp_path):
    """A source `metrics.json` predating Phase 4 (no hash) must NOT abort an
    otherwise-completed robustness analysis — the field is simply omitted
    (`None`), and the resulting artifact is legitimately refused downstream
    by `SensitivityGate`'s content-bind, not by this CLI crashing."""
    cli = _load_cli_module()
    input_dir = str(tmp_path)
    _write_minimal_run(input_dir, with_hash=False)

    exit_code = cli.main(["--input", input_dir, "--analyses", "whatif"])

    assert exit_code == 0
    with open(os.path.join(input_dir, "robustness.json"), encoding="utf-8") as fh:
        report_dict = json.load(fh)
    assert report_dict["strategy_yaml_sha256"] is None
