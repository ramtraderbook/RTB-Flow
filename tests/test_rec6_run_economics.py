"""Public association gate rejects economics that differ from its owning run."""
import asyncio

import pytest
from fastapi import HTTPException, Response

from backend_nautilus.api import backtest_routes as routes


def test_association_rejects_wrong_maker_fee(monkeypatch):
    class Storage:
        async def get_strategy_by_id(self, _):
            return {'run_id': 'gen-1', 'yaml_content': 'name: example\n'}

        async def get_run_config_dict(self, _):
            return {'date_from': '2026-01-01', 'date_to': '2026-01-02', 'maker_fee': 0.0004}

    monkeypatch.setattr(routes, '_get_generator_storage', lambda: Storage())
    body = routes.RunBody(yaml_content='name: example\n', date_from='2026-01-01', date_to='2026-01-02', maker_fees_pct=0.02, generator_association={'strategy_id': 42, 'generator_run_id': 'gen-1'})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.run_backtest(body, Response()))
    assert exc.value.status_code == 409
    assert 'economics' in str(exc.value.detail)
