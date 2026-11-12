"""Operator-controlled90-day batches; synthetic cache/child boundaries only."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import build_cache_range_driver as driver
from backend_nautilus.tests.test_cache_range_driver import _write_day_artifacts_for_range

REAL_CHILD = driver._run_child_build
RANGES = [('2026-01-01', '2026-03-31'), ('2026-04-01', '2026-06-29'),
          ('2026-06-30', '2026-09-27'), ('2026-09-28', '2026-10-31')]
WARNING = (
    '\n[WARNING] NO FIDELITY VERIFICATION for this range build: '
    'both --spot-check and --verify-parity are OFF (default). Pass '
    '--spot-check for the (blind, snapshot-vs-snapshot) fidelity '
    'check, or --verify-parity for the real signal-parity (G2) gate '
    'forwarded to each child build_cache_nautilus.py invocation.\n'
)


@pytest.fixture
def world(tmp_path, monkeypatch):
    context = driver.resolve_nautilus_cache_context(symbol='btcusdt', execution_mode='compat_fixed_slippage')
    state = SimpleNamespace(cache=tmp_path / 'cache', data=tmp_path / 'data', calls=[], context=context,
                            child_exit=0, gate_ok=True)
    monkeypatch.setattr(driver, 'time', SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(driver, 'resolve_nautilus_cache_context', lambda **_: context)
    monkeypatch.setattr(driver, 'check_nautilus_cache_coverage', lambda **_: SimpleNamespace(uncovered_dates=[]))

    def child(first, last, args, *, is_continuation=False):
        prefix = args.warmup_days if is_continuation else getattr(args, 'warmup_before_from', 0)
        state.calls.append((first, last, prefix, args.verify_parity, args.spot_check))
        count = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
        report = {'range': {'from': first, 'to': last},
                  'counters': {'days_attempted': count, 'days_cached': count if not state.child_exit else 0,
                               'days_failed': 0, 'days_skipped_missing_parquet': 0, 'total_ticks': count},
                  'errors': []}
        (state.cache / 'cache_build_report.json').write_text(json.dumps(report), encoding='utf-8')
        if not state.child_exit:
            _write_day_artifacts_for_range(state.cache, context, first, last,
                                          warmup_days=args.warmup_days, chunk_days=args.chunk_days,
                                          warmup_before_from=prefix)
        return state.child_exit

    monkeypatch.setattr(driver, '_run_child_build', child)
    monkeypatch.setattr(driver, '_run_verify_gate', lambda *_: (state.gate_ok, None if state.gate_ok else 'synthetic gate failure'))
    return state


def cli(world, monkeypatch, *extra):
    monkeypatch.setattr(sys, 'argv', ['build_cache_range_driver.py', '--from', '2026-01-01', '--to', '2026-10-31',
                                    '--cache-dir', str(world.cache), '--data-dir', str(world.data),
                                    '--range-days', '90', '--chunk-days', '30', '--warmup-days', '60',
                                    '--workers', '1', *extra])
    try:
        driver.main()
    except SystemExit as exc:
        return exc.code
    return 0


def expected_stdout(world, built, skipped, failed=0, *, paused=False, limited=False):
    label = 'Paused' if paused else 'Failed' if limited and failed else 'Done'
    pending = 4 - built - skipped
    ending = f'\n{"=" * 60}\n{label}. {built} built, {skipped} skipped, {failed} failed. Elapsed: 0.0s\n'
    if paused:
        ending += f'Remaining ranges: {pending}. Run the same command to continue.\n'
    return (
        '\nIndicator Cache Range Driver — Nautilus\n'
        '  Total range: 2026-01-01 → 2026-10-31\n'
        '  Sub-ranges:  4 x ~90d\n'
        f'  Cache:       {world.cache}\n'
        f'  Code:        {world.context.code_hash}\n'
        f'  Plan:        {world.context.actor_plan_hash}\n'
        '  Workers:     1 (per child build)\n' + WARNING + ending + '=' * 60 + '\n'
    )


def test_pause_then_resume_advances_once_through90_90_90_34(world, monkeypatch, capsys):
    for index, (first, last) in enumerate(RANGES):
        assert cli(world, monkeypatch, '--pause-after-range', '--warmup-before-from', '60') == 0
        captured = capsys.readouterr()
        assert captured.out == expected_stdout(world, 1, index, paused=index < 3, limited=True)
        assert captured.err == ''
        assert [(a, b) for a, b, *_ in world.calls] == RANGES[:index + 1]
        assert all(prefix == 60 and not parity and not spot for _, _, prefix, parity, spot in world.calls)
        status = json.loads((world.cache / 'cache_status.json').read_text())
        assert status['phase'] == ('paused' if index < 3 else 'done')
        assert status['chunks_done'] == index + 1 and status['chunks_total'] == 4
        assert status['ranges_pending'] == 3 - index and status['last_error'] is None
        markers = sorted((world.cache / '_range_markers').glob('*.done.json'))
        assert len(markers) == index + 1
        marker = json.loads((world.cache / '_range_markers' / f'{first}__{last}.done.json').read_text())
        assert marker['days_cached'] == (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
        assert marker['warmup_before_from'] == 60 and marker['warmup_days'] == 60 and marker['chunk_days'] == 30
    identities = {p: p.read_bytes() for p in world.cache.rglob('*') if p.is_file() and p.name != 'cache_status.json'}
    assert cli(world, monkeypatch, '--pause-after-range', '--warmup-before-from', '60') == 0
    captured = capsys.readouterr()
    assert captured.out == expected_stdout(world, 0, 4, limited=True) and captured.err == ''
    assert len(world.calls) == 4
    assert all(p.read_bytes() == content for p, content in identities.items())
    assert json.loads((world.cache / 'cache_status.json').read_text())['phase'] == 'done'


def test_first_warmup_is_forwarded_without_enabling_extra_replays(world, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(driver, '_run_child_build', REAL_CHILD)
    monkeypatch.setattr('subprocess.run', lambda cmd, **kw: calls.append((cmd, kw)) or MagicMock(returncode=0))
    assert cli(world, monkeypatch, '--pause-after-range', '--warmup-before-from', '60') == 0
    captured = capsys.readouterr()
    assert captured.out == expected_stdout(world, 1, 0, paused=True, limited=True) and captured.err == ''
    assert calls == [([sys.executable, str(Path(driver.PROJECT_ROOT) / 'scripts/build_cache_nautilus.py'),
                       '--from', '2026-01-01', '--to', '2026-03-31', '--cache-dir', str(world.cache),
                       '--data-dir', str(world.data), '--symbol', 'btcusdt', '--chunk-days', '30',
                       '--warmup-days', '60', '--workers', '1', '--warmup-before-from', '60'], {'text': True})]
    marker = json.loads((world.cache / '_range_markers/2026-01-01__2026-03-31.done.json').read_text())
    assert marker['warmup_before_from'] == 60


def test_changed_first_warmup_does_not_silently_reuse_cold_marker(world, monkeypatch, capsys):
    assert cli(world, monkeypatch, '--pause-after-range') == 0
    capsys.readouterr()
    assert world.calls[0][2] == 0
    assert cli(world, monkeypatch, '--pause-after-range', '--warmup-before-from', '60') == 0
    captured = capsys.readouterr()
    assert captured.out == expected_stdout(world, 1, 0, paused=True, limited=True) and captured.err == ''
    assert [(a, b) for a, b, *_ in world.calls] == [RANGES[0], RANGES[0]]
    marker = json.loads((world.cache / '_range_markers/2026-01-01__2026-03-31.done.json').read_text())
    assert marker['warmup_before_from'] == 60


@pytest.mark.parametrize('failure', ['child', 'gate'])
def test_pause_mode_stops_on_failure_without_done_marker_or_later_batch(world, monkeypatch, capsys, failure):
    world.child_exit = 7 if failure == 'child' else 0
    world.gate_ok = failure != 'gate'
    assert cli(world, monkeypatch, '--pause-after-range') == 1
    captured = capsys.readouterr()
    assert captured.out == expected_stdout(world, 0, 0, 1, limited=True) and captured.err == ''
    assert len(world.calls) == 1
    assert not list((world.cache / '_range_markers').glob('*.done.json'))
    status = json.loads((world.cache / 'cache_status.json').read_text())
    assert status['phase'] == 'failed' and status['chunks_done'] == 0 and status['ranges_pending'] == 4
    assert status['last_error'] == ('Child build failed for 2026-01-01 -> 2026-03-31 (exit code 7)' if failure == 'child' else 'synthetic gate failure')


def test_negative_first_warmup_rejected_before_writes(world, monkeypatch, capsys):
    parsers = []
    real_parser = argparse.ArgumentParser

    def capture_parser(*args, **kwargs):
        kwargs.setdefault('prog', 'build_cache_range_driver.py')
        parser = real_parser(*args, **kwargs)
        parsers.append(parser)
        return parser

    monkeypatch.setattr(driver, 'argparse', SimpleNamespace(ArgumentParser=capture_parser,
                        ArgumentTypeError=argparse.ArgumentTypeError, Namespace=argparse.Namespace,
                        RawDescriptionHelpFormatter=argparse.RawDescriptionHelpFormatter))
    assert cli(world, monkeypatch, '--warmup-before-from', '-1') == 2
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == parsers[0].format_usage() + 'build_cache_range_driver.py: error: argument --warmup-before-from: must be >= 0\n'
    assert world.calls == [] and not world.cache.exists()


def test_default_cli_still_processes_all_ranges_including_final34(world, monkeypatch, capsys):
    assert cli(world, monkeypatch) == 0
    captured = capsys.readouterr()
    assert captured.out == expected_stdout(world, 4, 0) and captured.err == ''
    assert [(a, b) for a, b, *_ in world.calls] == RANGES
    assert [prefix for _, _, prefix, *_ in world.calls] == [0, 60, 60, 60]
    status = json.loads((world.cache / 'cache_status.json').read_text())
    assert status['phase'] == 'done' and status['chunks_done'] == status['chunks_total'] == 4
    assert 'ranges_pending' not in status and len(list((world.cache / '_range_markers').glob('*.done.json'))) == 4
