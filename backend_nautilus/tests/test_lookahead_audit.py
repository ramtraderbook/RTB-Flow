"""Synthetic tests for the isolated lookahead comparison."""

import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pytest

from backend_nautilus.analysis.lookahead_audit import compare_entries, clip_inputs, audit
from scripts import audit_strategy_lookahead as cli


def test_future_dependent_signal_is_reported():
    baseline = [(10, "LONG"), (20, "SHORT"), (30, "LONG")]
    clipped = [(10, "LONG"), (20, "LONG"), (30, "SHORT")]
    assert compare_entries(baseline, clipped, 30) == {
        "cutoff": 30,
        "timestamp": 20,
        "expected": ["SHORT"],
        "observed": ["LONG"],
    }


def test_causal_prefix_passes_and_cutoff_is_exclusive():
    baseline = [(10, "LONG"), (20, "SHORT"), (30, "LONG")]
    clipped = [(10, "LONG"), (20, "SHORT"), (30, "SHORT")]
    assert compare_entries(baseline, clipped, 30) is None


def test_clip_all_feeds_preserves_source():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        source, dest = root / 'source', root / 'clipped'
        hashes = {}
        for feed, column in [('aggTrades', 'timestamp'), ('oi_history', 'timestamp'),
                             ('liquidations', 'timestamp'), ('klines_1m', 'open_time'),
                             ('net_positions', 'timestamp')]:
            path = source / 'btcusdt' / feed / '2026-01-01.parquet'
            path.parent.mkdir(parents=True)
            pd.DataFrame({column: [10, 20, 30], 'value': [1, 2, 3]}).to_parquet(path)
            hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        clip_inputs(source, dest, 20)
        for path, digest in hashes.items():
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            expected = [] if path.parent.name == 'klines_1m' else [10]
            assert pd.read_parquet(dest / path.relative_to(source)).iloc[:, 0].tolist() == expected
        with pytest.raises(ValueError):
            clip_inputs(source, source / 'unsafe', 20)


def test_capture_clipping_and_cutoffs_follow_observed_data():
    fixture = Path(__file__).parent / 'fixtures/live_capture/btcusdt/aggTrades/2026-06-10.parquet'
    original_hash = hashlib.sha256(fixture.read_bytes()).hexdigest()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / 'source/btcusdt/aggTrades/2026-06-10.parquet'
        source.parent.mkdir(parents=True)
        shutil.copyfile(fixture, source)
        frame = pd.read_parquet(source)
        ts = frame['timestamp']
        assert pd.api.types.is_integer_dtype(ts.dtype)
        assert 10**12 <= int(ts.min()) < int(ts.max()) < 10**13  # epoch ms
        low, high = int(ts.min()), int(ts.max())
        cutoff = low + (high - low) // 2
        clip_inputs(root / 'source', root / 'baseline', None)
        clip_inputs(root / 'source', root / 'clipped', cutoff)
        relative = source.relative_to(root / 'source')
        assert (root / 'baseline' / relative).read_bytes() == source.read_bytes()
        pd.testing.assert_frame_equal(pd.read_parquet(root / 'clipped' / relative).reset_index(drop=True),
                                      frame.loc[ts < cutoff].reset_index(drop=True))
        assert hashlib.sha256(fixture.read_bytes()).hexdigest() == original_hash
        assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
        yaml = root / 'strategy.yaml'
        yaml.write_text('name: test')
        def runner(strategy, start, end, data_dir, output):
            data = pd.read_parquet(data_dir / relative)
            assert not data.empty
            output.mkdir()
            (output / 'metrics.json').write_text(json.dumps({'entry_signal_observations': {'count': 0, 'observations': []}}))
        report = audit(yaml, '2026-06-10', '2026-06-10', root / 'source', 2, runner=runner)
        assert low < report['cutoffs_ms'][0] < report['cutoffs_ms'][1] < high


def test_audit_replays_all_cutoffs_and_extracts_observations():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        data = root / 'data' / 'btcusdt' / 'aggTrades'
        data.mkdir(parents=True)
        pd.DataFrame({'timestamp': [1767225601000, 1767229201000]}).to_parquet(data / '2026-01-01.parquet')
        yaml = root / 'candidate.yaml'
        yaml.write_text('name: candidate', encoding='utf-8')
        calls = []
        def runner(strategy, start, end, data_dir, output):
            calls.append((data_dir, output))
            output.mkdir(parents=True)
            observations = [{'timestamp_ms': 1767225601000, 'side': 'LONG' if len(calls) != 2 else 'SHORT'}]
            (output / 'metrics.json').write_text(json.dumps({'entry_signal_observations': {'count': 1, 'observations': observations}}))
        report = audit(yaml, '2026-01-01', '2026-01-01', root / 'data', 2, runner=runner)
        assert len(calls) == 3
        assert report['status'] == 'divergence'
        assert report['first_divergence']['timestamp'] == 1767225601000
        assert 'not proof' in report['disclaimer']


def test_cli_validation_and_exit_codes(monkeypatch, capsys):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        strategy = root / 's.yaml'
        strategy.write_text('name: s')
        output = root / 'report.json'
        data = root / 'data'
        data.mkdir()
        args = ['--yaml', str(strategy), '--from', '2026-01-01', '--to', '2026-01-01', '--data-dir', str(data), '--output', str(output)]
        monkeypatch.setattr(cli, 'audit', lambda *a, **k: {'status': 'clean', 'disclaimer': 'evidence, not proof'})
        assert cli.main(args) == 0
        assert json.loads(output.read_text())['status'] == 'clean'
        assert 'evidence, not proof' in capsys.readouterr().out
        monkeypatch.setattr(cli, 'audit', lambda *a, **k: {'status': 'divergence', 'disclaimer': 'evidence, not proof'})
        assert cli.main(args) == 1
        assert cli.main(args + ['--cutoffs', '0']) == 2
        monkeypatch.setattr(cli, 'audit', lambda *a, **k: (_ for _ in ()).throw(ValueError('failed replay')))
        assert cli.main(args) == 2
        assert 'failed replay' in capsys.readouterr().err
        assert json.loads(output.read_text())['status'] == 'error'
        assert json.loads(output.read_text())['message'] == 'failed replay'
