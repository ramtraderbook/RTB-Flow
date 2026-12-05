"""Research-only source checks; no dependency import, build or runtime proof."""
import hashlib
import subprocess
import tempfile
import textwrap
import urllib.request
from pathlib import Path

import pytest

PATCH = Path(__file__).with_name('nautilus_publisher_boundary.patch')
ROOT = 'https://raw.githubusercontent.com/nautechsystems/nautilus_trader/27a8e54e7ac3c57d6cbf8891f0283dfbaee97317/nautilus_trader/common/'
SOURCES = {
    'component.pyx': (101138, 'e1f8631be5baa1ef0113d5a654c0b41d10b5308b0ec00b136bc676020685a519', '62b2eb69cf22a4c726dcf1df505936add2bcc56c'),
    'component.pxd': (11812, '64f19f03d6d81a6dd68d380ada5e2e3d89d32a1bb2e673a51de514b7a21a2185', '925c896f4a00da6ea1c1f477f464dd2df41bee80'),
}

@pytest.fixture
def upstream():
    with tempfile.TemporaryDirectory(prefix='publisher-patch-test-') as tmp:
        root = Path(tmp) / 'tree'
        common = root / 'nautilus_trader' / 'common'
        common.mkdir(parents=True)
        for name, expected in SOURCES.items():
            with urllib.request.urlopen(ROOT + name, timeout=30) as response:
                data = response.read()
            blob = hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
            assert (len(data), hashlib.sha256(data).hexdigest(), blob) == expected
            (common / name).write_bytes(data)
        yield root


def apply(root, *args):
    return subprocess.run(['git', 'apply', *args, str(PATCH.resolve())], cwd=root, capture_output=True, text=True)


def test_pinned_apply_and_near_match_rejection(upstream):
    assert apply(upstream, '--check').returncode == 0
    path = upstream / 'nautilus_trader/common/component.pyx'
    source = path.read_text(encoding='utf-8')
    needle = '        # Send message to all matched subscribers\n'
    assert source.count(needle) == 1
    path.write_text(source.replace(needle, '        # Changed subscriber dispatch\n'), encoding='utf-8', newline='\n')
    assert apply(upstream, '--check').returncode != 0


def test_patch_preserves_boundary_and_off_loop(upstream):
    path = upstream / 'nautilus_trader/common/component.pyx'
    original = path.read_text(encoding='utf-8')
    assert apply(upstream).returncode == 0
    pyx = path.read_text(encoding='utf-8')
    pxd = (upstream / 'nautilus_trader/common/component.pxd').read_text(encoding='utf-8')
    body = pyx.split('    cdef void publish_c(', 1)[1].split('    cdef Subscription[:] _resolve_subscriptions', 1)[0]
    assert 'experimental_trade_dispatcher = None' in pyx
    assert 'cdef object _experimental_trade_dispatcher' in pxd
    assert body.index('Condition.not_none(msg, "msg")') < body.index('subs = self._resolve_subscriptions(topic)') < body.index('self._experimental_trade_dispatcher(')
    assert 'type(msg) is TradeTick' in body
    assert 'tuple(subs)' in body
    dispatch = body.split('        if self._experimental_trade_dispatcher is not None and type(msg) is TradeTick:', 1)[1].split('        # Publish externally', 1)[0]
    assert '\n        else:\n            for i in range(len(subs)):\n                sub = subs[i]\n                sub.handler(msg)' in dispatch
    assert 'dispatch_result is False' not in dispatch
    assert body.index('sub.handler(msg)') < body.index('# Publish externally') < body.index('self.pub_count += 1')
    original_body = original.split('    cdef void publish_c(', 1)[1].split('    cdef Subscription[:] _resolve_subscriptions', 1)[0]
    assert body.split('        # Send message to all matched subscribers', 1)[0] == original_body.split('        # Send message to all matched subscribers', 1)[0]
    assert body.split('        # Publish externally', 1)[1] == original_body.split('        # Publish externally', 1)[1]
    assert 'except' not in body


def test_applied_branch_rejects_false_without_replaying(upstream):
    path = upstream / 'nautilus_trader/common/component.pyx'
    assert apply(upstream).returncode == 0
    source = path.read_text(encoding='utf-8')
    branch = source.split('        if self._experimental_trade_dispatcher is not None and type(msg) is TradeTick:', 1)[1].split('        # Publish externally', 1)[0]
    branch = '        if self._experimental_trade_dispatcher is not None and type(msg) is TradeTick:' + branch
    namespace = {}
    exec('def walk(self, subs, msg, TradeTick):\n    dispatch_result = False\n' + textwrap.indent(textwrap.dedent(branch), '    '), namespace)
    class TradeTick:
        pass
    seen = []
    class Subscription:
        def handler(self, msg):
            seen.append(msg)
    class Bus:
        def _experimental_trade_dispatcher(self, subs, msg):
            subs[0].handler(msg)
            return False
    msg = TradeTick()
    with pytest.raises(TypeError, match='experimental dispatcher must return None'):
        namespace['walk'](Bus(), [Subscription()], msg, TradeTick)
    assert seen == [msg]


def test_bridge_contract_model():
    # Model only: the dispatcher owns the full walk; exceptions propagate.
    a, b, message = object(), object(), object()
    captured = [a, b]
    seen = []
    def walk(dispatcher):
        result = dispatcher(tuple(captured), message)
        if result is not None:
            raise TypeError('experimental dispatcher must return None')
    with pytest.raises(TypeError, match='experimental dispatcher must return None'):
        walk(lambda subs, msg: False)
    assert seen == []
    def complete(subs, msg):
        assert subs == (a, b) and msg is message
        seen.extend((sub, msg) for sub in subs)
        return None
    walk(complete)
    assert seen == [(a, message), (b, message)]
    seen.clear()
    def raises(subs, msg):
        seen.append((subs[0], msg))
        raise ValueError('failure')
    with pytest.raises(ValueError, match='failure'):
        walk(raises)
    assert seen == [(a, message)]
