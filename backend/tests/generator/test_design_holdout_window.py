from datetime import date

import pytest

from backend.generator.fresh_window import (
    split_design_holdout_window, select_fixed_holdout_window, verify_fixed_holdout_window,
)


def test_split_keeps_seven_final_days_out_of_design():
    design, holdout = split_design_holdout_window(date(2026, 9, 2), date(2026, 10, 12))
    assert design == (date(2026, 9, 2), date(2026, 10, 5))
    assert holdout == (date(2026, 10, 6), date(2026, 10, 12))


def test_minimum_design_window_is_fourteen_days():
    assert split_design_holdout_window(date(2026, 1, 1), date(2026, 1, 21))[0] == (
        date(2026, 1, 1), date(2026, 1, 14)
    )
    with pytest.raises(ValueError, match="14"):
        split_design_holdout_window(date(2026, 1, 1), date(2026, 1, 20))


def test_short_milestone_is_rejected_at_admission(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import AsyncMock, MagicMock
    from backend.api import generator_routes as routes

    app = FastAPI()
    app.include_router(routes.router)
    storage = MagicMock()
    storage.find_unresolved_classic_run = AsyncMock(return_value=None)
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock())
    monkeypatch.setattr(routes, '_milestone_coordinator', object())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_guard_unresolved_classic', AsyncMock())
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_populate_runtime_catalog', lambda *a, **k: {})
    with TestClient(app) as client:
        response = client.post('/api/generator/llm/milestones', json={
            'strategy_brief': 'scalp', 'run_config': {
                'date_from': '2026-01-01', 'date_to': '2026-01-20'}})
    assert response.status_code == 400
    assert '14' in str(response.json()['detail'])
    storage.admit_screening_milestone.assert_not_called()


def test_fixed_holdout_is_sealed_and_bound_to_admission():
    ledger = {"observations": [{"timestamp_ms": 1791158400000}]}
    holdout = {"date_from": "2026-10-06", "date_to": "2026-10-12"}
    window = select_fixed_holdout_window(ledger=ledger, holdout=holdout,
        coverage_start=date(2026, 10, 6), coverage_exclusive_end=date(2026, 10, 13))
    assert (window['date_from'], window['date_to']) == ('2026-10-06', '2026-10-13')
    assert verify_fixed_holdout_window(window, ledger, holdout=holdout,
        coverage_start=date(2026, 10, 6), coverage_exclusive_end=date(2026, 10, 13))
    with pytest.raises(ValueError):
        verify_fixed_holdout_window(window, ledger, holdout={**holdout, 'date_from': '2026-10-05'},
            coverage_start=date(2026, 10, 6), coverage_exclusive_end=date(2026, 10, 13))
