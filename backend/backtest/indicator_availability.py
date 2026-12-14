"""Gate de disponibilidad de indicadores para el backtester.

En modo vectorizado (fast, precise-legacy) el backtester NUNCA llama
process_trade() — solo on_period_close(). Los indicadores que dependen del
camino trade-by-trade llegan None y producen 0 trades silenciosos.

En modo trade-aware (precise/full con replay_trade_aware=True) el backtester
LLAMA process_trade() tick por tick. La mayoría de indicadores trade-only
se vuelven computables. Solo permanecen bloqueados los que requieren
inicialización REST que no existe en backtest (vwap_weekly/monthly).

Uso:
    from backend.backtest.indicator_availability import check_indicators_available
    bad = check_indicators_available(refs, has_liquidation_data=True, trade_aware=True)
    if bad:
        raise BacktestInvalidStrategyError(...)
"""
from __future__ import annotations


# BarStatsActor publishes these OI-dependent values and a 4h history
# containing per-bar oi_change; OITrackerActor and OISignalsActor use oi_*.
_OI_DERIVED_KEYS = frozenset({
    "bar_stats_5m_avg_oi_change", "bar_stats_15m_avg_oi_change",
    "bar_stats_1h_avg_oi_change", "bar_stats_4h_avg_oi_change",
    "bar_stats_1d_avg_oi_change", "bar_stats_4h_history",
})


def generator_feed_family_matches(family: str, key: str) -> bool:
    """Indica si una key publicada depende de la familia de datos."""
    key = key.lower()
    if family == "oi":
        return key.startswith("oi_") or key in _OI_DERIVED_KEYS
    if family == "liquidations":
        return key.startswith("liq_")
    return False


def summarize_missing_days(days: list[str]) -> dict:
    """Resumen estable y acotado de días faltantes consecutivos."""
    from datetime import date, timedelta

    ordered = sorted(set(days))
    ranges = []
    for day in ordered:
        if ranges and date.fromisoformat(day) == date.fromisoformat(ranges[-1][1]) + timedelta(days=1):
            ranges[-1][1] = day
        else:
            ranges.append([day, day])
    return {"missing_count": len(ordered), "first_missing": ordered[0] if ordered else None,
            "last_missing": ordered[-1] if ordered else None, "ranges": ranges[:5],
            "ranges_truncated": len(ranges) > 5}


def merge_generator_family_exclusions(excluded: dict, indicator_filters: dict) -> dict:
    """Une exclusiones automáticas y explícitas sin alterar el diagnóstico automático."""
    result = dict(excluded)
    requested = indicator_filters.get('exclude_families', [])
    if not isinstance(requested, list) or any(family not in ('oi',) for family in requested):
        raise ValueError('indicator_filters.exclude_families solo admite ["oi"]')
    for family in requested:
        result.setdefault(family, {'reason': 'Excluida por el operador', 'ranges': []})
    return result


def generator_feed_exclusions(data_dir, date_from: str, date_to: str) -> dict:
    """Exclusiones conservadoras compartidas entre rutas y CLI."""
    from datetime import date, timedelta

    start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
    if start > end:
        raise ValueError("date_from must be on or before date_to")
    # OISignalDetector retains 20 bars, including 1D (oi_signals.py:12;
    # base_accumulator_actor.py:28-34); OITracker seeds 7d (oi_tracker_actor.py:181).
    # LiquidationCalculator retains 30 daily bars (liquidations.py:17-29,47-49).
    lookbacks = {"oi": 20, "liquidations": 30}
    coverage = {}
    for days in set(lookbacks.values()):
        start_day = (start - timedelta(days=days)).isoformat()
        values = generator_feed_coverage(data_dir, start_day, date_to)
        coverage.update({family: values[family] for family, length in lookbacks.items() if length == days})
    return {
        family: {**summarize_missing_days(value["missing_days"]),
                 "reason": "Faltan datos para estos días; elegí una ventana con cobertura completa o incorporá los datos grabados."}
        for family, value in coverage.items() if value["missing_days"]
    }


