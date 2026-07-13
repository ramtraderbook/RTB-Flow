"""
StrategyCombinator — Generador de estrategias para RTB-Flow v1.0

Genera estrategias como dicts Python (compatibles con el strategy_loader.py) a partir
de restricciones del usuario. Soporta dos modos:
  - Manual:  parsea un YAML string y retorna el dict
  - Auto:    genera combinaciones de indicadores respetando las restricciones

Stateless — no accede al IndicatorRegistry ni al backtester. Solo genera dicts.
"""

from __future__ import annotations

import random
from typing import Any

import yaml

from backend.generator.models import CombinatorConfig, ValidationResult
from backend.generator.nautilus_indicator_gate import is_cribado_supported


# ─── Tipo alias ──────────────────────────────────────────────────────────────

IndicatorEntry = dict[str, Any]
StrategyDict = dict[str, Any]


# ─── Catálogo de indicadores por rol (required / optional) ───────────────────
# role: "required"  — core signals that MUST be true (was P1 triggers)
# role: "optional"   — supporting signals, N of M (was P2/P3/context)

_REQUIRED_CATALOG_SUMMARY: list[dict[str, Any]] = [
    # ── orderflow ──
    {"name": "absorption_sell_count", "module": "orderflow", "direction": "LONG", "timeframes": ["5m", "15m"], "available_in": ["precise", "full"]},
    {"name": "level_rejection_long", "module": "orderflow", "direction": "LONG", "timeframes": [None], "available_in": ["precise", "full"]},
    {"name": "absorption_buy_count", "module": "orderflow", "direction": "SHORT", "timeframes": ["5m", "15m"], "available_in": ["precise", "full"]},
    {"name": "level_rejection_short", "module": "orderflow", "direction": "SHORT", "timeframes": [None], "available_in": ["precise", "full"]},
    {"name": "delta_current", "module": "orderflow", "direction": "BOTH", "timeframes": ["5m", "15m"], "available_in": ["fast", "precise", "full"]},
    {"name": "sweep_direction", "module": "orderflow", "direction": "BOTH", "timeframes": [None], "available_in": ["precise", "full"]},
    {"name": "aggressive_burst_detected", "module": "orderflow", "direction": "BOTH", "timeframes": [None], "available_in": ["precise", "full"]},
    # ── depth ──
    {"name": "dom_imbalance_pct", "module": "depth", "direction": "BOTH", "timeframes": [None], "available_in": ["full"]},
    # ── general: VWAP ──
    {"name": "price_above_vwap_session", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "vwap_session_tap", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    # ── general: Price Levels / Breakouts ──
    {"name": "price_high_daily_breakout", "module": "general", "direction": "LONG", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "price_low_daily_breakout", "module": "general", "direction": "SHORT", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "price_high_weekly_breakout", "module": "general", "direction": "LONG", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "price_low_weekly_breakout", "module": "general", "direction": "SHORT", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "price_high_monthly_breakout", "module": "general", "direction": "LONG", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "price_low_monthly_breakout", "module": "general", "direction": "SHORT", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    # ── general: Volume Analysis ──
    {"name": "volume_5m_unusual", "module": "general", "direction": "BOTH", "timeframes": ["5m"], "available_in": ["fast", "precise", "full"]},
    {"name": "volume_15m_unusual", "module": "general", "direction": "BOTH", "timeframes": ["15m"], "available_in": ["fast", "precise", "full"]},
    {"name": "volume_1h_unusual", "module": "general", "direction": "BOTH", "timeframes": ["1h"], "available_in": ["fast", "precise", "full"]},
    # ── general: Trade Activity ──
    {"name": "trades_5m_vol_divergence", "module": "general", "direction": "BOTH", "timeframes": ["5m"], "available_in": ["fast", "precise", "full"]},
    {"name": "trades_15m_vol_divergence", "module": "general", "direction": "BOTH", "timeframes": ["15m"], "available_in": ["fast", "precise", "full"]},
    {"name": "trades_5m_unusual", "module": "general", "direction": "BOTH", "timeframes": ["5m"], "available_in": ["fast", "precise", "full"]},
    {"name": "trades_15m_unusual", "module": "general", "direction": "BOTH", "timeframes": ["15m"], "available_in": ["fast", "precise", "full"]},
    # ── general: OI Divergence (dict types — dot notation) ──
    {"name": "oi_divergence.signal", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "oi_flush.detected", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    # ── general: Volume Profile ──
    {"name": "vpoc_4h_tap", "module": "general", "direction": "BOTH", "timeframes": ["4h"], "available_in": ["fast", "precise", "full"]},
    {"name": "naked_vpoc_daily_tap", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    {"name": "naked_vpoc_weekly_tap", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    # ── general: Net Positions (dict type — dot notation) ──
    {"name": "net_divergence.signal", "module": "general", "direction": "BOTH", "timeframes": [None], "available_in": ["fast", "precise", "full"]},
    # NOTE: Funding (funding_*) candidate stays removed (Module 3.0 audit):
    # the Nautilus FundingActor publishes None (seed seam never called) and
    # screening runs on Nautilus Cribado, so a generated condition on it is
    # silently dead. Re-add once the funding feed is wired. Net Positions
    # (net_*) was un-gated in net-positions-backtest-feed — the actor's feed
    # seam is now wired via NetPositionsActor's sim-time as-of cursor.
]


def _is_required_available(
    entry: dict, config: CombinatorConfig, direction: str
) -> bool:
    """Check if a required catalog entry passes the filter given config and direction.

    Mirrors _filter_catalog logic:
    - Module must be in config.modules
    - If module is depth, available_in is bypassed BUT the entry is still gated
      per-key via is_cribado_supported: only ported Cribado families
      (dom/walls/stacking/exhaustion, minus always-None keys) pass; unported
      depth families are dropped.
    - Otherwise, available_in must include backtest_mode
    - Timeframe must match (None = always passes)
    """
    if entry["module"] not in config.modules:
        return False

    if entry["module"] == "depth" and "depth" in config.modules:
        # Depth se pide explícito, PERO solo las familias porteadas a Cribado
        # (dom/walls/stacking/exhaustion) están realmente disponibles — las no
        # porteadas (pulling/spoofing/layering/flipping/...) publican None y eran
        # inyectadas igual por la premisa stale de Legacy ("retornan True"). Se
        # gatea por-key con la MISMA fuente de verdad que el gate de Cribado.
        if not is_cribado_supported(entry["module"], entry["name"]):
            return False
    elif config.backtest_mode not in entry["available_in"]:
        return False

    ind_tfs = entry.get("timeframes", [None])
    if ind_tfs != [None] and not any(tf in config.timeframes for tf in ind_tfs):
        return False

    if entry["direction"] not in ("BOTH", direction):
        return False

    return True


def validate_combinator_config(
    config: CombinatorConfig,
    catalog: list[IndicatorEntry] | None = None,
) -> ValidationResult:
    """Valida CombinatorConfig y retorna errores específicos si es inválida.

    Si se provee `catalog`, deriva los required indicators dinámicamente.
    Si no, usa _REQUIRED_CATALOG_SUMMARY como fallback.
    """
    errors: list[str] = []

    if not config.modules:
        errors.append("modules no puede estar vacío — selecciona al menos un módulo (orderflow, depth, general)")

    if config.num_indicators[0] < 1:
        errors.append(f"num_indicators min={config.num_indicators[0]} inválido — debe ser >= 1")

    if config.num_indicators[1] > 6:
        errors.append(f"num_indicators max={config.num_indicators[1]} excede el límite de 6 indicadores por estrategia")

    if config.num_indicators[0] > config.num_indicators[1]:
        errors.append(f"num_indicators ({config.num_indicators[0]}, {config.num_indicators[1]}) inválido — min no puede ser mayor que max")

    if config.num_indicators[0] > 5:
        errors.append(
            f"num_indicators min={config.num_indicators[0]} excede el límite de 5 indicadores "
            f"(1 required + 4 optional). Reduce num_indicators min a 4 o menos."
        )

    if config.direction not in ("LONG", "SHORT", "BOTH"):
        errors.append(f"direction='{config.direction}' inválido — valores válidos: LONG, SHORT, BOTH")

    if config.backtest_mode == "full":
        errors.append(
            "backtest_mode='full' RETIRADO — el modo full legacy corre el Módulo 3.2 Depth "
            "en wall-clock (no determinístico e infiel al contrato de fidelidad). Para señales "
            "de Depth usá el motor Nautilus (Cribado/Replay Nautilus, actores DOM/WALLS/STACKING/"
            "EXHAUSTION SCREENING-only) vía scripts/run_backtest_nautilus.py."
        )
    elif config.backtest_mode not in ("fast", "precise"):
        errors.append(f"backtest_mode='{config.backtest_mode}' inválido — valores válidos: fast, precise")

    if not config.timeframes:
        errors.append("timeframes no puede estar vacío — selecciona al menos un timeframe (1m, 5m, 15m, 1h, 4h)")

    # Derivar required summary del catálogo si se provee
    if catalog is not None:
        req_summary = [
            {"name": e["name"], "module": e["module"], "direction": e.get("direction", "BOTH"),
             "timeframes": e.get("timeframes", [None]), "available_in": e.get("available_in", [])}
            for e in catalog if e.get("role") == "required"
        ]
    else:
        req_summary = _REQUIRED_CATALOG_SUMMARY

    directions = ["LONG", "SHORT"] if config.direction == "BOTH" else [config.direction]
    for direction in directions:
        required_available = [
            e for e in req_summary
            if _is_required_available(e, config, direction)
        ]
        if not required_available:
            timeframe_str = ", ".join(config.timeframes) if config.timeframes else "ninguno"
            errors.append(
                f"No hay indicadores required disponibles para {direction} con timeframes=[{timeframe_str}] "
                f"en modo {config.backtest_mode} con módulos={config.modules}. "
                f"Timeframes recomendados: ['5m', '15m']. "
                f"(Si usás depth, solo las familias porteadas a Cribado "
                f"dom/walls/stacking/exhaustion están disponibles; backtest_mode='full' "
                f"legacy está RETIRADO.)"
            )

    return ValidationResult(is_valid=len(errors) == 0, errors=errors)


# ─── Clase principal ─────────────────────────────────────────────────────────


class StrategyCombinator:
    """Genera combinaciones de estrategias a partir del catálogo de indicadores."""

    def __init__(self) -> None:
        self._catalog: list[IndicatorEntry] = self._build_catalog()

    # ── Interfaz pública ──────────────────────────────────────────────────────

    def generate_manual(self, yaml_string: str) -> list[StrategyDict]:
        """Parsea un YAML de estrategia y lo retorna como lista de un dict.

        El YAML debe representar una única estrategia (dict raíz).
        """
        strategy = yaml.safe_load(yaml_string)
        if not isinstance(strategy, dict):
            raise ValueError(
                "El YAML debe ser un dict (estrategia única). "
                "Para múltiples estrategias usa una lista YAML y llama generate_manual por separado."
            )
        return [strategy]

    def generate_auto(self, config: CombinatorConfig) -> list[StrategyDict]:
        """Genera combinaciones de estrategias a partir de las restricciones del config.

        Algoritmo:
        1. Filtra el catálogo por módulos, available_in y timeframes.
        2. Separa en required (core) y optional (supporting) pools.
        3. Para cada dirección (LONG/SHORT/BOTH):
           - Para cada required disponible:
             * Genera combos de optionals (0-N) sin repetir familia.
             * Para cada combo × cada valor de SL → crea dict de estrategia.
        4. Trunca a config.max_strategies.
        """
        validation = validate_combinator_config(config, self._catalog)
        if not validation.is_valid:
            raise ValueError(f"Configuración inválida: {'; '.join(validation.errors)}")

        filtered = self._filter_catalog(config)

        directions = (
            ["LONG", "SHORT"] if config.direction == "BOTH" else [config.direction]
        )

        strategies: list[StrategyDict] = []
        sl_values = self._sl_values(config)
        tp1 = (config.tp1_range[0] + config.tp1_range[1]) / 2
        tp2 = (config.tp2_range[0] + config.tp2_range[1]) / 2
        max_hold = (config.max_hold_range[0] + config.max_hold_range[1]) // 2

        # Recolectar (direction, required_ind) e intercalar para variedad
        # Evita que LONG llene todas las slots antes que SHORT
        dir_required_pairs: list[tuple[str, IndicatorEntry]] = []
        direction_pools: list[list[tuple[str, IndicatorEntry]]] = []
        for direction in directions:
            pool = [(direction, ind) for ind in self._pool(filtered, "required", direction)]
            direction_pools.append(pool)

        # Round-robin entre direcciones para intercalar
        max_len = max(len(p) for p in direction_pools) if direction_pools else 0
        for i in range(max_len):
            for pool in direction_pools:
                if i < len(pool):
                    dir_required_pairs.append(pool[i])

        max_per_pair = max(1, config.max_strategies // max(1, len(dir_required_pairs)))

        for direction, required_ind in dir_required_pairs:
            if len(strategies) >= config.max_strategies:
                break

            optional_pool = self._pool_optional(filtered, direction)

            # num_indicators[0] = min total (required + optional)
            # num_indicators[1] = max total (required + optional)
            min_total = config.num_indicators[0]
            max_total = config.num_indicators[1]

            # Number of optionals to pair with this required
            # min optionals = max(0, min_total - 1) since we always have 1 required
            min_opt = max(0, min_total - 1)
            max_opt = max_total - 1  # max optionals given 1 required

            # Si el pool optional está vacío, forzar a generar con 0 optionals
            # para no bloquear completamente la generación
            if not optional_pool:
                min_opt = 0
                max_opt = 0

            pair_count = 0
            for num_opt in range(min_opt, max_opt + 1):
                # Generate combos of exactly num_opt optionals
                optional_combos = self._build_optional_combos(
                    required_ind, optional_pool, num_opt
                )
                for optional_inds in optional_combos:
                    all_indicators = [required_ind] + optional_inds
                    for sl in sl_values:
                        s = self._build_strategy_dict(
                            required_ind=required_ind,
                            optional_inds=optional_inds,
                            direction=direction,
                            config=config,
                            sl=sl,
                            tp1=tp1,
                            tp2=tp2,
                            max_hold=max_hold,
                            counter=len(strategies),
                        )
                        strategies.append(s)
                        pair_count += 1
                        if len(strategies) >= config.max_strategies:
                            return strategies
                        if pair_count >= max_per_pair:
                            break
                    if pair_count >= max_per_pair:
                        break
                if pair_count >= max_per_pair:
                    break

        return strategies

    # ── Helpers de filtrado ───────────────────────────────────────────────────

    def _filter_catalog(self, config: CombinatorConfig) -> list[IndicatorEntry]:
        """Retorna indicadores cuyo módulo y available_in coinciden con el config."""
        result = []
        for ind in self._catalog:
            if ind["module"] not in config.modules:
                continue
            # Depth: gatear SIEMPRE por-key contra el soporte de Cribado, con
            # independencia de available_in. Solo las familias porteadas
            # (dom/walls/stacking/exhaustion, menos las keys always-None) pasan; las
            # no porteadas publican None. Antes el gate estaba DENTRO de la rama
            # `backtest_mode not in available_in`, correcto hoy solo por coincidencia
            # (todas las entradas depth son available_in=["full"] y 'full' se rechaza
            # upstream) — frágil: una entrada depth con available_in=[precise] habría
            # bypasseado el gate. Ahora es incondicional, igual que _is_required_available.
            if ind["module"] == "depth":
                if not is_cribado_supported(ind["module"], ind["name"]):
                    continue
            # Verificar disponibilidad según backtest_mode (no-depth)
            elif config.backtest_mode not in ind["available_in"]:
                continue
            # Verificar que algún timeframe del indicador esté en los permitidos
            ind_tfs = ind.get("timeframes", [None])
            if ind_tfs == [None]:
                # Indicador realtime (sin TF) — siempre pasa
                pass
            elif not any(tf in config.timeframes for tf in ind_tfs):
                continue
            result.append(ind)
        return result

    def _pool(
        self,
        catalog: list[IndicatorEntry],
        role: str,
        direction: str,
    ) -> list[IndicatorEntry]:
        """Retorna indicadores del rol y dirección indicados."""
        return [
            ind for ind in catalog
            if ind["role"] == role
            and self._valid_for_direction(ind, direction)
        ]

    def _pool_optional(
        self,
        catalog: list[IndicatorEntry],
        direction: str,
    ) -> list[IndicatorEntry]:
        """Retorna todos los indicadores optional válidos para la dirección."""
        return [
            ind for ind in catalog
            if ind["role"] == "optional"
            and self._valid_for_direction(ind, direction)
        ]

    def _valid_for_direction(self, ind: IndicatorEntry, direction: str) -> bool:
        """True si el indicador es aplicable a la dirección dada."""
        ind_dir = ind.get("direction", "BOTH")
        return ind_dir in ("BOTH", direction)

    # ── Combinaciones de optionals ─────────────────────────────────────────────

    def _build_optional_combos(
        self,
        required_ind: IndicatorEntry,
        optional_pool: list[IndicatorEntry],
        num_optional: int,
    ) -> list[list[IndicatorEntry]]:
        """Genera listas de indicadores optional sin repetir familia.

        Devuelve combos de exactamente num_optional indicadores optional.
        Cada combo garantiza que ningún par de optionals comparte familia,
        y ninguno comparte familia con el required.
        """
        if num_optional == 0:
            return [[]]

        required_families = {required_ind["family"]}
        # Filtrar optionals que no compartan familia con el required
        cands = [i for i in optional_pool if i["family"] not in required_families]

        combos: list[list[IndicatorEntry]] = []

        if num_optional == 1:
            for ind in cands:
                combos.append([ind])

        elif num_optional == 2:
            for i, a in enumerate(cands):
                fam_a = required_families | {a["family"]}
                for b in cands[i + 1:]:
                    if b["family"] not in fam_a:
                        combos.append([a, b])

        elif num_optional == 3:
            for i, a in enumerate(cands):
                fam_a = required_families | {a["family"]}
                for j, b in enumerate(cands[i + 1:], i + 1):
                    if b["family"] in fam_a:
                        continue
                    fam_ab = fam_a | {b["family"]}
                    for c in cands[j + 1:]:
                        if c["family"] not in fam_ab:
                            combos.append([a, b, c])

        # Deduplicar por nombre
        seen: set[frozenset[str]] = set()
        unique: list[list[IndicatorEntry]] = []
        for combo in combos:
            key = frozenset(i["name"] for i in combo)
            if key not in seen:
                seen.add(key)
                unique.append(combo)

        return unique

    # ── Construcción del dict de estrategia ───────────────────────────────────

    def _build_strategy_dict(
        self,
        required_ind: IndicatorEntry,
        optional_inds: list[IndicatorEntry],
        direction: str,
        config: CombinatorConfig,
        sl: float,
        tp1: float,
        tp2: float,
        max_hold: int,
        counter: int,
    ) -> StrategyDict:
        """Construye el dict completo de estrategia compatible con strategy_loader."""
        required_conditions, optional_conditions = self._build_conditions(
            required_ind, optional_inds, direction, config.timeframes
        )

        name = self._generate_name(required_ind, optional_inds, direction, sl, counter)
        all_indicators = [required_ind] + optional_inds
        modules_used = sorted({ind["module"] for ind in all_indicators})
        tags = ["auto"] + modules_used + (
            ["scalping"] if max_hold <= 1800 else ["intraday"]
        )

        # TP config
        if config.tp_type == "rr_ratio":
            tp_dict = {
                "take_profit": {"type": "rr_ratio", "value": round(tp1, 2)},
                "take_profit_2": {"type": "rr_ratio", "value": round(tp2, 2)},
            }
        else:
            tp_dict = {
                "take_profit": {"type": "fixed_pct", "value": round(sl * tp1, 3)},
                "take_profit_2": {"type": "fixed_pct", "value": round(sl * tp2, 3)},
            }

        # Trailing config
        trailing: dict[str, Any] = {
            "enabled": config.trailing_enabled,
            "type": config.trailing_type,
        }
        if config.trailing_type == "structure":
            trailing["activation_rr"] = 1.0
            trailing["use_vpoc"] = True
            trailing["use_swing"] = True
            trailing["offset_pct"] = 0.05
        elif config.trailing_type == "breakeven":
            trailing["activation_rr"] = 0.8
        else:  # percentage
            trailing["activation_rr"] = 1.0
            trailing["offset_pct"] = 0.1

        indicator_abbrev = "+".join(ind["name"][:8] for ind in all_indicators)

        # min_required for optional block: at least 1 if there are optionals
        min_required_opt = 1 if optional_inds else 0

        return {
            "name": name,
            "version": "auto_v1",
            "description": f"Auto-generated: {indicator_abbrev} {direction}",
            "direction": direction,
            "enabled": True,
            "primary_timeframe": _pick_primary_tf(all_indicators),
            "cooldown_seconds": 300,
            "max_daily_trades": 10,
            "allowed_market_modes": list(config.allowed_market_modes),
            "required_conditions": required_conditions,
            "optional_conditions": {
                "min_required": min_required_opt,
                "conditions": optional_conditions,
            },
            "exit_conditions": [],
            "stop_loss": {"type": "fixed_pct", "value": sl},
            **tp_dict,
            "position_size": _build_position_size_dict(config),
            "exit_config": {
                "trailing": trailing,
                "tp1_close_pct": 50,
                # L-1: la key correcta que lee strategy_loader es
                # 'context_invalidation' (antes emitía 'exit_on_context_invalidation',
                # que el loader NUNCA lee → knob muerto; el comportamiento coincidía
                # por el default True, pero el combinator no controlaba nada).
                "context_invalidation": True,
                "max_hold_seconds": max_hold,
                "exit_on_exhaustion": False,
            },
            "tags": tags,
        }

    def _build_conditions(
        self,
        required_ind: IndicatorEntry,
        optional_inds: list[IndicatorEntry],
        direction: str,
        config_tframes: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Construye las listas de required_conditions y optional_conditions.

        Returns (required_conditions, optional_conditions).
        No incluye weight ni layer en ningún condition dict.
        """
        # _condition_from_ind ahora devuelve una LISTA (condición primaria +
        # prerequisitos emparejados). Se aplanan acá.
        required_conds = self._condition_from_ind(required_ind, direction, config_tframes)
        optional_conds: list[dict[str, Any]] = []
        for ind in optional_inds:
            optional_conds.extend(self._condition_from_ind(ind, direction, config_tframes))
        return (required_conds, optional_conds)

    def _condition_from_ind(
        self,
        ind: IndicatorEntry,
        direction: str,
        config_tframes: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Construye la condición desde un indicador del catálogo.

        Devuelve una LISTA de UN solo elemento: la condición PRIMARIA del
        indicador (con su valor direccional). El bug original (M-3) devolvía
        SOLO el prerequisito emparejado y descartaba la dirección — p.ej.
        `sweep_direction` emitía solo `sweep_detected == True` y nunca
        `sweep_direction == UP/DOWN`, dejando LONG y SHORT idénticos.

        `paired_conditions` YA NO se honra: el único caso (sweep_direction) tiene
        un prerequisito REDUNDANTE (sweep_direction es None sin sweep activo → su
        valor UP/DOWN ya implica el sweep) que además es un trigger cuya inclusión
        como 2ª required rompería R01/R02. Devuelve lista por si un futuro
        indicador necesita emitir varias condiciones sin prerequisitos-trigger.

        No añade weight ni layer. Si config_tframes se provee, selecciona el
        primer TF del indicador que coincida con los timeframes del config.
        """
        # Determinar operador y threshold según dirección (condición PRIMARIA)
        op = ind.get("operator_per_direction", {}).get(direction, ind["operator"])
        thresholds = ind["thresholds"].get(direction) or ind["thresholds"].get("BOTH", [])
        value = thresholds[0] if thresholds else None

        # Seleccionar timeframe: preferir uno que esté en config_tframes
        tfs = ind.get("timeframes", [None])
        if config_tframes and tfs != [None]:
            tf = next((t for t in tfs if t in config_tframes), tfs[0])
        else:
            tf = tfs[0]  # None = realtime (no se añade al YAML)

        primary: dict[str, Any] = {
            "module": ind["module"],
            "indicator": ind["name"],
            "operator": op,
            "value": value,
            "description": ind.get("description_template", ind["name"]),
        }
        if tf is not None:
            primary["timeframe"] = tf

        # Solo la condición PRIMARIA direccional. El bug original (M-3) emitía SOLO
        # el prerequisito emparejado (sweep_detected==True) y descartaba la dirección
        # → LONG/SHORT idénticos. Ahora se emite la dirección (sweep_direction==UP/DOWN).
        # El prerequisito NO se re-emite: para sweep_direction es REDUNDANTE
        # (backend_nautilus/.../sweep.py: `sweep_direction = direction if active else None`
        # → sweep_direction=="UP" YA implica un sweep activo) y además sweep_detected
        # es role_hint=trigger: agregarlo como 2ª required_condition violaría R01
        # (trigger mezclado) y R02 (misma family/horizon), rompiendo la estrategia.
        return [primary]

    # ── Naming ────────────────────────────────────────────────────────────────

    def _generate_name(
        self,
        required_ind: IndicatorEntry,
        optional_inds: list[IndicatorEntry],
        direction: str,
        sl: float,
        counter: int,
    ) -> str:
        """Genera un nombre único y legible para la estrategia."""
        all_inds = [required_ind] + optional_inds
        abbrev = "_".join(ind["name"][:6] for ind in all_inds)
        sl_str = str(sl).replace(".", "")
        return f"auto_{abbrev}_{direction[:1]}_{sl_str}_{counter:04d}"

    # ── Grid de SL ────────────────────────────────────────────────────────────

    def _sl_values(self, config: CombinatorConfig) -> list[float]:
        """Genera la lista de valores de SL en el rango configurado."""
        lo, hi = config.sl_range
        step = config.sl_step
        values: list[float] = []
        v = lo
        while v <= hi + 1e-9:
            values.append(round(v, 4))
            v = round(v + step, 4)
        return values

    # ── Catálogo ──────────────────────────────────────────────────────────────

    @staticmethod
    def _build_general_catalog() -> list[IndicatorEntry]:
        """Genera catálogo completo de indicadores del módulo general.

        Todos los indicadores del GeneralModule están disponibles como
        required u optional. Bool/str → required o optional. Float/int → optional.
        Dict → required con dot-notation para subcampos.

        Timeframes se expanden dinámicamente: volume_5m → 5m, 15m, 1h, 4h, 1D.
        """
        catalog: list[IndicatorEntry] = []
        tfs = ["5m", "15m", "1h", "4h", "1D"]
        periods = ["daily", "weekly", "monthly", "quarterly", "semiannual", "annual"]
        all_available = ["fast", "precise", "full"]

        def _add(name, data_type, operator, thresholds, role, timeframes, family, direction, desc):
            entry: dict[str, Any] = {
                "name": name, "module": "general", "data_type": data_type,
                "operator": operator, "thresholds": thresholds, "role": role,
                "timeframes": timeframes, "available_in": all_available,
                "family": family, "direction": direction,
                "description_template": desc,
            }
            catalog.append(entry)

        # ══ VWAP Sesión ═══════════════════════════════════════════════════════
        _add("price_above_vwap_session", "bool", "==",
             {"LONG": [True], "SHORT": [False]}, "required", [None],
             "vwap_ses", "BOTH", "precio_vs_vwap_sesion")
        _add("vwap_session_tap", "bool", "==",
             {"LONG": [True], "SHORT": [True]}, "required", [None],
             "vwap_ses", "BOTH", "precio_toca_vwap_sesion")
        _add("vwap_session_position", "str", "==",
             {"LONG": ["ABOVE"], "SHORT": ["BELOW"]}, "optional", [None],
             "vwap_ses_pos", "BOTH", "vwap_sesion_posicion")
        # VWAP SD taps
        for sd in ["1sd", "2sd"]:
            for side in ["upper", "lower"]:
                _add(f"vwap_session_{sd}_{side}_tap", "bool", "==",
                     {"LONG": [True], "SHORT": [True]}, "optional", [None],
                     "vwap_sd", "BOTH", f"vwap_{sd}_{side}_tap")

        # ══ VWAP Multiperiodo ═════════════════════════════════════════════════
        for period in ["weekly", "monthly", "semiannual", "annual"]:
            _add(f"vwap_{period}_position", "str", "==",
                 {"LONG": ["ABOVE"], "SHORT": ["BELOW"]}, "optional", [None],
                 "vwap_multi", "BOTH", f"vwap_{period}_posicion")
            _add(f"vwap_{period}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "vwap_multi", "BOTH", f"precio_toca_vwap_{period}")
            for sd in ["1sd", "2sd"]:
                for side in ["upper", "lower"]:
                    _add(f"vwap_{period}_{sd}_{side}_tap", "bool", "==",
                         {"LONG": [True], "SHORT": [True]}, "optional", [None],
                         "vwap_multi_sd", "BOTH", f"vwap_{period}_{sd}_{side}_tap")

        # ══ Volume Analyzer (por TF) ══════════════════════════════════════════
        for tf in tfs:
            _add(f"volume_{tf}_unusual", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "required", [tf],
                 "vol_unusual", "BOTH", f"volumen_anomalo_{tf}")
            _add(f"volume_{tf}_regime", "str", "==",
                 {"LONG": ["EXPLOSIVE", "HIGH"], "SHORT": ["EXPLOSIVE", "HIGH"]},
                 "optional", [tf], "vol_regime", "BOTH", f"volumen_regime_{tf}")
            _add(f"volume_{tf}_increasing", "str", "==",
                 {"LONG": ["SURGE", "RISING"], "SHORT": ["SURGE", "RISING"]},
                 "optional", [tf], "vol_trend", "BOTH", f"volumen_creciente_{tf}")
            # Numeric → optional con thresholds
            _add(f"volume_{tf}_zscore", "float", ">",
                 {"LONG": [1.0, 1.5, 2.0], "SHORT": [1.0, 1.5, 2.0]},
                 "optional", [tf], "vol_z", "BOTH", f"volumen_zscore_{tf}")
            _add(f"volume_{tf}_percentile", "int", ">=",
                 {"LONG": [75, 85, 95], "SHORT": [75, 85, 95]},
                 "optional", [tf], "vol_pct", "BOTH", f"volumen_percentil_{tf}")

        # ══ Trade Activity (por TF) ═══════════════════════════════════════════
        for tf in tfs:
            _add(f"trades_{tf}_vol_divergence", "str", "==",
                 {"LONG": ["WHALE"], "SHORT": ["WHALE"]}, "required", [tf],
                 "trades_div", "BOTH", f"divergencia_whale_{tf}")
            _add(f"trades_{tf}_unusual", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "required", [tf],
                 "trades_unusual", "BOTH", f"trades_anomalo_{tf}")
            _add(f"trades_{tf}_regime", "str", "==",
                 {"LONG": ["FRENZY", "ACTIVE"], "SHORT": ["FRENZY", "ACTIVE"]},
                 "optional", [tf], "trades_regime", "BOTH", f"trades_regime_{tf}")
            _add(f"trades_{tf}_increasing", "str", "==",
                 {"LONG": ["SURGE", "RISING"], "SHORT": ["SURGE", "RISING"]},
                 "optional", [tf], "trades_trend", "BOTH", f"trades_creciente_{tf}")
            _add(f"trades_{tf}_zscore", "float", ">",
                 {"LONG": [1.0, 1.5, 2.0], "SHORT": [1.0, 1.5, 2.0]},
                 "optional", [tf], "trades_z", "BOTH", f"trades_zscore_{tf}")
            _add(f"trades_{tf}_percentile", "int", ">=",
                 {"LONG": [75, 85, 95], "SHORT": [75, 85, 95]},
                 "optional", [tf], "trades_pct", "BOTH", f"trades_percentil_{tf}")

        # ══ Open Interest ═════════════════════════════════════════════════════
        _add("oi_divergence.signal", "string", "==",
             {"LONG": ["TREND_CONFIRM", "CAPITULATION"],
              "SHORT": ["SHORT_SQUEEZE_RISK", "SHORT_COVERING"]},
             "required", [None], "oi_div", "BOTH", "oi_divergencia_vs_precio")
        _add("oi_flush.detected", "bool", "==",
             {"LONG": [True], "SHORT": [True]}, "required", [None],
             "oi_flush", "BOTH", "liquidaciones_masivas")
        _add("oi_trend_1h", "str", "==",
             {"LONG": ["rising"], "SHORT": ["falling"]}, "optional", [None],
             "oi_trend", "BOTH", "oi_trend_1h")
        _add("oi_trend_4h", "str", "==",
             {"LONG": ["rising"], "SHORT": ["falling"]}, "optional", [None],
             "oi_trend", "BOTH", "oi_trend_4h")
        _add("oi_change_1h_pct", "float", ">",
             {"LONG": [0.5, 1.0, 2.0], "SHORT": [0.5, 1.0, 2.0]},
             "optional", [None], "oi_change", "BOTH", "oi_cambio_1h_pct")
        _add("oi_percentile_24h", "float", ">=",
             {"LONG": [75, 90], "SHORT": [75, 90]}, "optional", [None],
             "oi_pct", "BOTH", "oi_percentil_24h")
        _add("oi_percentile_week", "float", ">=",
             {"LONG": [75, 90], "SHORT": [75, 90]}, "optional", [None],
             "oi_pct_w", "BOTH", "oi_percentil_semanal")

        # ══ Net Positions ═════════════════════════════════════════════════════
        _add("net_divergence.signal", "string", "==",
             {"LONG": ["WHALES_BUYING_DIP", "TREND_CONFIRM"],
              "SHORT": ["WHALES_SELLING_PUMP"]},
             "required", [None], "net_div", "BOTH", "divergencia_smart_money")
        _add("net_trend_1h", "str", "==",
             {"LONG": ["rising"], "SHORT": ["falling"]}, "optional", [None],
             "net_trend", "BOTH", "smart_money_trend_1h")
        _add("net_trend_4h", "str", "==",
             {"LONG": ["rising"], "SHORT": ["falling"]}, "optional", [None],
             "net_trend", "BOTH", "smart_money_trend_4h")
        _add("net_ls_ratio", "float", ">",
             {"LONG": [1.0, 1.2, 1.5], "SHORT": [1.0, 1.2, 1.5]},
             "optional", [None], "net_ratio", "BOTH", "ratio_ls_top_traders")
        _add("net_percentile_7d", "float", ">=",
             {"LONG": [75, 90], "SHORT": [75, 90]}, "optional", [None],
             "net_pct", "BOTH", "net_percentil_7d")

        # ══ Price Levels — Breakouts ══════════════════════════════════════════
        for period in periods:
            _add(f"price_high_{period}_breakout", "bool", "==",
                 {"LONG": [True]}, "required", [None],
                 "breakout", "LONG", f"breakout_{period}_alcista")
            _add(f"price_low_{period}_breakout", "bool", "==",
                 {"SHORT": [True]}, "required", [None],
                 "breakout", "SHORT", f"breakout_{period}_bajista")
            _add(f"price_high_{period}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "price_tap", "BOTH", f"precio_toca_high_{period}")
            _add(f"price_low_{period}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "price_tap", "BOTH", f"precio_toca_low_{period}")
            _add(f"price_high_{period}_breakout_false", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "false_bo", "BOTH", f"false_breakout_high_{period}")
            _add(f"price_low_{period}_breakout_false", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "false_bo", "BOTH", f"false_breakout_low_{period}")

        # ══ Volume Profile ════════════════════════════════════════════════════
        # Todos usan timeframes=[None] (realtime) porque son price taps,
        # no dependen de klines TF específicos. 1W/1M/6M/1Y no son TFs válidos en config.
        vp_tfs = ["4h", "1D", "1W", "1M", "6M", "1Y"]
        for tf in vp_tfs:
            _add(f"vpoc_{tf}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "required", [None],
                 "vp_tap", "BOTH", f"precio_toca_vpoc_{tf}")
            _add(f"vah_{tf}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "vah_tap", "BOTH", f"precio_toca_vah_{tf}")
            _add(f"val_{tf}_tap", "bool", "==",
                 {"LONG": [True], "SHORT": [True]}, "optional", [None],
                 "val_tap", "BOTH", f"precio_toca_val_{tf}")
            _add(f"vpoc_{tf}_position", "str", "==",
                 {"LONG": ["ABOVE"], "SHORT": ["BELOW"]}, "optional", [None],
                 "vp_pos", "BOTH", f"precio_vs_vpoc_{tf}")
            _add(f"vah_{tf}_position", "str", "==",
                 {"LONG": ["ABOVE"], "SHORT": ["BELOW"]}, "optional", [None],
                 "vah_pos", "BOTH", f"precio_vs_vah_{tf}")
            _add(f"val_{tf}_position", "str", "==",
                 {"LONG": ["ABOVE"], "SHORT": ["BELOW"]}, "optional", [None],
                 "val_pos", "BOTH", f"precio_vs_val_{tf}")

        # Naked VPOCs
        _add("naked_vpoc_daily_tap", "bool", "==",
             {"LONG": [True], "SHORT": [True]}, "required", [None],
             "naked_vp", "BOTH", "naked_vpoc_diario_tocado")
        _add("naked_vpoc_weekly_tap", "bool", "==",
             {"LONG": [True], "SHORT": [True]}, "required", [None],
             "naked_vp", "BOTH", "naked_vpoc_semanal_tocado")
        _add("naked_vpoc_monthly_tap", "bool", "==",
             {"LONG": [True], "SHORT": [True]}, "optional", [None],
             "naked_vp", "BOTH", "naked_vpoc_mensual_tocado")

        # ══ Funding ═══════════════════════════════════════════════════════════
        # REMOVED (Module 3.0 audit): funding_* keys publish None in canonical
        # Nautilus (FundingActor feed seam never called) → silently dead.

        return catalog

    def _build_catalog(self) -> list[IndicatorEntry]:
        """Catálogo completo de indicadores.

        Cada entrada tiene:
          name               — nombre base en el registry (sin sufijo TF)
          module             — módulo del registry (orderflow / depth / general)
          data_type          — tipo de dato retornado
          operator           — operador por defecto para la condición YAML
          operator_per_dir   — operadores específicos por dirección (opcional)
          thresholds         — {LONG: [...], SHORT: [...], BOTH: [...]} thresholds candidatos
          role               — "required" (core signal) | "optional" (supporting)
          timeframes         — [None] = realtime, o lista de TFs válidos
          available_in       — modos de backtest donde funciona correctamente
          family             — grupo para evitar redundancia intra-estrategia
          direction          — LONG / SHORT / BOTH
          description_template— texto para el campo 'description' en el YAML
          (nota: `paired_conditions` fue RETIRADO — _condition_from_ind ya no lo
          honra; ver su docstring para el porqué.)
        """
        catalog: list[IndicatorEntry] = []

        # ══ REQUIRED (was P1 triggers — core signals that MUST be true) ════════

        # Required-A · Absorción agresiva en tape
        catalog.append({
            "name": "absorption_sell_count",
            "module": "orderflow",
            "data_type": "int",
            "operator": ">=",
            "thresholds": {"LONG": [2, 3]},
            "role": "required",
            "timeframes": ["5m", "15m"],
            "available_in": ["precise", "full"],
            "family": "absorption",
            "direction": "LONG",
            "description_template": "absorcion_vendedora_tape_activa",
        })

        catalog.append({
            "name": "absorption_buy_count",
            "module": "orderflow",
            "data_type": "int",
            "operator": ">=",
            "thresholds": {"SHORT": [2, 3]},
            "role": "required",
            "timeframes": ["5m", "15m"],
            "available_in": ["precise", "full"],
            "family": "absorption",
            "direction": "SHORT",
            "description_template": "absorcion_compradora_tape_activa",
        })

        # Required-B · DOM imbalance extremo (depth — solo full)
        catalog.append({
            "name": "dom_imbalance_pct",
            "module": "depth",
            "data_type": "float",
            "operator": ">",
            "operator_per_direction": {"LONG": ">", "SHORT": "<"},
            "thresholds": {"LONG": [40, 50, 60], "SHORT": [-60, -50, -40]},
            "role": "required",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "dom",
            "direction": "BOTH",
            "description_template": "dom_imbalance_extremo",
        })

        # Required-C · Delta spike en barra activa
        catalog.append({
            "name": "delta_current",
            "module": "orderflow",
            "data_type": "float",
            "operator": ">",
            "operator_per_direction": {"LONG": ">", "SHORT": "<"},
            "thresholds": {"LONG": [50, 100, 200], "SHORT": [-200, -100, -50]},
            "role": "required",
            "timeframes": ["5m", "15m"],
            "available_in": ["fast", "precise", "full"],
            "family": "delta",
            "direction": "BOTH",
            "description_template": "delta_actual_alineado",
        })

        # Required-D · Rechazo de nivel clave con volumen (composite)
        catalog.append({
            "name": "level_rejection_long",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "required",
            "timeframes": [None],
            "available_in": ["precise", "full"],
            "family": "level_rejection",
            "direction": "LONG",
            "description_template": "rechazo_nivel_clave_long",
        })

        catalog.append({
            "name": "level_rejection_short",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "required",
            "timeframes": [None],
            "available_in": ["precise", "full"],
            "family": "level_rejection",
            "direction": "SHORT",
            "description_template": "rechazo_nivel_clave_short",
        })

        # Required-E · Sweep de liquidez resuelto en dirección del trade
        catalog.append({
            "name": "sweep_direction",
            "module": "orderflow",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["UP"], "SHORT": ["DOWN"]},
            "role": "required",
            "timeframes": [None],
            "available_in": ["precise", "full"],
            "family": "sweep",
            "direction": "BOTH",
            "description_template": "sweep_direccion_alineada",
            # (Ya NO se usa `paired_conditions`: sweep_direction es None sin sweep
            # activo — sweep_direction=="UP" ya implica sweep_detected — y agregarlo
            # como 2ª required rompería R01/R02. Ver _condition_from_ind.)
        })

        # Required-F · Burst agresivo súbito (tape event)
        catalog.append({
            "name": "aggressive_burst_detected",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True], "SHORT": [True]},
            "role": "required",
            "timeframes": [None],
            "available_in": ["precise", "full"],
            "family": "aggressive",
            "direction": "BOTH",
            "description_template": "burst_agresivo_detectado",
        })


        # ══ OPTIONAL (was P2/P3/context — supporting signals, N of M) ════════

        # Optional-A · Wall proximity
        catalog.append({
            "name": "nearest_bid_wall",
            "module": "depth",
            "data_type": "float_or_null",
            "operator": "!=",
            "thresholds": {"LONG": [None]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "walls",
            "direction": "LONG",
            "description_template": "bid_wall_soporte_existe",
        })

        catalog.append({
            "name": "nearest_ask_wall",
            "module": "depth",
            "data_type": "float_or_null",
            "operator": "!=",
            "thresholds": {"SHORT": [None]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "walls",
            "direction": "SHORT",
            "description_template": "ask_wall_resistencia_existe",
        })

        # Optional-B · CVD micro divergencia
        catalog.append({
            "name": "cvd_divergence",
            "module": "orderflow",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BULLISH"], "SHORT": ["BEARISH"]},
            "role": "optional",
            "timeframes": ["5m", "15m"],
            "available_in": ["fast", "precise", "full"],
            "family": "cvd",
            "direction": "BOTH",
            "description_template": "cvd_divergencia_alineada",
        })

        # Optional-C · OI position flow
        catalog.append({
            "name": "oi_longs_entering",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "optional",
            "timeframes": ["1h"],
            "available_in": ["fast", "precise", "full"],
            "family": "oi",
            "direction": "LONG",
            "description_template": "oi_longs_entrando_1h",
        })

        catalog.append({
            "name": "oi_shorts_entering",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "optional",
            "timeframes": ["1h"],
            "available_in": ["fast", "precise", "full"],
            "family": "oi",
            "direction": "SHORT",
            "description_template": "oi_shorts_entrando_1h",
        })

        # Optional-D · Stacking / Pulling
        catalog.append({
            "name": "stacking_direction_signal",
            "module": "depth",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BULLISH"], "SHORT": ["BEARISH"]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "stacking",
            "direction": "BOTH",
            "description_template": "stacking_alineado_con_tesis",
        })

        catalog.append({
            "name": "pulling_direction_signal",
            "module": "depth",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BULLISH"], "SHORT": ["BEARISH"]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "pulling",
            "direction": "BOTH",
            "description_template": "pulling_alineado_con_tesis",
        })

        # Optional-E · Aggressive flow dominante
        catalog.append({
            "name": "aggressive_whale_dominance",
            "module": "orderflow",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BUY"], "SHORT": ["SELL"]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["precise", "full"],
            "family": "aggressive",
            "direction": "BOTH",
            "description_template": "whale_dominance_alineado",
        })

        # Optional-F · Pay Up / Pay Down
        catalog.append({
            "name": "pay_up_detected",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "pay_movement",
            "direction": "LONG",
            "description_template": "pay_up_urgencia_compradora",
        })

        catalog.append({
            "name": "pay_down_detected",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "pay_movement",
            "direction": "SHORT",
            "description_template": "pay_down_urgencia_vendedora",
        })

        # Optional-G · Delta dominance
        catalog.append({
            "name": "delta_dominance",
            "module": "orderflow",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BUYERS"], "SHORT": ["SELLERS"]},
            "role": "optional",
            "timeframes": ["5m", "15m"],
            "available_in": ["fast", "precise", "full"],
            "family": "delta",
            "direction": "BOTH",
            "description_template": "delta_dominance_alineado",
        })

        # Optional-H · Flipping de muro
        catalog.append({
            "name": "flipping_detected",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True], "SHORT": [True]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "walls",
            "direction": "BOTH",
            "description_template": "flip_de_muro_detectado",
        })

        # Optional-I · Sat on bid / offer
        catalog.append({
            "name": "sat_on_bid",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "absorption_passive",
            "direction": "LONG",
            "description_template": "saturacion_pasiva_en_bid",
        })

        catalog.append({
            "name": "sat_on_offer",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "absorption_passive",
            "direction": "SHORT",
            "description_template": "saturacion_pasiva_en_offer",
        })

        # Optional-J · Spoofing detectado (filtro negativo)
        catalog.append({
            "name": "spoofing_detected",
            "module": "depth",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [False], "SHORT": [False]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "spoofing",
            "direction": "BOTH",
            "description_template": "sin_spoofing_en_dom",
        })

        # Optional-K · Liquidaciones recientes
        catalog.append({
            "name": "liq_above_avg",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True], "SHORT": [True]},
            "role": "optional",
            "timeframes": ["5m"],
            "available_in": ["precise", "full"],
            "family": "liquidations",
            "direction": "BOTH",
            "description_template": "liquidaciones_sobre_promedio",
        })

        # Optional-M · Señal de agotamiento
        catalog.append({
            "name": "exhaustion_signal",
            "module": "depth",
            "data_type": "string",
            "operator": "!=",
            "thresholds": {"LONG": ["NONE"], "SHORT": ["NONE"]},
            "role": "optional",
            "timeframes": [None],
            "available_in": ["full"],
            "family": "exhaustion",
            "direction": "BOTH",
            "description_template": "senal_agotamiento_activa",
        })

        # Optional-N · Delta ratio 24 bars (context)
        catalog.append({
            "name": "delta_ratio_24bars",
            "module": "orderflow",
            "data_type": "float",
            "operator": ">",
            "operator_per_direction": {"LONG": ">", "SHORT": "<"},
            "thresholds": {"LONG": [0], "SHORT": [0]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "delta",
            "direction": "BOTH",
            "description_template": "delta_ratio_24bars_alineado",
        })

        # Optional-O · OI alignment
        catalog.append({
            "name": "oi_alignment",
            "module": "orderflow",
            "data_type": "string",
            "operator": "==",
            "thresholds": {"LONG": ["BULLISH"], "SHORT": ["BEARISH"]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "oi",
            "direction": "BOTH",
            "description_template": "oi_alineado_4h",
        })

        # Optional-P · Absorption sell cluster
        catalog.append({
            "name": "absorption_sell_cluster",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "absorption",
            "direction": "LONG",
            "description_template": "cluster_absorcion_vendedora_4h",
        })

        catalog.append({
            "name": "absorption_buy_cluster",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "absorption",
            "direction": "SHORT",
            "description_template": "cluster_absorcion_compradora_4h",
        })

        # Optional-Q · Trapped longs/shorts
        catalog.append({
            "name": "trapped_longs_active",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"SHORT": [True]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "trapped",
            "direction": "SHORT",
            "description_template": "longs_atrapados_4h",
        })

        catalog.append({
            "name": "trapped_shorts_active",
            "module": "orderflow",
            "data_type": "bool",
            "operator": "==",
            "thresholds": {"LONG": [True]},
            "role": "optional",
            "timeframes": ["4h"],
            "available_in": ["fast", "precise", "full"],
            "family": "trapped",
            "direction": "LONG",
            "description_template": "shorts_atrapados_4h",
        })

        # Agregar todos los indicadores del modulo general (dinamico)
        catalog.extend(self._build_general_catalog())

        return catalog


# ─── Funciones auxiliares ─────────────────────────────────────────────────────


def _pick_primary_tf(indicators: list[IndicatorEntry]) -> str:
    """Devuelve el timeframe primario más bajo entre los indicadores seleccionados."""
    priority = {"5m": 1, "15m": 2, "1h": 3, "4h": 4, "1D": 5}
    tfs = [
        tf
        for ind in indicators
        for tf in ind.get("timeframes", [None])
        if tf is not None
    ]
    if not tfs:
        return "5m"
    return min(tfs, key=lambda t: priority.get(t, 99))


def _build_position_size_dict(config: "CombinatorConfig") -> dict:
    """Construye el bloque position_size para el YAML de estrategia generada."""
    sizing_mode = getattr(config, "sizing_mode", "convergence")
    if sizing_mode == "fixed_usd":
        return {
            "sizing_mode": "fixed_usd",
            "fixed_usd_amount": float(getattr(config, "fixed_usd_amount", 100.0)),
        }
    # convergence (default)
    return {
        "sizing_mode": "convergence",
        "base_pct": float(getattr(config, "base_pct", 1.0)),
        "per_extra_optional": float(getattr(config, "per_extra_optional", 0.25)),
        "max_pct": float(getattr(config, "max_pct", 2.5)),
    }


# ─── Test rápido ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    import os

    # Añadir raíz del proyecto al path para importar models
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

    from backend.generator.models import CombinatorConfig  # noqa: E402

    print("=" * 60)
    print("StrategyCombinator - Test de generacion automatica")
    print("=" * 60)

    combinator = StrategyCombinator()

    # Config: orderflow only, 2 indicadores, LONG, 5 estrategias
    config = CombinatorConfig(
        modules=["orderflow", "general"],
        num_indicators=(2, 2),
        direction="LONG",
        timeframes=["5m", "1h"],
        allowed_market_modes=["TRENDING_BULLISH", "RANGE"],
        backtest_mode="precise",
        sl_range=(0.5, 0.7),
        sl_step=0.1,
        tp_type="rr_ratio",
        tp1_range=(1.5, 1.5),
        tp2_range=(2.5, 2.5),
        max_hold_range=(1800, 1800),
        trailing_enabled=True,
        trailing_type="structure",
        max_strategies=5,
    )

    strategies = combinator.generate_auto(config)

    print(f"\nGeneradas: {len(strategies)} estrategia(s)\n")
    for i, s in enumerate(strategies, 1):
        print(f"[{i}] {s['name']}")
        print(f"     SL={s['stop_loss']['value']}% | TP1={s['take_profit']['value']} | "
              f"max_hold={s['exit_config']['max_hold_seconds']}s")
        print(f"     required_conditions: {len(s['required_conditions'])}")
        print(f"     optional_conditions: {len(s['optional_conditions']['conditions'])} "
              f"(min_required={s['optional_conditions']['min_required']})")
        for cond in s["required_conditions"]:
            tf_str = f"[{cond['timeframe']}]" if "timeframe" in cond else "[rt]"
            print(f"       [REQUIRED] {cond['module']}.{cond['indicator']}"
                  f"{tf_str} {cond['operator']} {cond['value']!r}")
        for cond in s["optional_conditions"]["conditions"]:
            tf_str = f"[{cond['timeframe']}]" if "timeframe" in cond else "[rt]"
            print(f"       [OPTIONAL] {cond['module']}.{cond['indicator']}"
                  f"{tf_str} {cond['operator']} {cond['value']!r}")
        print(f"     position_size: {s['position_size']}")
        print()

    # ── Verificacion 1: todas tienen exactamente 1 required ─────────────────
    all_have_required = all(
        len(s["required_conditions"]) == 1 for s in strategies
    )
    status = "[OK]" if all_have_required else "[FAIL]"
    print(f"{status} Todas las estrategias tienen exactamente 1 required_condition")

    # ── Verificacion 2: sin indicadores duplicados por estrategia ─────────────
    no_dups = True
    for s in strategies:
        all_conds = s["required_conditions"] + s["optional_conditions"]["conditions"]
        main_inds = [
            c["indicator"] for c in all_conds
            if not c["description"].endswith("_requerido")
        ]
        if len(main_inds) != len(set(main_inds)):
            no_dups = False
            print(f"  [WARN] Duplicado en: {s['name']} -> {main_inds}")
    status = "[OK]" if no_dups else "[FAIL]"
    print(f"{status} Sin indicadores duplicados por estrategia: {no_dups}")

    # ── Verificacion 3: sin weight ni layer en condiciones ───────────────────
    no_weight_layer = True
    for s in strategies:
        all_conds = s["required_conditions"] + s["optional_conditions"]["conditions"]
        for c in all_conds:
            if "weight" in c or "layer" in c:
                no_weight_layer = False
                print(f"  [WARN] weight/layer encontrado en: {s['name']} -> {c}")
    status = "[OK]" if no_weight_layer else "[FAIL]"
    print(f"{status} Sin weight/layer en condiciones")

    # ── Verificacion 4: position_size con sizing_mode ────────────────────────
    correct_ps = all(
        "sizing_mode" in s["position_size"]
        for s in strategies
    )
    status = "[OK]" if correct_ps else "[FAIL]"
    print(f"{status} position_size con campo sizing_mode")

    # ── Verificacion 5: sin min_conviction_score ni contrary_exit ─────────────
    no_old_fields = all(
        "min_conviction_score" not in s
        and s["exit_config"].get("contrary_exit", None) is None
        for s in strategies
    )
    status = "[OK]" if no_old_fields else "[FAIL]"
    print(f"{status} Sin min_conviction_score ni contrary_exit en estrategias")

    # ── Test manual ───────────────────────────────────────────────────────────
    print("\n-- Test generate_manual --")
    sample_yaml = """
name: test_manual
version: "1.0"
direction: LONG
enabled: true
required_conditions:
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 100
    description: test
optional_conditions:
  min_required: 1
  conditions:
    - module: orderflow
      indicator: absorption_sell_count
      timeframe: 5m
      operator: ">="
      value: 2
      description: absorcion
stop_loss:
  type: fixed_pct
  value: 0.5
take_profit:
  type: rr_ratio
  value: 1.5
"""
    parsed = combinator.generate_manual(sample_yaml)
    print(f"[OK] generate_manual retorna {len(parsed)} estrategia(s): {parsed[0]['name']}")
    print(f"     required={len(parsed[0]['required_conditions'])}, "
          f"optional={len(parsed[0]['optional_conditions']['conditions'])}")
