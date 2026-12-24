#!/usr/bin/env python3
"""Run the standalone hourly aggressive/passive flow indicator (loopback only)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.hourly_flow.config import (  # noqa: E402
    DEFAULT_HOST, DEFAULT_PORT,
)
from backend_nautilus.hourly_flow.service import (  # noqa: E402
    HourlyFlowService, create_app, validate_bind,
)


def _set_low_priority() -> None:
    """Best-effort below-normal CPU priority; never fatal."""
    try:
        import psutil
        proc = psutil.Process()
        if os.name == "nt":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)
    except Exception:
        try:
            if hasattr(os, "nice"):
                os.nice(10)
        except Exception:
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Hourly aggressive/passive flow indicator (loopback only)")
    p.add_argument("--data-root", default="D:/RTB-Flow",
                   help="Recorded data root (read-only); default D:/RTB-Flow")
    p.add_argument("--state-root", default=None,
                   help="State/output root; default <data-root>/results/hourly_flow/live")
    p.add_argument("--host", default=DEFAULT_HOST, help="Loopback bind host (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default 8003)")
    p.add_argument("--rebuild-hours", type=int, default=24,
                   help="Recent closed-hour window rebuilt on startup (default 24)")
    p.add_argument("--no-background-rebuild", action="store_true",
                   help="Build missing closed hours synchronously on refresh instead of in the background")
    p.add_argument("--depth-provider", choices=("live", "cryptohftdata"), default="live")
    p.add_argument("--no-positioning", action="store_true",
                   help="Disable Binance public positioning REST collection")
    p.add_argument("--positioning-backfill-days", type=int, default=30)
    p.add_argument("--model-score-file", default=None,
                   help="Live model score JSON (read-only); default <data-root>/results/multi_signal/live/score.json")
    p.add_argument("--log-level", default="warning")
    return p.parse_args(argv)


def _run_refresh_loop(service: HourlyFlowService, stop: threading.Event, interval_s: float = 2.0) -> None:
    while not stop.is_set():
        try:
            service.refresh()
        except Exception:
            pass
        stop.wait(interval_s)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        host, port = validate_bind(args.host, args.port)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.rebuild_hours < 0:
        print("--rebuild-hours must be >= 0", file=sys.stderr)
        return 2
    _set_low_priority()
    data_root = Path(args.data_root)
    state_root = Path(args.state_root) if args.state_root else (data_root / "results" / "hourly_flow" / "live")
    service = HourlyFlowService(
        data_root, state_root,
        rebuild_hours=args.rebuild_hours,
        depth_provider=args.depth_provider,
        positioning_enabled=not args.no_positioning,
        positioning_backfill_days=args.positioning_backfill_days,
        model_score_file=args.model_score_file,
        background_rebuild=not args.no_background_rebuild,
    )
    stop = threading.Event()
    worker = threading.Thread(target=_run_refresh_loop, args=(service, stop), name="hourly-flow-refresh", daemon=True)
    worker.start()
    app = create_app(service)
    try:
        import uvicorn
        uvicorn.run(app, host=host, port=port, log_level=args.log_level)
    finally:
        stop.set()
        service.shutdown(timeout=5.0)
        worker.join(timeout=5.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