def generator_feed_coverage(data_dir, date_from: str, date_to: str, symbol: str = "btcusdt") -> dict:
    """Días con al menos una muestra legible; no certifica continuidad intradía.

    Usa los mismos lectores que los actores Nautilus. Un día sin eventos de
    liquidación no puede distinguirse de una interrupción de captura: se
    considera faltante conservadoramente.
    """
    from datetime import date, datetime, timedelta, timezone
    import math
    import pandas as pd

    from backend_nautilus.backtest.data_loader import DataLoader
    from pathlib import Path

    start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
    if start > end:
        raise ValueError("date_from must be on or before date_to")
    days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    # OILookup accepts both column spellings and snaps timestamps to 5m. Read
    # each daily file separately so one corrupt file cannot poison the scan.
    oi_days = set()
    oi_dir = Path(data_dir) / symbol.lower() / "oi_history"
    for day in days:
        path = oi_dir / f"{day}.parquet"
        if not path.is_file():
            continue
        try:
            frame = pd.read_parquet(path)
            column = next(c for c in ("sum_open_interest", "sumOpenInterest") if c in frame.columns)
            day_ms = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)
            records = [(int(row.timestamp) // 300_000 * 300_000, float(getattr(row, column)))
                       for row in frame.itertuples(index=False)]
            # Invalid timestamps invalidate the file, rather than silently
            # treating a partially corrupt recording as complete coverage.
            if any(not day_ms <= ts < day_ms + 86_400_000 for ts, _ in records):
                continue
            if any(math.isfinite(value) and value > 0 for _, value in records):
                oi_days.add(day)
        except Exception:
            continue
    liq_days = set()
    loader = DataLoader(str(data_dir))
    for day, frame in loader.iter_liquidations_by_day(date_from, date_to, symbol):
        if frame.empty or not {"timestamp", "price", "quantity", "side"}.issubset(frame.columns):
            continue
        start_ms = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)
        timestamps = frame["timestamp"]
        try:
            price = pd.to_numeric(frame["price"], errors="coerce")
            quantity = pd.to_numeric(frame["quantity"], errors="coerce")
            valid = ((timestamps >= start_ms) & (timestamps < start_ms + 86_400_000)
                     & price.map(math.isfinite) & quantity.map(math.isfinite))
            if valid.any():
                liq_days.add(day)
        except (TypeError, ValueError):
            continue
    return {
        family: {"covered_days": [day for day in days if day in present],
                 "missing_days": [day for day in days if day not in present]}
        for family, present in (("oi", oi_days), ("liquidations", liq_days))
    }


# ─── Familias trade-only (sin proceso trade-by-trade → nunca se computan) ─────
#
# Por qué cada familia es trade-only:
#
# MÓDULO GENERAL — Volume Profile (vpoc/vah/val 4h/1D/1W)
#   VolumeProfileCalculator.TIMEFRAMES_VP marca 4h, 1D, 1W con source="trade".
#   Los datos solo llegan vía update_trade() → nunca llamado en backtest.
#   En backtest, initialize_for_backtest() es un stub vacío (sin REST, sin seed).
#   Resultado: vpoc_*/vah_*/val_* de esos TFs y sus derivados (_position, _tap)
#   quedan None/0 para siempre.
#
# MÓDULO GENERAL — Naked VPOCs tap/daily/weekly
#   naked_vpocs_daily / naked_vpocs_weekly dependen del Volume Profile trade-based.
#   naked_vpoc_daily_tap / naked_vpoc_weekly_tap idem.
#   naked_vpoc_nearest también (requiere datos VP de 1D/1W vivos).
#   OJO: naked_vpoc_count_* y naked_vpoc_nearest_above/below_* SÍ funcionan
#   (se computan por period_close desde klines históricos). No los marcamos.
#
# MÓDULO GENERAL — VWAP semanal/mensual
#   VWAPMultiperiodCalculator.initialize() hace fetch REST de 720 klines 1h.
#   GeneralModule.initialize_for_backtest() es stub vacío: no llama initialize().
#   Sin seed REST, vwap_weekly y vwap_monthly quedan None todo el backtest.
#   OJO: vwap_session, vwap_5m/15m/1h/4h/1D SÍ funcionan (period_close). No los marcamos.
#
# MÓDULO ORDERFLOW — sweep_detected, aggressive_burst_detected
#   Seteados explícitamente a None en OrderFlowModule.initialize_for_backtest()
#   porque requieren el stream aggTrade tick-by-tick de SweepDetector y
#   AggressiveOrderTracker. Ver module.py líneas ~120.
#
# MÓDULO ORDERFLOW — absorption_buy_cluster_* / absorption_sell_cluster_*
#   Los clusters de absorción son eventos que ocurren dentro del trade tick-by-tick.
#   Seteados a None en initialize_for_backtest() para todos los TFs.
#   OJO: absorption_active_* y absorption_ratio_* SÍ funcionan (period_close los calcula
#   desde precomputed_buy/sell inyectados por el backtester vectorizado). No los marcamos.
#
# MÓDULO ORDERFLOW — liq_* (todas las familias de liquidaciones)
#   process_liquidation() solo se llama desde el stream forceOrder en live.
#   En backtest ese stream no existe. Todos los liq_* están seteados a None
#   en initialize_for_backtest(). Ver module.py líneas ~125-160.

