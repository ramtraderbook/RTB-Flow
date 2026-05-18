#!/usr/bin/env python3
"""Auto-build incremental del indicator stream cache.

Escanea un rango de fechas, detecta qué dias YA están cacheados, y BUILDEA
solo los dias faltantes. Idempotente — re-ejecutarlo no rebuildea nada.

Uso típico:
    # Build/extender cache hasta hoy (cubre lo que ya tenés + lo nuevo)
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30

    # Build solo Q1 (verifica que cada dia este, si falta lo construye)
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-03-31

    # Cambiar destino del cache
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-01-31 \\
        --cache-dir data/indicator_cache/btcusdt_precise_v2/

El script construye cada día faltante por separado (build de 1 día a la vez)
para evitar memoria explosiva en rangos grandes. Cada build usa la strategy
mínima ya disponible (no afecta el cache — solo necesita una para ejecutar
el replay y capturar el stream).

Workflow recomendado: correr nightly (cron/scheduled task) sobre los últimos
N dias -> mantiene el cache siempre actualizado con la data nueva descargada.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay
from backend.backtest.data_loader import DataLoader
from backend.backtest.indicator_cache import DailyCacheBuilder

logger = logging.getLogger("build_cache_incremental")


def _daterange(date_from: str, date_to: str) -> list[str]:
    """Lista YYYY-MM-DD inclusiva entre dos fechas."""
    d = datetime.strptime(date_from, "%Y-%m-%d")
    end = datetime.strptime(date_to, "%Y-%m-%d")
    days = []
    while d <= end:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return days


def _missing_days(cache_dir: Path, days: list[str]) -> list[str]:
    """Días que NO existen en el cache_dir."""
    return [d for d in days if not (cache_dir / f"{d}.pkl.gz").exists()]


def _available_data_days(data_dir: Path, symbol: str, days: list[str]) -> tuple[list[str], list[str]]:
    """Devuelve (dias con data, dias sin data) según aggTrades parquet existentes."""
    agg_dir = data_dir / symbol.lower() / "aggTrades"
    has = []
    missing = []
    for d in days:
        if (agg_dir / f"{d}.parquet").exists():
            has.append(d)
        else:
            missing.append(d)
    return has, missing


async def _build_one_day(
    day: str,
    cache_dir: Path,
    config_template: BacktestConfig,
    strategies_dir: str,
) -> None:
    """Build el cache de UN día UTC. Reutiliza DailyCacheBuilder, que escribe
    el archivo YYYY-MM-DD.pkl.gz al rollover (final del día) o en finalize.

    Optimización: aísla el strategy a un dir temporal con un solo YAML para
    evitar que signal_engine cargue las 20 strategies del dir real (el cache
    captura el stream de indicators que es strategy-agnóstico — cualquier
    strategy mínima sirve, pero cargar 20 multiplica el costo de evaluate)."""
    import shutil
    import tempfile

    cfg = BacktestConfig(
        **{**config_template.__dict__, "date_from": day, "date_to": day}
    )

    # Aislar la strategy a un tmpdir con solo el YAML necesario
    src_yaml = Path(strategies_dir) / f"{cfg.strategy_name}.yaml"
    if not src_yaml.exists():
        src_yaml = Path(strategies_dir) / f"{cfg.strategy_name}.yml"

    with tempfile.TemporaryDirectory(prefix=f"rtb_cache_{day}_") as tmp:
        tmp_strat_dir = Path(tmp) / "strategies"
        tmp_strat_dir.mkdir()
        if src_yaml.exists():
            shutil.copy(src_yaml, tmp_strat_dir / src_yaml.name)
        else:
            # Fallback: si no encontramos la strategy específica, copiamos todo
            for f in Path(strategies_dir).glob("*.yaml"):
                shutil.copy(f, tmp_strat_dir / f.name)
                break  # solo el primer YAML

        replay = BacktestReplay()
        builder = DailyCacheBuilder(
            cache_dir=cache_dir,
            metadata_base={
                "symbol": cfg.symbol,
                "mode": cfg.mode,
                "indicator_update_interval": 5,
                "built_by_strategy": cfg.strategy_name or "any",
            },
        )
        await replay.run(cfg, str(tmp_strat_dir), db=None, cache_builder=builder)
        builder.finalize()


def _build_one_day_worker(args_tuple: tuple) -> tuple[str, float, str | None]:
    """Top-level worker function para multiprocessing.Pool.

    Args:
        args_tuple: (day, cache_dir_str, config_dict, strategies_dir)
    Returns:
        (day, elapsed_seconds, error_or_None)
    """
    import time as _time
    day, cache_dir_str, config_dict, strategies_dir = args_tuple
    t0 = _time.time()
    try:
        cfg = BacktestConfig(**config_dict)
        asyncio.run(_build_one_day(day, Path(cache_dir_str), cfg, strategies_dir))
        return (day, _time.time() - t0, None)
    except Exception as exc:
        import traceback
        return (day, _time.time() - t0, f"{exc}\n{traceback.format_exc()}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Build incremental del indicator stream cache.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--from", dest="date_from", required=True,
                        help="Fecha inicio YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", required=True,
                        help="Fecha fin YYYY-MM-DD (inclusivo)")
    parser.add_argument("--mode", default="precise", choices=["precise"],
                        help="Modo (solo precise soportado por cache MVP)")
    parser.add_argument("--symbol", default="btcusdt")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--cache-dir", default=None,
                        help="Override del cache dir. Default: "
                             "data/indicator_cache/{symbol}_{mode}/")
    parser.add_argument("--strategy",
                        default="05142026_test_generator_manual_vah_position_only",
                        help="Strategy para ejecutar durante el build. NO afecta "
                             "el contenido del cache — el cache captura el stream "
                             "de indicators que es estrategia-agnóstico. Cualquier "
                             "strategy mínima sirve.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Solo reporta qué se buildearía, no ejecuta.")
    parser.add_argument("--workers", type=int, default=1,
                        help="Cantidad de workers paralelos (multiprocessing). "
                             "Default: 1 (secuencial). Recomendado: 4-8 para "
                             "rangos grandes. Cada worker procesa días distintos "
                             "en paralelo. Speedup ~Nx con N cores.")
    parser.add_argument("--quiet", "-q", action="store_true")
    return parser.parse_args()


async def main_async(args) -> int:
    level = logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    project_root = Path(__file__).resolve().parents[1]
    data_dir = Path(args.data_dir)
    cache_dir = Path(args.cache_dir) if args.cache_dir else (
        data_dir / "indicator_cache" / f"{args.symbol}_{args.mode}"
    )
    cache_dir.mkdir(parents=True, exist_ok=True)

    days_in_range = _daterange(args.date_from, args.date_to)
    missing_in_cache = _missing_days(cache_dir, days_in_range)
    if not missing_in_cache:
        logger.info(
            "Cache ya cubre todo el rango %s -> %s (%d dias). Nada que buildear.",
            args.date_from, args.date_to, len(days_in_range),
        )
        return 0

    data_has, data_missing = _available_data_days(data_dir, args.symbol, missing_in_cache)

    print(f"\n== Build incremental indicator cache ==")
    print(f"  Rango pedido    : {args.date_from} -> {args.date_to} ({len(days_in_range)} dias)")
    print(f"  Ya en cache     : {len(days_in_range) - len(missing_in_cache)} dias")
    print(f"  Faltan en cache : {len(missing_in_cache)} dias")
    print(f"  Con data disp.  : {len(data_has)} dias (se buildean)")
    if data_missing:
        print(f"  Sin data (skip) : {len(data_missing)} dias — falta aggTrades")
        if len(data_missing) <= 10:
            print(f"      Ejemplos: {data_missing}")
        else:
            print(f"      Primeros 10: {data_missing[:10]}")
    print(f"  Destino         : {cache_dir}")

    if args.dry_run:
        print("\n[DRY-RUN] No se buildea nada. Re-ejecutá sin --dry-run para construir.")
        return 0

    if not data_has:
        print("\nNo hay dias con data disponible para buildear. Descargá aggTrades primero.")
        return 1

    strategies_dir = str(project_root / "backend" / "signals" / "strategies")
    if not Path(strategies_dir).exists():
        print(f"Error: strategies_dir {strategies_dir} no existe.")
        return 1

    # Template config — solo se usa para defaults, cada día override date_from/to
    config_template = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        mode=args.mode,
        initial_capital=500.0, leverage=5,
        slippage_pct=0.01,
        symbol=args.symbol,
        data_dir=args.data_dir,
        output_dir="results",
        save_trades=False, verbose=False, force_enabled=False,
        entry_fee_type="taker", exit_fee_type="taker",
        taker_fee=0.00055, maker_fee=0.00020,
        max_position_size_pct=100.0, allow_shorts=True,
        timeframes=["5m", "15m", "1h", "4h", "1D"],
        indicator_update_interval=5, max_trades=0,
    )

    import time
    t0 = time.time()
    workers = max(1, args.workers)

    if workers == 1:
        # Path secuencial (default) — útil para debug + máxima compatibilidad
        for i, day in enumerate(data_has, 1):
            print(f"\n[{i}/{len(data_has)}] Building {day} ...")
            td0 = time.time()
            try:
                await _build_one_day(day, cache_dir, config_template, strategies_dir)
                print(f"   ok ({time.time() - td0:.1f}s)")
            except Exception as exc:
                print(f"   FAILED: {exc}")
                logger.exception("Build %s failed", day)
    else:
        # Path paralelo: cada worker procesa días distintos en su propio proceso.
        # Speedup ~N cores. Cada día es independiente (escribe a su propio
        # archivo YYYY-MM-DD.pkl.gz), sin conflicto entre workers.
        import multiprocessing as _mp
        import dataclasses as _dc
        config_dict = _dc.asdict(config_template)
        worker_args = [
            (day, str(cache_dir), config_dict, strategies_dir)
            for day in data_has
        ]
        print(f"\n[parallel] Building {len(data_has)} days con {workers} workers...")
        completed = 0
        failed = 0
        with _mp.Pool(processes=workers) as pool:
            for day, elapsed, err in pool.imap_unordered(
                _build_one_day_worker, worker_args
            ):
                completed += 1
                progress = f"[{completed}/{len(data_has)}]"
                if err:
                    failed += 1
                    print(f"   {progress} {day} FAILED ({elapsed:.1f}s): {err.splitlines()[0]}")
                    logger.error("Build %s failed: %s", day, err)
                else:
                    print(f"   {progress} {day} ok ({elapsed:.1f}s)")
        if failed:
            print(f"\n[WARNING] {failed}/{len(data_has)} días fallaron.")

    total = time.time() - t0
    print(f"\n== Done in {total:.1f}s ({total/60:.1f} min) ==")
    return 0


def main():
    args = parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
