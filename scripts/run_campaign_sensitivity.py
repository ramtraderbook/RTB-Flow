"""Single-child campaign sensitivity analysis; never reads the OOS window."""
import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml
from backend_nautilus.analysis.sensitivity_oat import build_oat_plan, evaluate_oat
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.gates.analysis_gates import SensitivityGate, SensitivityThresholds
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.oat_policy import (
    OAT_MIN_TRADES, OAT_RETENTION, build_plan, oat_artifact_path, oat_verdict, replay_identity)
from backend_nautilus.signals.strategy_loader import parse_strategy_dict


def digest(data):
    return hashlib.sha256(data).hexdigest()


class ISWindow:
    def __init__(self, start, end):
        self.start, self.end = start, end

    def contains(self, window_from, window_to):
        return (isinstance(window_from, str) and isinstance(window_to, str)
                and self.start <= window_from <= window_to <= self.end)

    def assert_window_is_in_sample(self, *, campaign_id, window_from, window_to):
        # L9(3): any sub-window of the frozen IS is admissible, never beyond it.
        if not self.contains(window_from, window_to):
            raise ValueError('robustness window is outside the frozen IS')


def _input_window_error(passthrough, window):
    allowed = {'--input', '--trial-definition', '--n-trials'}
    flags = passthrough[::2]
    for flag in flags:
        if flag not in allowed:
            return f'disallowed passthrough flag: {flag}'
    if len(passthrough) % 2:
        return 'passthrough flag missing value'
    if len(set(flags)) != len(flags):
        return 'duplicate passthrough flag'
    if '--input' not in flags:
        return 'missing --input passthrough'
    try:
        metrics = json.loads((Path(passthrough[passthrough.index('--input') + 1]) / 'metrics.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'cannot read input results metrics.json'
    if not isinstance(metrics, dict) or not window.contains(metrics.get('date_from'), metrics.get('date_to')):
        return 'input results window outside the IS window'
    return None


def _input_window_ok(passthrough, window):
    """L9(3): the replay results analysed by robustness must lie inside the frozen IS."""
    return _input_window_error(passthrough, window) is None


def _error(code, reason):
    print(f'ERROR: {reason}', file=sys.stderr)
    return code


class ChildBinding:
    """L9(9): bind Replay children to this wrapper's lifetime.

    Windows: the wrapper puts ITSELF in a Job Object with KILL_ON_JOB_CLOSE before
    spawning anything, so every child is born inside the job (no spawn/assign race);
    when the wrapper dies, even via TerminateProcess, its only handle closes and the
    whole job is killed. POSIX: the wrapper leads its own process group and SIGTERM
    kills the group."""

    def __init__(self):
        self._job = None
        if os.name == 'nt':
            self._job = _create_kill_on_close_job()
            _assign_current_process(self._job)
        else:
            import signal
            os.setpgrp()
            signal.signal(signal.SIGTERM, lambda *_args: os.killpg(0, signal.SIGKILL))

    def run(self, command):
        child = subprocess.Popen(command)
        return subprocess.CompletedProcess(command, child.wait())


def _create_kill_on_close_job():
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
            'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class BASIC(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong), ('PerJobUserTimeLimit', ctypes.c_longlong),
                    ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                    ('SchedulingClass', wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', BASIC), ('IoInfo', IO_COUNTERS),
                    ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                    ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), 'CreateJobObjectW failed')
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(ctypes.get_last_error(), 'SetInformationJobObject failed')
    return job


def _assign_current_process(job):
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        raise OSError(ctypes.get_last_error(), 'AssignProcessToJobObject(self) failed')


def _assign_to_job(job, child):
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    if not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(child._handle))):
        child.kill()
        raise OSError(ctypes.get_last_error(), 'AssignProcessToJobObject failed')


def _split_output(argv):
    """Remove the JobManager `--output <file>` (and `--yes`) from the robustness passthrough."""
    rest, output, index = [], None, 0
    while index < len(argv):
        if argv[index] == '--output' and index + 1 < len(argv):
            output, index = argv[index + 1], index + 2
            continue
        if argv[index] not in ('--yes', '-y'):
            rest.append(argv[index])
        index += 1
    return rest, output