# Prefijos exactos de keys trade-only (sin TF, se matchean con startswith)
# Cada entrada tiene un comentario indicando el módulo fuente.

_GENERAL_TRADE_ONLY_PREFIXES: frozenset[str] = frozenset({
    # Volume Profile 4h — source="trade" en VolumeProfileCalculator
    "vpoc_4h",
    "vah_4h",
    "val_4h",
    # Volume Profile 1D — source="trade"
    "vpoc_1D",
    "vah_1D",
    "val_1D",
    # Volume Profile 1W — source="trade"
    "vpoc_1W",
    "vah_1W",
    "val_1W",
    # Naked VPOCs basados en Volume Profile trade-based de 1D/1W
    "naked_vpocs_daily",
    "naked_vpocs_weekly",
    "naked_vpoc_daily_tap",
    "naked_vpoc_weekly_tap",
    "naked_vpoc_nearest",
    # VWAP multiperiod — sin seed REST en backtest (initialize_for_backtest es stub)
    "vwap_weekly",
    "vwap_monthly",
})

_ORDERFLOW_TRADE_ONLY_PREFIXES: frozenset[str] = frozenset({
    # Seteados explícitamente a None en initialize_for_backtest()
    "sweep_detected",
    "aggressive_burst_detected",
    # Clusters de absorción (eventos tick-by-tick)
    "absorption_buy_cluster_",
    "absorption_sell_cluster_",
    # Todas las familias de liquidaciones (sin stream forceOrder en backtest)
    # NOTA: solo son trade-only si NO hay datos grabados por LiquidationRecorder.
    # Cuando hay datos, el replay inyecta eventos via process_liquidation() y
    # los indicadores se computan normalmente. Ver check_indicators_available().
    "liq_",
    # sweep_follow_through_{tf} (ADR-0013) — SOLO existe en el motor Nautilus
    # (backend_nautilus/indicators/orderflow/sweep.py on_bar_close_ft()). El
    # SweepDetector legacy (este módulo) NO implementa follow-through — no
    # se agrega a _ORDERFLOW_TRADE_AWARE_UNLOCKED: debe permanecer bloqueado
    # incluso en modo trade-aware, porque este engine nunca lo produce.
    "sweep_follow_through_",
})

# En modo trade-aware, estos indicadores de orderflow dejan de ser trade-only
# porque process_trade_sync() se llama tick por tick durante el replay.
# Solo permanecen bloqueados aquellos que requieren el stream forceOrder live.
_ORDERFLOW_TRADE_AWARE_UNLOCKED: frozenset[str] = frozenset({
    "sweep_detected",
    "aggressive_burst_detected",
    "absorption_buy_cluster_",
    "absorption_sell_cluster_",
})

# En modo trade-aware, estos indicadores del módulo general se desbloquean
# porque general.process_trade_sync() llama volume_profile.update_trade().
_GENERAL_TRADE_AWARE_UNLOCKED: frozenset[str] = frozenset({
    "vpoc_4h", "vah_4h", "val_4h",
    "vpoc_1D", "vah_1D", "val_1D",
    "vpoc_1W", "vah_1W", "val_1W",
    "naked_vpocs_daily", "naked_vpocs_weekly",
    "naked_vpoc_daily_tap", "naked_vpoc_weekly_tap",
    "naked_vpoc_nearest",
})
# vwap_weekly y vwap_monthly permanecen bloqueados: requieren seed REST
# (720 klines 1h) que BacktestRESTStub no provee.

# Indicadores de false-positive conocidos — NO son trade-only aunque
# compartan substring con prefijos de arriba:
#   - footprint_vah_* / footprint_vpoc_* / footprint_val_*   → period_close
#   - naked_vpoc_count_*                                      → period_close
#   - naked_vpoc_nearest_above_* / naked_vpoc_nearest_below_* → period_close
#   - absorption_active_* / absorption_ratio_*                → period_close
#   - vwap_session, vwap_5m, vwap_15m, vwap_1h, vwap_4h, vwap_1D → period_close
#
# El matching más restrictivo (ver _is_general_trade_only / _is_orderflow_trade_only)
# evita que estos caigan en el gate.

