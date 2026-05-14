"""Tests de indicadores del GeneralModule expuestos en replay vectorizado.

El backtester vectorizado no llama process_trade(): publica indicadores
manualmente desde on_period_close_sync. Estos tests verifican que la
exposición sea consistente con el catálogo (lo que el catálogo permite,
el backtest lo tiene que publicar)."""

from unittest.mock import MagicMock

from backend.indicators.general.module import GeneralModule


def _build_module() -> GeneralModule:
    module = GeneralModule(MagicMock())
    module._backtest_mode = True
    module._fast_required_indicators = None  # sin fast-path selectivo: todo activo
    return module


def _period_data(close: float, vwap: float) -> dict:
    return {
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 100.0,
        "buy_volume": 60.0,
        "sell_volume": 40.0,
        "vwap": vwap,
        "timestamp": 1_700_000_000_000,
    }


def test_vwap_session_position_publicado_above() -> None:
    module = _build_module()
    module.on_period_close_sync("5m", _period_data(close=100.0, vwap=95.0), 1_700_000_000.0)

    assert module.get_value("vwap_session_position") == "ABOVE"
    assert module.get_value("price_above_vwap_session") is True


def test_vwap_session_position_publicado_below() -> None:
    module = _build_module()
    module.on_period_close_sync("5m", _period_data(close=90.0, vwap=95.0), 1_700_000_000.0)

    assert module.get_value("vwap_session_position") == "BELOW"
    assert module.get_value("price_above_vwap_session") is False


def test_vwap_session_position_consistente_con_booleano() -> None:
    """El string y el booleano salen del mismo close>vwap — no deben divergir."""
    for close, vwap in [(100.0, 95.0), (90.0, 95.0), (95.0, 95.0)]:
        module = _build_module()
        module.on_period_close_sync("5m", _period_data(close, vwap), 1_700_000_000.0)
        pos = module.get_value("vwap_session_position")
        above = module.get_value("price_above_vwap_session")
        assert (pos == "ABOVE") == bool(above)
