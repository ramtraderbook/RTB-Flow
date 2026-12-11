import hashlib
import json

import pytest

from pathlib import Path

from backend.generator.screening_priority import canonical_yaml_sha256
from backend_nautilus.api.fresh_run_artifacts import (
    ArtifactVerificationError, append_fresh_daily_checkpoint, finalize_fresh_artifacts,
    prepare_fresh_artifacts, verify_fresh_artifacts,
)


@pytest.fixture
def verified_snapshot(tmp_path):
    yaml = 'name: test\n'
    binding = {
        'yaml_sha256': canonical_yaml_sha256(yaml), 'fidelity_gate_sha256': 'gate',
        'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY',
        'selector': 'screening-signal-trailing-7d/v1', 'generation_id': 'gen',
        'date_from': '2026-01-01', 'date_to': '2026-01-02',
        'window_semantics': 'exclusive_end',
    }
    identity = {'pid': 1, 'started_at_ns': 1}
    path = prepare_fresh_artifacts(result_root=tmp_path, nautilus_run_id='naut_test',
        expected_binding=binding, yaml_content=yaml, argv=['replay'], process_identity=identity)
    append_fresh_daily_checkpoint(path, generation_id='gen', day_index=0,
        interval_from='2026-01-01', interval_to='2026-01-02', progress={})
    finalize_fresh_artifacts(path, status='done', process_identity=identity,
        metrics={'result_class': 'VALIDATED', 'date_from': '2026-01-01',
                 'date_to': '2026-01-01', 'execution_mode': 'nautilus_trade_fill',
                 'total_trades': 10, 'profit_factor': float('inf'),
                 'profit_factor_haircut': 1.5},
        fidelity_gate={'status': 'passed', 'sha256': 'gate'})
    return path, binding


def test_verifier_reads_each_artifact_once_and_returns_snapshot(verified_snapshot, monkeypatch):
    path, binding = verified_snapshot
    reads = {}
    original_bytes, original_text = Path.read_bytes, Path.read_text

    def count_bytes(self):
        reads[self.name] = reads.get(self.name, 0) + 1
        return original_bytes(self)

    def count_text(self, *args, **kwargs):
        reads[self.name] = reads.get(self.name, 0) + 1
        return original_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_bytes', count_bytes)
    monkeypatch.setattr(Path, 'read_text', count_text)
    receipt = verify_fresh_artifacts(path, binding)
    assert receipt['accepted'] is True
    assert receipt['metrics'] == {'profit_factor': 'Infinity',
                                  'profit_factor_haircut': 1.5, 'total_trades': 10}
    assert receipt['checkpoint_count'] == 1
    assert reads == {name: 1 for name in ('completion.json', 'request.json',
        'strategy.yaml', 'run-manifest.json', 'metrics.json', 'fidelity-gate.json',
        'daily-checkpoints.json')}


@pytest.mark.parametrize('name', ['request.json', 'strategy.yaml', 'run-manifest.json',
    'metrics.json', 'fidelity-gate.json', 'daily-checkpoints.json'])
def test_verifier_rejects_invalid_artifact_digest(verified_snapshot, name):
    path, binding = verified_snapshot
    completion_path = path / 'completion.json'
    completion = json.loads(completion_path.read_text(encoding='utf-8'))
    completion['artifact_hashes'][name] = '0' * 64
    completion_path.write_text(json.dumps(completion), encoding='utf-8')
    with pytest.raises(ArtifactVerificationError, match='artifact hash mismatch'):
        verify_fresh_artifacts(path, binding)


def test_verifier_rejects_unbound_checkpoint(verified_snapshot):
    path, binding = verified_snapshot
    completion_path = path / 'completion.json'
    completion = json.loads(completion_path.read_text(encoding='utf-8'))
    del completion['artifact_hashes']['daily-checkpoints.json']
    completion_path.write_text(json.dumps(completion), encoding='utf-8')
    with pytest.raises(ArtifactVerificationError, match='artifact hash mismatch: daily-checkpoints.json'):
        verify_fresh_artifacts(path, binding)


def test_verifier_rejects_nonstandard_json_even_with_matching_digest(verified_snapshot):
    path, binding = verified_snapshot
    metrics_path = path / 'metrics.json'
    content = metrics_path.read_bytes().replace(b'"Infinity"', b'Infinity')
    metrics_path.write_bytes(content)
    completion_path = path / 'completion.json'
    completion = json.loads(completion_path.read_text(encoding='utf-8'))
    completion['artifact_hashes']['metrics.json'] = hashlib.sha256(content).hexdigest()
    completion_path.write_text(json.dumps(completion), encoding='utf-8')
    with pytest.raises(ArtifactVerificationError, match='missing or corrupt metrics'):
        verify_fresh_artifacts(path, binding)


def test_finalize_loss_free_metrics_are_strict_json(tmp_path):
    (tmp_path / 'request.json').write_text('{}')
    (tmp_path / 'strategy.yaml').write_text('name: test')
    (tmp_path / 'run-manifest.json').write_text('{"argv_sha256":"abc"}')
    source = {'profit_factor': float('inf'), 'profit_factor_haircut': float('inf'),
              'sortino_ratio': float('inf'), 'sortino_ratio_compound': float('inf'),
              'calmar_ratio': float('inf'), 'total_trades': 20}
    finalize_fresh_artifacts(tmp_path, status='done', metrics=source,
        fidelity_gate={}, process_identity={'pid': 1, 'started_at_ns': 1})
    assert source['calmar_ratio'] == float('inf')
    assert source['sortino_ratio_compound'] == float('inf')
    metrics = json.loads((tmp_path / 'metrics.json').read_text(), parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    assert metrics['profit_factor_haircut'] == 'Infinity'
    assert metrics['sortino_ratio_compound'] == 'Infinity'
    assert metrics['calmar_ratio'] == 'Infinity'
    assert json.loads((tmp_path / 'completion.json').read_text())['status'] == 'done'


@pytest.mark.parametrize('key,value', [
    ('profit_factor', float('nan')), ('profit_factor_haircut', float('-inf')),
    ('calmar_ratio', float('nan')), ('sortino_ratio_compound', float('-inf')),
    ('total_pnl', float('inf')),
])
def test_finalize_rejects_other_nonfinite_values(tmp_path, key, value):
    (tmp_path / 'run-manifest.json').write_text('{"argv_sha256":"abc"}')
    with pytest.raises(ValueError, match='not JSON compliant'):
        finalize_fresh_artifacts(tmp_path, status='done', metrics={key: value},
            fidelity_gate={}, process_identity={'pid': 1, 'started_at_ns': 1})
    assert not (tmp_path / 'completion.json').exists()
