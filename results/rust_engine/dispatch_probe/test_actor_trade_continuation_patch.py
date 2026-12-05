"""Source-only experiment; no compiled or runtime eligibility claim.

Set RTB_ACTOR_UPSTREAM_DIR to the absolute root of the pinned upstream tree.
The experimental callback is a Python-callable slot body, not proof of one
Rust/PyO3 entry; its callback ABI plan remains open.
"""
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

PATCH = Path(__file__).with_name('nautilus_actor_trade_continuation.patch')
DIGESTS = {'actor.pyx': (175098, '9b3ef1db633508094098107562954e796f429c920a57660ea93b705a50a615ff'), 'actor.pxd': (19764, '22a1b34090f6415d66d585ba1d84027d60a9ba6ea656c9f3589d4aabd9e46374')}

def load_upstream():
    value = os.environ.get('RTB_ACTOR_UPSTREAM_DIR')
    if not value:
        raise ValueError('Set RTB_ACTOR_UPSTREAM_DIR to the absolute upstream checkout root')
    root = Path(value)
    if not root.is_absolute():
        raise ValueError('RTB_ACTOR_UPSTREAM_DIR must be an absolute upstream checkout root')
    sources = {}
    for name, (size, digest) in DIGESTS.items():
        path = root / 'nautilus_trader/common' / name
        if not path.is_file():
            raise ValueError(f'RTB_ACTOR_UPSTREAM_DIR: expected regular file {path}')
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError(f'RTB_ACTOR_UPSTREAM_DIR: cannot read {path}: {exc}') from exc
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'RTB_ACTOR_UPSTREAM_DIR: size or SHA-256 mismatch for {path}')
        sources[name] = data
    return sources


@pytest.fixture
def tree():
    sources = load_upstream()
    with tempfile.TemporaryDirectory(prefix='actor-patch-test-') as tmp:
        root = Path(tmp)
        target = root / 'nautilus_trader/common'
        target.mkdir(parents=True)
        for name, data in sources.items():
            (target / name).write_bytes(data)
        yield root


def apply(root, *args):
    return subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', *args, str(PATCH.resolve())], cwd=root, capture_output=True, text=True)


@pytest.mark.parametrize('value, message', [(None, 'RTB_ACTOR_UPSTREAM_DIR'), ('relative/tree', 'absolute')])
def test_source_environment_required(monkeypatch, value, message):
    if value is None:
        monkeypatch.delenv('RTB_ACTOR_UPSTREAM_DIR', raising=False)
    else:
        monkeypatch.setenv('RTB_ACTOR_UPSTREAM_DIR', value)
    with pytest.raises(ValueError, match=message):
        load_upstream()


def test_source_requires_files_and_exact_bytes(monkeypatch):
    sources = load_upstream()
    with tempfile.TemporaryDirectory(prefix='actor-source-contract-') as tmp:
        root = Path(tmp)
        common = root / 'nautilus_trader/common'
        common.mkdir(parents=True)
        monkeypatch.setenv('RTB_ACTOR_UPSTREAM_DIR', str(root))
        with pytest.raises(ValueError, match='regular file'):
            load_upstream()
        (common / 'actor.pyx').mkdir()
        with pytest.raises(ValueError, match='regular file'):
            load_upstream()
        common = root / 'other/nautilus_trader/common'
        common.mkdir(parents=True)
        monkeypatch.setenv('RTB_ACTOR_UPSTREAM_DIR', str(root / 'other'))
        for name in DIGESTS:
            (common / name).write_bytes(sources[name])
        path = common / 'actor.pyx'
        data = path.read_bytes()
        path.write_bytes(data.replace(b'    cpdef void _handle_indicators_for_trade', b'    cpdef void _handle_indicators_for_tradE', 1))
        with pytest.raises(ValueError, match='size or SHA-256'):
            load_upstream()
        path.write_bytes(data[:-1])
        with pytest.raises(ValueError, match='size or SHA-256'):
            load_upstream()


def test_apply_off_and_hooks(tree):
    path = tree / 'nautilus_trader/common/actor.pyx'
    original = path.read_bytes()
    check = apply(tree, '--check')
    assert check.returncode == 0, f'git apply --check exited {check.returncode}: {check.stdout}\n{check.stderr}'
    result = apply(tree)
    assert result.returncode == 0, f'git apply exited {result.returncode}: {result.stdout}\n{result.stderr}'
    source = path.read_bytes()
    start = b'    cpdef void handle_trade_tick('
    end = b'    cpdef void _handle_indicators_for_trade('
    assert source.split(start, 1)[1].split(b'    cpdef void _experimental_trade_continuation(', 1)[0] == original.split(start, 1)[1].split(end, 1)[0]
    text = source.decode()
    method = text.split('    cpdef void _experimental_trade_continuation(', 1)[1].split('    cpdef void _handle_indicators_for_trade(', 1)[0]
    assert method.index('Condition.not_none(tick, "tick")') < method.index('self._indicators_for_trades.get(tick.instrument_id)') < method.index('self._handle_indicators_for_trade(indicators, tick)') < method.index('self._fsm.state == ComponentState.RUNNING') < method.index('try:') < method.index('callback(tick)') < method.index('except Exception as e:')
    assert 'self.log.exception(f"Error on handling {repr(tick)}", e)\n                raise' in method
    assert '# Live-only: the caller must not use this entry for historical ticks.' in method
    assert 'handle_historical_data' not in method
    pxd = (tree / 'nautilus_trader/common/actor.pxd').read_text(encoding='utf-8')
    assert 'cpdef void _experimental_trade_continuation(self, TradeTick tick, object callback)' in pxd


def test_near_match_rejected(tree):
    path = tree / 'nautilus_trader/common/actor.pyx'
    data = path.read_bytes()
    needle = b'    cpdef void _handle_indicators_for_trade(self, list indicators, TradeTick tick):'
    assert data.count(needle) == 1
    path.write_bytes(data.replace(needle, needle.replace(b'_handle_indicators_for_trade', b'_different_indicators_for_trade')))
    result = apply(tree, '--check')
    assert result.returncode != 0, f'git apply unexpectedly accepted drift: {result.stdout}\n{result.stderr}'
