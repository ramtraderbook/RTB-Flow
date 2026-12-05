"""E2E smoke tests for the Familia B WFO CLI (`scripts/run_wfo_nautilus.py`).

CI-default: mocked end-to-end (`fake_run`), sub-second. NO real replay.
One opt-in `@pytest.mark.slow` test runs two real 1-fold CLI cases:
`momentum_long` must fail closed as EXPERIMENTAL, while the fixed VAH strategy
produces a WARNING report (exit 4), evidence of execution only, not promotion.
It requires RTB_WFO_REAL_SMOKE=1, an absolute isolated system TEMP input root
in RTB_WFO_SMOKE_DATA_DIR, and the fresh same-checkout PR gate summary SHA-256
in RTB_WFO_SMOKE_GATE_SHA256. Stage verified aggTrades and OI into an empty
TEMP directory with `python -B results/rust_engine/stage_windows_wfo_inputs.py
--data-dir <absolute-empty-temp-directory>` before running `-m slow`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_wfo_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_wfo_nautilus_under_test", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_synthetic_outputs(output_dir: str, total_pnl_pct: float, *, strategy="momentum_long",
                              date_from="2026-01-01", date_to="2026-01-02",
                              slippage_pct=0.01, fees_pct=0.055):
    from backend_nautilus.backtest.metrics import BacktestMetrics

    os.makedirs(output_dir, exist_ok=True)
    total_pnl = total_pnl_pct * 5.0
    # WU1 (fix/fill-fidelity-prompt6): default fixture carries the post-hoc
    # execution haircut (empty trades -> cost 0.0) so this stub satisfies guard
    # #3 by default in the nautilus_trade_fill path.
    hc = BacktestMetrics.execution_haircut([], slippage_pct, 500.0)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": "nautilus_trade_fill",
        "exit_model": "native_bracket",
        "validation_status": "VALIDATED",
        "result_class": "VALIDATED",
        "days_missing": [],
        "total_pnl_pct": total_pnl_pct,
        "total_pnl": total_pnl,
        "total_trades": 4,
        "win_rate": 0.5,
        "sharpe_ratio": 0.2,
        "slippage_pct": slippage_pct,
        "fees_pct": fees_pct,
        "execution_haircut": hc,
        "total_pnl_haircut": total_pnl - hc["cost_usdt"],
        "total_pnl_pct_haircut": (total_pnl - hc["cost_usdt"]) / 500.0 * 100,
    }
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


def _write_synthetic_outputs_matching_argv(argv, total_pnl_pct: float):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2: read back the ACTUAL requested slippage/fees from argv so guard #4 passes.
    slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
    fees_pct = float(argv[argv.index("--fees-pct") + 1])
    _write_synthetic_outputs(
        output_dir, total_pnl_pct, strategy=strategy, date_from=date_from, date_to=date_to,
        slippage_pct=slippage_pct, fees_pct=fees_pct,
    )
    return output_dir


def test_mocked_e2e_cli_produces_valid_wfo_json(tmp_path, monkeypatch):
    cli = _load_cli_module()

    # Isolate output: `main()` computes fold-artifact `out_root` from its own
    # `PROJECT_ROOT` module global regardless of `--output` (which only
    # overrides the final wfo.json path) -- without this, a mocked CLI run
    # would write real `fold_X_is/`, `fold_X_oos/` dirs under the repo's real
    # `results/wfo_<run_id>/` tree. Redirect PROJECT_ROOT into tmp_path so
    # NOTHING from this mocked run ever touches the real results/ tree.
    real_project_root = cli.PROJECT_ROOT
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))

    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        output_dir = argv[argv.index("--output") + 1]
        abs_output_dir = os.path.abspath(output_dir)
        assert os.path.commonpath([abs_output_dir, str(tmp_path)]) == os.path.normpath(str(tmp_path)), (
            f"fold segment output_dir={output_dir!r} escaped tmp_path isolation "
            f"(would pollute real results/ under {real_project_root!r})"
        )
        # Alternate pnl so at least 2/3 folds are OOS-profitable -> PASS-ish.
        pnl = 1.5 if call_count["n"] % 2 == 0 else 1.0
        _write_synthetic_outputs_matching_argv(argv, pnl)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("y\n"))

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc == 0
    assert call_count["n"] == 6  # 3 folds * (IS + OOS)

    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["schema_version"] == "familia_b_wfo/4"
    assert len(report["folds"]) == 3
    assert report["verdict"] in ("PASS", "WARNING", "FAIL")
    assert report["dsr"] is None
    # A2 (judgment-day round 2): wfo.json must echo the PnL-material replay
    # params so the artifact is self-describing without the original argv.
    assert report["run"]["capital"] == 500.0
    assert report["run"]["leverage"] == 5
    # FIX 1 (judgment-day round 2 re-judge): this is a fixed-param run (no
    # --optimize) -- zero Optuna trials ran, so n_trials/seed must be
    # honestly echoed as 0, not the CLI's --seed default (42).
    assert report["run"]["seed"] == 0
    assert report["run"]["n_trials"] == 0
    assert report["run"]["optimize"] is False


def test_dry_run_prints_plan_and_launches_nothing(monkeypatch, capsys):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called in --dry-run")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "fold plan" in captured.out.lower()
    assert "fold 0" in captured.out

    # Regression guard for the wall-time estimate formula: each of the
    # 2*k_folds replays (IS + OOS per fold) pays its own fixed startup
    # overhead -- it must NOT be amortized once for the whole run (the old,
    # buggy formula). Recompute the expected estimate independently via
    # `generate_folds` + the documented CLI defaults and assert the printed
    # plan reflects it exactly, so a regression to the old formula fails.
    from backend_nautilus.analysis.wfo.purged_folds import generate_folds

    folds = generate_folds(
        "2026-02-13", "2026-05-31", k_folds=3, is_days=10, oos_days=5, purge_days=1, embargo_days=1
    )
    seconds_per_day = 161.0  # CLI default (--seconds-per-day)
    fixed_overhead_s = 600.0  # CLI default (--fixed-overhead-s)
    n_replays = 2 * len(folds)
    total_days = sum(
        (
            (__import__("datetime").date.fromisoformat(fold.is_to)
             - __import__("datetime").date.fromisoformat(fold.is_from)).days + 1
        )
        + (
            (__import__("datetime").date.fromisoformat(fold.oos_to)
             - __import__("datetime").date.fromisoformat(fold.oos_from)).days + 1
        )
        for fold in folds
    )
    expected_est_wall_s = n_replays * fixed_overhead_s + total_days * seconds_per_day

    assert f"total replay-days: {total_days}  replays: {n_replays}" in captured.out
    assert f"est. wall time: ~{expected_est_wall_s / 3600.0:.1f}h" in captured.out


def test_fold_failure_mid_loop_writes_no_output_and_returns_abort_code(tmp_path, monkeypatch):
    """A fold failing on its 2nd replay (OOS of fold 0) must abort the whole
    run: no `wfo.json` is written, and the CLI returns the abort exit code
    (5, G10 judgment-day round 1) — distinct from a legitimate FAIL
    verdict (1)."""
    cli = _load_cli_module()

    # Isolate output: see comment in test_mocked_e2e_cli_produces_valid_wfo_json
    # -- `--output` alone does NOT isolate the fold-artifact out_root.
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))

    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        output_dir = argv[argv.index("--output") + 1]
        abs_output_dir = os.path.abspath(output_dir)
        assert os.path.commonpath([abs_output_dir, str(tmp_path)]) == os.path.normpath(str(tmp_path))
        if call_count["n"] == 2:
            return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="boom")
        _write_synthetic_outputs_matching_argv(argv, 1.0)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc == cli._EXIT_CODE_ABORT
    assert rc != 1
    assert not os.path.exists(output_path)


def test_timeout_safety_flag_parses_and_is_forwarded_to_run_fold(tmp_path, monkeypatch):
    """`--timeout-safety` must parse and be threaded into every `run_fold(...)`
    call, mirroring how `--fixed-overhead-s` is threaded. Does not change the
    timeout formula itself -- just verifies CLI plumbing."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    captured_kwargs = []

    def fake_run_fold(spec, **kwargs):
        captured_kwargs.append(kwargs)
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=1,
            win_rate=1.0,
            sharpe_ratio=0.1,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
            "--timeout-safety", "7.5",
            "--output", output_path,
        ]
    )
    assert rc == 0
    assert len(captured_kwargs) == 3  # 3 folds
    for kwargs in captured_kwargs:
        assert kwargs["timeout_safety"] == 7.5


