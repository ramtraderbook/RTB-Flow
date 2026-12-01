import io

from backend_nautilus.backtest import state_checkpoint as ckpt

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator


def test_profile_and_checkpoint_parity():
    from footprint_probe_native import NativeFootprintCalculator

    reference, native = FootprintCalculator(), NativeFootprintCalculator()
    start = 1767311100000
    for calc in (reference, native):
        calc.open_period('5m', start)
        calc.seed_live_bar_from_klines('5m', [
            {'low': 9990.0, 'high': 10050.0, 'volume': 0.3, 'taker_buy_base_vol': 0.1},
        ])
    for i in range(20):
        trade = {'timestamp': start + i * 1000, 'price': 9990.0 + (i % 7) * 10,
                 'quantity': (i + 1) / 37, 'is_buyer_maker': bool(i % 2)}
        reference.add_trade(trade)
        native.add_trade(trade)
        assert native.get_live_scalars('5m') == reference.get_live_scalars('5m')
        assert native.get_live_indicators('5m') == reference.get_live_indicators('5m')
        if i == 9:
            # Production checkpoints use state_checkpoint's pickler (lambda defaultdicts).
            buf = io.BytesIO()
            ckpt._Pickler(buf, registry=None, actors=[], snapper=None).dump(native)
            buf.seek(0)
            native = ckpt._Unpickler(buf, registry=None, actors=[], snapper=None).load()
    assert native.close_period('5m', start) == reference.close_period('5m', start)