_GENERAL_SAFELIST_PREFIXES: frozenset[str] = frozenset({
    # footprint_* nunca son trade-only en el contexto de este gate
    "footprint_vah",
    "footprint_vpoc",
    "footprint_val",
    # naked_vpoc_count y nearest_above/below sí funcionan
    "naked_vpoc_count",
    "naked_vpoc_nearest_above",
    "naked_vpoc_nearest_below",
    # vwap con TF corto (session, 5m, 15m, 1h, 4h, 1D) — period_close
    "vwap_session",
    "vwap_5m",
    "vwap_15m",
    "vwap_1h",
    "vwap_4h",
    "vwap_1D",
    # vwap_weekly_position y vwap_monthly_position son derivados de vwap_weekly/monthly
    # y por tanto también trade-only — no los ponemos en la safelist.
})

_ORDERFLOW_SAFELIST_PREFIXES: frozenset[str] = frozenset({
    # absorption_active y absorption_ratio funcionan vía period_close
    "absorption_active",
    "absorption_ratio",
})


def _is_general_trade_only(key: str) -> bool:
    """True si key es un indicador general no computable en backtest vectorizado."""
    # Safelist primero: si está en ella, no es trade-only
    for safe in _GENERAL_SAFELIST_PREFIXES:
        if key.startswith(safe):
            return False
    # Luego verificar contra prefijos trade-only
    for prefix in _GENERAL_TRADE_ONLY_PREFIXES:
        if key.startswith(prefix):
            return True
    return False


def _is_orderflow_trade_only(key: str) -> bool:
    """True si key es un indicador orderflow no computable en backtest vectorizado."""
    # Safelist primero
    for safe in _ORDERFLOW_SAFELIST_PREFIXES:
        if key.startswith(safe):
            return False
    # Luego verificar contra prefijos trade-only
    for prefix in _ORDERFLOW_TRADE_ONLY_PREFIXES:
        if key.startswith(prefix):
            return True
    return False


def is_trade_only(module: str, indicator_key: str) -> bool:
    """Retorna True si indicator_key del módulo module no es computable en backtest vectorizado.

    Args:
        module: "general" | "orderflow" | cualquier otro (siempre False para otros módulos).
        indicator_key: clave normalizada del registro (ej: "vah_1D_position", "liq_cascade_active").

    Returns:
        True si el indicador requiere process_trade() y no puede computarse en backtest.
    """
    if module == "general":
        return _is_general_trade_only(indicator_key)
    if module == "orderflow":
        return _is_orderflow_trade_only(indicator_key)
    return False


def check_indicators_available(
    refs: dict[str, set[str]],
    has_liquidation_data: bool = False,
    trade_aware: bool = False,
) -> list[str]:
    """Verifica que todos los indicadores referenciados sean computables en backtest.

    Args:
        refs: dict retornado por SignalEngine.get_referenced_indicators_by_module().
              Formato: {"general": {"vah_1D_position", "ohlcv_close", ...}, "orderflow": {...}}.
        has_liquidation_data: True si el DataLoader encontró datos de liquidaciones
              grabados por LiquidationRecorder para el rango del backtest.
              Cuando es True, los indicadores liq_* NO se marcan como no computables.
        trade_aware: True cuando el replay llama process_trade() tick-by-tick
              (modos precise/full). Desbloquea indicadores que antes solo
              estaban disponibles en live. Los únicos que permanecen bloqueados
              son los que requieren seed REST ausente en backtest (vwap_weekly/monthly).

    Returns:
        Lista ordenada de strings "modulo.indicador" con los indicadores no computables.
        Lista vacía significa que todo está OK y el backtest puede proceder.
    """
    offenders: list[str] = []
    for module, keys in refs.items():
        for key in keys:
            # Si hay datos de liquidaciones, los indicadores liq_* son computables
            if has_liquidation_data and module == "orderflow" and key.startswith("liq_"):
                continue

            # En modo trade-aware, desbloquear indicadores que ya se computan
            if trade_aware:
                if module == "orderflow" and any(
                    key.startswith(p) for p in _ORDERFLOW_TRADE_AWARE_UNLOCKED
                ):
                    continue
                if module == "general" and any(
                    key.startswith(p) for p in _GENERAL_TRADE_AWARE_UNLOCKED
                ):
                    continue

            if is_trade_only(module, key):
                offenders.append(f"{module}.{key}")
    return sorted(offenders)
