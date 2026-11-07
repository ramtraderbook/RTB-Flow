"""The daily refresh must not select the new study unless explicitly named."""
import json

import pytest

from backend.probability.studies import registry
from scripts import refresh_probability_books as refresh


@pytest.mark.parametrize(('selection', 'expected'), [
    ([], ['A', 'B', 'C', 'D', 'E', 'F']),
    (['--studies', 'all'], ['A', 'B', 'C', 'D', 'E', 'F']),
    (['--studies', 'G'], ['G']),
    (['--studies', 'B,G'], ['B', 'G']),
    (['--studies', 'B'], ['B']),
])
def test_refresh_plan_is_opt_in(selection, expected, monkeypatch, capsys):
    assert registry.get_study('G') is not None
    monkeypatch.setattr(refresh, '_configure_logging', lambda verbose: None)
    monkeypatch.setattr(refresh, 'refresh_study', lambda *a, **k: pytest.fail('unexpected build'))
    monkeypatch.setattr(refresh.subprocess, 'run', lambda *a, **k: pytest.fail('unexpected subprocess'))
    assert refresh.main(['--dry-run', *selection]) == 0
    captured = capsys.readouterr()
    assert captured.err == ''
    assert json.loads(captured.out)['studies'] == expected
