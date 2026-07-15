#!/usr/bin/env python3
"""Auto-build incremental del indicator stream cache (chunks continuos + warmup).

Construye los dias faltantes del cache en CHUNKS CONTINUOS, manteniendo el
state cross-day de los indicadores (volume_15m_percentile, vwap_weekly,
volume_*_zscore, etc.) que necesitan history acumulada entre dias para tener
valores validos.

Arquitectura
============

1. Detectar dias faltantes en el cache (con data aggTrades disponible).
2. Agrupar dias faltantes en RUNS consecutivos (sin gaps de data).
3. Dividir cada run en CHUNKS de --chunk-days (default 30).
4. Cada chunk arranca con WARMUP de --warmup-days (default 14) dias PREVIOS,
   que se replayan SIN escribir al cache (solo calientan los indicators).
5. Los chunks corren en PARALELO via multiprocessing.Pool. Dentro de cada
   chunk el replay es CONTINUO (single process) → indicators acumulan state
   cross-day correctamente.

Trade-off
=========

Con chunks de 30 dias + warmup 14:
- Cada chunk replay 44 dias para guardar 30 → overhead ~47%.
- 8 workers en paralelo → speedup neto ~5-6x sobre secuencial continuo.
- Indicators cross-day CORRECTOS desde el dia 1 de cada chunk guardado.

Fidelity:
- Mismo _replay_precise que un backtest full → bit-exact con live.
- Determinismo preservado (sim-time, no wall-clock).
- DailyCacheBuilder con min_save_day descarta events de dias warmup
  (no contaminacion del cache, no double-write).

Uso
===

    # Build incremental con defaults (chunk=30d, warmup=14d, workers=8)
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30 --workers 8

    # Chunks mas chicos para mas paralelismo en rangos grandes
    python scripts/build_cache_incremental.py --from 2025-10-01 --to 2026-04-10 \\
        --chunk-days 15 --warmup-days 14 --workers 8

    # Sin warmup (rapido pero indicators cross-day pueden venir None)
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-01-31 --warmup-days 0

    # Dry-run para ver el plan sin ejecutar
    python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30 --dry-run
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
from backend.backtest.indicator_cache import DailyCacheBuilder

logger = logging.getLogger("build_cache_incremental")


# ─── Helpers de fechas y agrupacion ──────────────────────────────────────────

def _daterange(date_from: str, date_to: str) -> list[str]:
    """Lista YYYY-MM-DD inclusiva entre dos fechas."""
    d = datetime.strptime(date_from, "%Y-%m-%d")
    end = datetime.strptime(date_to, "%Y-%m-%d")
    days = []
    while d <= end:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return days


def _date_offset(day: str, offset_days: int) -> str:
    """Devuelve la fecha day + offset_days (negativo = anterior)."""
    return (
        datetime.strptime(day, "%Y-%m-%d") + timedelta(days=offset_days)
    ).strftime("%Y-%m-%d")


def _missing_days(cache_dir: Path, days: list[str]) -> list[str]:
    return [d for d in days if not (cache_dir / f"{d}.pkl.gz").exists()]


def _available_data_days(data_dir: Path, symbol: str, days: list[str]) -> tuple[list[str], list[str]]:
    """Devuelve (dias con data, dias sin data) segun aggTrades parquet existentes."""
    agg_dir = data_dir / symbol.lower() / "aggTrades"
    has = []
    missing = []
    for d in days:
        if (agg_dir / f"{d}.parquet").exists():
            has.append(d)
        else:
            missing.append(d)
    return has, missing


def _all_data_days_set(data_dir: Path, symbol: str) -> set[str]:
    """Set completo de dias con parquet disponible — usado para resolver warmup."""
    agg_dir = data_dir / symbol.lower() / "aggTrades"
    if not agg_dir.is_dir():
        return set()
    return {f.stem for f in agg_dir.glob("*.parquet")}


def _group_consecutive(days: list[str]) -> list[list[str]]:
    """Agrupa una lista ordenada de YYYY-MM-DD en runs de dias consecutivos."""
    if not days:
        return []
    groups: list[list[str]] = [[days[0]]]
    for d in days[1:]:
        prev = datetime.strptime(groups[-1][-1], "%Y-%m-%d")
        cur = datetime.strptime(d, "%Y-%m-%d")
        if (cur - prev).days == 1:
            groups[-1].append(d)
        else:
            groups.append([d])
    return groups


def _resolve_warmup_from(chunk_from: str, warmup_days: int, all_data: set[str]) -> str:
    """Backwalk desde chunk_from hasta warmup_days dias atras, frenando en el
    primer dia SIN data parquet. Si hay un gap dentro del rango de warmup,
    arrancamos despues del gap (la replay-engine no puede saltar dias)."""
    if warmup_days <= 0:
        return chunk_from
    earliest = chunk_from
    for i in range(1, warmup_days + 1):
        candidate = _date_offset(chunk_from, -i)
        if candidate in all_data:
            earliest = candidate
        else:
            break  # gap → no podemos warmup mas atras
    return earliest


def _plan_chunks(
    missing_with_data: list[str],
    all_data: set[str],
    chunk_days: int,
    warmup_days: int,
) -> list[tuple[str, str, str]]:
    """Genera el plan de chunks: lista de (warmup_from, chunk_from, chunk_to).

    - Agrupa dias missing en runs consecutivos.
    - Divide cada run en chunks de chunk_days.
    - Calcula warmup_from para cada chunk independientemente.
    """
    chunks: list[tuple[str, str, str]] = []
    for group in _group_consecutive(missing_with_data):
        for i in range(0, len(group), chunk_days):
            sub = group[i:i + chunk_days]
            chunk_from = sub[0]
            chunk_to = sub[-1]
            warmup_from = _resolve_warmup_from(chunk_from, warmup_days, all_data)
            chunks.append((warmup_from, chunk_from, chunk_to))
    return chunks


# ─── Build de un chunk continuo ──────────────────────────────────────────────

async def _build_chunk(
    warmup_from: str,
    chunk_from: str,
    chunk_to: str,
    cache_dir: Path,
    config_template: BacktestConfig,
    strategies_dir: str,
) -> None:
    """Build un chunk continuo del cache.

    Corre UN solo _replay_precise sobre [warmup_from .. chunk_to]. Los dias
    [warmup_from .. chunk_from-1] son warmup: se computan pero NO se escriben
    al cache (DailyCacheBuilder.min_save_day filtra). Indicators acumulan
    state cross-day naturalmente durante el replay.

    Aisla la strategy en un tmpdir con UN solo YAML (evita el costo de cargar
    20 strategies del dir real).
    """
    import shutil
    import tempfile

    cfg = BacktestConfig(
        **{**config_template.__dict__, "date_from": warmup_from, "date_to": chunk_to}
    )

    src_yaml = Path(strategies_dir) / f"{cfg.strategy_name}.yaml"
    if not src_yaml.exists():
        src_yaml = Path(strategies_dir) / f"{cfg.strategy_name}.yml"

    with tempfile.TemporaryDirectory(prefix=f"rtb_cache_{chunk_from}_") as tmp:
        tmp_strat_dir = Path(tmp) / "strategies"
        tmp_strat_dir.mkdir()
        if src_yaml.exists():
            shutil.copy(src_yaml, tmp_strat_dir / src_yaml.name)
        else:
            for f in Path(strategies_dir).glob("*.yaml"):
                shutil.copy(f, tmp_strat_dir / f.name)
                break

        replay = BacktestReplay()
        builder = DailyCacheBuilder(
            cache_dir=cache_dir,
            metadata_base={
                "symbol": cfg.symbol,
                "mode": cfg.mode,
                "indicator_update_interval": 5,
                "built_by_strategy": cfg.strategy_name or "any",
                "chunk_warmup_from": warmup_from,
                "chunk_save_from": chunk_from,
                "chunk_save_to": chunk_to,
            },
            min_save_day=chunk_from,  # filtra dias de warmup
        )
        await replay.run(cfg, str(tmp_strat_dir), db=None, cache_builder=builder)
        builder.finalize()


def _build_chunk_worker(args_tuple: tuple) -> tuple[str, float, str | None]:
    """Top-level worker para multiprocessing.Pool.

    Args:
        args_tuple: (warmup_from, chunk_from, chunk_to, cache_dir_str, config_dict, strategies_dir)
    Returns:
        (chunk_label, elapsed_seconds, error_or_None)
    """
    import time as _time
    warmup_from, chunk_from, chunk_to, cache_dir_str, config_dict, strategies_dir = args_tuple
    label = f"{chunk_from}..{chunk_to} (warmup {warmup_from})"
    t0 = _time.time()
    try:
        cfg = BacktestConfig(**config_dict)
        asyncio.run(_build_chunk(
            warmup_from, chunk_from, chunk_to,
            Path(cache_dir_str), cfg, strategies_dir,
        ))
        return (label, _time.time() - t0, None)
    except Exception as exc:
        import traceback
        return (label, _time.time() - t0, f"{exc}\n{traceback.format_exc()}")


# ─── CLI ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(
        description="Build incremental del indicator stream cache (chunks + warmup).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--from", dest="date_from", required=True,
                        help="Fecha inicio YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", required=True,
                        help="Fecha fin YYYY-MM-DD (inclusivo)")
    parser.add_argument("--mode", default="precise", choices=["precise"])
    parser.add_argument("--symbol", default="btcusdt")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--cache-dir", default=None,
                        help="Override del cache dir. Default: "
                             "data/indicator_cache/{symbol}_{mode}/")
    parser.add_argument("--strategy",
                        default="05142026_test_generator_manual_vah_position_only",
                        help="Strategy minima para correr el replay (cache es "
                             "strategy-agnostico — cualquier YAML simple sirve).")
    parser.add_argument("--chunk-days", type=int, default=30,
                        help="Tamano de cada chunk en dias (default 30). Mas "
                             "chico = mas paralelismo posible, mas overhead "
                             "de warmup. Mas grande = menos overhead, menos "
                             "paralelismo.")
    parser.add_argument("--warmup-days", type=int, default=14,
                        help="Dias de warmup previos a cada chunk (default 14). "
                             "Cubre indicators con history hasta ~2 semanas "
                             "(volume_15m_percentile, vwap_weekly, etc.). "
                             "0 = sin warmup (rapido pero indicators cross-day "
                             "pueden venir None en los primeros dias del chunk).")
    parser.add_argument("--workers", type=int, default=8,
                        help="Cantidad de workers paralelos (default 8). Cada "
                             "worker procesa UN chunk completo de forma "
                             "continua. Speedup ~Nx cuando hay >= N chunks.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Solo reporta el plan, no ejecuta.")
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

    if args.chunk_days < 1:
        print("Error: --chunk-days debe ser >= 1")
        return 1
    if args.warmup_days < 0:
        print("Error: --warmup-days no puede ser negativo")
        return 1

    days_in_range = _daterange(args.date_from, args.date_to)
    missing_in_cache = _missing_days(cache_dir, days_in_range)

    if not missing_in_cache:
        logger.info(
            "Cache ya cubre todo el rango %s -> %s (%d dias). Nada que buildear.",
            args.date_from, args.date_to, len(days_in_range),
        )
        return 0

    data_has, data_missing = _available_data_days(data_dir, args.symbol, missing_in_cache)
    all_data = _all_data_days_set(data_dir, args.symbol)
    chunks = _plan_chunks(data_has, all_data, args.chunk_days, args.warmup_days)

    total_save = sum(
        len(_daterange(cf, ct)) for _, cf, ct in chunks
    )
    total_warmup = sum(
        max(0, len(_daterange(wf, cf)) - 1) for wf, cf, _ in chunks
    )

    print(f"\n== Build incremental indicator cache (chunks continuos) ==")
    print(f"  Rango pedido      : {args.date_from} -> {args.date_to} ({len(days_in_range)} dias)")
    print(f"  Ya en cache       : {len(days_in_range) - len(missing_in_cache)} dias")
    print(f"  Faltan en cache   : {len(missing_in_cache)} dias")
    print(f"  Con data disp.    : {len(data_has)} dias")
    if data_missing:
        print(f"  Sin data (skip)   : {len(data_missing)} dias — falta aggTrades")
        if len(data_missing) <= 10:
            print(f"      Ejemplos: {data_missing}")
        else:
            print(f"      Primeros 10: {data_missing[:10]}")
    print(f"  Chunks a buildear : {len(chunks)} (chunk_days={args.chunk_days}, warmup_days={args.warmup_days})")
    print(f"  Total a guardar   : {total_save} dias")
    print(f"  Total warmup      : {total_warmup} dias (replay sin escribir)")
    print(f"  Workers paralelos : {args.workers}")
    print(f"  Destino           : {cache_dir}")
    print()

    for i, (wf, cf, ct) in enumerate(chunks, 1):
        warmup_n = max(0, len(_daterange(wf, cf)) - 1)
        save_n = len(_daterange(cf, ct))
        print(f"  Chunk {i:>3}: warmup {wf} ({warmup_n}d) -> save {cf}..{ct} ({save_n}d)")
    print()

    if args.dry_run:
        print("[DRY-RUN] No se buildea nada. Re-ejecuta sin --dry-run.")
        return 0

    if not chunks:
        print("No hay chunks para buildear.")
        return 1

    strategies_dir = str(project_root / "backend" / "signals" / "strategies")
    if not Path(strategies_dir).exists():
        print(f"Error: strategies_dir {strategies_dir} no existe.")
        return 1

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

    if workers == 1 or len(chunks) == 1:
        for i, (wf, cf, ct) in enumerate(chunks, 1):
            print(f"\n[{i}/{len(chunks)}] Building chunk {cf}..{ct} (warmup {wf}) ...")
            td0 = time.time()
            try:
                await _build_chunk(
                    wf, cf, ct, cache_dir, config_template, strategies_dir,
                )
                print(f"   ok ({time.time() - td0:.1f}s)")
            except Exception as exc:
                print(f"   FAILED: {exc}")
                logger.exception("Chunk %s..%s failed", cf, ct)
    else:
        import multiprocessing as _mp
        import dataclasses as _dc
        config_dict = _dc.asdict(config_template)
        worker_args = [
            (wf, cf, ct, str(cache_dir), config_dict, strategies_dir)
            for (wf, cf, ct) in chunks
        ]
        print(f"\n[parallel] Building {len(chunks)} chunks con {workers} workers...")
        completed = 0
        failed = 0
        with _mp.Pool(processes=workers) as pool:
            for label, elapsed, err in pool.imap_unordered(
                _build_chunk_worker, worker_args
            ):
                completed += 1
                progress = f"[{completed}/{len(chunks)}]"
                if err:
                    failed += 1
                    print(f"   {progress} {label} FAILED ({elapsed:.1f}s): {err.splitlines()[0]}")
                    logger.error("Chunk %s failed: %s", label, err)
                else:
                    print(f"   {progress} {label} ok ({elapsed:.1f}s)")
        if failed:
            print(f"\n[WARNING] {failed}/{len(chunks)} chunks fallaron.")

    total = time.time() - t0
    print(f"\n== Done in {total:.1f}s ({total/60:.1f} min) ==")
    return 0


_DEPRECATION_BANNER = """
################################################################################
# DEPRECATED (motor LEGACY, backend/) — build_cache_incremental.py
#
# Este script construye el Indicator Stream Cache del motor Legacy
# (backend/backtest/, backend/backtest/indicator_cache.py). Está EN RETIRO.
#
# El cache canonico para hunt de edge a escala es el CRIBADO NAUTILUS:
#     python scripts/build_cache_nautilus.py --from <YYYY-MM-DD> --to <YYYY-MM-DD>
#
# Ver docs/NAUTILUS_BACKTESTER_USAGE.md y docs/archive/INDICATOR_CACHE.md
# (este último ya archivado como referencia del motor legacy).
################################################################################
"""


def main():
    # Banner-only deprecation notice (no rewrite of the build logic below) —
    # WU1 cosmetics, cribado-cache-hardening. Motor Legacy en retiro; el
    # cache canonico es build_cache_nautilus.py (motor Nautilus).
    print(_DEPRECATION_BANNER, file=sys.stderr)
    logger.warning(
        "build_cache_incremental.py is DEPRECATED (motor Legacy, en retiro). "
        "Use scripts/build_cache_nautilus.py (Cribado Nautilus, canonico) instead."
    )
    args = parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
