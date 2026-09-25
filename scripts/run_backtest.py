#!/usr/bin/env python3
"""CLI para ejecutar backtests de RTB-Flow v1.0.

Uso básico:
    python scripts/run_backtest.py --strategy momentum_long --from 2025-01-01 --to 2025-03-01
    python scripts/run_backtest.py --strategy all --from 2025-01-01 --to 2025-02-01 --mode precise
    python scripts/run_backtest.py --strategy momentum_long --from 2025-01-01 --to 2025-01-31 --capital 1000 --leverage 10
"""

import argparse
import asyncio
import json
import os
import sys

# Añadir raíz del proyecto al path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# LB-04: los imports pesados del motor legacy (config, replay, data_loader,
# report) YA NO se resuelven a nivel de módulo. ``--help`` y ``--info`` deben
# funcionar sin tocar el motor de ejecución; la ejecución se niega antes de
# importar cualquiera de esos módulos (ver guard en ``main()``).
#
# Destino de cada import que antes era module-level:
#   backend.backtest.config      -> dentro de run_backtest(args)
#   backend.backtest.replay      -> dentro de run_backtest(args)
#   backend.backtest.data_loader -> dentro de show_data_info() (solo --info)
#   backend.backtest.report      -> era un import module-level SIN uso en este
#                                   script (ReportGenerator solo lo usa
#                                   backend/backtest/replay.py): eliminado.


