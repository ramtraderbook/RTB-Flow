"""Test de validación del refactor simulator.py + replay.py

Ejecutar desde la raíz del proyecto:
    python -m pytest scripts/test_simulator_refactor.py -v

O directamente:
    python scripts/test_simulator_refactor.py

Verifica:
  1. Cierre total funciona (SL hit via ExitManager)
  2. Cierre parcial funciona (TP1 50%)
  3. on_price_update ya no cierra posiciones
  4. Secuencia TP1 parcial → TP2 total
  5. Estado correcto post-cierre (capital, equity, remanente)
"""
from __future__ import annotations

import sys
import os

# ── Minimal stubs para no importar todo el proyecto ──────────────────────

class _StubConfig:
    """Stub mínimo de BacktestConfig."""
    initial_capital: float = 10_000.0
    slippage_pct: float = 0.01
    leverage: int = 1
    max_position_size_pct: float = 100.0
    taker_fee: float = 0.0004
    maker_fee: float = 0.0002
    entry_fee_type: str = "taker"
    exit_fee_type: str = "taker"
    verbose: bool = False


class _StubSignal:
    """Stub mínimo de Signal para apertura."""
    class _Type:
        def __init__(self, v):
            self.value = v
    def __init__(self, direction, price, sl=None, tp=None, size_pct=100.0):
        self.type = self._Type(direction)
        self.strategy_name = "test_strategy"
        self.price = price
        self.entry_price = price
        self.stop_loss = sl
        self.take_profit = tp
        self.take_profit_2 = None
        self.position_size_pct = size_pct
        self.conviction_score = 3
        self.market_mode = "RANGE"
        self.timestamp = 1000000.0


class _StubExitSignal:
    """Stub mínimo de ExitSignal."""
    def __init__(self, reason, exit_price, close_pct=100.0):
        self.reason = reason
        self.exit_price = exit_price
        self.close_pct = close_pct
        self.details = f"{reason} at {exit_price}"
        self.pnl_pct = 0.0


# ── Importar simulator refactorizado ─────────────────────────────────────

# Agregar backend/ al path si estamos corriendo desde scripts/
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from backend.backtest.simulator import TradeSimulator, SimulatedTrade


# ── Tests ────────────────────────────────────────────────────────────────

def test_open_position():
    """Abrir posición y verificar estado."""
    sim = TradeSimulator(_StubConfig())
    signal = _StubSignal("LONG", 50000.0, sl=49750.0, tp=50500.0, size_pct=1.0)
    trade = sim.on_signal(signal, 50000.0, 1000000.0)

    assert trade is not None, "Debería retornar el trade abierto"
    assert sim.position_open, "Posición debería estar abierta"
    assert sim._remaining_notional > 0, "Notional remanente debería ser > 0"
    print("  ✓ test_open_position OK")
    return sim


def test_on_price_update_no_close():
    """on_price_update NO debe cerrar posiciones (delegado a ExitManager)."""
    sim = test_open_position()
    initial_trades = len(sim.trade_history)

    # Precio toca el SL "viejo" — el simulator NO debe cerrar
    result = sim.on_price_update(49700.0, 1001000.0)  # debajo del SL
    assert result is None, "on_price_update no debe retornar nada"
    assert sim.position_open, "Posición debe seguir abierta (SL no es chequeado)"
    assert len(sim.trade_history) == initial_trades, "No debe haber trades nuevos"

    # Precio toca el TP "viejo" — tampoco debe cerrar
    result = sim.on_price_update(50600.0, 1002000.0)  # encima del TP
    assert result is None, "on_price_update no debe retornar nada"
    assert sim.position_open, "Posición debe seguir abierta (TP no es chequeado)"
    assert len(sim.trade_history) == initial_trades, "No debe haber trades nuevos"

    # Verificar MAE/MFE se actualizaron
    trade = sim.current_trade
    assert trade.max_adverse is not None, "MAE debería estar seteado"
    assert trade.max_favorable is not None, "MFE debería estar seteado"
    assert trade.max_adverse < 0, "MAE debería ser negativo (precio bajó a 49700)"
    assert trade.max_favorable > 0, "MFE debería ser positivo (precio subió a 50600)"
    print("  ✓ test_on_price_update_no_close OK")