def test_preflight_missing_nautilus_trader_returns_abort_code_before_launch(monkeypatch):
    """Cheap pre-flight UX: if `nautilus_trader` isn't importable by the
    interpreter that will run the replays, abort with a clear error BEFORE
    the confirmation prompt / any subprocess launch. Must not fire on
    --dry-run (already covered by test_dry_run_prints_plan_and_launches_nothing).

    G10 (judgment-day round 1): this abort must return the DISTINCT abort
    exit code (5), never the same code as a legitimate FAIL verdict (1) —
    see test_wfo_cli_exit_codes.py."""
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when nautilus_trader is missing")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: False)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
        ]
    )
    assert rc == cli._EXIT_CODE_ABORT
    assert rc != 1


def test_eof_on_stdin_without_yes_aborts_and_launches_nothing(monkeypatch):
    """Non-interactive invocation (EOF on stdin) without `--yes` must abort
    with a non-zero return code and must never call the replay subprocess."""
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when stdin hits EOF")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(""))  # EOF immediately

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
        ]
    )
    assert rc != 0


def _admit_smoke_inputs(data_dir, project_root, expected_digest):
    """Bind the smoke to explicitly staged inputs and this checkout's gate."""
    if not data_dir:
        raise ValueError('RTB_WFO_SMOKE_DATA_DIR is required')
    if not Path(data_dir).is_absolute():
        raise ValueError('data root must be absolute')
    root = Path(data_dir).resolve()
    temp = Path(tempfile.gettempdir()).resolve()
    if root == temp or not root.is_relative_to(temp) or not root.is_dir():
        raise ValueError('data root must be an isolated directory under system temp')
    for kind in ('aggTrades', 'oi_history'):
        for day in range(1, 4):
            path = root / 'btcusdt' / kind / f'2026-03-0{day}.parquet'
            if not path.resolve().is_relative_to(root) or not path.is_file():
                raise ValueError(f'missing or unsafe input: {path}')
    try:
        project = Path(project_root).resolve()
        gate_path = project / 'fidelity_gates_summary.json'
        if not gate_path.resolve().is_relative_to(project):
            raise ValueError('gate path escapes checkout')
        raw = gate_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError('gate digest mismatch')
        gate = json.loads(raw)
        if not isinstance(gate.get('cwd'), str) or Path(gate['cwd']).resolve() != Path(project_root).resolve():
            raise ValueError('gate cwd mismatch')
        if (not isinstance(gate.get('python_executable'), str)
                or not gate['python_executable']
                or Path(gate['python_executable']).resolve() != Path(sys.executable).resolve()):
            raise ValueError('gate python_executable mismatch')
        required = {'gate_scope': 'pr', 'gate_status': 'passed', 'returncode': 0,
                    'failed_gates': [], 'untested_gates': [], 'nautilus_trader_version': '1.231.0'}
        if any(gate.get(key) != value for key, value in required.items()) or type(gate.get('returncode')) is not int:
            raise ValueError('gate fields invalid')
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise ValueError('gate unavailable or invalid') from exc
    return root


