"""Legacy warmup must not mix individual executions with aggTrades."""
import asyncio
import os

os.environ.setdefault('BINANCE_API_KEY', 'placeholder')
os.environ.setdefault('BINANCE_API_SECRET', 'placeholder')

from backend.indicators.general.module import GeneralModule


def test_kline_warmup_seeds_volume_but_not_trade_counts():
    class Rest:
        async def get_klines(self, **kwargs):
            return [[0, 1, 1, 1, 1, '5', 0, 0, 100], [1, 1, 1, 1, 1, '9', 0, 0, 200]]

    module = GeneralModule(Rest())
    asyncio.run(module._seed_volume_trade_analyzers())
    assert module.volume_analyzer._history['1D'][-1] == 5.0
    assert module.trade_activity.get_history('1D') == []