def parse_args():
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Backtesting Engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ejemplos:
  # Backtest rápido (klines 1m)
  python scripts/run_backtest.py --strategy momentum_long --from 2025-01-01 --to 2025-03-01

  # Backtest preciso (tick-by-tick)
  python scripts/run_backtest.py --strategy all --from 2025-01-01 --to 2025-01-31 --mode precise

  # Con capital y leverage personalizados
  python scripts/run_backtest.py --strategy absorption_fade_long --from 2025-02-01 --to 2025-02-28 --capital 1000 --leverage 10

  # Ver datos disponibles
  python scripts/run_backtest.py --info
        """,
    )

    parser.add_argument(
        "--strategy",
        default="all",
        help='Nombre de la estrategia YAML (sin .yml) o "all" para todas. Default: all',
    )
    parser.add_argument(
        "--from", dest="date_from", default="2025-01-01",
        help="Fecha inicio YYYY-MM-DD. Default: 2025-01-01",
    )
    parser.add_argument(
        "--to", dest="date_to", default="2025-03-01",
        help="Fecha fin YYYY-MM-DD. Default: 2025-03-01",
    )
    parser.add_argument(
        "--mode", choices=["fast", "precise"], default="fast",
        help='Modo de datos: fast=klines_1m, precise=aggTrades. Default: fast',
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="Capital inicial en USDT. Default: 500",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="Apalancamiento. Default: 5",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Símbolo en minúsculas. Default: btcusdt",
    )
    parser.add_argument(
        "--data-dir", default="data",
        help="Directorio de datos históricos. Default: data",
    )
    parser.add_argument(
        "--output-dir", default="results",
        help="Directorio de salida de reportes. Default: results",
    )
    parser.add_argument(
        "--slippage", type=float, default=0.01,
        help="Slippage en porcentaje. Default: 0.01%%",
    )
    parser.add_argument(
        "--no-save-trades", action="store_true",
        help="No guardar trades.csv en el reporte",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true",
        help="Silenciar logs de progreso",
    )
    parser.add_argument(
        "--info", action="store_true",
        help="Mostrar datos disponibles y salir",
    )
    parser.add_argument(
        "--no-db", action="store_true",
        help="No persistir resultados en SQLite (por defecto sí se guarda)",
    )
    parser.add_argument(
        "--force-enabled", action="store_true",
        help="Ignora 'enabled: false' en los YAMLs (útil para validar canónicas como ground truth)",
    )
    parser.add_argument(
        "--build-cache",
        metavar="PATH",
        default=None,
        help="También construye un indicator stream cache en PATH (gzipped pickle). "
             "Ese cache despues se puede usar para evaluar otras strategies sin "
             "re-correr el replay completo (ver replay_strategy_from_cache).",
    )
    parser.add_argument(
        "--build-cache-dir",
        metavar="DIR",
        default=None,
        help="Como --build-cache pero escribe un archivo por día UTC en el "
             "directorio (YYYY-MM-DD.pkl.gz). Permite cache incremental: "
             "extender rangos sin re-buildear lo ya cacheado. RECOMENDADO para "
             "rangos largos (semanas/meses).",
    )

    return parser.parse_args()


def show_data_info(data_dir: str, symbol: str) -> None:
    """Muestra rangos de datos disponibles."""
    # LB-04: import lazy — solo la rama --info toca DataLoader.
    from backend.backtest.data_loader import DataLoader

    loader = DataLoader(data_dir)
    ranges = loader.get_available_ranges(symbol)

    print(f"\n{'='*50}")
    print(f"Datos disponibles para {symbol.upper()}")
    print(f"{'='*50}")
    for mode, info in ranges.items():
        if info["days"] > 0:
            print(f"  {mode:10s} {info['from']} -> {info['to']}  ({info['days']} dias, {info['size_mb']:.1f} MB)")
        else:
            print(f"  {mode:10s} Sin datos")
    print()


async def run_backtest(args) -> None:
    # LB-04: imports legacy ejecución, solo alcanzables si el caller decidió
    # ejecutar (hoy inalcanzable: el guard de retiro en main() sale antes).
    from backend.backtest.config import BacktestConfig
    from backend.backtest.replay import BacktestReplay

    import logging

    level = logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # Resolver directorio de estrategias
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_dir = os.path.dirname(script_dir)
    strategies_dir = os.path.join(project_dir, "backend", "signals", "strategies")

    # Si se especificó una estrategia concreta, verificar que existe
    if args.strategy != "all":
        strategy_path = os.path.join(strategies_dir, f"{args.strategy}.yml")
        if not os.path.exists(strategy_path):
            strategy_path2 = os.path.join(strategies_dir, f"{args.strategy}.yaml")
            if not os.path.exists(strategy_path2):
                print(f"Error: Estrategia '{args.strategy}' no encontrada en {strategies_dir}")
                available = [
                    f.replace(".yml", "").replace(".yaml", "")
                    for f in os.listdir(strategies_dir)
                    if f.endswith((".yml", ".yaml"))
                ]
                print(f"Disponibles: {available}")
                sys.exit(1)

    # Construir configuración
    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name=None if args.strategy == "all" else args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        mode=args.mode,
        initial_capital=args.capital,
        leverage=args.leverage,
        symbol=args.symbol,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        slippage_pct=args.slippage,
        save_trades=not args.no_save_trades,
        verbose=not args.quiet,
        force_enabled=args.force_enabled,
    )

    # DB (por defecto activo, usar --no-db para deshabilitar)
    db = None
    if not args.no_db:
        from backend.storage.database import Database
        db = Database()
        await db.connect()

    try:
        replay = BacktestReplay()

        # Si se pidió build-cache(-dir), instanciar el builder apropiado y
        # pasarlo al replay.
        cache_builder = None
        if args.build_cache_dir:
            from backend.backtest.indicator_cache import DailyCacheBuilder
            cache_builder = DailyCacheBuilder(
                cache_dir=args.build_cache_dir,
                metadata_base={
                    "symbol": args.symbol,
                    "mode": args.mode,
                    "indicator_update_interval": 5,
                    "built_by_strategy": args.strategy,
                },
            )
        elif args.build_cache:
            from backend.backtest.indicator_cache import CacheBuilder
            cache_builder = CacheBuilder(
                output_path=args.build_cache,
                metadata={
                    "date_from": args.date_from,
                    "date_to": args.date_to,
                    "symbol": args.symbol,
                    "mode": args.mode,
                    "indicator_update_interval": 5,
                    "built_by_strategy": args.strategy,
                },
            )

        result = await replay.run(
            config, strategies_dir, db=db, cache_builder=cache_builder,
        )

        if cache_builder is not None:
            stats = cache_builder.finalize()
            if "days_written" in stats:
                print(f"\nDailyIndicatorCache built: {stats['dir']}")
                print(f"  days={stats['days_written']} ({stats['first_day']} -> {stats['last_day']})")
                print(f"  total_size={stats['total_size_mb']} MB")
            else:
                print(f"\nIndicator cache built: {stats['path']}")
                print(f"  events={stats['events_total']} (segs={stats['segments']} evals={stats['evaluates']})")
                print(f"  size={stats['file_size_mb']} MB")

        print(f"\nReporte guardado en: {result['report_dir']}")
        if result.get("run_id"):
            print(f"Run ID en DB: {result['run_id']}")

        m = result["metrics"]
        print(f"\nResumen rápido:")
        print(f"  Trades:       {m['total_trades']}")
        print(f"  Win Rate:     {m['win_rate']:.1f}%")
        print(f"  Profit Factor:{m['profit_factor']:.2f}")
        print(f"  PnL:          ${m['total_pnl']:+.2f} ({m['total_pnl_pct']:+.1f}%)")
        print(f"  Max Drawdown: {m['max_drawdown_pct']:.1f}%")
        print(f"  Sharpe:       {m['sharpe_ratio']:.2f}")

    finally:
        if db:
            await db.close()


def main():
    args = parse_args()

    # LB-04: --info sigue siendo un inspector de datos read-only (DataLoader
    # se importa lazy dentro de show_data_info) y no recibe el guard de retiro.
    if args.info:
        show_data_info(args.data_dir, args.symbol)
        return

    # LB-04 RETIREMENT GUARD — la ejecución legacy se niega ANTES de:
    #   - importar backend.backtest.config / replay / report
    #   - abrir conexión a DB (Database.connect)
    #   - crear directorios, logs o el stack recorder/DataLoader
    # Payload machine-readable, espejo del HTTP 410 de los endpoints.
    print(
        json.dumps({
            "success": False,
            "status": "retired",
            "code": "legacy_backtest_retired",
            "message": (
                "El backtester legacy está RETIRADO. Usa el motor Nautilus "
                "(canónico): scripts/run_backtest_nautilus.py (Cribado con "
                "--use-nautilus-cache para señales; Replay Nautilus para PnL "
                "fiel a paper/real). --info sigue disponible como inspector "
                "de datos read-only."
            ),
            "replacement": "scripts/run_backtest_nautilus.py",
        }),
        file=sys.stderr,
    )
    sys.exit(2)

    # ── Código de ejecución legacy, INALCANZABLE desde LB-04 ──────────────
    # Se conserva sin cambios hasta LB-05 (removal de hojas execution-only).

    # RETIRO 3.8b: `POST /api/cache/build` era el ÚNICO lugar que rechazaba
    # construir cache legacy fuera de modo `precise` (HTTP 400). Al retirar ese
    # endpoint, el guard tenía que mudarse acá o se perdía del todo — y su
    # ausencia es silenciosa, no ruidosa: con `--mode fast --build-cache-dir
    # <dir precise>` se escriben snapshots aproximados desde klines dentro del
    # directorio `precise`; `CacheReader` solo valida `version` (nunca el modo)
    # y `GET /api/cache/status` los cuenta como días cubiertos porque glob-ea
    # nombres de archivo. Resultado: tiers de fidelidad mezclados sin un solo
    # warning, que es exactamente lo que la regla de fidelidad prohíbe.
    if (args.build_cache_dir or args.build_cache) and args.mode != "precise":
        print(
            f"ERROR: --build-cache/--build-cache-dir requiere --mode precise "
            f"(recibido: {args.mode!r}).\n"
            f"El cache legacy solo soporta modo precise; mezclar modos en un "
            f"mismo directorio corrompe la fidelidad en silencio.",
            file=sys.stderr,
        )
        sys.exit(2)

    if args.info:
        show_data_info(args.data_dir, args.symbol)
        return

    asyncio.run(run_backtest(args))


if __name__ == "__main__":
    main()
