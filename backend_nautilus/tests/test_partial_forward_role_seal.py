import json
from pathlib import Path

import pytest
from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import WrapperRunner, env, run
from scripts import run_campaign_true_wfo as wrapper


def test_partial_forward_cannot_borrow_sibling_metrics_seal(env, monkeypatch):
    execute = wrapper.execute
    def modified(args, backtest):
        def child(argv):
            result = backtest(argv)
            if '--legacy-bar-exits' in argv and argv[argv.index('--from') + 1] == '2026-01-13':
                path = Path(argv[argv.index('--output') + 1], 'metrics.json')
                values = json.loads(path.read_bytes())
                values['leverage'] = 5.0
                path.write_text(json.dumps(values))
            return result
        return execute(args, child)
    monkeypatch.setattr(wrapper, 'execute', modified)
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted')
    with monkeypatch.context() as mp:
        mp.setattr(checkpoint, 'apply_gate_result', interrupted)
        with pytest.raises(RuntimeError, match='interrupted'):
            run(env, WrapperRunner(open_legacy=True), [])
    artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    journal = artifact.with_name('progress.json')
    before = artifact.read_bytes(), journal.read_bytes()
    evidence = json.loads(before[0])
    assert evidence['stopped_at'] == {'fold': 0, 'stage': 'legacy_train'}
    fold = evidence['folds'][0]
    point = fold['selection']['winner']['point_id']
    window = '_'.join(fold['forward_window'])
    native = artifact.parent / 'native_bracket' / window / point / 'metrics.json'
    legacy = artifact.parent / 'bar_close_heuristic' / window / point / 'metrics.json'
    def no_dispatch(*args, **kwargs):
        pytest.fail('must not dispatch')
    assert 'child economics mismatch: leverage' in run(env, no_dispatch, [])['error']
    legacy.write_bytes(native.read_bytes())
    result = run(env, no_dispatch, [])
    print(result)
    assert (artifact.read_bytes(), journal.read_bytes()) == before
    assert result['error'].startswith('true WFO evidence recovery failed:')
    assert not env[2].list_gate_results('d')
