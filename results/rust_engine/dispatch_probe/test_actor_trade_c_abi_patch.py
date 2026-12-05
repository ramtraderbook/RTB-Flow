"""Source-only C ABI hypothesis, not a compiled or runtime equivalence proof.

A future single owning PyO3 frame supplies one borrowed ctx for one CVD host;
its C callback maps that ctx and this tick to IndicatorEngine's existing
`cvd_on_trade` slot (timestamp ms, price, size, buyer-maker), not another
Python-callable slot wrapper. The eventual bridge must preserve the host's
synthetic-close and calendar handling before that body. Falsifier: a compiled trace showing an
extra Python/PyO3 wrapper per recipient, a changed indicator/callback failure
prefix, or a nested callback observing a mutable engine borrow. C still crosses
into Rust; no dispatcher, binding, deployment or speed claim is made here.
"""
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

PATCH = Path(__file__).with_name('nautilus_actor_trade_c_abi.patch')
DIGESTS = {'actor.pyx': (175098, '9b3ef1db633508094098107562954e796f429c920a57660ea93b705a50a615ff'), 'actor.pxd': (19764, '22a1b34090f6415d66d585ba1d84027d60a9ba6ea656c9f3589d4aabd9e46374')}


def sources():
    value = os.environ.get('RTB_ACTOR_UPSTREAM_DIR')
    if not value or not Path(value).is_absolute():
        raise ValueError('RTB_ACTOR_UPSTREAM_DIR must be absolute')
    common = Path(value) / 'nautilus_trader/common'
    result = {}
    for name, (size, digest) in DIGESTS.items():
        path = common / name
        if not path.is_file():
            raise ValueError('missing source: ' + name)
        data = path.read_bytes()
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('source drift: ' + name)
        result[name] = data
    return result


@pytest.fixture
def tree():
    data = sources()
    with tempfile.TemporaryDirectory(prefix='actor-c-abi-test-') as tmp:
        root = Path(tmp)
        common = root / 'nautilus_trader/common'
        common.mkdir(parents=True)
        for name, contents in data.items():
            (common / name).write_bytes(contents)
        yield root


def apply(root, *args):
    return subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', *args, str(PATCH.resolve())], cwd=root, capture_output=True, text=True)


def test_source_rejects_missing_or_drift(monkeypatch, tree):
    monkeypatch.delenv('RTB_ACTOR_UPSTREAM_DIR', raising=False)
    with pytest.raises(ValueError, match='absolute'):
        sources()
    monkeypatch.setenv('RTB_ACTOR_UPSTREAM_DIR', 'relative')
    with pytest.raises(ValueError, match='absolute'):
        sources()
    monkeypatch.setenv('RTB_ACTOR_UPSTREAM_DIR', str(tree))
    path = tree / 'nautilus_trader/common/actor.pyx'
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(ValueError, match='drift'):
        sources()


def test_public_callback_typedef():
    patch = PATCH.read_text(encoding='utf-8')
    assert '+ctypedef public int (*TradeSlotCallback)(void *ctx, object tick) except -1\n' in patch
    assert '+cdef api int experimental_trade_c_abi(object actor, object tick, TradeSlotCallback callback,' in patch
    assert '+cpdef ' not in patch and '\n+def ' not in patch


def test_typed_trade_access_and_single_callback_in_source():
    patch = PATCH.read_text(encoding='utf-8')
    method = patch.split('+cdef api int experimental_trade_c_abi(', 1)[1]
    body = method.split('+    cdef Actor recipient\n', 1)[1]
    assert body == (
        '+    cdef TradeTick trade\n'
        '+    cdef list indicators\n'
        '+    if not isinstance(actor, Actor):\n'
        '+        raise TypeError("actor must be an Actor")\n'
        '+    if not isinstance(tick, TradeTick):\n'
        '+        raise TypeError("tick must be a TradeTick")\n'
        '+    if callback == NULL or ctx == NULL or not live_capability:\n'
        '+        raise ValueError("unavailable live trade capability")\n'
        '+    recipient = actor\n'
        '+    trade = tick\n'
        '+    indicators = recipient._indicators_for_trades.get(trade.instrument_id)\n'
        '+    if indicators:\n'
        '+        recipient._handle_indicators_for_trade(indicators, tick)\n'
        '+    if recipient._fsm.state == ComponentState.RUNNING:\n'
        '+        try:\n'
        '+            if callback(ctx, tick) != 0:\n'
        '+                raise RuntimeError("trade callback returned invalid ABI status")\n'
        '+        except Exception as e:\n'
        '+            recipient.log.exception(f"Error on handling {repr(tick)}", e)\n'
        '+            raise\n'
        '+    return 0\n'
    )


def test_typed_callback_rejects_nonzero_status_in_source():
    patch = PATCH.read_text(encoding='utf-8')
    method = patch.split('+cdef api int experimental_trade_c_abi(', 1)[1]
    callback_block = method.split('+        try:\n', 1)[1].split('+        except Exception as e:\n', 1)[0]
    assert callback_block == (
        '+            if callback(ctx, tick) != 0:\n'
        '+                raise RuntimeError("trade callback returned invalid ABI status")\n'
    )
    assert '+            raise\n+    return 0\n' in method


def test_patch_contract_and_preserved_handler(tree):
    common = tree / 'nautilus_trader/common'
    original = (common / 'actor.pyx').read_bytes()
    check = apply(tree, '--check')
    assert check.returncode == 0, check.stderr
    result = apply(tree)
    assert result.returncode == 0, result.stderr
    patched = (common / 'actor.pyx').read_bytes()
    assert patched.startswith(original)
    text = patched.decode()
    old = original.decode()
    start = '    cpdef void handle_trade_tick('
    end = '    cpdef void _handle_indicators_for_trade('
    assert text.split(start, 1)[1].split(end, 1)[0] == old.split(start, 1)[1].split(end, 1)[0]
    method = text.split('cdef api int experimental_trade_c_abi(', 1)[1]
    pxd = (common / 'actor.pxd').read_text(encoding='utf-8')
    assert 'ctypedef public int (*TradeSlotCallback)(void *ctx, object tick) except -1' in pxd
    assert 'cdef api int experimental_trade_c_abi(' in pxd
    assert 'cpdef ' not in method and '\n    def ' not in method
    checks = ['isinstance(actor, Actor)', 'isinstance(tick, TradeTick)', 'callback == NULL', 'ctx == NULL', 'not live_capability', '_indicators_for_trades.get(trade.instrument_id)', '_handle_indicators_for_trade(indicators, tick)', '_fsm.state == ComponentState.RUNNING', 'try:', 'callback(ctx, tick)', 'except Exception as e:', 'log.exception(f"Error on handling {repr(tick)}", e)', '\n            raise']
    positions = [method.index(item) for item in checks]
    assert positions == sorted(positions)
    assert 'handle_historical_data' not in method
    assert 'return 0' in method
    for invariant in ('hold the GIL', 'owning thread', 'never stored', 'historical or unproven', 'No mutable engine borrow', 'Nested dispatch', 'original Python exception', 'no unwind crosses the ABI', 'pointer deserialization'):
        assert invariant in method


def test_patch_rejects_context_drift(tree):
    path = tree / 'nautilus_trader/common/actor.pyx'
    data = path.read_bytes()
    needle = b'        self._msgbus.request(endpoint="DataEngine.request", request=request)'
    assert needle in data
    pos = data.rfind(needle)
    path.write_bytes(data[:pos] + data[pos:].replace(needle, needle.replace(b'DataEngine.request', b'DataEngine.changed'), 1))
    result = apply(tree, '--check')
    assert result.returncode != 0, result.stdout
