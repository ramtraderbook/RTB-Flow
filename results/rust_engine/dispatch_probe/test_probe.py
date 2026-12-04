import importlib.util
from importlib.machinery import ExtensionFileLoader
import pathlib
import unittest

DLL = pathlib.Path(__file__).parent / 'target' / 'debug' / 'dispatch_probe.dll'
spec = importlib.util.spec_from_file_location('dispatch_probe', DLL, loader=ExtensionFileLoader('dispatch_probe', str(DLL)))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class DispatchTests(unittest.TestCase):
    def test_order_mixed_and_nested_crossings(self):
        events = []
        counts = {'host': 0, 'inner': 0}
        def native_host(tick):
            counts['host'] += 1
            events.append(('host', tick))
            counts['inner'] += 1
            events.append(('inner', probe.primitive(tick)))
        def fallback(tick):
            counts['host'] += 1
            events.append(('fallback', tick))
        callbacks = (native_host, fallback, native_host)
        probe.dispatch(callbacks, 7)
        self.assertEqual(events, [('host', 7), ('inner', 8), ('fallback', 7), ('host', 7), ('inner', 8)])
        self.assertEqual(counts, {'host': 3, 'inner': 2})

    def test_reentry(self):
        events = []
        def nested(tick):
            events.append(tick)
            if tick == 1:
                probe.dispatch((nested,), 2)
        probe.dispatch((nested,), 1)
        self.assertEqual(events, [1, 2])

    def test_exception_prefix_and_identity(self):
        events = []
        error = ValueError('stop')
        def first(tick): events.append(('first', tick))
        def fail(tick):
            events.append(('fail', tick))
            raise error
        def last(tick): events.append(('last', tick))
        with self.assertRaises(ValueError) as raised:
            probe.dispatch((first, fail, last), 9)
        self.assertIs(raised.exception, error)
        self.assertEqual(events, [('first', 9), ('fail', 9)])

    def test_tuple_required_and_empty(self):
        self.assertIsNone(probe.dispatch((), 1))
        with self.assertRaises(TypeError): probe.dispatch([], 1)

if __name__ == '__main__':
    unittest.main()
