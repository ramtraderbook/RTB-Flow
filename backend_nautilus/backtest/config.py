"""Configuración de un backtest RTB-Flow v1.0."""

from dataclasses import dataclass, field
from typing import Any, Literal, Optional, List

ExecutionMode = Literal[
    "compat_fixed_slippage",
    "nautilus_trade_fill",
    "nautilus_l2_fill",
]


@dataclass
class BacktestConfig:
    """Configuración de un backtest."""

    # Estrategia
    strategy_file: str               # path al archivo YAML
    strategy_name: Optional[str] = None  # override del nombre
    force_enabled: bool = False      # ignora `enabled: false` en los YAMLs

    # Periodo
    date_from: str = "2025-01-01"    # YYYY-MM-DD
    date_to: str = "2025-03-01"      # YYYY-MM-DD

    # Modo de datos
    mode: str = "fast"               # "precise" (tick-by-tick), "fast" (klines 1m), "full" (tick + depth)

    # Modo de ejecución
    execution_mode: ExecutionMode = "nautilus_trade_fill"
    l2_manifest_path: Optional[str] = None
    l2_authority_path: Optional[str] = None
    l2_project_id: Optional[str] = None

    # Exits intrabar via órdenes nativas (Opción A, ADR-0008). DEFAULT desde el
    # flip final del ADR-0008: cuando True (default) y
    # execution_mode == nautilus_trade_fill, SL/TP se submiten como órdenes
    # protectoras reduce-only al SimulatedExchange (fill intrabar por orden de tick,
    # OCO/cancel, partial, condition exits y trailing nativo incluidos) en vez de
    # evaluarse al cierre de vela 5m con la heurística low->high->close.
    # Escape hatch reversible (one-release deprecation, ver ADR-0008 rollout
    # step 3): pasar `--legacy-bar-exits` en el CLI (o `native_bracket_exits=False`
    # explícito acá) para volver a la heurística de cierre de vela 5m.
    # NUNCA afecta el Cribado (cache usa nautilus_cache_evaluator, path aparte,
    # gateado también por execution_mode == nautilus_trade_fill).
    native_bracket_exits: bool = True

    # Capital y costos
    initial_capital: float = 500.0   # USDT
    maker_fee: float = 0.0002        # 0.02%
    taker_fee: float = 0.00055       # 0.055%
    entry_fee_type: str = "taker"    # "maker" o "taker" para entrada
    exit_fee_type: str = "taker"     # "maker" o "taker" para salida

    # Slippage
    slippage_pct: float = 0.01       # 0.01% de slippage

    # Ejecución
    max_position_size_pct: float = 100.0
    allow_shorts: bool = True

    # Position sizing override (opcional — "strategy" usa el modo del YAML)
    sizing_mode_override: str = "strategy"  # "strategy" | "convergence" | "fixed_usd"
    fixed_usd_amount_override: float = 100.0  # Solo cuando sizing_mode_override="fixed_usd"

    # Apalancamiento
    leverage: int = 5
    max_leverage: int = 10

    # Timeframes a calcular
    timeframes: List[str] = field(default_factory=lambda: ["5m", "15m", "1h", "4h", "1D"])

    # Output
    output_dir: str = "results"
    save_trades: bool = True
    save_equity_curve: bool = True
    verbose: bool = False

    # Performance
    indicator_update_interval: int = 5  # segundos entre evaluaciones
    max_trades: int = 0              # 0 = sin límite
    symbol: str = "btcusdt"
    data_dir: str = "data"

    # Imbalance aggTrades warmup (opt-in). Default disabled preserves the cold
    # historical behavior. When enabled, the runner loads a bounded pre-start
    # aggTrades window and replays it through ImbalanceCalculator; klines are not
    # used because they lack price-level/aggressor-side distribution.
    imbalance_warmup_enabled: bool = False
    imbalance_warmup_lookback_days: int = 0
    imbalance_warmup_trades: Optional[List[dict[str, Any]]] = None

    # Bar-close maintenance-margin liquidation halt (native lane only, v1 —
    # see openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md).
    # Default on: no-op on non-liquidating runs (bit-exact), so leaving it on
    # is safe. CLI: `--no-liquidation-halt` flips this False for rollback/debug.
    liquidation_halt_enabled: bool = True

    # Real funding-settlement modeling (native lane only, v1 bar-close accrual
    # — see openspec/changes/2026-07-12-nautilus-funding-settlement/design.md).
    # Default on: no-op without a provisioned funding table (fail-soft INFO,
    # funding_modeled=False) and no-op on any run that never crosses an 8h
    # settlement boundary (bit-exact by construction). CLI:
    # `--no-funding-settlement` flips this False for rollback/debug.
    # Execution-only field — see cache.py::_CACHE_EXECUTION_ONLY_CONFIG_FIELDS
    # (must stay blacklisted so this flag never forces a Cribado rebuild).
    funding_settlement_enabled: bool = True
