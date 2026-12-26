"""Paper-only boundary: only sandbox execution, no keys read or accepted."""
from __future__ import annotations

from pathlib import Path

import pytest


MODEL_BOT_DIR = Path(__file__).resolve().parents[3] / "backend_nautilus" / "model_bot"
RUNNER = Path(__file__).resolve().parents[3] / "scripts" / "run_model_paper.py"
SUPERVISOR = Path(__file__).resolve().parents[3] / "scripts" / "model_paper_supervisor.py"


def test_model_bot_sources_have_no_real_exec_client_or_key_reads():
    forbidden = (
        "BinanceLiveExecClientFactory",
        "BinanceExecClientConfig",
        "RTBBinanceExecClientFactory",
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BINANCE_FUTURES_TESTNET_API_KEY",
        "BINANCE_FUTURES_TESTNET_API_SECRET",
        "MAINNET_CONFIRM_TOKEN",
        "testnet_exec",
        "mainnet_exec",
        "--real",
    )
    files = list(MODEL_BOT_DIR.glob("*.py")) + [RUNNER, SUPERVISOR]
    for path in files:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{token!r} must not appear in {path}"


def test_build_sandbox_config_only_sandbox_and_no_keys():
    from decimal import Decimal

    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig

    from backend_nautilus.model_bot.config import default_bot_config
    from backend_nautilus.model_bot.sandbox import build_sandbox_client_config

    cfg = default_bot_config()
    sc = build_sandbox_client_config(cfg.accounts["A"], starting_balance=10000.0)
    assert isinstance(sc, SandboxExecutionClientConfig)
    assert sc.venue == "BINANCE"
    assert sc.trade_execution is False
    assert sc.default_leverage == Decimal("1")
    sb = build_sandbox_client_config(cfg.accounts["B"], starting_balance=250.0)
    assert sb.default_leverage == Decimal("3")


def test_runner_rejects_api_key_cli_flags(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("run_model_paper_test", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    for flag in ("--api-key", "--api-secret", "--testnet-exec", "--real"):
        with pytest.raises(SystemExit):
            mod.parse_args(["--account", "A", flag, "x"])
