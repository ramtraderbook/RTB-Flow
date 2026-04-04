"""PositionManager — Gestión de sizing, riesgo y estado de cuenta.

Compartido por:
  - BacktestExecutor (backtesting simulado)
  - PaperExecutor  (simulación en vivo — Paso 9, pendiente)
  - LiveExecutor   (Binance API real — Paso 8, pendiente)

Responsabilidades:
  - Calcular el tamaño de posición según el modo de sizing (convergencia | fixed_usd)
  - Controlar el estado de la cuenta (equity, balance, daily PnL)
  - Aplicar validaciones de riesgo antes de abrir una posición
  - Llevar registro de la posición actualmente abierta (máximo 1 a la vez)

Lo que NO hace:
  - No decide cuándo entrar o salir (eso es SignalEngine + ExitManager)
  - No ejecuta órdenes (eso es LiveExecutor)
  - No calcula MAE/MFE (eso es TradeSimulator en backtest)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from backend.signals.models import Signal
    from backend.signals.exit_manager import OpenPosition

logger = logging.getLogger("execution.position_manager")


# ── Dataclasses ────────────────────────────────────────────────────────────────

@dataclass
class AccountState:
    """Estado de la cuenta de trading.

    En backtest: se sincroniza con el capital del TradeSimulator.
    En live (Paso 8): se sincroniza con el balance real de Binance.
    """

    equity: float
    """Equity total = balance + unrealized PnL."""

    unrealized_pnl: float = 0.0
    """PnL no realizado de la posición actualmente abierta."""

    margin_used: float = 0.0
    """Margen actualmente comprometido en posiciones abiertas."""

    daily_pnl: float = 0.0
    """PnL acumulado del día. Se resetea en reset_daily()."""

    peak_equity: float = 0.0
    """Equity máxima histórica — para calcular drawdown."""

    @property
    def balance(self) -> float:
        """Balance disponible = equity - margin_used. Nunca negativo."""
        return max(0.0, self.equity - self.margin_used)

    @classmethod
    def from_capital(cls, initial_capital: float) -> "AccountState":
        """Crea un AccountState inicial con el capital dado."""
        return cls(
            equity=initial_capital,
            peak_equity=initial_capital,
        )

    @property
    def drawdown_pct(self) -> float:
        """Drawdown actual desde el pico histórico de equity, en porcentaje."""
        if self.peak_equity <= 0:
            return 0.0
        return (self.equity - self.peak_equity) / self.peak_equity * 100

    def update_peak(self) -> None:
        """Actualiza el pico de equity si el equity actual lo supera."""
        if self.equity > self.peak_equity:
            self.peak_equity = self.equity


@dataclass
class PositionConfig:
    """Configuración de position sizing y límites de riesgo.

    Se crea una vez al iniciar el sistema y se comparte con el PositionManager.
    En backtest, se construye desde BacktestConfig.
    En live (Paso 8), se construye desde .env o la UI.
    """

    # ── Sizing: modo convergencia ──────────────────────────────────────────────
    base_pct: float = 1.0
    """Tamaño base como porcentaje del equity. Ej: 1.0 → 1% del equity."""

    per_extra_optional: float = 0.25
    """Incremento porcentual por cada condición opcional extra cumplida sobre
    el mínimo requerido. Ej: 0.25 → +0.25% por cada opcional extra."""

    max_pct: float = 2.5
    """Tope máximo del tamaño de posición como % del equity."""

    # ── Sizing: modo fixed_usd ─────────────────────────────────────────────────
    fixed_usd_amount: float = 100.0
    """Monto fijo en USDT por operación (cuando sizing_mode='fixed_usd')."""

    # ── Límites de riesgo ──────────────────────────────────────────────────────
    max_positions: int = 1
    """Posiciones simultáneas máximas. Por ahora siempre 1."""

    max_daily_loss_pct: float = 5.0
    """Máxima pérdida diaria permitida como % del equity inicial.
    Si se supera, bloquear nuevas entradas hasta el próximo día."""

    max_drawdown_pct: float = 15.0
    """Máximo drawdown permitido desde el pico de equity.
    Si se supera, bloquear nuevas entradas (kill switch suave)."""

    allow_pyramiding: bool = False
    """Permite agregar a una posición ganadora. NO implementado aún."""

    # ── Apalancamiento ─────────────────────────────────────────────────────────
    leverage: int = 1
    """Apalancamiento a usar en futuros. 1 = sin apalancamiento."""


# ── PositionManager ────────────────────────────────────────────────────────────

class PositionManager:
    """Gestiona el sizing, riesgo y estado de cuenta del sistema.

    Stateful: mantiene la posición actualmente abierta y el AccountState.
    No toma decisiones de entrada/salida — esas son responsabilidad de
    SignalEngine + ExitManager.

    Ciclo de vida de una posición:
      1. can_open_position(signal) → bool (pre-checks)
      2. calculate_size(signal, price, convergence_score) → float (notional en USDT)
      3. on_position_opened(position) → actualiza account state
      4. on_position_closed(pnl_net, notional) → actualiza account state

    Compatible con backtest, paper trading y live:
      - En backtest: BacktestExecutor sincroniza equity con TradeSimulator.capital
      - En live: LiveExecutor sincroniza equity con Binance balance real.
    """

    def __init__(
        self,
        account: AccountState,
        config: PositionConfig,
    ) -> None:
        self.account = account
        self.config = config
        self._position: Optional["OpenPosition"] = None
        # Equity inicial para calcular daily_loss_pct
        self._initial_equity = account.equity

    # ── Getters de estado ──────────────────────────────────────────────────────

    @property
    def has_position(self) -> bool:
        """True si hay una posición actualmente abierta."""
        return self._position is not None

    @property
    def position(self) -> Optional["OpenPosition"]:
        """Posición actualmente abierta, o None."""
        return self._position

    @property
    def position_open(self) -> Optional[str]:
        """Backward-compat: 'LONG' | 'SHORT' | None."""
        return self._position.direction if self._position is not None else None

    @property
    def position_strategy(self) -> Optional[str]:
        """Backward-compat: nombre de la estrategia activa o None."""
        return self._position.strategy_name if self._position is not None else None

    # ── Validaciones de riesgo ─────────────────────────────────────────────────

    def can_open_position(self, signal: "Signal") -> tuple[bool, str]:
        """Verifica si se puede abrir una nueva posición según las reglas de riesgo.

        Returns:
            (True, "") si se puede abrir.
            (False, reason) si hay algún bloqueo activo.
        """
        # 1. Solo 1 posición a la vez (por ahora siempre)
        if self.has_position:
            return False, "ya_hay_posicion_abierta"

        # 2. Límite de pérdida diaria
        if self.config.max_daily_loss_pct > 0 and self._initial_equity > 0:
            daily_loss_pct = (self.account.daily_pnl / self._initial_equity) * 100
            if daily_loss_pct <= -self.config.max_daily_loss_pct:
                return False, f"limite_diario_superado ({daily_loss_pct:.2f}%)"

        # 3. Máximo drawdown (kill switch suave)
        if self.config.max_drawdown_pct > 0:
            dd = self.account.drawdown_pct
            if dd <= -self.config.max_drawdown_pct:
                return False, f"max_drawdown_superado ({dd:.2f}%)"

        return True, ""

    # ── Cálculo de sizing ──────────────────────────────────────────────────────

    def calculate_size(
        self,
        signal: "Signal",
        price: float,
        convergence_score: int,
        sizing_mode_override: Optional[str] = None,
    ) -> tuple[float, float, float]:
        """Calcula el tamaño de posición.

        Soporta dos modos:
          - 'convergence': % del equity según convergencia de indicadores
          - 'fixed_usd': monto fijo en USDT por operación

        El modo puede venir del Signal (YAML de estrategia) o de un override
        del BacktestConfig (para testing o comparativas).

        Args:
            signal: La señal de trading emitida por el motor.
            price: Precio actual del mercado.
            convergence_score: Score de convergencia de indicadores.
            sizing_mode_override: Fuerza un modo de sizing ("convergence" |
                "fixed_usd" | "strategy"). None → usa el modo del signal.

        Returns:
            (capital_used, notional_usd, size_pct) donde:
              - capital_used: USDT de capital comprometido (margen)
              - notional_usd: capital_used × leverage (posición total)
              - size_pct: % del equity usado (solo informativo)
        """
        equity = self.account.equity
        leverage = self.config.leverage

        # Determinar qué modo usar
        override = sizing_mode_override or "strategy"
        if override == "fixed_usd":
            sizing_mode = "fixed_usd"
        elif override == "convergence":
            sizing_mode = "convergence"
        else:
            # "strategy" → respetar lo que el Signal/YAML definen
            sizing_mode = getattr(signal, "sizing_mode", "convergence")

        if sizing_mode == "fixed_usd":
            # Modo monto fijo
            fixed_usd = (
                getattr(self.config, "fixed_usd_amount", 100.0)
                if override in ("fixed_usd",)
                else (getattr(signal, "fixed_usd_amount", None) or self.config.fixed_usd_amount)
            )
            capital_used = min(float(fixed_usd), equity)
            size_pct = (capital_used / equity * 100) if equity > 0 else 0.0
        else:
            # Modo convergencia: base_pct + extras por opcionales cumplidas
            size_pct = self._calc_convergence_pct(
                signal, convergence_score, equity
            )
            capital_used = equity * (size_pct / 100)

        # Aplicar límite de capital disponible
        capital_used = min(capital_used, self.account.balance)
        # Notional = capital × leverage
        notional_usd = capital_used * leverage
        # Recalcular size_pct sobre equity real
        size_pct = (capital_used / equity * 100) if equity > 0 else 0.0

        return capital_used, notional_usd, size_pct

    def _calc_convergence_pct(
        self, signal: "Signal", convergence_score: int, equity: float
    ) -> float:
        """Calcula el % de posición según convergencia.

        Primero intenta usar el position_size_pct ya calculado por el
        TriggerEvaluator (que ya aplicó base_pct + per_extra_optional).
        Si no está disponible, lo calcula desde la configuración del
        PositionConfig (modo override 'convergence').
        """
        # El TriggerEvaluator ya calcula position_size_pct en Signal
        signal_pct = getattr(signal, "position_size_pct", None)
        if signal_pct is not None and signal_pct > 0:
            # Cappear al max_pct de esta config
            return min(float(signal_pct), self.config.max_pct)

        # Fallback: calcular desde PositionConfig
        optional_extra = max(0, convergence_score - 1)  # extras sobre el mínimo
        pct = self.config.base_pct + (optional_extra * self.config.per_extra_optional)
        return min(pct, self.config.max_pct)

    # ── Lifecycle hooks ────────────────────────────────────────────────────────

    def set_position(self, position: "OpenPosition") -> None:
        """Registra una nueva posición abierta y actualiza el account state.

        Llamado por SignalEngine (live) o BacktestExecutor (backtest) justo
        después de que se confirmó la apertura de la posición.
        """
        self._position = position
        # Actualizar margen en uso (estimado como capital_used)
        # En live, el margin_used lo provee Binance. En backtest, es aproximado.
        if position.position_size_pct and self.account.equity > 0:
            capital_used = self.account.equity * (position.position_size_pct / 100)
            self.account.margin_used = capital_used
        logger.debug(
            "Posición abierta: %s %s @ %.2f | size_pct=%.2f%%",
            position.direction,
            position.strategy_name,
            position.entry_price,
            position.position_size_pct,
        )

    def clear_position(
        self, pnl_net: float, margin_closed: float = 0.0
    ) -> None:
        """Limpia la posición activa y actualiza el account state.

        Llamado por SignalEngine (live) o BacktestExecutor (backtest) después
        de que se confirmó el cierre de la posición.

        Args:
            pnl_net: PnL neto (después de fees) en USDT.
            margin_closed: Capital sin leverage que se libera al cerrar.
        """
        if self._position is None:
            return

        old_pos = self._position
        self._position = None

        # Actualizar equity y daily_pnl (balance se recalcula como property)
        self.account.equity += pnl_net
        self.account.daily_pnl += pnl_net
        self.account.margin_used = max(0.0, self.account.margin_used - margin_closed)
        self.account.update_peak()

        logger.debug(
            "Posición cerrada: %s %s | PnL=%.2f | Equity=%.2f",
            old_pos.direction,
            old_pos.strategy_name,
            pnl_net,
            self.account.equity,
        )

    def sync_equity(self, new_equity: float) -> None:
        """Sincroniza el equity del account con un valor externo.

        Llamado por BacktestExecutor después de cada cierre para mantener
        el equity en sync con el TradeSimulator.capital.

        En live (Paso 8), lo llamará LiveExecutor con el balance real de Binance.
        """
        self.account.equity = new_equity
        self.account.update_peak()

    def reset_daily(self) -> None:
        """Reinicia los contadores diarios (daily_pnl).

        Llamado automáticamente en el reset diario del sistema.
        """
        self.account.daily_pnl = 0.0

    # ── Estado para API / Debug ────────────────────────────────────────────────

    def get_status(self) -> dict:
        """Retorna el estado del account y posición para la API."""
        pos = self._position
        return {
            "equity": self.account.equity,
            "balance": self.account.balance,
            "daily_pnl": self.account.daily_pnl,
            "drawdown_pct": self.account.drawdown_pct,
            "margin_used": self.account.margin_used,
            "position_open": pos.direction if pos else None,
            "position_strategy": pos.strategy_name if pos else None,
            "position_entry": pos.entry_price if pos else None,
            "position_sl": pos.current_sl if pos else None,
            "position_tp1": pos.tp1_price if pos else None,
            "position_size_pct": pos.position_size_pct if pos else None,
        }
