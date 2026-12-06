import struct

import pytest

from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder


def _float(bits):
    return struct.unpack('>d', bytes.fromhex(bits))[0]


def _digest(value):
    recorder = Recorder(joint=True)
    with recorder.callback('actor', 'on_trade', 1):
        recorder.write('registry', 'value', value)
    return (recorder.results(['actor'])['actor']['sha256'],
            recorder.global_results()['sha256'], recorder.joint_results()['sha256'])


@pytest.mark.parametrize('left,right', [
    ('7ff8000000000001', '7ff8000000000002'),
    ('7ff8000000000001', 'fff8000000000001'),
    ('8000000000000000', '0000000000000000'),
])
def test_float_bits_are_distinct(left, right):
    a, b = _float(left), _float(right)
    assert all(x != y for x, y in zip(_digest(a), _digest(b)))
    with pytest.raises(AssertionError):
        assert_writes_equal([('value', a)], [('value', b)])
    assert_writes_equal([('value', a)], [('value', _float(left))])
