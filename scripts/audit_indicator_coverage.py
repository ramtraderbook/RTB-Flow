"""Auditoría empírica de cobertura de indicadores en el backtester vectorizado.

Mide qué indicadores son realmente computados (publicados con valor no-None) por el
backtester en cada modo (fast / precise / full), sin depender de análisis manual.

Estrategia:
  1. Monkeypatchea BaseIndicatorModule._set para registrar cada publicación con valor real.
  2. Enumera el universo de indicadores esperados vía get_metadata() + warm-up.
  3. Corre el backtester en los modos solicitados.
  4. Compara universo vs. lo que realmente se publicó.
  5. Emite backend/backtest/indicator_coverage.json y stdout resumen.

Uso:
    python scripts/audit_indicator_coverage.py
    python scripts/audit_indicator_coverage.py --mode fast
    python scripts/audit_indicator_coverage.py --mode precise
    python scripts/audit_indicator_coverage.py --mode all
    python scripts/audit_indicator_coverage.py --from 2025-02-01 --to 2025-03-01 --mode fast
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# ── Configurar path para imports del proyecto ─────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import TIMEFRAMES
from backend.indicators.base import BaseIndicatorModule, IndicatorRegistry
from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule
from backend.indicators.depth.module import DepthModule
from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay

logging.basicConfig(
    level=logging.WARNING,
    format="%(levelname)s [%(name)s] %(message)s",
)

# Habilitar solo nuestro logger de progreso
audit_logger = logging.getLogger("audit")
audit_logger.setLevel(logging.INFO)
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
audit_logger.addHandler(_handler)
audit_logger.propagate = False


# ── Tipos ─────────────────────────────────────────────────────────────────────

# Set global: {(module_name, key)} de lo que se publicó con valor real
_ever_populated: set[tuple[str, str]] = set()

# Flag de modo auditoría activo
_AUDIT_ACTIVE = False


# ── Monkeypatch ───────────────────────────────────────────────────────────────

_original_set = BaseIndicatorModule._set


def _patched_set(
    self: BaseIndicatorModule,
    name: str,
    value: Any,
    timeframe: str | None = None,
    timestamp: float | None = None,
    metadata: dict | None = None,
) -> None:
    """Wrapper de _set que registra publicaciones con valor real."""
    if _AUDIT_ACTIVE and value is not None:
        # Filtrar valores vacíos que no aportan información real
        is_empty = False
        if isinstance(value, (list, dict)) and len(value) == 0:
            is_empty = True
        elif isinstance(value, str) and value == "":
            is_empty = True
        if not is_empty:
            _ever_populated.add((self.module_name, name))
    _original_set(self, name, value, timeframe, timestamp, metadata)


BaseIndicatorModule._set = _patched_set  # type: ignore[method-assign]


# ── Helpers de datos disponibles ──────────────────────────────────────────────

DATA_DIR = str(PROJECT_ROOT / "data")
SYMBOL = "btcusdt"


def _list_available_dates(subdir: str) -> list[str]:
    """Lista fechas disponibles como YYYY-MM-DD para un subdirectorio de datos."""
    p = Path(DATA_DIR) / SYMBOL / subdir
    if not p.exists():
        return []
    dates = []
    for f in sorted(p.glob("*.parquet")):
        dates.append(f.stem)
    return dates


def _detect_full_range() -> tuple[str, str] | None:
    """Detecta el rango para modo full: ventana CORTA (3 días) sobre depth ∩ aggTrades.

    full necesita AMBOS: depth snapshots y aggTrades. El módulo `depth` (lo único
    exclusivo de este modo) computa estado instantáneo del libro — NO necesita
    warmup largo. Procesar depth a 1s es lento (~1h por 10 días), así que se usa
    una ventana de 3 días: suficiente para medir cobertura de depth sin esperar
    una hora. general/orderflow ya se miden con ventanas largas en fast/precise.
    """
    depth_dates = _list_available_dates("depth_snapshots")
    agg_dates = _list_available_dates("aggTrades")
    if not depth_dates or not agg_dates:
        return None
    date_from = max(depth_dates[0], agg_dates[0])
    # Ventana corta: 3 días desde el inicio (los primeros depth dates son contiguos)
    start_idx = depth_dates.index(date_from) if date_from in depth_dates else 0
    window = depth_dates[start_idx:start_idx + 3]
    if not window:
        return None
    date_to = min(window[-1], agg_dates[-1])
    return window[0], date_to


def _clamp_range(dates: list[str], from_date: str, to_date: str) -> tuple[str, str]:
    """Ajusta from/to a los límites disponibles."""
    available = sorted(dates)
    f = max(from_date, available[0]) if from_date < available[0] else from_date
    t = min(to_date, available[-1]) if to_date > available[-1] else to_date
    return f, t


# ── Warm-up para poblar universo de indicadores ───────────────────────────────

def _warmup_module(module: BaseIndicatorModule) -> None:
    """Fuerza un on_period_close_sync por cada TF para poblar indicadores ricos."""
    dummy_data = {
        "delta": 1.0,
        "delta_cumulative": 1.0,
        "buy_volume": 100.0,
        "sell_volume": 90.0,
        "vwap": 80000.0,
        "trade_count": 100,
        "open": 80000.0,
        "high": 80100.0,
        "low": 79900.0,
        "close": 80000.0,
        "oi": 0.0,
        "is_current": False,
        "period_start": int(time.time() * 1000),
    }
    dummy_ts = time.time() * 1000

    if hasattr(module, "on_period_close_sync"):
        for tf in TIMEFRAMES:
            dummy_data["timeframe"] = tf
            try:
                module.on_period_close_sync(tf, dummy_data, dummy_ts)
            except Exception:
                pass


def _build_universe() -> dict[str, set[str]]:
    """Construye el universo de indicadores esperados por módulo.

    Instancia módulos frescos, hace warm-up, y recolecta todas las claves
    que quedan registradas. Esto incluye indicadores None (que el backtester
    no pudo computar) porque warm-up solo hace period_close_sync.

    Returns:
        {"general": {keys}, "orderflow": {keys}, "depth": {keys}}
    """
    audit_logger.info("Construyendo universo de indicadores esperados...")

    class _Stub:
        async def get_klines(self, *a, **kw): return []

    stub = _Stub()
    registry = IndicatorRegistry()
    g = GeneralModule(stub)
    g._backtest_mode = True
    of = OrderFlowModule(registry=registry)

    registry.register_module(g)
    registry.register_module(of)

    # Warm-up para poblar indicadores ricos
    _warmup_module(g)
    _warmup_module(of)

    universe: dict[str, set[str]] = {}

    for mod_name in ("general", "orderflow"):
        mod = registry.get_module(mod_name)
        if mod is None:
            universe[mod_name] = set()
            continue
        all_ind = mod.get_all_indicators()
        universe[mod_name] = set(all_ind.keys())

    # Depth: get_metadata() solo tiene 15 claves de las ~35 que realmente publica.
    # Usamos get_metadata() como semilla, pero el universo real se completa
    # en _update_universe_from_full_run() después de correr modo full.
    try:
        depth_mod = DepthModule(registry=registry)
        meta = depth_mod.get_metadata()
        depth_keys = set(meta.keys())
    except Exception:
        depth_keys = set()
    universe["depth"] = depth_keys

    total = sum(len(v) for v in universe.values())
    for mod, keys in universe.items():
        audit_logger.info("  [universo] %s: %d indicadores", mod, len(keys))
    audit_logger.info("  Total universo: %d indicadores", total)

    return universe


# ── Estrategia temporal mínima para que el replay corra ──────────────────────

_TEMP_STRATEGY_PATH = PROJECT_ROOT / "scripts" / "_audit_temp_strategy.yaml"

_TEMP_STRATEGY_YAML = """\
# Estrategia temporal para auditoría — no para producción
name: _audit_passthrough
description: Estrategia dummy para forzar cómputo de todos los indicadores
version: "2.0"
enabled: true
direction: LONG
primary_timeframe: "5m"
cooldown_seconds: 0
max_daily_trades: 0
allowed_market_modes:
  - TRENDING_BULLISH
  - TRENDING_BEARISH
  - RANGE
  - TRANSITION
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 0
    description: "precio de cierre > 0 (siempre verdad)"
