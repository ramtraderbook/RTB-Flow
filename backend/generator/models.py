"""
Modelos de configuración para el generador de estrategias — RTB-Flow v1.0
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CombinatorConfig:
    """Restricciones para la generación automática de estrategias."""

    # ── Indicadores ──────────────────────────────────────────────────────────
    modules: list[str] = field(
        default_factory=lambda: ["orderflow", "depth", "general"]
    )
    """Módulos del registry permitidos: 'orderflow', 'depth', 'general'."""

    num_indicators: tuple[int, int] = (2, 3)
    """Rango (min, max) de condiciones de entrada por estrategia (required + optional)."""

    direction: str = "LONG"
    """Dirección: 'LONG' | 'SHORT' | 'BOTH' (genera las dos)."""

    timeframes: list[str] = field(default_factory=lambda: ["5m", "15m"])
    """Timeframes permitidos para indicadores con sufijo TF."""

    # ── Contexto de mercado ───────────────────────────────────────────────────
    allowed_market_modes: list[str] = field(
        default_factory=lambda: ["TRENDING_BULLISH", "RANGE"]
    )
    """Modos de mercado en los que la estrategia puede operar."""

    backtest_mode: str = "precise"
    """Modo de backtest objetivo: 'fast' | 'precise' | 'full'.
    Determina qué indicadores están disponibles (depth solo en 'full')."""

    # ── Stop Loss ─────────────────────────────────────────────────────────────
    sl_range: tuple[float, float] = (0.3, 0.8)
    """Rango de SL en % (ej. 0.3 = 0.3%)."""

    sl_step: float = 0.1
    """Paso del grid de SL."""

    # ── Take Profit ───────────────────────────────────────────────────────────
    tp_type: str = "rr_ratio"
    """Tipo de TP: 'rr_ratio' (múltiplo del SL) | 'fixed_pct' (% fijo).
    Nota: rr_ratio es mejor para estrategias de duración variable (validado v6 vs v7)."""

    tp1_range: tuple[float, float] = (1.0, 2.0)
    """Rango del TP1. Para rr_ratio: múltiplo (1.0–2.0). Para fixed_pct: % (0.5%–2%)."""

    tp2_range: tuple[float, float] = (2.0, 3.5)
    """Rango del TP2. Se usa el midpoint como valor fijo (no se hace grid)."""

    # ── Gestión de posición ───────────────────────────────────────────────────
    max_hold_range: tuple[int, int] = (1200, 3600)
    """Rango de max_hold_seconds. Se usa el midpoint como valor fijo."""

    trailing_enabled: bool = True
    """Activa el trailing stop."""

    trailing_type: str = "structure"
    """Tipo de trailing: 'structure' (VPOC/swing) | 'breakeven' | 'percentage'."""

    # ── Position Sizing ───────────────────────────────────────────────────────
    sizing_mode: str = "convergence"
    """Modo de sizing: 'convergence' (% capital basado en opcionales) | 'fixed_usd' (monto fijo)."""

    base_pct: float = 5.0
    """[convergence] Tamaño base como % del capital."""

    per_extra_optional: float = 2.0
    """[convergence] +% por cada condición opcional extra sobre el mínimo."""

    max_pct: float = 10.0
    """[convergence] Tope máximo % (base 5 + 3 extras × 2, cappado a 10)."""

    fixed_usd_amount: float = 100.0
    """[fixed_usd] Monto fijo en USDT por operación."""

    # ── Generación ────────────────────────────────────────────────────────────
    max_strategies: int = 50
    """Límite máximo de estrategias a generar."""


@dataclass
class ValidationResult:
    """Resultado de la validación de CombinatorConfig."""

    is_valid: bool
    """True si la configuración es válida."""

    errors: list[str] = field(default_factory=list)
    """Lista de errores encontrados. Vacía si is_valid=True."""

    @classmethod
    def ok(cls) -> ValidationResult:
        return cls(is_valid=True, errors=[])

    @classmethod
    def error(cls, message: str) -> ValidationResult:
        return cls(is_valid=False, errors=[message])

    def add(self, message: str) -> ValidationResult:
        """Añade un error adicional (para encadenar validaciones)."""
        if self.is_valid:
            return ValidationResult(is_valid=False, errors=[message])
        return ValidationResult(is_valid=False, errors=self.errors + [message])


@dataclass
class GeneratorConfig:
    """Configuración completa del generador: modo, combinator, backtest y filtros."""

    # ── Modo ──────────────────────────────────────────────────────────────────
    mode: str = "auto"
    """'auto' genera combinaciones; 'manual' usa manual_yaml directamente."""

    manual_yaml: str | None = None
    """YAML string de la estrategia cuando mode='manual'."""

    # ── Combinator (modo auto) ────────────────────────────────────────────────
    combinator: CombinatorConfig = field(default_factory=CombinatorConfig)
    """Restricciones para la generación automática de estrategias."""

    # ── Backtest ──────────────────────────────────────────────────────────────
    date_from: str = "2026-01-01"
    """Inicio del período de backtest (YYYY-MM-DD)."""

    date_to: str = "2026-03-10"
    """Fin del período de backtest (YYYY-MM-DD)."""

    initial_capital: float = 500.0
    """Capital inicial en USDT."""

    leverage: int = 5
    """Apalancamiento."""

    slippage_pct: float = 0.01
    """Slippage en % (0.01 = 0.01%)."""

    taker_fee: float = 0.00055
    """Fee taker de Binance (0.055%)."""

    maker_fee: float = 0.00020
    """Fee maker de Binance (0.020%)."""

    # ── Filtros de fitness ────────────────────────────────────────────────────
    min_profit_factor: float = 1.0
    """Profit Factor mínimo para pasar el filtro."""

    max_drawdown_pct: float = 15.0
    """Drawdown máximo tolerado en % (valor positivo; se compara con abs(dd))."""

    min_trades: int = 10
    """Número mínimo de trades para que la muestra sea estadísticamente válida.

    10 es el mínimo aceptable para filtrado inicial del generador.
    Estrategias de módulo general tienen señales menos frecuentes que orderflow.
    El filtrado estadístico fino se aplica en el Paso 6 (análisis de robustez).
    """

    min_win_rate: float = 40.0
    """Win Rate mínimo en % (0–100)."""

    max_consecutive_losses: int = 15
    """Máximo de pérdidas consecutivas aceptables."""

    min_avg_trade_pnl: float = 0.0
    """PnL promedio por trade mínimo en USDT (0 = breakeven mínimo)."""

    max_stagnation_pct: float = 30.0
    """Máximo % del período sin nuevo equity high."""

    # ── Control de generación ─────────────────────────────────────────────────
    seed: int | None = None
    """Semilla para reproducibilidad cuando shuffle=True."""

    shuffle: bool = True
    """Mezcla las estrategias antes de backtest para muestreo aleatorio del espacio."""
