#!/usr/bin/env python3
"""CLI del backtester legacy — RETIRADO (LB-05): solo inspector ``--info``.

La ejecución de backtests del motor legacy está RETIRADA: cualquier
invocación sin ``--info`` imprime el contrato de retiro (una línea JSON en
stderr) y sale con código 2, ANTES de importar el motor, abrir DB, crear
directorios o escribir logs. Los flags de ejecución (``--strategy``,
``--build-cache``/``--build-cache-dir``, etc.) se aceptan por compatibilidad
de invocación pero ya no hacen nada: la ejecución se niega siempre.

Usa el motor Nautilus (canónico): ``scripts/run_backtest_nautilus.py``
(Cribado con ``--use-nautilus-cache`` para filtrar candidatos por señales;
Replay Nautilus para PnL fiel).

``--info`` sigue disponible como inspector de datos read-only (DataLoader).
"""

import argparse
import os
import sys

# Añadir raíz del proyecto al path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# LB-05: los imports del motor legacy de ejecución (config, replay) ya no
# existen en este script — el guard de retiro en main() sale antes de
# importarlos. ``backend.backtest.data_loader`` se importa lazy dentro de
# show_data_info() (solo rama --info, read-only). El import module-level de
# backend.backtest.report (sin uso real en este script) fue eliminado en
# LB-04.


def parse_args():
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Backtesting Engine (RETIRADO: solo --info)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
La ejecución de backtests del motor legacy está RETIRADA: sin --info, este
CLI imprime el contrato de retiro (JSON) y sale con código 2.

Motor canónico:
  python scripts/run_backtest_nautilus.py --strategy momentum_long --from 2026-03-01 --to 2026-03-31
  python scripts/run_backtest_nautilus.py --strategy momentum_long --use-nautilus-cache  # Cribado

Ejemplo activo:
  # Ver datos disponibles (inspector read-only)
  python scripts/run_backtest.py --info
        """,
    )

    parser.add_argument(
        "--strategy",
        default="all",
        help='(RETIRADO, sin efecto) Nombre de la estrategia YAML o "all".',
    )
    parser.add_argument(
        "--from", dest="date_from", default="2025-01-01",
        help="(RETIRADO, sin efecto) Fecha inicio YYYY-MM-DD.",
    )
    parser.add_argument(
        "--to", dest="date_to", default="2025-03-01",
        help="(RETIRADO, sin efecto) Fecha fin YYYY-MM-DD.",
    )
    parser.add_argument(
        "--mode", choices=["fast", "precise"], default="fast",
        help="(RETIRADO, sin efecto) Modo de datos: fast=klines_1m, precise=aggTrades.",
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="(RETIRADO, sin efecto) Capital inicial en USDT.",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="(RETIRADO, sin efecto) Apalancamiento.",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Símbolo en minúsculas (usado por --info). Default: btcusdt",
    )
    parser.add_argument(
        "--data-dir", default="data",
        help="Directorio de datos históricos (usado por --info). Default: data",
    )
    parser.add_argument(
        "--output-dir", default="results",
        help="(RETIRADO, sin efecto) Directorio de salida de reportes.",
    )
    parser.add_argument(
        "--slippage", type=float, default=0.01,
        help="(RETIRADO, sin efecto) Slippage en porcentaje.",
    )
    parser.add_argument(
        "--no-save-trades", action="store_true",
        help="(RETIRADO, sin efecto)",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true",
        help="(RETIRADO, sin efecto)",
    )
    parser.add_argument(
        "--info", action="store_true",
        help="Mostrar datos disponibles y salir (único uso activo)",
    )
    parser.add_argument(
        "--no-db", action="store_true",
        help="(RETIRADO, sin efecto)",
    )
    parser.add_argument(
        "--force-enabled", action="store_true",
        help="(RETIRADO, sin efecto)",
    )

    return parser.parse_args()


def show_data_info(data_dir: str, symbol: str) -> None:
    """Muestra rangos de datos disponibles."""
    # Import lazy — solo la rama --info toca DataLoader.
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


def main():
    args = parse_args()

    # --info sigue siendo un inspector de datos read-only (DataLoader se
    # importa lazy dentro de show_data_info) y no recibe el guard de retiro.
    if args.info:
        show_data_info(args.data_dir, args.symbol)
        return

    # RETIREMENT GUARD — la ejecución legacy se niega ANTES de:
    #   - importar backend.backtest.config / replay / report
    #   - abrir conexión a DB (Database.connect)
    #   - crear directorios, logs o el stack recorder/DataLoader
    # Payload machine-readable desde la única fuente del contrato
    # (backend/backtest/retirement.py), espejo del HTTP 410 de los endpoints.
    from backend.backtest.retirement import emit_cli_refusal

    sys.exit(
        emit_cli_refusal(
            stream=sys.stderr,
            extra=(
                "Este CLI legacy queda retirado: --info sigue disponible como "
                "inspector de datos read-only."
            ),
        )
    )


if __name__ == "__main__":
    main()