optional_conditions:
  min_required: 0
  conditions: []
position_size:
  base_pct: 1.0
  min_required: 0
  max_pct: 1.0
  per_extra_optional: 0.0
exit_config:
  stop_loss_pct: 5.0
  take_profit_pct: 10.0
  context_invalidation: false
"""

def _write_temp_strategy() -> str:
    """Escribe la estrategia temporal y retorna el directorio."""
    _TEMP_STRATEGY_PATH.write_text(_TEMP_STRATEGY_YAML, encoding="utf-8")
    return str(_TEMP_STRATEGY_PATH.parent)


def _remove_temp_strategy() -> None:
    """Elimina la estrategia temporal."""
    try:
        _TEMP_STRATEGY_PATH.unlink(missing_ok=True)
    except Exception:
        pass


# ── Lógica de un modo de auditoría ───────────────────────────────────────────

async def _run_audit_mode(
    mode: str,
    date_from: str,
    date_to: str,
    strategies_dir: str,
) -> set[tuple[str, str]]:
    """Corre el backtester en un modo y retorna el set de pares (module, key) vistos.

    Modifica _fast_required_indicators a None ANTES de llamar configure_fast_backtest
    para asegurar cómputo completo en modo fast.
    """
    global _AUDIT_ACTIVE, _ever_populated

    audit_logger.info("")
    audit_logger.info("=" * 70)
    audit_logger.info("MODO: %s | %s -> %s", mode.upper(), date_from, date_to)
    audit_logger.info("=" * 70)

    # Limpiar set para esta corrida
    _ever_populated = set()
    _AUDIT_ACTIVE = True

    config = BacktestConfig(
        strategy_file="",            # no usado directamente
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        initial_capital=500.0,
        data_dir=DATA_DIR,
        symbol=SYMBOL,
        force_enabled=True,
        verbose=False,
    )

    # Parchear replay para neutralizar configure_fast_backtest en modo fast
    # El replay llama configure_fast_backtest(refs.get("general", set())) que
    # activa el filtro selectivo. Para la auditoría queremos cómputo completo,
    # así que inyectamos None (que hace que _needs_any/_needs_exact devuelvan True).
    _original_configure_fast_general = GeneralModule.configure_fast_backtest
    _original_configure_fast_orderflow = OrderFlowModule.configure_fast_backtest

    def _configure_fast_noop_general(self, required_indicators=None):
        # Ignorar — dejar _fast_required_indicators = None (cómputo completo)
        self._fast_required_indicators = None

    def _configure_fast_noop_orderflow(self, required_indicators=None):
        self._fast_required_indicators = None

    GeneralModule.configure_fast_backtest = _configure_fast_noop_general  # type: ignore
    OrderFlowModule.configure_fast_backtest = _configure_fast_noop_orderflow  # type: ignore

    # También necesitamos saltar el gate de indicadores trade-only para poder
    # correr cualquier estrategia incluyendo las que referencian ohlcv simple.
    # El gate verifica las estrategias cargadas, no el cómputo interno.
    # La estrategia dummy solo usa ohlcv_close que siempre funciona — no hay problema.

    # Parchear check_indicators_available para que no aborte
    import backend.backtest.replay as _replay_mod
    _original_check = _replay_mod.check_indicators_available

    def _check_noop(refs, has_liquidation_data=False, trade_aware=False):
        return []  # nunca abortar en auditoría

    _replay_mod.check_indicators_available = _check_noop

    try:
        replay = BacktestReplay()
        result = await replay.run(config, strategies_dir)
        audit_logger.info(
            "  Replay completado: %d trades | capital: $%.2f",
            result["metrics"].get("total_trades", 0),
            result["metrics"].get("final_capital", config.initial_capital),
        )
    except Exception as exc:
        audit_logger.warning("  Replay falló: %s", exc)
    finally:
        _AUDIT_ACTIVE = False
        # Restaurar originales
        GeneralModule.configure_fast_backtest = _original_configure_fast_general  # type: ignore
        OrderFlowModule.configure_fast_backtest = _original_configure_fast_orderflow  # type: ignore
        _replay_mod.check_indicators_available = _original_check

    populated = set(_ever_populated)
    audit_logger.info("  Indicadores publicados con valor real: %d", len(populated))
    return populated


# ── Actualizar universo depth con indicadores reales de modo full ─────────────

def _update_universe_depth_from_full(
    universe: dict[str, set[str]],
    populated: set[tuple[str, str]],
) -> None:
    """Amplía universe["depth"] con todas las claves realmente publicadas en modo full.

    get_metadata() de DepthModule tiene solo 15 claves. El módulo publica ~35+
    (persistent walls, passive levels, nearest_bid/ask, etc.). Los capturamos
    empíricamente del monkeypatch en la corrida full.
    """
    depth_keys_full = {key for mod, key in populated if mod == "depth"}
    before = len(universe.get("depth", set()))
    universe["depth"] = universe.get("depth", set()) | depth_keys_full
    after = len(universe["depth"])
    if after > before:
        audit_logger.info(
            "  [universo depth actualizado] %d -> %d claves (desde corrida full)",
            before,
            after,
        )


# ── Reporte y salida ──────────────────────────────────────────────────────────

def _value_is_real(v: Any) -> bool:
    """True si v constituye un valor real (no None, no vacío)."""
    if v is None:
        return False
    if isinstance(v, (list, dict)) and len(v) == 0:
        return False
    if isinstance(v, str) and v == "":
        return False
    return True


def _build_coverage_map(
    universe: dict[str, set[str]],
    results: dict[str, set[tuple[str, str]]],
) -> dict[str, dict[str, dict[str, bool]]]:
    """Construye el mapa de cobertura {module: {key: {mode: bool}}}."""
    modes = list(results.keys())
    coverage: dict[str, dict[str, dict[str, bool]]] = {}

    for mod, keys in universe.items():
        coverage[mod] = {}
        for key in sorted(keys):
            coverage[mod][key] = {}
            for mode in modes:
                populated_set = results[mode]
                coverage[mod][key][mode] = (mod, key) in populated_set

    return coverage


def _print_report(
    universe: dict[str, set[str]],
    coverage: dict[str, dict[str, dict[str, bool]]],
    modes: list[str],
) -> None:
    """Imprime el resumen de cobertura a stdout."""
    print("")
    print("=" * 70)
    print("  REPORTE DE COBERTURA - BACKTESTER VECTORIZADO")
    print("=" * 70)

    for mod in ("general", "orderflow", "depth"):
        keys = universe.get(mod, set())
        if not keys:
            continue
        mod_cov = coverage.get(mod, {})
        print(f"\n{'-' * 60}")
        print(f"  MODULO: {mod.upper()}")
        print(f"{'-' * 60}")

        for mode in modes:
            total = len(keys)
            available = sum(1 for k in keys if mod_cov.get(k, {}).get(mode, False))
            broken = total - available
            broken_keys = sorted(k for k in keys if not mod_cov.get(k, {}).get(mode, False))

            print(f"\n  [{mode.upper():8s}] Total: {total} | Disponibles: {available} | Rotos: {broken}")
            if broken_keys:
                print(f"           Indicadores NO computados ({broken}):")
                for k in broken_keys:
                    print(f"             - {k}")

    print("\n" + "=" * 70)


def _save_json(coverage: dict, modes: list[str], output_path: str) -> None:
    """Guarda el mapa de cobertura en JSON."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    output = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "modes_audited": modes,
        "coverage": coverage,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    audit_logger.info("JSON guardado en: %s", output_path)


