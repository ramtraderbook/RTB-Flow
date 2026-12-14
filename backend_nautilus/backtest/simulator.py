"""TradeSimulator — Simulador de ejecución para backtesting RTB-Flow v1.0.

REFACTORED (2026-03-21): El simulador es ahora un tracker puro de ejecución.
NO chequea SL/TP — esa responsabilidad es del ExitManager.

Responsabilidades del simulador:
  - Abrir posiciones con slippage y fee de entrada
  - Cerrar posiciones (total o parcial) con slippage y fee de salida
  - Trackear MAE/MFE en cada tick de precio
  - Mantener equity curve, drawdown, historial de trades

Responsabilidades delegadas al ExitManager:
  - Chequeo de SL (fijo y trailing)
  - Chequeo de TP1 (parcial) y TP2 (total)
  - Context invalidation, max hold time, tape exhaustion, contrary STRONG

Flujo en backtest:
  1. replay.py llama sim.on_price_update() → actualiza MAE/MFE (sin cerrar)
  2. replay.py llama ExitManager.check_exit() → retorna ExitSignal o None
  3. Si hay ExitSignal → replay.py llama sim.on_exit_signal() → cierra total o parcial
  4. replay.py llama engine._process_exit() → limpia estado del engine

Flujo en live:
  1. engine.evaluate() llama ExitManager.check_exit() cada 5s
  2. Si hay ExitSignal → engine._process_exit() emite Signal CLOSE_*
  3. El executor (Paso 8) traduce CLOSE_* a orden de mercado
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional, List, TYPE_CHECKING

from backend_nautilus.signals.models import (
    MACRO_ENTRY_DECISION_ABSENT,
    MacroEntryDecision,
    macro_entry_decision_allows_entry,
    macro_entry_decision_from_carrier,
)

if TYPE_CHECKING:
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.exit_manager import ExitSignal


@dataclass
class SimulatedTrade:
    """Una operación simulada completa (o parcial).

    Para cierres parciales (TP1), se genera un SimulatedTrade con el notional
    de la porción cerrada. La posición sigue abierta con el remanente.
    """

    id: int
    strategy_name: str
    direction: str             # "LONG" o "SHORT"
    entry_time: float          # timestamp ms
    entry_price: float         # con slippage
    entry_price_raw: float     # sin slippage
    entry_fee: float           # en USDT (proporcional si es cierre parcial)
    exit_time: Optional[float] = None
    exit_price: Optional[float] = None
    exit_price_raw: Optional[float] = None
    exit_fee: Optional[float] = None
    exit_reason: Optional[str] = None
    # Razones posibles:
    #   "stop_loss"            — SL fijo o trailing (ExitManager)
    #   "trailing_stop"        — trailing SL activado (ExitManager)
    #   "take_profit_1"        — TP1 parcial (ExitManager)
    #   "take_profit_2"        — TP2 cierre total del remanente (ExitManager)
    #   "context_invalidation" — contexto 4H invalidado (ExitManager)
    #   "max_hold_time"        — se superó max_hold_seconds (ExitManager)
    #   "tape_exhaustion"      — agotamiento detectado (ExitManager)
    #   "exit_condition"       — condición del YAML (engine)
    #   "END_OF_DATA"          — fin del backtest (force_close_all)
    pnl_gross: Optional[float] = None  # sin fees
    pnl_net: Optional[float] = None    # con fees
    pnl_pct: Optional[float] = None    # % del capital en ese momento
    # D2 (fidelity note — READ before consuming this field for ROE): pnl_pct is
    # ``pnl_net / capital_at_entry * 100`` where ``capital_at_entry`` is the ORIGINAL
    # position capital, NOT the capital allocated to THIS leg. On a PARTIAL close
    # (TP1) and its remainder, each leg divides its own dollar pnl_net by the same
    # original capital, so a partial's pnl_pct reads LOW and the remainder's reads
    # HIGH — it is NOT the per-leg ROE. This is intentional: the two legs' pnl_pct
    # then SUM to the correct blended trade return (dollar pnl_net, fees, and equity
    # are all exact per leg). Do NOT read a single partial leg's pnl_pct as its ROE.
    #
    # For a true per-leg ROE, read ``pnl_pct_per_leg`` (below): it divides pnl_net
    # by the capital ATTRIBUTABLE to that leg (capital_at_entry scaled by the leg's
    # notional fraction), so a partial reads the leg's actual return, higher in
    # magnitude than pnl_pct. It is DISPLAY-ONLY (exactly like pnl_pct) and is NEVER
    # fed into equity/sizing/metrics — those stay on the dollar pnl_net.
    duration_seconds: Optional[float] = None
    max_favorable: Optional[float] = None   # MFE en USDT
    max_adverse: Optional[float] = None     # MAE en USDT (negativo)
    convergence_score: int = 0
    market_mode: str = ""
    macro_entry_decision: object = MACRO_ENTRY_DECISION_ABSENT
    position_size_usdt: float = 0.0   # notional de ESTA porción
    leverage: int = 1
    capital_at_entry: float = 0.0     # capital cuando se abrió la posición original
    is_partial: bool = False          # True si es un cierre parcial (TP1)
    # C (D2 follow-up): per-leg ROE = pnl_net / leg_capital * 100 (display-only,
    # additive). See the pnl_pct docstring above. Default 0.0 keeps every existing
    # constructor / snapshot / test unchanged.
    pnl_pct_per_leg: float = 0.0

    @property
    def is_winner(self) -> bool:
        return self.pnl_net is not None and self.pnl_net > 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "strategy_name": self.strategy_name,
            "direction": self.direction,
            "entry_time": self.entry_time,
            "entry_price": self.entry_price,
            "exit_time": self.exit_time,
            "exit_price": self.exit_price,
            "exit_reason": self.exit_reason,
            "pnl_gross": self.pnl_gross,
            "pnl_net": self.pnl_net,
            "pnl_pct": self.pnl_pct,
            "pnl_pct_per_leg": self.pnl_pct_per_leg,  # C: additive per-leg ROE (display-only)
            "duration_seconds": self.duration_seconds,
            "max_favorable": self.max_favorable,
            "max_adverse": self.max_adverse,
            "convergence_score": self.convergence_score,
            "market_mode": self.market_mode,
            "macro_entry_decision": (
                self.macro_entry_decision.value
                if isinstance(self.macro_entry_decision, MacroEntryDecision)
                else None
            ),
            "position_size_usdt": self.position_size_usdt,
            "leverage": self.leverage,
            "entry_fee": self.entry_fee,
            "exit_fee": self.exit_fee,
            "is_partial": self.is_partial,
            "capital_at_entry": self.capital_at_entry,  # follow-up #2: per-trade base
        }


class TradeSimulator:
    """Simula ejecución de trades: apertura, cierre, slippage, fees, equity.

    NO chequea SL/TP. Esa responsabilidad es del ExitManager (llamado desde
    replay.py en backtest, o desde engine.evaluate() en live).
    """

    def __init__(self, config: "BacktestConfig"):
        self.config = config
        self.capital = config.initial_capital
        self.initial_capital = config.initial_capital
        self.current_trade: Optional[SimulatedTrade] = None
        self.trade_history: List[SimulatedTrade] = []
        self.equity_curve: List[dict] = []
        self.trade_counter = 0
        self.peak_equity = config.initial_capital
        self.current_drawdown_pct = 0.0
        self.position_open = False
        self.current_price: float = 0.0
        from backend_nautilus.data.catalog_helpers import min_notional_usdt
        self.min_notional_rejections = {
            "count": 0,
            "min_notional_usdt": min_notional_usdt(),
            "max_attempted_notional_usdt": None,
        }

        # Notional remanente — se reduce con cierres parciales.
        # Inicializado en _open_position(), reducido en _partial_close().
        self._remaining_notional: float = 0.0
        # Entry fee proporcional restante (se reduce con cierres parciales)
        self._remaining_entry_fee: float = 0.0

        self.logger = logging.getLogger("backtest.simulator")

    # ── Señales de entrada ─────────────────────────────────────────────────

    def on_signal(
        self, signal, current_price: float, timestamp: float
    ) -> Optional[SimulatedTrade]:
        """Procesa una señal de ENTRADA del motor.

        - LONG/SHORT sin posición abierta → abrir
        - CLOSE_LONG/CLOSE_SHORT con posición → cerrar (cierre por signal, no por ExitManager)
        - LONG/SHORT con posición contraria → cerrar primero, luego abrir

        Nota: los cierres normales los maneja on_exit_signal(). Este método
        solo procesa CLOSE_* como fallback para exit_conditions del YAML.

        Retorna el trade abierto (si hubo apertura), o None.
        """
        signal_type = (
            signal.type.value if hasattr(signal.type, "value") else str(signal.type)
        )

        if signal_type in ("LONG", "SHORT"):
            macro_decision = macro_entry_decision_from_carrier(signal)
            if (
                macro_decision is not MACRO_ENTRY_DECISION_ABSENT
                and not macro_entry_decision_allows_entry(macro_decision)
            ):
                self.logger.warning("SKIP entry %s: macro entry decision is not allowed", signal_type)
                return None
            direction = signal_type

            # Si hay posición contraria, cerrarla primero
            if self.position_open and self.current_trade:
                current_dir = self.current_trade.direction
                if current_dir != direction:
                    self._close_position(current_price, timestamp, "exit_condition")

            # Abrir nueva posición si no hay ninguna (o se cerró la anterior)
            if not self.position_open:
                return self._open_position(signal, direction, current_price, timestamp)

        elif signal_type in ("CLOSE_LONG", "CLOSE_SHORT"):
            if self.position_open:
                self._close_position(current_price, timestamp, "exit_condition")

        return None

    # ── Actualización de precio (solo MAE/MFE) ────────────────────────────

    def on_price_update(self, price: float, timestamp: float) -> None:
        """Actualiza precio y MAE/MFE. NO chequea SL/TP.

        El chequeo de SL/TP es responsabilidad del ExitManager, llamado
        desde replay.py después de cada on_price_update().
        """
        self.current_price = price

        if not self.position_open or self.current_trade is None:
            return

        trade = self.current_trade

        # Actualizar MAE/MFE sobre el notional REMANENTE
        if trade.direction == "LONG":
            unrealized = (
                (price - trade.entry_price) / trade.entry_price
                * self._remaining_notional
            )
        else:
            unrealized = (
                (trade.entry_price - price) / trade.entry_price
                * self._remaining_notional
            )

        if trade.max_favorable is None or unrealized > trade.max_favorable:
            trade.max_favorable = unrealized
        if trade.max_adverse is None or unrealized < trade.max_adverse:
            trade.max_adverse = unrealized

    # ── Cierre por ExitManager ─────────────────────────────────────────────

    def on_exit_signal(
        self,
        exit_signal: "ExitSignal",
        current_price: float,
        timestamp: float,
    ) -> Optional[SimulatedTrade]:
        """Procesa una señal de cierre del ExitManager.

        Maneja cierres totales (SL, TP2, context, max_hold, exhaustion)
        y parciales (TP1 con close_pct < 100).

        Args:
            exit_signal: ExitSignal del ExitManager con reason, exit_price, close_pct.
            current_price: Precio actual del mercado (para logging).
            timestamp: Timestamp en ms.

        Returns:
            SimulatedTrade generado (parcial o total), o None si no hay posición.
        """
        if not self.position_open or self.current_trade is None:
            return None

        if exit_signal.close_pct >= 100.0:
            return self._close_position(
                exit_signal.exit_price, timestamp, exit_signal.reason
            )
        else:
            return self._partial_close(
                exit_signal.exit_price,
                timestamp,
                exit_signal.reason,
                exit_signal.close_pct,
            )

    # ── Cierre forzado (fin de backtest) ───────────────────────────────────

    def force_close_all(
        self, price: float, timestamp: float
    ) -> Optional[SimulatedTrade]:
        """Cierra posición abierta al final del backtest."""
        if self.position_open:
            return self._close_position(price, timestamp, "END_OF_DATA")
        return None

    # ── Internals: apertura ────────────────────────────────────────────────

    def _open_position(
        self, signal, direction: str, price: float, timestamp: float
    ) -> Optional[SimulatedTrade]:
        """Abre una posición con slippage y fee.

        Retorna None (sin abrir posición) cuando el capital disponible o el notional
        computado son <= 0 — mismo comportamiento que el carril nativo, que saltea
        la entrada cuando la qty es <= 0 (yaml_signal_strategy._submit_native_entry).
        Abrir con capital 0 produciría un trade fantasma de notional 0 y luego una
        ZeroDivisionError en el cálculo de pnl_pct (capital_at_entry == 0).
        """
        macro_decision = macro_entry_decision_from_carrier(signal)
        # Slippage: comprar más caro, vender más barato
        slippage = self.config.slippage_pct / 100
        if direction == "LONG":
            entry_price = price * (1 + slippage)
        else:
            entry_price = price * (1 - slippage)

        # Position size — soporta modo convergencia (% capital) y fixed_usd (monto fijo)
        # El config puede hacer override del sizing definido en el YAML de la estrategia
        config_override = getattr(self.config, "sizing_mode_override", "strategy")
        if config_override == "fixed_usd":
            # Override desde BacktestConfig (lanzado desde UI)
            fixed_usd = float(getattr(self.config, "fixed_usd_amount_override", 100.0))
            # JD PROMPT B F6: clamp fixed_usd by max_position_size_pct for
            # parity with the native lane (_apply_max_pct_cap_to_fixed_usd).
            # Without this, compat opens a larger notional than native for the
            # same config when max_position_size_pct < 100. No-op at the 100%
            # default (min term == capital).
            capital_used = min(
                fixed_usd,
                self.capital,
                self.capital * (self.config.max_position_size_pct / 100.0),
            )
            notional = capital_used * self.config.leverage
            size_pct = (capital_used / self.capital * 100) if self.capital > 0 else 0.0
        elif config_override == "convergence":
            # Override: forzar modo convergencia aunque el YAML diga fixed_usd
            size_pct = getattr(signal, "position_size_pct", 1.0) or 1.0
            if size_pct < 0:
                size_pct = 1.0
            size_pct = min(size_pct, self.config.max_position_size_pct)
            capital_used = self.capital * (size_pct / 100)
            notional = capital_used * self.config.leverage
        else:
            # "strategy" — usa el modo definido en el YAML/Signal
            sizing_mode = getattr(signal, "sizing_mode", "convergence")
            if sizing_mode == "fixed_usd":
                fixed_usd = getattr(signal, "fixed_usd_amount", None) or 100.0
                # fixed_usd es el capital comprometido; el notional es fixed_usd × leverage
                # JD PROMPT B F6: clamp by max_position_size_pct for native
                # parity (see the config-override branch above). No-op at 100%.
                capital_used = min(
                    float(fixed_usd),
                    self.capital,
                    self.capital * (self.config.max_position_size_pct / 100.0),
                )
                notional = capital_used * self.config.leverage
                # Calculamos el size_pct equivalente solo para registro
                size_pct = (capital_used / self.capital * 100) if self.capital > 0 else 0.0
            else:
                size_pct = getattr(signal, "position_size_pct", 100.0) or 100.0
                # -1.0 es señal especial de fixed_usd que no llegó correctamente → usar 1%
                if size_pct < 0:
                    size_pct = 1.0
                size_pct = min(size_pct, self.config.max_position_size_pct)
                capital_used = self.capital * (size_pct / 100)
                notional = capital_used * self.config.leverage

        # A1: capital agotado (floored a 0 en _update_equity tras una liquidación) o
        # notional/capital_used no positivos → NO abrir. Un trade de notional 0 sería
        # fantasma y su pnl_pct dividiría por capital_at_entry == 0 (ZeroDivisionError).
        # El carril nativo ya saltea la entrada cuando la qty resultante es <= 0.
        if self.capital <= 0 or capital_used <= 0 or notional <= 0:
            # R4-001: log at WARNING with NO verbose gate, matching the native lane
            # (_submit_native_entry logs its non-positive-qty skip unconditionally).
            # A compat run going flat after a capital wipe must be visible by default
            # — a silenced INFO hid the fact that entries had stopped firing.
            self.logger.warning(
                "SKIP entry %s: capital/notional no positivo "
                "(capital=%.2f capital_used=%.2f notional=%.2f)",
                direction, self.capital, capital_used, notional,
            )
            return None

        # B1: min_notional fail-closed (compat lane). Binance testnet/mainnet
        # REJECTS an order whose notional is below the instrument's min_notional
        # (100 USDT for BTCUSDT-PERP, the enforced floor — see
        # CANONICAL_BTCUSDT_MIN_NOTIONAL_USDT in
        # backend_nautilus/data/catalog_helpers.py), but this simulator (like the Sandbox
        # SimulatedExchange) would happily fill it — a backtest/paper vs real
        # divergence. The simulator's `notional` is the order value in USDT
        # (qty * price = capital_used * leverage), so it is compared directly
        # against min_notional. Reject sub-min entries cleanly (no trade opened)
        # so the backtest never books a fill the venue would refuse.
        #
        # G5 asymmetry (intentional, NOT a parity bug): the native lane's
        # _submit_native_entry adds a small conservative buffer (min_notional *
        # 1.001) because it fills a MARKET order at a LATER trade tick — an
        # adverse move between signal and fill could push the real notional under
        # the floor, so the native lane rejects the boundary band defensively.
        # The compat simulator has NO such gap: it fills SYNCHRONOUSLY at the
        # signal price, so `notional` here IS the booked fill value and the raw
        # floor is already exact. Adding the buffer here would reject compat
        # entries for a risk this lane does not have. The two lanes therefore
        # intentionally differ only in the [min_notional, min_notional*1.001)
        # band; compat is baseline/debug (never paper/real) per CLAUDE.md.
        #
        # JD-002 (compat lane): unlike the native lane, the compat simulator books
        # positions purely in USDT `notional` and does NOT round a qty down to the
        # instrument's size_increment before "submitting" — there is no
        # post-check quantization step here. So this check already runs on the
        # FINAL booked value (`notional`), which is exactly what the compat lane
        # fills; it cannot be silently rounded below min after the check.
        from backend_nautilus.data.catalog_helpers import min_notional_usdt
        min_notional = min_notional_usdt()
        if min_notional > 0.0 and notional < min_notional:
            evidence = self.min_notional_rejections
            evidence["count"] += 1
            evidence["min_notional_usdt"] = min_notional
            previous_max = evidence["max_attempted_notional_usdt"]
            evidence["max_attempted_notional_usdt"] = max(previous_max, notional) if previous_max is not None else notional
            self.logger.warning(
                "SKIP entry %s: notional %.2f USDT < min_notional %.2f USDT "
                "(venue would reject; no trade opened)",
                direction, notional, min_notional,
            )
            return None

        # Fee de entrada
        fee_rate = (
            self.config.taker_fee
            if self.config.entry_fee_type == "taker"
            else self.config.maker_fee
        )
        entry_fee = notional * fee_rate

        self.trade_counter += 1
        trade = SimulatedTrade(
            id=self.trade_counter,
            strategy_name=getattr(signal, "strategy_name", "unknown"),
            direction=direction,
            entry_time=timestamp,
            entry_price=entry_price,
            entry_price_raw=price,
            entry_fee=entry_fee,
            convergence_score=getattr(signal, "convergence_score", 0),
            market_mode=getattr(signal, "market_mode", ""),
            macro_entry_decision=macro_decision,
            position_size_usdt=notional,
            leverage=self.config.leverage,
            capital_at_entry=self.capital,
        )

        self.current_trade = trade
        self.position_open = True
        self._remaining_notional = notional
        self._remaining_entry_fee = entry_fee

        if self.config.verbose:
            self.logger.info(
                "OPEN %s @ %.2f (raw %.2f) | Notional: $%.2f | CS: %d",
                direction,
                entry_price,
                price,
                notional,
                trade.convergence_score,
            )

        return trade

    # ── Internals: cierre total ────────────────────────────────────────────

    @staticmethod
    def _calc_pnl_pct_per_leg(
        pnl_net: float,
        capital_at_entry: float,
        leg_notional: float,
        full_notional: float,
    ) -> float:
        """C (D2 follow-up): per-leg ROE = pnl_net / leg_capital * 100.

        ``leg_capital`` is the entry capital ATTRIBUTABLE to this leg: for a full
        close it equals ``capital_at_entry`` (leg_notional == full_notional → ratio
        1.0); for a partial/remainder it is ``capital_at_entry`` scaled by that
        leg's notional fraction. Display-only, never fed into equity/sizing/metrics.
        Guards div-by-zero (non-positive capital or notional → 0.0).
        """
        if capital_at_entry <= 0 or full_notional <= 0:
            return 0.0
        leg_capital = capital_at_entry * (leg_notional / full_notional)
        if leg_capital <= 0:
            return 0.0
        return pnl_net / leg_capital * 100

    def _close_position(
        self, price: float, timestamp: float, reason: str
    ) -> SimulatedTrade:
        """Cierra el remanente completo de la posición con slippage y fee.

        Si hubo un cierre parcial previo (TP1), solo cierra lo que queda.
        """
        trade = self.current_trade
        assert trade is not None

        notional = self._remaining_notional
        entry_fee_remaining = self._remaining_entry_fee

        # Slippage en salida
        slippage = self.config.slippage_pct / 100
        if trade.direction == "LONG":
            exit_price = price * (1 - slippage)
        else:
            exit_price = price * (1 + slippage)

        # Fee de salida sobre el notional de SALIDA (qty × exit_price), no sobre el
        # notional de ENTRADA. F7: Binance cobra la comisión sobre el valor del fill
        # de salida; usar `notional` (= valor de entrada del remanente) sesga el fee
        # por rate × qty × |exit−entry|. Chico (<0.001 USDT) pero sistemático, y
        # también contamina el TP1 cuando el precio de salida difiere del de entrada.
        fee_rate = (
            self.config.taker_fee
            if self.config.exit_fee_type == "taker"
            else self.config.maker_fee
        )
        exit_qty = notional / trade.entry_price if trade.entry_price > 0 else 0.0
        exit_fee = (exit_qty * exit_price) * fee_rate

        # PnL bruto del remanente
        if trade.direction == "LONG":
            pnl_gross = (
                (exit_price - trade.entry_price) / trade.entry_price * notional
            )
        else:
            pnl_gross = (
                (trade.entry_price - exit_price) / trade.entry_price * notional
            )

        pnl_net = pnl_gross - entry_fee_remaining - exit_fee
        # A1 defensive guard (mirror _calc_pnl_pct entry_price==0): a wiped-to-0
        # capital_at_entry must not raise ZeroDivisionError.
        pnl_pct = (pnl_net / trade.capital_at_entry * 100) if trade.capital_at_entry > 0 else 0.0
        # C: additive per-leg ROE (display-only). leg_notional = remaining notional.
        pnl_pct_per_leg = self._calc_pnl_pct_per_leg(
            pnl_net, trade.capital_at_entry, notional, trade.position_size_usdt
        )
        duration = (timestamp - trade.entry_time) / 1000

        # Si hubo cierre parcial previo, generar trade separado para el remanente.
        # Si no hubo parcial, actualizar el trade original (backward compat).
        had_partial = trade.position_size_usdt != self._remaining_notional

        if had_partial:
            # Generar trade nuevo para el remanente
            self.trade_counter += 1
            close_trade = SimulatedTrade(
                id=self.trade_counter,
                strategy_name=trade.strategy_name,
                direction=trade.direction,
                entry_time=trade.entry_time,
                entry_price=trade.entry_price,
                entry_price_raw=trade.entry_price_raw,
                entry_fee=entry_fee_remaining,
                exit_time=timestamp,
                exit_price=exit_price,
                exit_price_raw=price,
                exit_fee=exit_fee,
                exit_reason=reason,
                pnl_gross=pnl_gross,
                pnl_net=pnl_net,
                pnl_pct=pnl_pct,
                pnl_pct_per_leg=pnl_pct_per_leg,
                duration_seconds=duration,
                max_favorable=trade.max_favorable,
                max_adverse=trade.max_adverse,
                convergence_score=trade.convergence_score,
                market_mode=trade.market_mode,
                macro_entry_decision=trade.macro_entry_decision,
                position_size_usdt=notional,
                leverage=trade.leverage,
                capital_at_entry=trade.capital_at_entry,
                is_partial=False,
            )
        else:
            # Sin parcial previo: actualizar trade original (comportamiento clásico)
            trade.exit_time = timestamp
            trade.exit_price = exit_price
            trade.exit_price_raw = price
            trade.exit_fee = exit_fee
            trade.exit_reason = reason
            trade.pnl_gross = pnl_gross
            trade.pnl_net = pnl_net
            trade.pnl_pct = pnl_pct
            trade.pnl_pct_per_leg = pnl_pct_per_leg
            trade.duration_seconds = duration
            close_trade = trade

        # Actualizar capital
        self.capital += pnl_net
        self._update_equity(close_trade.id, timestamp, pnl_net)

        # Guardar en historial (solo si es trade nuevo; si es el original ya está
        # referenciado pero no en el historial aún)
        if had_partial:
            self.trade_history.append(close_trade)
        else:
            self.trade_history.append(trade)

        # Limpiar estado
        self.current_trade = None
        self.position_open = False
        self._remaining_notional = 0.0
        self._remaining_entry_fee = 0.0

        if self.config.verbose:
            sign = "+" if pnl_net >= 0 else ""
            self.logger.info(
                "CLOSE %s @ %.2f | PnL: %s$%.2f (%.2f%%) | Reason: %s | Capital: $%.2f%s",
                trade.direction,
                exit_price,
                sign,
                pnl_net,
                pnl_pct,
                reason,
                self.capital,
                " [remanente]" if had_partial else "",
            )

        return close_trade

    # ── Internals: cierre parcial ──────────────────────────────────────────

    def _partial_close(
        self,
        price: float,
        timestamp: float,
        reason: str,
        close_pct: float,
    ) -> SimulatedTrade:
        """Cierra un porcentaje de la posición y genera un trade parcial.

        El trade principal sigue abierto con el notional remanente.
        Usado para TP1 (close_pct=50 típicamente).

        Args:
            price: Precio de salida (antes de slippage).
            timestamp: Timestamp en ms.
            reason: Razón de cierre (ej: "take_profit_1").
            close_pct: Porcentaje de la posición a cerrar (0-100).

        Returns:
            SimulatedTrade del cierre parcial.
        """
        trade = self.current_trade
        assert trade is not None
        assert 0 < close_pct < 100, f"close_pct debe ser 0-100, got {close_pct}"

        fraction = close_pct / 100.0
        partial_notional = self._remaining_notional * fraction
        partial_entry_fee = self._remaining_entry_fee * fraction

        # Slippage en salida
        slippage = self.config.slippage_pct / 100
        if trade.direction == "LONG":
            exit_price = price * (1 - slippage)
        else:
            exit_price = price * (1 + slippage)

        # Fee de salida sobre el notional de SALIDA de la porción cerrada
        # (qty × exit_price), no sobre el notional de ENTRADA. Ver F7 en
        # _close_position: el venue cobra sobre el valor del fill de salida.
        fee_rate = (
            self.config.taker_fee
            if self.config.exit_fee_type == "taker"
            else self.config.maker_fee
        )
        exit_qty = (
            partial_notional / trade.entry_price if trade.entry_price > 0 else 0.0
        )
        exit_fee = (exit_qty * exit_price) * fee_rate

        # PnL de la porción cerrada
        if trade.direction == "LONG":
            pnl_gross = (
                (exit_price - trade.entry_price) / trade.entry_price
                * partial_notional
            )
        else:
            pnl_gross = (
                (trade.entry_price - exit_price) / trade.entry_price
                * partial_notional
            )

        pnl_net = pnl_gross - partial_entry_fee - exit_fee
        # A1 defensive guard (mirror _calc_pnl_pct entry_price==0): a wiped-to-0
        # capital_at_entry must not raise ZeroDivisionError.
        pnl_pct = (pnl_net / trade.capital_at_entry * 100) if trade.capital_at_entry > 0 else 0.0
        # C: additive per-leg ROE (display-only). leg_notional = partial_notional.
        pnl_pct_per_leg = self._calc_pnl_pct_per_leg(
            pnl_net, trade.capital_at_entry, partial_notional, trade.position_size_usdt
        )
        duration = (timestamp - trade.entry_time) / 1000

        # Crear trade parcial para el historial
        self.trade_counter += 1
        partial_trade = SimulatedTrade(
            id=self.trade_counter,
            strategy_name=trade.strategy_name,
            direction=trade.direction,
            entry_time=trade.entry_time,
            entry_price=trade.entry_price,
            entry_price_raw=trade.entry_price_raw,
            entry_fee=partial_entry_fee,
            exit_time=timestamp,
            exit_price=exit_price,
            exit_price_raw=price,
            exit_fee=exit_fee,
            exit_reason=reason,
            pnl_gross=pnl_gross,
            pnl_net=pnl_net,
            pnl_pct=pnl_pct,
            pnl_pct_per_leg=pnl_pct_per_leg,
            duration_seconds=duration,
            max_favorable=trade.max_favorable,
            max_adverse=trade.max_adverse,
            convergence_score=trade.convergence_score,
            market_mode=trade.market_mode,
            macro_entry_decision=trade.macro_entry_decision,
            position_size_usdt=partial_notional,
            leverage=trade.leverage,
            capital_at_entry=trade.capital_at_entry,
            is_partial=True,
        )

        # Reducir remanente de la posición principal
        self._remaining_notional -= partial_notional
        self._remaining_entry_fee -= partial_entry_fee

        # Actualizar capital y equity curve
        self.capital += pnl_net
        self._update_equity(partial_trade.id, timestamp, pnl_net)

        # Guardar en historial — posición sigue abierta
        self.trade_history.append(partial_trade)

        if self.config.verbose:
            sign = "+" if pnl_net >= 0 else ""
            self.logger.info(
                "PARTIAL CLOSE %s @ %.2f | %.0f%% cerrado | PnL: %s$%.2f (%.2f%%) | "
                "Reason: %s | Remanente: $%.2f | Capital: $%.2f",
                trade.direction,
                exit_price,
                close_pct,
                sign,
                pnl_net,
                pnl_pct,
                reason,
                self._remaining_notional,
                self.capital,
            )

        return partial_trade

    # ── Helpers ────────────────────────────────────────────────────────────

    def _update_equity(
        self, trade_id: int, timestamp: float, pnl_net: float
    ) -> None:
        """Actualiza peak equity, drawdown, y agrega punto a la equity curve."""
        # Floor capital at 0 to mirror the native lane (yaml_signal_strategy
        # _record_native_equity_snapshot). Flooring at 0 models a liquidated
        # isolated-margin account: once a loss wipes the account the equity curve
        # must not go negative, or the rolling-equity sizing ledger corrupts.
        # (A precise maintenance-margin liquidation model is deeper future work.)
        self.capital = max(self.capital, 0.0)
        if self.capital > self.peak_equity:
            self.peak_equity = self.capital
        self.current_drawdown_pct = (
            (self.capital - self.peak_equity) / self.peak_equity * 100
        )
        self.equity_curve.append(
            {
                "trade_id": trade_id,
                "timestamp": timestamp,
                "equity": self.capital,
                "peak": self.peak_equity,
                "drawdown_pct": self.current_drawdown_pct,
                "pnl_net": pnl_net,
            }
        )

    def get_summary(self) -> dict:
        """Resumen rápido del estado actual."""
        return {
            "capital": self.capital,
            "trades": len(self.trade_history),
            "position_open": self.position_open,
            "current_drawdown_pct": self.current_drawdown_pct,
            "remaining_notional": self._remaining_notional,
        }
