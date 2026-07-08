#!/usr/bin/env python3
"""CLI para descarga de datos históricos de Binance Futures.

Uso:
    python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode fast
    python scripts/download_history.py --estimate --from 2024-01-01 --to 2025-01-01 --mode precise
"""

import argparse
import asyncio
import io
import logging
import os
import sys

# Forzar UTF-8 en stdout/stderr para Windows (evita UnicodeEncodeError con cp1252)
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# Agregar el directorio raíz al path para que funcionen los imports del proyecto
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.data_downloader import DataDownloader  # noqa: E402


def _setup_logging(verbose: bool = True) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Descarga datos históricos de Binance Futures para RTB-Flow backtesting.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--from",
        dest="date_from",
        required=True,
        metavar="YYYY-MM-DD",
        help="Fecha de inicio (inclusive).",
    )
    parser.add_argument(
        "--to",
        dest="date_to",
        required=True,
        metavar="YYYY-MM-DD",
        help="Fecha de fin (inclusive).",
    )
    parser.add_argument(
        "--mode",
        choices=["fast", "precise"],
        default="fast",
        help=(
            "Modo de descarga: "
            "'fast' descarga klines 1m (~0.5 MB/día), "
            "'precise' descarga aggTrades (~300 MB/día). "
            "Ambos modos incluyen OI history. "
            "Default: fast."
        ),
    )
    parser.add_argument(
        "--symbol",
        default="BTCUSDT",
        metavar="SYMBOL",
        help="Par de futuros a descargar. Default: BTCUSDT.",
    )
    parser.add_argument(
        "--estimate",
        action="store_true",
        default=False,
        help="Solo mostrar estimación de tamaño y tiempo, sin descargar.",
    )
    parser.add_argument(
        "--data-dir",
        dest="data_dir",
        default="data",
        metavar="PATH",
        help="Directorio base donde guardar los datos. Default: data.",
    )
    return parser.parse_args()


def _print_estimate(downloader: DataDownloader, date_from: str, date_to: str, mode: str) -> None:
    est = downloader.get_download_estimate(date_from, date_to, mode)
    print()
    print("=" * 50)
    print("  ESTIMACIÓN DE DESCARGA")
    print("=" * 50)
    print(f"  Modo           : {est['mode']}")
    print(f"  Período        : {date_from} → {date_to}")
    print(f"  Días totales   : {est['total_days']}")
    print(f"  Tamaño aprox.  : {est['estimated_size_mb']:,.1f} MB")
    horas = est["estimated_time_seconds"] // 3600
    mins = (est["estimated_time_seconds"] % 3600) // 60
    segs = est["estimated_time_seconds"] % 60
    if horas > 0:
        tiempo_fmt = f"{int(horas)}h {int(mins)}m {int(segs)}s"
    elif mins > 0:
        tiempo_fmt = f"{int(mins)}m {int(segs)}s"
    else:
        tiempo_fmt = f"{est['estimated_time_seconds']:.0f}s"
    print(f"  Tiempo aprox.  : {tiempo_fmt}")
    print("=" * 50)
    print()


def _print_summary(mode: str, results: dict) -> None:
    print()
    print("=" * 50)
    print("  RESUMEN DE DESCARGA")
    print("=" * 50)
    for label, data in results.items():
        print(f"\n  [{label}]")
        for key, val in data.items():
            print(f"    {key:<22}: {val:,}" if isinstance(val, int) else f"    {key:<22}: {val}")
    print()
    print("=" * 50)
    print()


async def _run_download(args: argparse.Namespace) -> None:
    downloader = DataDownloader(data_dir=args.data_dir, symbol=args.symbol)

    print(f"\nIniciando descarga — modo: {args.mode.upper()}, símbolo: {args.symbol}")
    print(f"Período: {args.date_from} → {args.date_to}")
    print(f"Directorio de datos: {os.path.abspath(args.data_dir)}\n")

    results: dict = {}

    if args.mode == "fast":
        print("[1/3] Descargando klines 1m...")
        klines_result = await downloader.download_klines_1m(args.date_from, args.date_to)
        results["klines_1m"] = klines_result

        print("\n[2/3] Descargando OI History...")
        oi_result = await downloader.download_oi_history(args.date_from, args.date_to)
        results["oi_history"] = oi_result

        print("\n[3/3] Descargando Net Positions (Top Trader Ratio) History...")
        net_result = await downloader.download_top_position_ratio(args.date_from, args.date_to)
        results["net_positions"] = net_result

    elif args.mode == "precise":
        print("[1/3] Descargando aggTrades (tick-by-tick)...")
        trades_result = await downloader.download_agg_trades(args.date_from, args.date_to)
        results["aggTrades"] = trades_result

        print("\n[2/3] Descargando OI History...")
        oi_result = await downloader.download_oi_history(args.date_from, args.date_to)
        results["oi_history"] = oi_result

        print("\n[3/3] Descargando Net Positions (Top Trader Ratio) History...")
        net_result = await downloader.download_top_position_ratio(args.date_from, args.date_to)
        results["net_positions"] = net_result

    _print_summary(args.mode, results)


def main() -> None:
    args = _parse_args()
    _setup_logging(verbose=True)

    downloader = DataDownloader(data_dir=args.data_dir, symbol=args.symbol)

    if args.estimate:
        _print_estimate(downloader, args.date_from, args.date_to, args.mode)
        return

    try:
        asyncio.run(_run_download(args))
    except KeyboardInterrupt:
        print("\nDescarga interrumpida por el usuario.")
        sys.exit(0)
    except Exception as exc:
        logging.getLogger(__name__).exception("Error fatal: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