def test_admission_rejects_missing_and_unsafe_roots(tmp_path):
    with pytest.raises(ValueError):
        _admit_smoke_inputs('', tmp_path, '0' * 64)
    with pytest.raises(ValueError):
        _admit_smoke_inputs(tempfile.gettempdir(), tmp_path, '0' * 64)
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(Path(_SCRIPT_PATH).resolve().parent), tmp_path, '0' * 64)
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(tmp_path / 'missing'), tmp_path, '0' * 64)
    with pytest.raises(ValueError):
        _admit_smoke_inputs('.', tmp_path, '0' * 64)


def test_admission_validates_data_and_gate(tmp_path, monkeypatch):
    root = tmp_path / 'data'
    root.mkdir()
    project = tmp_path / 'project'
    project.mkdir()
    gate = project / 'fidelity_gates_summary.json'
    summary = dict(cwd=str(project), python_executable=sys.executable, gate_scope='pr',
                   gate_status='passed', returncode=0, failed_gates=[], untested_gates=[],
                   nautilus_trader_version='1.231.0')
    gate.write_text(json.dumps(summary), encoding='utf-8')
    digest = hashlib.sha256(gate.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(root), project, digest)
    for kind in ('aggTrades', 'oi_history'):
        folder = root / 'btcusdt' / kind
        folder.mkdir(parents=True)
        for day in range(1, 4):
            (folder / f'2026-03-0{day}.parquet').write_bytes(b'data')
    assert _admit_smoke_inputs(str(root), project, digest) == root.resolve()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        _admit_smoke_inputs('data', project, digest)
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(root), tmp_path / 'no-gate', digest)
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(root), project, '0' * 64)
    for key, value in [('cwd', str(root)), ('python_executable', ''),
                       ('python_executable', str(tmp_path / 'wrong-python')), ('gate_scope', 'nightly'),
                       ('gate_status', 'failed'), ('returncode', 1), ('failed_gates', ['x']),
                       ('untested_gates', ['x']), ('nautilus_trader_version', 'wrong')]:
        bad = dict(summary, **{key: value})
        gate.write_text(json.dumps(bad), encoding='utf-8')
        with pytest.raises(ValueError):
            _admit_smoke_inputs(str(root), project, hashlib.sha256(gate.read_bytes()).hexdigest())
    linked_project = tmp_path / 'linked-project'
    linked_project.mkdir()
    external = tmp_path / 'external-gate.json'
    external.write_text(json.dumps(dict(summary, cwd=str(linked_project))), encoding='utf-8')
    try:
        (linked_project / 'fidelity_gates_summary.json').symlink_to(external)
    except OSError:
        pytest.skip('symlink creation unavailable')
    with pytest.raises(ValueError):
        _admit_smoke_inputs(str(root), linked_project, hashlib.sha256(external.read_bytes()).hexdigest())


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("RTB_WFO_REAL_SMOKE") != "1",
    reason="real (non-mocked) replay — opt-in only via RTB_WFO_REAL_SMOKE=1, "
    "requires real aggTrades data on disk and takes real wall-clock time",
)
def test_real_one_fold_one_day_replay_via_cli(tmp_path, monkeypatch, capsys):
    """Manual/slow: momentum fail-closed and VAH WARNING real CLI cases.

    Set RTB_WFO_REAL_SMOKE=1 and RTB_WFO_SMOKE_DATA_DIR to the absolute
    isolated TEMP directory staged with `python -B results/rust_engine/
    stage_windows_wfo_inputs.py --data-dir <absolute-empty-temp-directory>`.
    Set RTB_WFO_SMOKE_GATE_SHA256 to the SHA-256 of the fresh passing PR gate
    summary from this checkout and interpreter. Run with `-m slow`; VAH's
    WARNING exit 4 demonstrates execution only, not promotion or profitability.
    """
    cli = _load_cli_module()
    project = Path(cli.PROJECT_ROOT).resolve()
    data = _admit_smoke_inputs(os.environ.get('RTB_WFO_SMOKE_DATA_DIR'), project,
                               os.environ.get('RTB_WFO_SMOKE_GATE_SHA256'))
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    strategy = '05142026_test_generator_manual_vah_position_only'
    expected_sha = 'efa55e9976dc161d519e829c8704e5ff0d198f20d7ac2bd7692149e90b84f1f2'
    for name in (strategy, 'momentum_long'):
        blob = subprocess.run(
            ['git', 'show', f'HEAD:backend/signals/strategies/{name}.yaml'],
            cwd=project, check=True, capture_output=True,
        ).stdout
        (strategies / f'{name}.yaml').write_bytes(blob)
        assert (strategies / f'{name}.yaml').read_bytes() == blob
    assert hashlib.sha256((strategies / f'{strategy}.yaml').read_bytes()).hexdigest() == expected_sha
    monkeypatch.setattr(cli, 'PROJECT_ROOT', str(tmp_path))
    common = ['--from', '2026-03-01', '--to', '2026-03-03', '--k-folds', '1',
              '--is-days', '1', '--oos-days', '1', '--purge-days', '0',
              '--embargo-days', '0', '--yes', '--data-dir', str(data),
              '--strategies-dir', str(strategies)]
    negative = tmp_path / 'momentum.json'
    rc = cli.main(['--strategy', 'momentum_long', *common, '--output', str(negative)])
    captured = capsys.readouterr()
    assert rc == 5
    assert "result_class='EXPERIMENTAL'" in captured.err
    assert 'non-promotable actor plan' in captured.err
    assert not negative.exists()
    output = tmp_path / 'vah.json'
    rc = cli.main(['--strategy', strategy, *common, '--output', str(output)])
    assert rc == 4
    report = json.loads(output.read_text(encoding='utf-8'))
    assert report['verdict'] == 'WARNING'
    assert report['strategy_yaml_sha256'] == expected_sha
    assert len(report['folds']) == 1
    for segment, trades in [('is_metrics', 1), ('oos_metrics', 8)]:
        assert report['folds'][0][segment]['execution_mode'] == 'nautilus_trade_fill'
        assert report['folds'][0][segment]['total_trades'] == trades
