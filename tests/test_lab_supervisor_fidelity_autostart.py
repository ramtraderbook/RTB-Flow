"""Lab startup requests fidelity asynchronously and never runs the suite in tests."""
from unittest.mock import patch

from scripts import lab_supervisor as supervisor


import pytest


@pytest.fixture(autouse=True)
def configured_interpreter(monkeypatch):
    monkeypatch.setattr('backend_nautilus.api.backtest_routes._resolve_nautilus_python', lambda: 'replay-python')


def test_autostart_requests_shared_refresh_off_thread(monkeypatch):
    monkeypatch.delenv('RTB_LAB_FIDELITY_AUTO_REFRESH', raising=False)
    with patch.object(supervisor.threading, 'Thread') as thread:
        supervisor.start_fidelity_refresh()
        thread.assert_called_once()
        assert thread.call_args.kwargs['daemon'] is True
        thread.return_value.start.assert_called_once()
        with patch('backend.generator.fidelity_refresh.request_status', side_effect=[{'status': 'needed'}, {'status': 'running'}]) as request:
            thread.call_args.kwargs['target']()
        assert request.call_count == 2
        request.assert_called_with('replay-python', start=True)


def test_autostart_does_not_retry_ready_or_failed(monkeypatch):
    monkeypatch.delenv('RTB_LAB_FIDELITY_AUTO_REFRESH', raising=False)
    for status in ('ready', 'running', 'failed', 'interrupted'):
        with patch.object(supervisor.threading, 'Thread') as thread:
            supervisor.start_fidelity_refresh()
            with patch('backend.generator.fidelity_refresh.request_status', return_value={'status': status}) as request:
                thread.call_args.kwargs['target']()
            request.assert_called_once_with('replay-python')


def test_autostart_opt_out(monkeypatch):
    monkeypatch.setenv('RTB_LAB_FIDELITY_AUTO_REFRESH', '0')
    with patch.object(supervisor.threading, 'Thread') as thread:
        supervisor.start_fidelity_refresh()
        thread.assert_not_called()


def test_autostart_errors_are_logged_not_raised(monkeypatch, caplog):
    monkeypatch.delenv('RTB_LAB_FIDELITY_AUTO_REFRESH', raising=False)
    with patch.object(supervisor.threading, 'Thread') as thread:
        supervisor.start_fidelity_refresh()
        with patch('backend.generator.fidelity_refresh.request_status', side_effect=RuntimeError('checker unavailable')):
            thread.call_args.kwargs['target']()
    assert 'fidelity' in caplog.text.lower()