def test_full_close_via_exit_signal():
    """Cierre total via on_exit_signal (simula ExitManager SL hit)."""
    sim = TradeSimulator(_StubConfig())
    signal = _StubSignal("LONG", 50000.0, size_pct=2.0)  # 2% del capital
    sim.on_signal(signal, 50000.0, 1000000.0)

    initial_capital = sim.capital
    exit_sig = _StubExitSignal("stop_loss", 49750.0, close_pct=100.0)
    trade = sim.on_exit_signal(exit_sig, 49750.0, 1005000.0)

    assert trade is not None, "Debería retornar el trade cerrado"
    assert not sim.position_open, "Posición debe estar cerrada"
    assert sim.current_trade is None, "current_trade debe ser None"
    assert sim._remaining_notional == 0.0, "Notional remanente debe ser 0"
    assert trade.exit_reason == "stop_loss", f"Razón debe ser stop_loss, got {trade.exit_reason}"
    assert trade.pnl_net < 0, "PnL debe ser negativo (SL hit en LONG)"
    assert sim.capital < initial_capital, "Capital debe haber bajado"
    assert len(sim.trade_history) == 1, "Debe haber 1 trade en el historial"
    assert len(sim.equity_curve) == 1, "Debe haber 1 punto en equity curve"
    print("  ✓ test_full_close_via_exit_signal OK")


def test_partial_close_tp1():
    """Cierre parcial de 50% en TP1."""
    sim = TradeSimulator(_StubConfig())
    signal = _StubSignal("LONG", 50000.0, size_pct=2.0)
    sim.on_signal(signal, 50000.0, 1000000.0)

    notional_original = sim._remaining_notional
    capital_before_tp1 = sim.capital

    # TP1 parcial: cerrar 50% en $50500
    exit_sig = _StubExitSignal("take_profit_1", 50500.0, close_pct=50.0)
    partial_trade = sim.on_exit_signal(exit_sig, 50500.0, 1003000.0)

    assert partial_trade is not None, "Debería retornar el trade parcial"
    assert partial_trade.is_partial, "Trade debe estar marcado como parcial"
    assert partial_trade.exit_reason == "take_profit_1"
    assert partial_trade.pnl_net > 0, "PnL parcial debe ser positivo (TP1 en profit)"
    assert sim.position_open, "Posición debe SEGUIR abierta (cierre parcial)"
    assert sim.current_trade is not None, "current_trade debe existir"

    # Notional remanente debe ser ~50% del original
    expected_remaining = notional_original * 0.5
    tolerance = notional_original * 0.01  # 1% de tolerancia
    assert abs(sim._remaining_notional - expected_remaining) < tolerance, (
        f"Remanente {sim._remaining_notional:.2f} debería ser ~{expected_remaining:.2f}"
    )

    # Capital debe haber subido (ganancia del parcial)
    assert sim.capital > capital_before_tp1, "Capital debe subir post-TP1"
    print("  ✓ test_partial_close_tp1 OK")
    return sim, notional_original