def execute(args, runner=None):
    if runner is None:
        runner = ChildBinding().run
    passthrough, job_output = _split_output(list(args.robustness_args))
    if job_output is None and args.out_dir is None:
        return _error(2, 'missing --out-dir or --output')
    window = ISWindow(args.is_from, args.is_to)
    input_error = _input_window_error(passthrough, window)
    if input_error:
        return _error(2, input_error)
    if args.out_dir:
        # A failed run must never leave a previous run's verdict behind.
        try:
            (Path(args.out_dir) / 'oat.json').unlink()
        except FileNotFoundError:
            pass
    robustness = Path(job_output).resolve() if job_output else Path(args.out_dir).resolve() / 'robustness.json'
    out = Path(args.out_dir).resolve() if args.out_dir else oat_artifact_path(robustness).parent
    out.mkdir(parents=True, exist_ok=True)
    robustness.parent.mkdir(parents=True, exist_ok=True)
    source = Path(args.candidate_yaml).read_bytes()
    yaml_hash = digest(source)
    declaration = json.loads(args.oat_json)
    result = runner([sys.executable, str(ROOT / 'scripts/run_robustness.py'), *passthrough,
                     '--output', str(robustness), '--yes'])
    if result.returncode != 0:
        return _error(1, f'robustness child failed with exit {result.returncode}')
    payload = json.loads(robustness.read_bytes())
    name = payload.get('run', {}).get('strategy')
    if not isinstance(name, str) or not name:
        return _error(1, 'robustness result missing strategy name')
    ctx = GateContext(campaign_id='wrapper', candidate_id='wrapper', strategy_name=name,
                      results_root=str(out), now_ms=0, minted_yaml_sha256=yaml_hash)
    gate = SensitivityGate(window, SensitivityThresholds(dsr_min=args.dsr_min))
    dsr = gate.evaluate(ctx, robustness_json_path=str(robustness))
    if dsr.verdict != Verdict.PASS:
        (out / 'oat.json').write_text(json.dumps({'status': 'skipped_dsr_failed' if dsr.verdict == Verdict.FAIL else 'skipped_dsr_inconclusive'}), encoding='utf-8')
        return 0
    if not 0 <= args.oat_min_robust_fraction <= 1 or not math.isfinite(args.oat_min_robust_fraction):
        return _error(1, 'invalid --oat-min-robust-fraction')
    plan, files = build_plan(source, declaration, parse_strategy_dict)
    identity = replay_identity(args.is_from, args.is_to)
    binding = digest(json.dumps([plan['plan_sha256'], args.is_from, args.is_to, args.capital, args.leverage, identity], separators=(',', ':')).encode())
    progress_path = out / 'progress.json'
    try:
        progress = json.loads(progress_path.read_text(encoding='utf-8'))
        if progress.get('binding') != binding or not isinstance(progress.get('points'), dict):
            progress = {'binding': binding, 'points': {}}
    except (OSError, ValueError, AttributeError):
        progress = {'binding': binding, 'points': {}}
    from backend_nautilus.campaign.maker_replay import maker_metrics, maker_replay_argv

    result_dirs, points = {}, []
    for point in plan['points']:
        point_id = point['point_id']
        directory = out / 'points' / point_id
        metrics = directory / 'metrics.json'
        previous = progress['points'].get(point_id)
        try:
            data = metrics.read_bytes()
            item = json.loads(data)
            # L9(2): skip only hash-verified, VALIDATED points on the frozen IS window.
            verified = (isinstance(previous, dict) and previous.get('yaml_sha256') == point['yaml_sha256']
                        and digest(data) == previous.get('metrics_sha256')
                        and item.get('result_class') == 'VALIDATED'
                        and item.get('date_from') == args.is_from and item.get('date_to') == args.is_to)
        except (OSError, ValueError, AttributeError):
            verified = False
        if not verified:
            strategy_dir = out / 'strategies' / point_id
            strategy_dir.mkdir(parents=True, exist_ok=True)
            # Never use untrusted YAML content as a filesystem path: reuse the driver-owned
            # staged filename stem, validated as a plain identifier.
            strategy_name = Path(args.candidate_yaml).stem
            if not strategy_name.replace('_', '').isalnum():
                return _error(2, 'unsafe strategy filename')
            (strategy_dir / f'{strategy_name}.yaml').write_bytes(files[point_id])
            command = [sys.executable, str(ROOT / 'scripts/run_backtest_nautilus.py'), '--strategy', strategy_name,
                       '--strategies-dir', str(strategy_dir), '--from', args.is_from, '--to', args.is_to]
            if args.capital is not None:
                command += ['--capital', str(args.capital)]
            if args.leverage is not None:
                command += ['--leverage', str(args.leverage)]
            command += maker_replay_argv(files[point_id])
            result = runner(command + ['--output', str(directory), '--yes'])
            if result.returncode != 0:
                return _error(1, f'replay child failed with exit {result.returncode}')
            data = metrics.read_bytes()
            item = json.loads(data)
            if item.get('strategy_yaml_sha256') != point['yaml_sha256'] or item.get('date_from') != args.is_from or item.get('date_to') != args.is_to:
                return _error(1, 'replay metrics do not match point YAML or IS window')
            previous = {'yaml_sha256': point['yaml_sha256'], 'metrics_sha256': digest(data)}
            progress['points'][point_id] = previous
            temporary = progress_path.with_suffix('.tmp')
            with temporary.open('w', encoding='utf-8') as handle:
                json.dump(progress, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, progress_path)
        result_dirs[point_id] = str(directory)
        points.append({'point_id': point_id, 'yaml_sha256': point['yaml_sha256'], 'result_dir': str(directory),
                       'metrics_sha256': previous['metrics_sha256'], **maker_metrics(item)})
    evaluation = evaluate_oat(plan, result_dirs, min_trades=OAT_MIN_TRADES, retention=OAT_RETENTION)
    if replay_identity(args.is_from, args.is_to) != identity:
        return _error(1, 'replay identity changed while points were replaying')
    artifact = {'status': 'complete', 'candidate_yaml_sha256': yaml_hash, 'replay_identity': identity,
                'robustness_sha256': digest(robustness.read_bytes()), 'plan_sha256': plan['plan_sha256'], 'points': points, 'evaluation': evaluation, 'threshold': args.oat_min_robust_fraction, 'verdict': oat_verdict(evaluation, args.oat_min_robust_fraction, declaration).value}
    if 'criterion' in declaration:
        artifact['declaration'] = declaration
    (out / 'oat.json').write_text(json.dumps(artifact, sort_keys=True, allow_nan=False), encoding='utf-8')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'Robustness passthrough requires --input, --trial-definition and --n-trials >= 2.'))
    parser.add_argument('--candidate-yaml', required=True)
    parser.add_argument('--oat-json', required=True)
    parser.add_argument('--is-from', required=True)
    parser.add_argument('--is-to', required=True)
    parser.add_argument('--capital', type=float, default=None)
    parser.add_argument('--leverage', type=int, default=None)
    parser.add_argument('--dsr-min', type=float, required=True)
    parser.add_argument('--oat-min-robust-fraction', type=float, default=0.5)
    parser.add_argument('--out-dir', default=None)
    args, args.robustness_args = parser.parse_known_args()
    return execute(args)


if __name__ == '__main__':
    sys.exit(main())
