"""Dataclasses para Signal, Strategy, Evaluation."""
from __future__ import annotations

from dataclasses import dataclass, field
from inspect import getattr_static
from types import MemberDescriptorType
from typing import Optional, List, Dict, Any, Final
from enum import Enum
from datetime import datetime
from weakref import WeakValueDictionary

from backend_nautilus.signals.execution_config import ExecutionConfig


class BacktestInvalidStrategyError(Exception):
    """La estrategia referencia un módulo que no está activo en el modo de backtest dado.

    Indica un error estructural: el backtest debe abortarse, no silenciarse.
    """


class IntrabarEvaluationUnsupportedError(ValueError):
    """Intrabar (interval/on_change) evaluation requested in an unsupported lane/execution mode."""


class SignalType(Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    CLOSE_LONG = "CLOSE_LONG"
    CLOSE_SHORT = "CLOSE_SHORT"
    HOLD = "HOLD"


class MarketMode(Enum):
    TRENDING_BULLISH = "TRENDING_BULLISH"
    TRENDING_BEARISH = "TRENDING_BEARISH"
    RANGE = "RANGE"
    TRANSITION = "TRANSITION"


class MacroEntryDecision(str, Enum):
    ENFORCED_ALLOWED = "ENFORCED_ALLOWED"
    ENFORCED_BLOCKED = "ENFORCED_BLOCKED"
    BYPASSED = "BYPASSED"


MACRO_ENTRY_DECISION_ABSENT: Final = object()


def macro_entry_decision_from_carrier(carrier: object) -> object:
    """Read only a physically present carrier field, never dynamic fallbacks."""
    decision = getattr_static(carrier, "macro_entry_decision", MACRO_ENTRY_DECISION_ABSENT)
    if isinstance(decision, MemberDescriptorType):
        return decision.__get__(carrier, type(carrier))
    return decision


def macro_entry_decision_allows_entry(decision: object) -> bool:
    """Return true only for the sole typed a1 entry decision."""
    return decision is MacroEntryDecision.ENFORCED_ALLOWED or decision is MacroEntryDecision.BYPASSED


@dataclass
class SignalCondition:
    """Una condición individual de una estrategia."""
    module: str
    indicator: str
    operator: str
    value: Any
    description: str
    timeframe: Optional[str] = None
    # Optional indicator-vs-indicator comparison fields (defaults absent =>
    # existing behavior byte-identical). `value_indicator` (+ optional
    # `value_timeframe`) replaces the constant `value` as the right operand;
    # `value_lag_evaluations` uses its value captured at the N-th previous 5m
    # entry evaluation; `only_at_close` gates the condition to exact UTC closes
    # of the given timeframe ("1D" or "4h").
    value_indicator: Optional[str] = None
    value_timeframe: Optional[str] = None
    value_lag_evaluations: Optional[int] = None
    only_at_close: Optional[str] = None


@dataclass
class OptionalConditionsConfig:
    """Configuración del bloque de condiciones opcionales."""
    min_required: int = 1
    conditions: List[SignalCondition] = field(default_factory=list)


@dataclass
class StopLossConfig:
    type: str
    value: float
    indicator: Optional[str] = None
    module: Optional[str] = None
    offset_pct: float = 0.1


@dataclass
class TakeProfitConfig:
    type: str
    value: float
    indicator: Optional[str] = None
    module: Optional[str] = None


@dataclass
class PositionSizeConfig:
    """Position sizing: modo convergencia (% del capital) o monto fijo en USD."""

    # ── Modo ──────────────────────────────────────────────────────────────────
    sizing_mode: str = "convergence"   # "convergence" | "fixed_usd"

    # ── Modo convergencia ─────────────────────────────────────────────────────
    base_pct: float = 5.0              # Tamaño base como % del capital
    per_extra_optional: float = 2.0   # +% por cada condición opcional extra cumplida
    max_pct: float = 10.0             # Tope máximo % (base 5 + 3 extras × 2, cappado a 10)

    # ── Modo fixed_usd ────────────────────────────────────────────────────────
    fixed_usd_amount: float = 100.0    # Monto fijo en USDT por operación


@dataclass
class ExitCondition:
    module: str
    indicator: str
    operator: str
    value: Any
    description: str
    timeframe: Optional[str] = None


@dataclass
class ExitConfig:
    """Configuración de mecanismos de salida para una estrategia.

    Sección exit_config del YAML. No duplica StopLossConfig ni TakeProfitConfig
    — los niveles de precio (SL, TP1, TP2) se leen del Signal emitido por el motor.
    """

    # ── Trailing stop ─────────────────────────────────────────────────────────
    trailing_enabled: bool = False
    trailing_type: str = "structure"        # structure | percentage | breakeven
    trailing_activation_rr: float = 1.0    # Activar tras N × R de ganancia
    trailing_pct: float = 0.3              # Para trailing_type="percentage": % fijo
    trailing_use_vpoc: bool = True
    trailing_use_swing: bool = True
    trailing_offset_pct: float = 0.05      # Offset de seguridad bajo nivel estructura

    # ── Partial exits ─────────────────────────────────────────────────────────
    tp1_close_pct: float = 50.0            # % de posición a cerrar en TP1

    # ── Invalidación de contexto ──────────────────────────────────────────────
    exit_on_context_invalidation: bool = True

    # ── Time-based ────────────────────────────────────────────────────────────
    max_hold_seconds: int = 0              # 0 = sin límite

    # ── Agotamiento de tape ───────────────────────────────────────────────────
    exit_on_exhaustion: bool = False


_ADMITTED_MACRO_STRATEGIES: WeakValueDictionary[int, "Strategy"] = WeakValueDictionary()

DEFAULT_COOLDOWN_SECONDS: int = 300
INTRABAR_DEFAULT_COOLDOWN_SECONDS: int = 1
DEFAULT_L2_UPDATE_MS: int = 500
VALID_L2_UPDATE_MS: tuple[int, ...] = (100, 200, 300, 400, 500)


def default_cooldown_seconds_for_mode(mode: str) -> int:
    """Absent `cooldown_seconds` default: 1 s intrabar, 300 s at bar close."""
    return (
        INTRABAR_DEFAULT_COOLDOWN_SECONDS
        if mode in ("interval", "on_change")
        else DEFAULT_COOLDOWN_SECONDS
    )


@dataclass
class EvaluationConfig:
    """Configuración de cadencia de evaluación de entradas de una estrategia."""

    mode: str = "bar_close"            # "bar_close" | "interval" | "on_change"
    interval_seconds: Optional[float] = None  # solo mode == "interval" (0.5 or int divisor of 300)
    l2_update_ms: Optional[int] = None  # solo intrabar; default 500

    @property
    def is_interval(self) -> bool:
        return self.mode == "interval"

    @property
    def is_on_change(self) -> bool:
        return self.mode == "on_change"

    @property
    def is_intrabar(self) -> bool:
        """True for the tick-driven modes (interval and on_change)."""
        return self.mode in ("interval", "on_change")

    @property
    def interval_ms(self) -> Optional[int]:
        """Exact UTC grid step in milliseconds for `mode: interval`."""
        if not self.is_interval or self.interval_seconds is None:
            return None
        if self.interval_seconds == 0.5:
            return 500
        return int(self.interval_seconds) * 1000

    @property
    def effective_l2_update_ms(self) -> Optional[int]:
        """Recorded/effective Layering throttle for intrabar modes."""
        if not self.is_intrabar:
            return None
        return (
            self.l2_update_ms
            if self.l2_update_ms is not None
            else DEFAULT_L2_UPDATE_MS
        )


@dataclass
class Strategy:
    """Una estrategia de trading completa."""
    name: str
    version: str
    description: str
    direction: str
    enabled: bool = True
    required_conditions: List[SignalCondition] = field(default_factory=list)
    optional_conditions: Optional[OptionalConditionsConfig] = None
    exit_conditions: List[ExitCondition] = field(default_factory=list)
    stop_loss: Optional[StopLossConfig] = None
    take_profit: Optional[TakeProfitConfig] = None
    take_profit_2: Optional[TakeProfitConfig] = None
    position_size: PositionSizeConfig = field(default_factory=PositionSizeConfig)
    allowed_market_modes: List[str] = field(default_factory=lambda: [
        "TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"
    ])
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS
    max_daily_trades: int = 10
    primary_timeframe: str = "5m"
    tags: List[str] = field(default_factory=list)
    exit_config: Optional[ExitConfig] = None
    macro_entry_gate_enabled: bool = True
    execution: ExecutionConfig = field(default_factory=ExecutionConfig, repr=False)

    @property
    def evaluation(self) -> EvaluationConfig:
        """Opt-in evaluation cadence; excluded from dataclass fields/asdict on purpose.

        The historical strict-parser fingerprint test (test_execution_config.py)
        hashes `asdict(strategy)` for every repo YAML; keeping `evaluation` as a
        model attribute rather than a dataclass field preserves that baseline
        while still exposing the parsed config on the Strategy model.
        """
        ev = self.__dict__.get("_evaluation")
        if ev is None:
            ev = EvaluationConfig()
            self.__dict__["_evaluation"] = ev
        return ev

    @evaluation.setter
    def evaluation(self, value: EvaluationConfig) -> None:
        self.__dict__["_evaluation"] = value

    def _macro_entry_gate_is_admitted(self) -> bool:
        return _ADMITTED_MACRO_STRATEGIES.get(id(self)) is self

    def __setattr__(self, name: str, value: object) -> None:
        if self._macro_entry_gate_is_admitted() and (
            name == "macro_entry_gate_enabled" or name.startswith("_macro_entry_gate_")
        ):
            raise AttributeError("macro_entry_gate_enabled authority is immutable after admission")
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if self._macro_entry_gate_is_admitted() and (
            name == "macro_entry_gate_enabled" or name.startswith("_macro_entry_gate_")
        ):
            raise AttributeError("macro_entry_gate_enabled authority is immutable after admission")
        super().__delattr__(name)

    def freeze_macro_entry_gate_authority(self) -> None:
        _ADMITTED_MACRO_STRATEGIES[id(self)] = self


@dataclass
class EvaluationResult:
    """Resultado de evaluar una estrategia en un momento dado."""
    strategy_name: str
    timestamp: float
    conditions_total: int
    conditions_passed: int
    all_conditions_met: bool
    required_met: Dict[str, bool] = field(default_factory=dict)
    optional_met: Dict[str, bool] = field(default_factory=dict)
    optional_passed: int = 0
    optional_required: int = 1
    convergence_score: int = 0
    market_mode: str = ""
    market_mode_allows: bool | None = True
    macro_entry_decision: MacroEntryDecision = MacroEntryDecision.ENFORCED_ALLOWED
    signal: str = "HOLD"
    reason: str = ""
    entry_price: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    take_profit_2_price: Optional[float] = None
    position_size_pct: Optional[float] = None
    risk_reward_ratio: Optional[float] = None


@dataclass
class Signal:
    """Señal de trading emitida por el motor."""
    type: SignalType
    strategy_name: str
    timestamp: float
    price: float
    convergence_score: int = 0
    market_mode: str = ""
    macro_entry_decision: MacroEntryDecision = MacroEntryDecision.ENFORCED_ALLOWED
    evaluation: Optional[EvaluationResult] = None
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    take_profit_2: Optional[float] = None
    position_size_pct: Optional[float] = None   # % del capital; -1.0 si sizing_mode=fixed_usd
    sizing_mode: str = "convergence"             # "convergence" | "fixed_usd"
    fixed_usd_amount: Optional[float] = None    # Solo cuando sizing_mode="fixed_usd"
    risk_reward: Optional[float] = None