def test_tp1_then_tp2():
    """Secuencia completa: TP1 parcial (50%) → TP2 total del remanente."""
    sim, notional_original = test_partial_close_tp1()

    capital_before_tp2 = sim.capital

    # TP2 total: cerrar el remanente en $51000
    exit_sig = _StubExitSignal("take_profit_2", 51000.0, close_pct=100.0)
    final_trade = sim.on_exit_signal(exit_sig, 51000.0, 1006000.0)

    assert final_trade is not None, "Debería retornar el trade final"
    assert not final_trade.is_partial, "Trade final NO es parcial"
    assert final_trade.exit_reason == "take_profit_2"
    assert final_trade.pnl_net > 0, "PnL final debe ser positivo"
    assert not sim.position_open, "Posición debe estar cerrada"
    assert sim.current_trade is None, "current_trade debe ser None"
    assert sim._remaining_notional == 0.0, "Notional remanente debe ser 0"

    # Debe haber 2 trades en historial (parcial + final)
    assert len(sim.trade_history) == 2, f"Historial debe tener 2 trades, got {len(sim.trade_history)}"
    assert sim.trade_history[0].is_partial, "Primer trade debe ser parcial"
    assert not sim.trade_history[1].is_partial, "Segundo trade NO debe ser parcial"

    # Capital debe haber subido de nuevo
    assert sim.capital > capital_before_tp2, "Capital debe subir post-TP2"

    # PnL total del parcial + final
    total_pnl = sum(t.pnl_net for t in sim.trade_history)
    assert total_pnl > 0, f"PnL total debe ser positivo, got {total_pnl:.2f}"
    print("  ✓ test_tp1_then_tp2 OK")


def test_force_close_after_partial():
    """force_close_all después de un cierre parcial."""
    sim, _ = test_partial_close_tp1()

    # Force close el remanente (fin de backtest)
    trade = sim.force_close_all(50200.0, 1010000.0)

    assert trade is not None, "Debería retornar el trade de cierre"
    assert not sim.position_open, "Posición debe estar cerrada"
    assert len(sim.trade_history) == 2, "Historial debe tener 2 trades (parcial + force close)"
    print("  ✓ test_force_close_after_partial OK")


def test_context_invalidation_close():
    """Cierre por context invalidation (razón del ExitManager)."""
    sim = TradeSimulator(_StubConfig())
    signal = _StubSignal("SHORT", 50000.0, size_pct=1.0)
    sim.on_signal(signal, 50000.0, 1000000.0)

    exit_sig = _StubExitSignal("context_invalidation", 50100.0, close_pct=100.0)
    trade = sim.on_exit_signal(exit_sig, 50100.0, 1005000.0)

    assert trade is not None
    assert not sim.position_open
    assert trade.exit_reason == "context_invalidation"
    assert trade.pnl_net < 0, "Short cerrado arriba del entry = pérdida"
    print("  ✓ test_context_invalidation_close OK")


def test_no_position_exit_signal():
    """on_exit_signal sin posición abierta debe retornar None."""
    sim = TradeSimulator(_StubConfig())
    exit_sig = _StubExitSignal("stop_loss", 49000.0, close_pct=100.0)
    result = sim.on_exit_signal(exit_sig, 49000.0, 1000000.0)
    assert result is None, "Sin posición, on_exit_signal debe retornar None"
    print("  ✓ test_no_position_exit_signal OK")


# ── Main ─────────────────────────────────────────────────────────────────

def run_all():
    print("\n=== Test de validación: simulator.py refactorizado ===\n")
    tests = [
        test_open_position,
        test_on_price_update_no_close,
        test_full_close_via_exit_signal,
        test_partial_close_tp1,
        test_tp1_then_tp2,
        test_force_close_after_partial,
        test_context_invalidation_close,
        test_no_position_exit_signal,
    ]
    passed = 0
    failed = 0
    for test in tests:
        try:
            test()
            passed += 1
        except AssertionError as exc:
            print(f"  ✗ {test.__name__} FAILED: {exc}")
            failed += 1
        except Exception as exc:
            print(f"  ✗ {test.__name__} ERROR: {exc}")
            failed += 1

    print(f"\n{'='*50}")
    print(f"Resultados: {passed} passed, {failed} failed de {len(tests)} tests")
    if failed == 0:
        print("✅ Todos los tests pasaron — simulator.py listo")
    else:
        print("❌ Hay tests fallidos — revisar antes de continuar")
    print()
    return failed == 0


if __name__ == "__main__":
    success = run_all()
    sys.exit(0 if success else 1)