# ── Main ──────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Auditoría empírica de cobertura de indicadores del backtester RTB-Flow."
    )
    parser.add_argument(
        "--mode",
        choices=["fast", "precise", "full", "all"],
        default="all",
        help="Modo(s) a auditar (default: all)",
    )
    parser.add_argument(
        "--from",
        dest="date_from",
        default=None,
        help="Fecha inicio YYYY-MM-DD (override automático)",
    )
    parser.add_argument(
        "--to",
        dest="date_to",
        default=None,
        help="Fecha fin YYYY-MM-DD (override automático)",
    )
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()

    modes_to_run = ["fast", "precise", "full"] if args.mode == "all" else [args.mode]

    # Rangos por defecto por modo
    default_ranges: dict[str, tuple[str, str]] = {}

    # fast: 90 días de klines_1m (ventana larga para warmup de indicadores diarios)
    klines_dates = _list_available_dates("klines_1m")
    if klines_dates:
        fast_to = klines_dates[-1]
        fast_from_dt = datetime.strptime(fast_to, "%Y-%m-%d") - timedelta(days=90)
        fast_from = max(fast_from_dt.strftime("%Y-%m-%d"), klines_dates[0])
        default_ranges["fast"] = (fast_from, fast_to)
    else:
        default_ranges["fast"] = ("", "")

    # precise: 60 días de aggTrades (ventana larga para warmup)
    agg_dates = _list_available_dates("aggTrades")
    if agg_dates:
        prec_to = agg_dates[-1]
        prec_from_dt = datetime.strptime(prec_to, "%Y-%m-%d") - timedelta(days=60)
        prec_from = max(prec_from_dt.strftime("%Y-%m-%d"), agg_dates[0])
        default_ranges["precise"] = (prec_from, prec_to)
    else:
        default_ranges["precise"] = ("", "")

    # full: rango de depth_snapshots disponibles
    full_range = _detect_full_range()
    if full_range:
        default_ranges["full"] = full_range
    else:
        default_ranges["full"] = ("", "")

    audit_logger.info("RTB-Flow — Auditoría Empírica de Indicadores")
    audit_logger.info("Modos a auditar: %s", modes_to_run)
    for m, (f, t) in default_ranges.items():
        if m in modes_to_run:
            audit_logger.info("  %s: %s -> %s", m, f or "(sin datos)", t or "(sin datos)")

    # Construir universo
    universe = _build_universe()

    # Escribir estrategia temporal
    strategies_dir = _write_temp_strategy()

    results: dict[str, set[tuple[str, str]]] = {}
    modes_run: list[str] = []

    try:
        for mode in modes_to_run:
            if args.date_from and args.date_to:
                date_from, date_to = args.date_from, args.date_to
            else:
                date_from, date_to = default_ranges[mode]

            if not date_from or not date_to:
                audit_logger.warning(
                    "Sin datos disponibles para modo '%s' — omitiendo.", mode
                )
                continue

            t0 = time.perf_counter()
            populated = await _run_audit_mode(mode, date_from, date_to, strategies_dir)
            elapsed = time.perf_counter() - t0
            audit_logger.info("  Tiempo: %.1fs", elapsed)

            results[mode] = populated
            modes_run.append(mode)

            # Si corrimos full, ampliar universo depth con claves reales
            if mode == "full" and populated:
                _update_universe_depth_from_full(universe, populated)

    finally:
        _remove_temp_strategy()

    if not results:
        audit_logger.error("No se pudo correr ningún modo. Verificá los datos.")
        return

    # Construir mapa de cobertura
    coverage = _build_coverage_map(universe, results)

    # Imprimir reporte
    _print_report(universe, coverage, modes_run)

    # Guardar JSON
    json_path = str(PROJECT_ROOT / "backend" / "backtest" / "indicator_coverage.json")
    _save_json(coverage, modes_run, json_path)

    # Resumen final
    print("\n  RESUMEN POR MODO:")
    for mode in modes_run:
        total = sum(len(universe.get(m, set())) for m in ("general", "orderflow", "depth"))
        avail = sum(
            1
            for mod, keys in universe.items()
            for k in keys
            if coverage.get(mod, {}).get(k, {}).get(mode, False)
        )
        pct = avail / total * 100 if total else 0
        print(f"    {mode:8s}: {avail:3d}/{total:3d} ({pct:.0f}%) disponibles")

    print(f"\n  JSON: {json_path}")


if __name__ == "__main__":
    # Forzar UTF-8 en stdout para Windows (evita UnicodeEncodeError con caracteres especiales)
    import io
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(_main())
