"""Time the registered Replay API workload, with independently checked alternating pairs."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import traceback
import uuid

import real_replay_api_ab as api

FIELDS = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'bar_counts',
          'on_start_count', 'decisions', 'evaluations', 'signals', 'fills',
          'trades', 'equity', 'metrics')


def child(stage, lane):
    api.check_revision()
    before = api.pilot_fingerprint()
    result = api.register_lane(Path(stage), lane, replay=True)
    after = api.pilot_fingerprint()
    api.check_revision()
    result['verified_revision'] = api.REVISION
    result['pilot_before'] = before
    result['pilot_after'] = after
    print(json.dumps(result, sort_keys=True, allow_nan=False))


def run():
    api.check_revision()
    output = api.ROOT / 'results/rust_engine/engine_ab_runs' / ('timed-replay-api-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'revision': api.REVISION,
              'command': f'"{sys.executable}" -B results/rust_engine/time_real_replay_api.py',
              'boundary': 'perf_counter immediately before replay_one_day through engine.end; excludes loading/sorting dataframe, setup, hashing, artifact comparison and metrics calculation; includes replay feed conversion/sorting, on_start, validation, finalization and identical sys.setprofile diagnostic callback overhead on both lanes',
              'scope': 'Replay API workload only; not CLI equivalence or promotion evidence'}
    try:
        report['pilot_before'] = api.pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', api.REVISION + ':' + api.YAML], cwd=api.ROOT)
        pairs = []
        with tempfile.TemporaryDirectory(prefix='timed-replay-stage-') as tmp:
            stage = Path(tmp)
            (stage / (api.STRATEGY + '.yaml')).write_bytes(blob)
            for index, order in enumerate((('off', 'on'), ('on', 'off')), 1):
                results = {}
                for lane in order:
                    name = f'pair{index}-{lane}'
                    proc = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(stage), lane],
                                          cwd=api.ROOT, capture_output=True, text=True)
                    (output / (name + '.stdout')).write_text(proc.stdout, encoding='utf-8')
                    (output / (name + '.stderr')).write_text(proc.stderr, encoding='utf-8')
                    if proc.returncode:
                        raise RuntimeError(f'{name} child exit {proc.returncode}; see {name}.stderr')
                    result = json.loads(proc.stdout.splitlines()[-1])
                    (output / (name + '.json')).write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
                    if result['verified_revision'] != api.REVISION or result['pilot_before'] != api.FINGERPRINT or result['pilot_after'] != api.FINGERPRINT:
                        raise ValueError(f'{name} identity check failed')
                    results[lane] = result
                for field in FIELDS:
                    if json.dumps(results['off'][field], sort_keys=True, allow_nan=False) != json.dumps(results['on'][field], sort_keys=True, allow_nan=False):
                        raise ValueError(f'pair{index} mismatch: {field}')
                off = results['off']
                counts = {'ticks': off['ticks'], 'evaluations': len(off['evaluations']), 'signals': len(off['signals']), 'fills': len(off['fills']), 'trades': len(off['trades'])}
                if counts != {'ticks': 399219, 'evaluations': 28, 'signals': 5, 'fills': 16, 'trades': 5}:
                    raise ValueError(f'pair{index} unexpected counts: {counts}')
                pairs.append({'order': list(order), 'counts': counts,
                              'seconds': {lane: results[lane]['replay_finalization_seconds'] for lane in order},
                              'compared_fields': list(FIELDS)})
        report['pilot_after'] = api.pilot_fingerprint()
        api.check_revision()
        report['pairs'] = pairs
        report['median_seconds'] = {lane: statistics.median(pair['seconds'][lane] for pair in pairs) for lane in ('off', 'on')}
        report['status'] = 'match'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['final_pilot'] = api.pilot_fingerprint()
        api.check_revision()
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['status'] == 'match' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--child', nargs=2, metavar=('STAGE', 'LANE'))
    args = parser.parse_args()
    if args.child:
        if args.child[1] not in ('off', 'on'):
            parser.error('invalid lane')
        child(*args.child)
        return 0
    return run()


if __name__ == '__main__':
    sys.exit(main())
