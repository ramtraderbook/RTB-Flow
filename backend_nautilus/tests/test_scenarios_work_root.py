"""Producer-to-Campaign gate binding for staged candidate receipts (no real Replay)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from backend_nautilus.analysis.wfo.contracts import SegmentMetrics
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.gates.analysis_gates import LatencyGate, ScenariosGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.store import CampaignStore

ROOT = Path(__file__).resolve().parents[2]


def _script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def minted(tmp_path):
    name = "staged_candidate"
    stage = tmp_path / "staging"
    stage.mkdir()
    yaml_bytes = b"name: staged_candidate\nparameters: {}\n"
    (stage / f"{name}.yaml").write_bytes(yaml_bytes)
    digest = hashlib.sha256(yaml_bytes).hexdigest()
    store = CampaignStore(str(tmp_path / "campaign.db"))
    store.ensure_schema()
    with sqlite3.connect(str(tmp_path / "campaign.db")) as con:
        con.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)", ("camp1", "2026-01-01", "2026-04-30", "2026-05-01", "2026-05-31"))
    ctx = GateContext(campaign_id="camp1", candidate_id="cand1", strategy_name=name,
                      results_root=str(tmp_path), now_ms=int(time.time() * 1000), minted_yaml_sha256=digest)
    return stage, ctx, store


def test_inconclusive_baseline_does_not_require_skipped_cells(tmp_path, minted, monkeypatch):
    stage, ctx, _ = minted
    cli = _script('run_scenarios_nautilus')
    monkeypatch.setattr(cli, '_nautilus_trader_importable', lambda: True)
    metrics = SegmentMetrics(0.0, 0.0, 0, 0.0, 0.0, 'nautilus_trade_fill', 'VALIDATED', 'stub')
    def replay(identity, specs, root, **kwargs):
        target = Path(root) / 'baseline'
        target.mkdir()
        (target / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': ctx.minted_yaml_sha256}))
        return metrics, []
    monkeypatch.setattr(cli, 'run_all_scenarios', replay)
    output = tmp_path / 'receipt.json'
    rc = cli.main(['--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', str(stage), '--work-root', str(tmp_path / 'work'), '--output', str(output), '--yes'])
    assert rc == 3
    assert json.loads(output.read_text())['meta']['strategy_yaml_sha256'] == ctx.minted_yaml_sha256


@pytest.mark.parametrize('bad_digest,custom_output', [('wrong', False), ('wrong', True), (None, False), ('correct', False)])
def test_default_scenarios_digest_and_receipt(tmp_path, monkeypatch, capsys, bad_digest, custom_output):
    cli = _script('run_scenarios_nautilus')
    monkeypatch.setattr(cli, 'PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(cli, '_nautilus_trader_importable', lambda: True)
    strategies = tmp_path / 'backend' / 'signals' / 'strategies'
    strategies.mkdir(parents=True)
    payload = b'name: default_candidate\n'
    (strategies / 'default_candidate.yaml').write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    metrics = SegmentMetrics(10.0, 100.0, 10, 60.0, 1.0, 'nautilus_trade_fill', 'VALIDATED', 'stub')
    seen = []
    def replay(identity, specs, root, **kwargs):
        seen.append(Path(root))
        for index, name in enumerate(['baseline'] + [cli._scenario_dir_name(spec) for spec in specs]):
            target = Path(root) / name
            target.mkdir(parents=True)
            value = digest if index != 1 or bad_digest == 'correct' else bad_digest
            data = {} if value is None else {'strategy_yaml_sha256': value}
            (target / 'metrics.json').write_text(json.dumps(data))
        return metrics, [(spec, metrics) for spec in specs]
    monkeypatch.setattr(cli, 'run_all_scenarios', replay)
    args = ['--strategy', 'default_candidate', '--from', '2026-03-01', '--to', '2026-03-05', '--yes']
    custom = tmp_path / 'custom' / 'scenarios.json'
    if custom_output:
        args += ['--output', str(custom)]
    rc = cli.main(args)
    captured = capsys.readouterr()
    default = seen[0] / 'scenarios.json'
    assert seen[0].parent == tmp_path / 'results'
    if bad_digest == 'correct':
        assert rc == 0
        assert captured.err == ''
        assert json.loads(default.read_text())['meta']['strategy_yaml_sha256'] == digest
    else:
        assert rc == 5
        assert captured.err == 'ERROR: replay strategy digest mismatch\n'
        assert not default.exists()
        assert not custom.exists()


def test_staged_scenario_rejects_wrong_replay_digest(tmp_path, minted, monkeypatch):
    stage, ctx, _ = minted
    cli = _script('run_scenarios_nautilus')
    monkeypatch.setattr(cli, '_nautilus_trader_importable', lambda: True)
    metrics = SegmentMetrics(10.0, 100.0, 10, 60.0, 1.0, 'nautilus_trade_fill', 'VALIDATED', 'stub')
    def replay(identity, specs, root, **kwargs):
        for name in ['baseline'] + [cli._scenario_dir_name(spec) for spec in specs]:
            target = Path(root) / name
            target.mkdir()
            (target / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': 'wrong'}))
        return metrics, [(spec, metrics) for spec in specs]
    monkeypatch.setattr(cli, 'run_all_scenarios', replay)
    output = tmp_path / 'receipt.json'
    assert cli.main(['--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', str(stage), '--work-root', str(tmp_path / 'work'), '--output', str(output), '--yes']) == 5
    assert not output.exists()


def test_staged_latency_never_publishes_partial_or_wrong_digest(tmp_path, minted, monkeypatch):
    stage, ctx, _ = minted
    cli = _script('latency_stress_sweep')
    out = tmp_path / 'latency'
    def replay(args, latency, directory):
        assert Path(args.strategies_dir).is_absolute()
        assert not (out / 'summary.json').exists()
        digest = ctx.minted_yaml_sha256 if latency == 0 else 'wrong'
        (directory / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': digest, 'result_class': 'VALIDATED', 'cache_source': 'none', 'gate_status': 'passed'}))
    monkeypatch.setattr(cli, '_run_cell', replay)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['sweep', '--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', 'staging', '--output-base', str(out), '--latencies', '0,80'])
    assert cli.main() == 2
    assert not (out / 'summary.json').exists()


@pytest.mark.parametrize('digest', ['wrong', None, 'correct'])
def test_staged_scenarios_without_work_root_bind_each_cell(tmp_path, minted, monkeypatch, digest):
    stage, ctx, _ = minted
    cli = _script('run_scenarios_nautilus')
    monkeypatch.setattr(cli, 'PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(cli, '_nautilus_trader_importable', lambda: True)
    metrics = SegmentMetrics(10.0, 100.0, 10, 60.0, 1.0, 'nautilus_trade_fill', 'VALIDATED', 'stub')
    def replay(identity, specs, root, **kwargs):
        for i, name in enumerate(['baseline'] + [cli._scenario_dir_name(spec) for spec in specs]):
            target = Path(root) / name
            target.mkdir(parents=True)
            value = ctx.minted_yaml_sha256 if i != 1 or digest == 'correct' else digest
            (target / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': value}))
        return metrics, [(spec, metrics) for spec in specs]
    monkeypatch.setattr(cli, 'run_all_scenarios', replay)
    output = tmp_path / 'receipt.json'
    rc = cli.main(['--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', str(stage), '--output', str(output), '--yes'])
    assert rc == (0 if digest == 'correct' else 5)
    assert output.exists() == (digest == 'correct')


def test_staged_latency_interruption_and_failed_cell(tmp_path, minted, monkeypatch):
    stage, ctx, _ = minted
    cli = _script('latency_stress_sweep')
    out = tmp_path / f'{ctx.strategy_name}_fixture'
    out.mkdir()
    (out / 'summary.json').write_text('old')
    monkeypatch.setattr(sys, 'argv', ['sweep', '--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', str(stage), '--output-base', str(out), '--latencies', '0,80'])
    def replay(args, latency, directory):
        assert not list(tmp_path.glob(f'{ctx.strategy_name}_*/summary.json'))
        if latency:
            raise KeyboardInterrupt()
        (directory / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': ctx.minted_yaml_sha256}))
    monkeypatch.setattr(cli, '_run_cell', replay)
    with pytest.raises(KeyboardInterrupt):
        cli.main()
    assert not (out / 'summary.json').exists()
    def failed(args, latency, directory):
        (directory / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': ctx.minted_yaml_sha256, 'total_trades': 0, 'result_class': 'INVALID', 'cache_source': 'none', 'gate_status': 'failed'}))
    monkeypatch.setattr(cli, '_run_cell', failed)
    assert cli.main() == 1
    assert json.loads((out / 'summary.json').read_text())['verdict']['passes_latency_gate'] is False


def test_atomic_summary_error_does_not_publish(tmp_path, monkeypatch):
    cli = _script('latency_stress_sweep')
    monkeypatch.setattr(cli, '_render_md', lambda *args: 'summary')
    (tmp_path / 'SUMMARY.md').mkdir()
    with pytest.raises(OSError):
        cli._write_summary(tmp_path, {}, [], {}, {}, atomic=True)
    assert not (tmp_path / 'summary.json').exists()


def test_shared_work_root_is_not_deleted(tmp_path, minted, monkeypatch):
    stage, ctx, _ = minted
    cli = _script('run_scenarios_nautilus')
    monkeypatch.setattr(cli, '_nautilus_trader_importable', lambda: True)
    work = tmp_path / 'shared'
    (work / 'baseline').mkdir(parents=True)
    (work / 'baseline' / 'important').write_text('keep')
    rc = cli.main(['--strategy', ctx.strategy_name, '--from', '2026-03-01', '--to', '2026-03-05', '--strategies-dir', str(stage), '--work-root', str(work), '--yes'])
    assert rc == 5
    assert (work / 'baseline' / 'important').read_text() == 'keep'


def _scenarios_receipt(tmp_path, stage, ctx, monkeypatch):
    cli = _script("run_scenarios_nautilus")
    metrics = SegmentMetrics(10.0, 100.0, 10, 60.0, 1.0, "nautilus_trade_fill", "VALIDATED", "stub")
    seen = []
    def replay(identity, specs, out_root, **kwargs):
        seen.append((out_root, kwargs["strategies_dir"]))
        for directory in ['baseline'] + [cli._scenario_dir_name(spec) for spec in specs]:
            target = Path(out_root) / directory
            target.mkdir(parents=True, exist_ok=True)
            (target / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': ctx.minted_yaml_sha256}))
        return metrics, [(spec, metrics) for spec in specs]
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)
    monkeypatch.setattr(cli, "run_all_scenarios", replay)
    work = tmp_path / "replay-work"
    output = tmp_path / f"scenarios_{ctx.strategy_name}_fixture" / "scenarios.json"
    rc = cli.main(["--strategy", ctx.strategy_name, "--from", "2026-03-01", "--to", "2026-03-05", "--strategies-dir", str(stage), "--work-root", str(work), "--output", str(output), "--yes"])
    assert rc == 0
    assert seen == [(str(work), str(stage))]
    assert work.is_dir()
    return output


def _latency_receipt(tmp_path, stage, ctx, monkeypatch):
    cli = _script("latency_stress_sweep")
    calls = []
    def replay(args, latency, out_dir):
        calls.append((args.strategy, args.strategies_dir, latency))
        (out_dir / "metrics.json").write_text(json.dumps({"total_pnl": 100.0, "total_trades": 10, "result_class": "VALIDATED", "cache_source": "none", "gate_status": "passed", "latency_model_ms": {"base": latency}, "strategy_yaml_sha256": ctx.minted_yaml_sha256}), encoding="utf-8")
    monkeypatch.setattr(cli, "_run_cell", replay)
    output = tmp_path / "latency" / f"{ctx.strategy_name}_fixture"
    monkeypatch.setattr(sys, "argv", ["latency_stress_sweep.py", "--strategy", ctx.strategy_name, "--from", "2026-03-01", "--to", "2026-03-05", "--strategies-dir", str(stage), "--output-base", str(output), "--latencies", "0,80"])
    assert cli.main() == 0
    assert calls == [(ctx.strategy_name, str(stage), 0.0), (ctx.strategy_name, str(stage), 80.0)]
    return output / "summary.json"


@pytest.mark.parametrize("kind", ["scenarios", "latency"])
@pytest.mark.parametrize("mismatch", ["none", "hash", "strategy"])
def test_staged_producer_receipts_bind_to_campaign_candidate(tmp_path, minted, monkeypatch, kind, mismatch):
    stage, ctx, store = minted
    if kind == "scenarios":
        receipt = _scenarios_receipt(tmp_path, stage, ctx, monkeypatch)
        gate = ScenariosGate(store, accept_caution=False)
        root = tmp_path
    else:
        receipt = _latency_receipt(tmp_path, stage, ctx, monkeypatch)
        gate = LatencyGate()
        root = tmp_path / "latency"
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    assert payload["meta"]["strategy"] == ctx.strategy_name
    assert payload["meta"]["strategy_yaml_sha256"] == ctx.minted_yaml_sha256
    if mismatch == "hash":
        payload["meta"]["strategy_yaml_sha256"] = hashlib.sha256(b"different YAML").hexdigest()
    elif mismatch == "strategy":
        payload["meta"]["strategy"] = "other_candidate"
    if mismatch != "none":
        receipt.write_text(json.dumps(payload), encoding="utf-8")
    ctx = replace(ctx, now_ms=int(time.time() * 1000))
    result = gate.evaluate(ctx, results_root=str(root))
    assert result.verdict == (Verdict.PASS if mismatch == "none" else Verdict.INCONCLUSIVE)
    assert result.campaign_id == "camp1"
    assert result.candidate_id == "cand1"
    if mismatch == "none":
        assert Path(result.artifact_path) == receipt
