"""
Modelos de configuración para el generador de estrategias — RTB-Flow v1.0
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

# Minimo operable de una entrada en el Replay Nautilus para BTCUSDT-PERP: el
# min_notional de Binance (100 USDT, CANONICAL_BTCUSDT_MIN_NOTIONAL_USDT en
# backend_nautilus/data/catalog_helpers.py) mas el buffer de 0.1% que aplica
# YAMLSignalStrategy. Se replica aca porque ese modulo importa nautilus_trader,
# que no existe en el interprete del backend Legacy.
MIN_OPERABLE_NOTIONAL_USDT: float = 100.0 * 1.001

# Monto fijo por defecto. 250 y no 100: el Replay redondea la cantidad hacia
# abajo a 0.001 BTC, asi que el monto debe superar el minimo mas un paso entero.
DEFAULT_FIXED_USD_AMOUNT: float = 250.0


def default_llm_exit_constraints() -> dict[str, Any]:
    """Defaults permisivos para runs LLM de scalping/intradía."""
    return {
        "sl_range": [0.3, 1.5],
        "tp1_range": [2.0, 3.5],
        "tp2_range": [3.0, 5.0],
        "trailing_types": ["breakeven"],
        "max_hold_range": [7200, 28800],
        "tp1_close_range": [100.0, 100.0],
        "exit_on_exhaustion": "deny",
        "context_invalidation": "deny",
    }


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

    fixed_usd_amount: float = DEFAULT_FIXED_USD_AMOUNT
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

    # ── Indicator stream cache (Capa 1/2) ────────────────────────────────────
    cache_dir: str | None = None
    """Directorio con cache de indicator stream (YYYY-MM-DD.pkl.gz), motor Legacy.

    Deuda: el resolver que consumía este campo (GeneratorEngine._resolve_cache_dir /
    _cache_covers_range, motor Legacy) fue retirado como dead code — el path LLM
    (run_llm, entrypoint canónico) delega a StrategyIterator (Nautilus Cribado) y
    nunca lo usó. El campo queda como configuración legacy sin resolver activo;
    ningún componente vivo lo consume hoy."""


# ─── LLMRunConfig ─────────────────────────────────────────────────────────────


@dataclass
class LLMRunConfig:
    """Configuración persistida para runs LLM compatibles con CLI + web UI."""

    run_id: str
    run_type: str = "llm"
    source: str = "cli"
    strategy_brief: str = ""

    # Basic
    direction: str = "BOTH"
    trigger_timeframes: list[str] = field(default_factory=lambda: ["5m", "15m", "1h"])
    context_timeframes: list[str] = field(default_factory=lambda: ["4h", "1D"])
    backtest_mode: str = "fast"
    date_from: str = ""
    date_to: str = ""
    design_window: dict[str, str] | None = None
    holdout_window: dict[str, str] | None = None
    max_iterations: int = 25

    # Capital
    initial_capital: float = 1000.0
    leverage: int = 1
    sizing_mode: str = "fixed_usd"
    sizing_params: dict[str, Any] = field(default_factory=dict)

    # Constraints / targets / filters
    exit_constraints: dict[str, Any] = field(default_factory=default_llm_exit_constraints)
    fitness_targets: dict[str, Any] = field(default_factory=dict)
    indicator_filters: dict[str, Any] = field(default_factory=dict)
    composition: dict[str, list[str]] | None = None

    # Snapshot / state
    catalog_snapshot: dict[str, Any] = field(default_factory=dict)
    status: str = "in_progress"
    best_fitness: float = 0.0
    passed_count: int = 0
    failed_count: int = 0
    created_at: str = ""
    updated_at: str = ""

    # Backtest extras
    slippage_pct: float = 0.01
    taker_fee: float = 0.00055
    maker_fee: float = 0.00020
    imbalance_warmup_days: int = 0
    label: str = ""
    stop_reason: str | None = None
    """Razón de detención del loop (StopReason.value), persistida al completar."""

    archetype: str | None = None
    """Arquetipo semántico a usar en el loop (opcional, legacy single-fix).

    Si se proporciona, el prompt builder usará ese arquetipo para filtrar el catálogo
    y estructurar el prompt. Si es None, se aplica round-robin automático entre los
    arquetipos habilitados (ver ``enabled_archetypes``).

    Valores válidos: 'momentum_continuation', 'mean_reversion_rejection',
    'breakout_confirmation', 'positioning_squeeze_continuation'.
    """

    enabled_archetypes: list[str] | None = None
    """Subset de arquetipos habilitados para round-robin (opcional).

    - None o lista vacía → todos los arquetipos canónicos (comportamiento default).
    - Lista no vacía → round-robin restringido a ese subset.

    Si ``archetype`` está fijo, este campo se ignora.
    """

    use_memory: bool = False
    """Si True, inyecta estrategias ganadoras de runs anteriores en el prompt del LLM.

    Independientemente de este flag, las estrategias que pasen fitness en este run
    SIEMPRE se persisten al archivo de memoria (memory/winning_strategies.yaml).

    Compatibilidad: si use_memory=True y memory_mode no está seteado, se usa 'winners'.
    """

    memory_top_n: int = 5
    """Cuántas estrategias ganadoras inyectar en el prompt cuando memory_mode incluye winners."""

    memory_mode: str = "off"
    """Modo de memoria para inyección en prompt.

    Valores:
        'off'     — sin memoria (default cuando use_memory=False).
        'winners' — solo estrategias ganadoras (comportamiento Nivel 1).
        'lessons' — solo lecciones agregadas del MemoryAnalyzer (Nivel 2).
        'both'    — lecciones primero, luego winners (máximo contexto).

    Compatibilidad backward: si use_memory=True y memory_mode='off',
    se trata como 'winners' para mantener comportamiento anterior.
    """

    screening_gates: dict[str, Any] = field(default_factory=dict)
    execution: dict[str, Any] | None = None

    @property
    def timeframes(self) -> list[str]:
        """Alias backward-compatible para código previo."""
        return self.trigger_timeframes

    @property
    def modules(self) -> list[str]:
        return list(self.indicator_filters.get("modules", []))

    @property
    def families(self) -> list[str] | None:
        return self.indicator_filters.get("families")

    @property
    def excludes(self) -> list[str]:
        return list(self.indicator_filters.get("exclude", []))

    @staticmethod
    def validate_excludes(indicator_filters: dict) -> list[str]:
        """`indicator_filters.exclude` must be a list of non-empty key patterns."""
        if "exclude" not in (indicator_filters or {}):
            return []
        value = indicator_filters["exclude"]
        if not isinstance(value, list) or not all(isinstance(p, str) and p.strip() for p in value):
            return ["indicator_filters.exclude debe ser una lista de patrones de claves no vacíos"]
        return []

    def validate(self) -> list[str]:
        """Valida la configuración para persistencia segura."""
        errors: list[str] = []
        errors.extend(self.validate_excludes(self.indicator_filters))
        if not self.run_id:
            errors.append("run_id vacío")
        if self.run_type != "llm":
            errors.append(f"run_type='{self.run_type}' inválido")
        if self.source not in ("cli", "web"):
            errors.append(f"source='{self.source}' inválido")
        from backend.generator.strategy_intent import STRATEGY_BRIEF_MAX_LENGTH
        if not self.strategy_brief.strip():
            errors.append("strategy_brief no puede estar vacío")
        elif len(self.strategy_brief) > STRATEGY_BRIEF_MAX_LENGTH:
            errors.append(
                f"strategy_brief no puede superar {STRATEGY_BRIEF_MAX_LENGTH} caracteres"
            )
        if self.direction not in ("LONG", "SHORT", "BOTH"):
            errors.append(f"direction='{self.direction}' inválido")
        if self.backtest_mode not in ("fast", "precise"):
            if self.backtest_mode == "full":
                errors.append(
                    "backtest_mode='full' RETIRADO (fail-loud, ver "
                    "BacktestReplay._setup_modules_full): instancia DepthModule "
                    "en wall-clock, no determinístico. Usa 'fast'/'precise' o "
                    "el motor Nautilus (Cribado/Replay Nautilus)."
                )
            else:
                errors.append(f"backtest_mode='{self.backtest_mode}' inválido")
        if self.sizing_mode not in ("fixed_usd", "pct_capital", "convergence"):
            errors.append(f"sizing_mode='{self.sizing_mode}' inválido")
        if self.sizing_mode == "fixed_usd" and self.leverage > 0:
            # El Replay Nautilus redondea la cantidad al paso del instrumento y
            # exige el minimo del venue; el Cribado no redondea. Un nocional por
            # debajo del minimo nunca opera en Replay, a ningun precio.
            amount = self.sizing_params.get(
                "fixed_usd_amount", self.sizing_params.get("fixed_usd", DEFAULT_FIXED_USD_AMOUNT)
            )
            try:
                notional = float(amount) * self.leverage
            except (TypeError, ValueError):
                notional = float("nan")
            # bool es subclase de int y un monto infinito "supera" cualquier minimo.
            if isinstance(amount, bool) or not math.isfinite(notional):
                notional = float("nan")
            if not notional >= MIN_OPERABLE_NOTIONAL_USDT:
                errors.append(
                    f"sizing fixed_usd: el nocional {notional:.2f} USDT (monto x leverage) queda por "
                    f"debajo del minimo operable de Binance ({MIN_OPERABLE_NOTIONAL_USDT:.2f} USDT); "
                    "el Replay Nautilus rechazaria todas las entradas. Subi el monto o el leverage."
                )
        if self.max_iterations < 1:
            errors.append("max_iterations debe ser >= 1")
        if self.initial_capital <= 0:
            errors.append("initial_capital debe ser > 0")
        if self.leverage <= 0:
            errors.append("leverage debe ser > 0")
        if not self.trigger_timeframes:
            errors.append("trigger_timeframes no puede estar vacío")
        if not self.indicator_filters.get("modules"):
            errors.append("indicator_filters.modules no puede estar vacío")
        # Validación de rango de fechas: date_from debe ser anterior a date_to.
        # Un rango inverso genera múltiples FAIL_BACKTEST y desperdicia tokens LLM.
        if self.date_from and self.date_to:
            try:
                from datetime import datetime as _dt
                _d0 = _dt.strptime(self.date_from, "%Y-%m-%d")
                _d1 = _dt.strptime(self.date_to, "%Y-%m-%d")
                if _d0 >= _d1:
                    errors.append(
                        f"Rango de fechas inválido: date_from ({self.date_from}) "
                        f"debe ser anterior a date_to ({self.date_to}). "
                        "Un rango inverso o nulo causa FAIL_BACKTEST en todas las iteraciones."
                    )
            except ValueError as exc:
                errors.append(f"Formato de fecha inválido: {exc}")
        elif not self.date_from:
            errors.append("date_from no puede estar vacío")
        elif not self.date_to:
            errors.append("date_to no puede estar vacío")
        return errors

    def to_db_dict(self) -> dict[str, Any]:
        """Serializa la config completa a un dict persistible."""
        return {
            "run_id": self.run_id,
            "run_type": self.run_type,
            "source": self.source,
            "strategy_brief": self.strategy_brief,
            "direction": self.direction,
            "trigger_timeframes": self.trigger_timeframes,
            "context_timeframes": self.context_timeframes,
            "backtest_mode": self.backtest_mode,
            "date_from": self.date_from,
            "date_to": self.date_to,
            **({"design_window": self.design_window, "holdout_window": self.holdout_window}
               if self.holdout_window is not None else {}),
            "max_iterations": self.max_iterations,
            "initial_capital": self.initial_capital,
            "leverage": self.leverage,
            "sizing_mode": self.sizing_mode,
            "sizing_params": self.sizing_params,
            "exit_constraints": self.exit_constraints,
            "fitness_targets": self.fitness_targets,
            **({"screening_gates": self.screening_gates} if self.screening_gates else {}),
            **({"execution": self.execution} if self.execution else {}),
            "indicator_filters": self.indicator_filters,
            **({"composition": self.composition} if self.composition is not None else {}),
            "catalog_snapshot": self.catalog_snapshot,
            "status": self.status,
            "best_fitness": self.best_fitness,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "slippage_pct": self.slippage_pct,
            "taker_fee": self.taker_fee,
            "maker_fee": self.maker_fee,
            "imbalance_warmup_days": self.imbalance_warmup_days,
            "label": self.label,
            "archetype": self.archetype,
            "enabled_archetypes": self.enabled_archetypes,
            "use_memory": self.use_memory,
            "memory_top_n": self.memory_top_n,
            "memory_mode": self.memory_mode,
        }

    @classmethod
    def from_db_row(cls, row: dict[str, Any]) -> "LLMRunConfig":
        """Reconstruye config desde una fila de DB tolerando DBs viejas."""
        config_json = row.get("config_json") or "{}"
        try:
            payload = json.loads(config_json) if isinstance(config_json, str) else dict(config_json)
        except Exception:
            payload = {}

        def _json_field(name: str, default: Any) -> Any:
            raw = row.get(name)
            if raw in (None, ""):
                return payload.get(name, default)
            if isinstance(raw, str):
                try:
                    return json.loads(raw)
                except Exception:
                    return payload.get(name, default)
            return raw

        def _field(name: str, default: Any) -> Any:
            value = row.get(name)
            if value not in (None, ""):
                return value
            return payload.get(name, default)

        return cls(
            run_id=_field("run_id", payload.get("run_id", "")),
            run_type=_field("run_type", "llm"),
            source=_field("source", "cli"),
            strategy_brief=str(payload.get("strategy_brief", "")),
            direction=_field("direction", "BOTH"),
            trigger_timeframes=_json_field("trigger_timeframes", payload.get("trigger_timeframes", payload.get("timeframes", ["5m", "15m", "1h"]))),
            context_timeframes=_json_field("context_timeframes", payload.get("context_timeframes", ["4h", "1D"])),
            backtest_mode=_field("backtest_mode", "fast"),
            date_from=_field("date_from", ""),
            date_to=_field("date_to", ""),
            design_window=payload.get("design_window"),
            holdout_window=payload.get("holdout_window"),
            max_iterations=int(_field("max_iterations", 25) or 25),
            initial_capital=float(_field("initial_capital", 10000.0) or 10000.0),
            leverage=int(_field("leverage", 10) or 10),
            sizing_mode=_field("sizing_mode", payload.get("sizing_mode", "fixed_usd")),
            sizing_params=_json_field("sizing_params", payload.get("sizing_params", {})),
            exit_constraints=_json_field("exit_constraints", payload.get("exit_constraints", {})),
            fitness_targets=_json_field("fitness_targets", payload.get("fitness_targets", {})),
            screening_gates=_json_field("screening_gates", payload.get("screening_gates", {})),
            execution=payload.get("execution"),
            indicator_filters=_json_field("indicator_filters", payload.get("indicator_filters", {})),
            composition=payload.get("composition"),
            catalog_snapshot=_json_field("catalog_snapshot", payload.get("catalog_snapshot", {})),
            status=_field("status", "in_progress"),
            best_fitness=float(_field("best_fitness", 0.0) or 0.0),
            passed_count=int(_field("passed_count", 0) or 0),
            failed_count=int(_field("failed_count", 0) or 0),
            created_at=_field("created_at", ""),
            updated_at=_field("updated_at", ""),
            slippage_pct=float(payload.get("slippage_pct", 0.01)),
            taker_fee=float(payload.get("taker_fee", 0.00055)),
            maker_fee=float(payload.get("maker_fee", 0.00020)),
            imbalance_warmup_days=int(payload.get("imbalance_warmup_days", 0) or 0),
            label=payload.get("label", ""),
            stop_reason=row.get("stop_reason") or payload.get("stop_reason"),
            archetype=_field("archetype", payload.get("archetype", None)) or None,
            enabled_archetypes=_json_field("enabled_archetypes", payload.get("enabled_archetypes")) or None,
            use_memory=bool(payload.get("use_memory", False)),
            memory_top_n=int(payload.get("memory_top_n", 5) or 5),
            memory_mode=str(payload.get("memory_mode", "off")),
        )
