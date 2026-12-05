"""Fresh-process synthetic registered Replay pair: not real-day or production proof."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from test_replay_pilot_order import test_replay_shared_pair_checkpoint as run_harness


def encode(value):
    if value is None or type(value) in (bool, str, int):
        return [type(value).__name__, value]
    if type(value) is float:
        return ['float64', struct.pack('>d', value).hex()]
    if type(value) is bytes:
        return ['bytes', value.hex()]
    if isinstance(value, type):
        return ['type', value.__module__ + '.' + value.__qualname__]
    if type(value) in (list, tuple):
        return [type(value).__name__, [encode(v) for v in value]]
    if type(value) is dict:
        return ['dict', [[encode(k), encode(v)] for k, v in value.items()]]
    raise TypeError(f'Unsupported observed semantic value: {type(value).__module__}.{type(value).__qualname__}')


def digest(value):
    return hashlib.sha256(json.dumps(encode(value), ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def child(mode):
    patch = pytest.MonkeyPatch()
    try:
        counts, state, events, registry, selection = run_harness(patch, with_bar=True, process_lane=mode == 'fused')
    finally:
        patch.undo()
    method = 'experimental_cvd_delta_dispatch'
    expected = 3 if mode == 'fused' else 0
    assert counts[method] == expected, counts
    assert [event[0].__name__ for event in events] == ['CVDSnapshot', 'DeltaSnapshot']
    assert selection == ['05142026_test_generator_manual_vah_position_only']
    semantic = {'events': events, 'registry': registry, 'state': state, 'selection': selection}
    altered = dict(semantic, events=events[:-1])
    assert digest(altered) != digest(semantic), 'missing delivered snapshot must change digest'
    return {'digest': digest(semantic), 'counts': dict(counts), 'order': [e[0].__name__ for e in events],
            'selection': selection, 'events': len(events), 'registry_keys': len(registry)}


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_fresh_process_replay_pair():
    results = []
    for mode in ('baseline', 'fused', 'baseline', 'fused'):
        proc = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), mode],
                              capture_output=True, text=True, env=os.environ.copy())
        assert proc.returncode == 0, f'{mode} child exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}'
        marker = [line for line in proc.stdout.splitlines() if line.startswith('RESULT ')]
        assert len(marker) == 1, (proc.stdout, proc.stderr)
        results.append(json.loads(marker[0][7:]))
    print('PROCESS_ORDER baseline,fused,baseline,fused', json.dumps(results, sort_keys=True))
    assert results[0] == results[2]
    assert results[1] == results[3]
    assert len({r['digest'] for r in results}) == 1
    assert results[1]['counts']['experimental_cvd_delta_dispatch'] > 0


if __name__ == '__main__':
    print('RESULT ' + json.dumps(child(sys.argv[1]), sort_keys=True))
