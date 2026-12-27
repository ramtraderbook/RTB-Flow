#!/usr/bin/env python3
"""Run one simulated account of the model paper bot (sandbox only, no keys)."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.model_bot.config import (  # noqa: E402
    ACCOUNT_IDS,
    BOT_ID,
    DEFAULT_STATE_ROOT,
    DISPLAY_NAME,
    INSTRUMENT_ID,
    load_bot_config,
)
from backend_nautilus.model_bot.decisions import write_decision_pair  # noqa: E402
from backend_nautilus.model_bot.freshness import SteadyClock  # noqa: E402
from backend_nautilus.model_bot.sandbox import (  # noqa: E402
    SandboxLiveExecClientFactory,
    build_node_config,
    build_sandbox_client_config,
    set_active_client,
)
from backend_nautilus.model_bot.session import PaperSession  # noqa: E402
from backend_nautilus.model_bot.state import (  # noqa: E402
    ConfigMismatch,
    FileLock,
    PaperStateStore,
    compute_restore_starting_balance,
    new_state,
    _atomic_write_json,
)
from backend_nautilus.model_bot.strategy import ModelPaperStrategy  # noqa: E402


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


def drop_exchange_environment() -> None:
    """The Nautilus adapter must find no exchange credential to pick up."""
    for name in list(os.environ):
        if name.upper().startswith(("BINANCE_", "TESTNET_", "MAINNET_")):
            del os.environ[name]


def _write_identity(root: Path) -> None:
    """Who holds the account lock, so a supervisor can verify before any kill."""
    import psutil

    me = psutil.Process()
    temporary = root / "worker.pid.tmp"
    temporary.write_text(json.dumps({"pid": me.pid, "create_time": me.create_time()}),
                         encoding="utf-8")
    os.replace(temporary, root / "worker.pid")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            f"Model paper bot ({DISPLAY_NAME}, bot_id={BOT_ID}) — "
            "simulated sandbox account only, never real orders"
        )
    )
    p.add_argument("--account", required=True, choices=list(ACCOUNT_IDS))
    p.add_argument("--bot-id", default=None, choices=[BOT_ID], help=f"bot id (default {BOT_ID})")
    p.add_argument("--state-root", default=None,
                   help="Paper state root (default D:/RTB-Flow/results/multi_signal/paper)")
    p.add_argument("--decision-source", default=None,
                   help="Decision source directory (default live scorer directory, read-only)")
    p.add_argument("--config", default=None, help="Optional plain JSON config overrides")
    p.add_argument("--dry-run", action="store_true",
                   help="Run in a scratch state directory; never touches live paper state")
    p.add_argument("--synthetic-decisions", action="store_true",
                   help="Write a timed synthetic open/change/close decision source (dry-run only)")
    p.add_argument("--synthetic-stage-seconds", type=float, default=45.0)
    p.add_argument("--poll-interval", type=float, default=None)
    p.add_argument("--log-level", default="info")
    p.add_argument("--log-file", default=None)
    return p.parse_args(argv)


def _synthetic_writer(source_dir: Path, stop: threading.Event, stage_seconds: float,
                      market_ready) -> None:
    stages = [0.5, 0.8, -0.3, 0.0]
    previous = 0.0
    while not market_ready() and not stop.wait(0.5):
        pass
    stop.wait(2.0)
    for target in stages:
        if stop.is_set():
            return
        now_ms = int(time.time() * 1000)
        decision_ts_ms = now_ms - 1000
        try:
            write_decision_pair(
                source_dir,
                decision_ts_ms=decision_ts_ms,
                generated_at_ms=now_ms,
                target_exposure=target,
                previous_exposure=previous,
            )
            previous = target
        except Exception:
            pass
        stop.wait(max(0.5, float(stage_seconds)))


def _setup_logging(args: argparse.Namespace) -> logging.Logger:
    level = getattr(logging, str(args.log_level).upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if args.log_file:
        path = Path(args.log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(
            path, maxBytes=1_000_000, backupCount=5, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("model_paper")


def _hold_mismatched(store: PaperStateStore, reason: str, log: logging.Logger) -> int:
    """Trade nothing and change nothing but the reason and heartbeat, until stopped."""
    log.error("%s account stopped: %s; run reset-account", DISPLAY_NAME, reason)
    stop_file = store.paths.control_dir / "stop.request"
    while not stop_file.is_file():
        state = json.loads(store.paths.state_path.read_text(encoding="utf-8"))
        state["config_mismatch"] = reason
        state["last_heartbeat_ts"] = int(time.time() * 1000)
        _atomic_write_json(store.paths.state_path, state)
        time.sleep(1.0)
    stop_file.unlink(missing_ok=True)
    return 0


async def _run_node(build_node, strategy, store: PaperStateStore, log: logging.Logger) -> int:
    # The node binds to the running loop, so it is built inside it.
    node = build_node(asyncio.get_running_loop())
    stop_file = store.paths.control_dir / "stop.request"
    task = asyncio.create_task(node.run_async())
    try:
        while not task.done() and not strategy.stop_requested:
            if stop_file.is_file():
                strategy.poll_now()
                if strategy.stop_requested:
                    break
            await asyncio.sleep(0.25)
    finally:
        try:
            await node.stop_async()
        except Exception as exc:
            log.warning("node stop failed: %s", exc)
        try:
            await asyncio.wait_for(task, timeout=15.0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.warning("node task ended with error: %s", type(exc).__name__)
    if strategy.session.state is None:
        log.error("node never started the strategy (no connection to market data)")
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    log = _setup_logging(args)
    _set_low_priority()
    if args.synthetic_decisions and not args.dry_run:
        print("ERROR: --synthetic-decisions requires --dry-run", file=sys.stderr)
        return 2
    if args.synthetic_decisions and (args.decision_source or args.config):
        print("ERROR: --synthetic-decisions writes its own scratch source; "
              "drop --decision-source and --config", file=sys.stderr)
        return 2
    if args.dry_run and args.state_root:
        production = DEFAULT_STATE_ROOT.resolve()
        chosen = Path(args.state_root).resolve()
        if chosen == production or production in chosen.parents:
            print("ERROR: --dry-run refuses the production paper state root", file=sys.stderr)
            return 2
    drop_exchange_environment()

    config_overrides: dict = {}
    if args.bot_id:
        config_overrides["bot_id"] = args.bot_id
    if args.state_root:
        config_overrides["state_root"] = args.state_root
    if args.decision_source:
        config_overrides["decision_source"] = args.decision_source
    if args.poll_interval is not None:
        config_overrides["poll_interval_s"] = float(args.poll_interval)

    if args.dry_run and not args.state_root:
        scratch = tempfile.mkdtemp(prefix="model_paper_dry_")
        config_overrides["state_root"] = scratch
    if args.synthetic_decisions:
        config_overrides["decision_source"] = str(
            Path(config_overrides["state_root"]) / f"synthetic_live_{args.account}")

    try:
        cfg = load_bot_config(args.config, **config_overrides)
    except Exception as exc:
        print(f"ERROR: config invalid: {exc}", file=sys.stderr)
        return 2
    try:
        account = cfg.account(args.account)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    paths = cfg.account_paths(account.account_id)
    store = PaperStateStore(paths)
    lock = FileLock(paths.root / "worker.lock")
    if not lock.acquire():
        print(f"ERROR: account {account.account_id} already has a running writer", file=sys.stderr)
        return 4
    now_ms = int(time.time() * 1000)
    if store.exists():
        try:
            state_before = store.load(cfg, account, now_ms)
        except ConfigMismatch as exc:
            _write_identity(paths.root)
            try:
                return _hold_mismatched(store, str(exc), log)
            finally:
                lock.release()
    else:
        state_before = new_state(cfg, account, now_ms)
        store.save(state_before)
    starting_balance, _, _ = compute_restore_starting_balance(state_before, account, cfg)

    synthetic_stop = threading.Event()
    synthetic_thread = None
    _write_identity(paths.root)

    try:
        from nautilus_trader.adapters.binance.common.enums import (
            BinanceAccountType,
            BinanceEnvironment,
        )
        from nautilus_trader.adapters.binance.config import (
            BinanceDataClientConfig,
            BinanceInstrumentProviderConfig,
        )
        from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
        from nautilus_trader.live.node import TradingNode

        from backend_nautilus.data.catalog_helpers import make_instrument
    except Exception as exc:
        print(f"ERROR: Nautilus import failed: {exc}", file=sys.stderr)
        return 2

    data_config = BinanceDataClientConfig(
        account_type=BinanceAccountType.USDT_FUTURES,
        use_agg_trade_ticks=True,
        environment=BinanceEnvironment.LIVE,
        instrument_provider=BinanceInstrumentProviderConfig(
            load_ids=frozenset({INSTRUMENT_ID})
        ),
    )
    exec_config = build_sandbox_client_config(account, starting_balance=starting_balance)
    node_config = build_node_config(
        f"MODEL-PAPER-{account.account_id}-{cfg.bot_id}", exec_config,
        data_clients={"BINANCE": data_config}, log_level=str(args.log_level).upper(),
    )

    clock = SteadyClock()  # a host clock step cannot distort ages or durations
    session = PaperSession(cfg, account, store, port=None, now_fn=clock, dry_run=args.dry_run)
    session.fetch_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="model-paper-fetch")
    strategy = ModelPaperStrategy(
        bot_config=cfg,
        account=account,
        store=store,
        decision_source=cfg.decision_source,
        session=session,
        now_fn=clock,
        wall_fn=lambda: int(time.time() * 1000),
        dry_run=args.dry_run,
    )
    session.port = strategy

    log.info(
        "%s account=%s bot_id=%s simulated=true state=%s starting_balance=%.4f leverage=%s",
        cfg.display_name, account.account_id, cfg.bot_id, paths.root,
        starting_balance, account.leverage,
    )
    def build_node(loop):
        node = TradingNode(config=node_config, loop=loop)
        node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
        node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
        node.build()
        node.kernel.cache.add_instrument(
            make_instrument(taker_fee=cfg.taker_fee, maker_fee=cfg.maker_fee))
        node.trader.add_strategy(strategy)
        return node

    if args.synthetic_decisions:
        log.info("%s dry-run synthetic decision source: %s (%.0fs per stage)",
                 cfg.display_name, cfg.decision_source, args.synthetic_stage_seconds)
        synthetic_thread = threading.Thread(
            target=_synthetic_writer,
            args=(Path(cfg.decision_source), synthetic_stop, args.synthetic_stage_seconds,
                  lambda: session.gate.seen_fresh),
            name="model-paper-synthetic",
            daemon=True,
        )
        synthetic_thread.start()

    try:
        code = asyncio.run(_run_node(build_node, strategy, store, log))
        log.info("%s account=%s exited code=%s (simulated paper)",
                 cfg.display_name, account.account_id, code)
        return code
    except KeyboardInterrupt:
        log.info("%s account=%s interrupted", cfg.display_name, account.account_id)
        return 0
    except Exception as exc:
        log.exception("model paper runner failed: %s", exc)
        try:
            session._log("events", {"event": "runner_error", "error": f"{type(exc).__name__}: {exc}"})
            session._persist("runner_error")
        except Exception:
            pass
        return 3
    finally:
        synthetic_stop.set()
        if synthetic_thread is not None:
            synthetic_thread.join(timeout=2.0)
        set_active_client(None)
        session.fetch_pool.shutdown(wait=False, cancel_futures=True)
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
