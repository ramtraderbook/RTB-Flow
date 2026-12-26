"""Shared fixtures/helpers for model paper bot tests (simulated only, no keys)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_exchange_credentials(monkeypatch):
    """The model paper bot must never depend on exchange credentials."""
    for name in (
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BINANCE_FUTURES_TESTNET_API_KEY",
        "BINANCE_FUTURES_TESTNET_API_SECRET",
        "TESTNET_EXEC_ENABLED",
        "MAINNET_EXEC_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)


class FakePort:
    """Deterministic execution port recording every action."""

    def __init__(self) -> None:
        self.limit_orders: list[dict] = []
        self.market_orders: list[dict] = []
        self.cancels: list[str] = []
        self.adjustments: list[tuple[float, int | None]] = []
        self.restore_prepared: list[tuple[float, float]] = []

    def submit_limit(self, *, client_order_id, side, quantity, price, tags=()):
        self.limit_orders.append(
            {
                "client_order_id": client_order_id,
                "side": side,
                "quantity": float(quantity),
                "price": float(price),
                "tags": tuple(tags),
            }
        )

    def submit_market(self, *, client_order_id, side, quantity, tags=(), price=None):
        self.market_orders.append(
            {
                "client_order_id": client_order_id,
                "side": side,
                "quantity": float(quantity),
                "tags": tuple(tags),
            }
        )

    def cancel(self, client_order_id: str):
        self.cancels.append(client_order_id)

    def adjust_cash(self, delta_usdt: float, ts_ms: int | None = None):
        self.adjustments.append((float(delta_usdt), ts_ms))

    def prepare_restore(self, price: float, quantity: float):
        self.restore_prepared.append((float(price), float(quantity)))


@pytest.fixture
def fake_port():
    return FakePort()


def make_config(tmp_path: Path, **overrides):
    from backend_nautilus.model_bot.config import default_bot_config

    kwargs = {
        "state_root": str(tmp_path / "paper"),
        "decision_source": str(tmp_path / "live"),
    }
    kwargs.update(overrides)
    return default_bot_config(**kwargs)


def make_session(tmp_path: Path, account: str = "A", port=None, **config_overrides):
    from backend_nautilus.model_bot.state import PaperStateStore, PaperPaths
    from backend_nautilus.model_bot.session import PaperSession

    cfg = make_config(tmp_path, **config_overrides)
    acc = cfg.accounts[account]
    paths = PaperPaths.from_config(cfg, account)
    store = PaperStateStore(paths)
    port = port if port is not None else FakePort()
    session = PaperSession(cfg, acc, store, port)
    return session, port, cfg, acc


def decision_payload(
    *,
    decision_ts: str = "2026-12-26T12:00:00Z",
    generated_at: str = "2026-12-26T12:12:00Z",
    target_exposure: float = 0.25,
    previous_exposure: float = 0.0,
    decision_status: str = "applied",
    history: bool = True,
    extra_history: dict | None = None,
    **overrides,
):
    score = {
        "approved_for_trading": False,
        "generated_at": generated_at,
        "hour_ts": "2026-12-26T13:00:00Z",
        "score_status": "ok",
        "score_percentile": 60.0,
        "label": "neutral",
        "decision_ts": decision_ts,
        "execution_ts": "2026-12-26T12:05:00Z",
        "decision_score_percentile": 60.0,
        "decision_status": decision_status,
        "target_exposure": target_exposure,
        "previous_exposure": previous_exposure,
        "rules": {"long": 2, "short": 1, "flat": 9},
        "next_decision_ts": "2026-12-26T16:00:00Z",
        "contributions_ridge": {"order_flow": 0.1},
        "data_quality": {"not_available_reasons": []},
    }
    score.update(overrides)
    hist = {
        "decision_ts": decision_ts,
        "execution_ts": "2026-12-26T12:05:00Z",
        "generated_at": generated_at,
        "decision_score_percentile": 60.0,
        "decision_status": decision_status,
        "target_exposure": target_exposure,
        "previous_exposure": previous_exposure,
        "rules": {"long": 2, "short": 1, "flat": 9},
        "model_month": "2026-12",
        "approved_for_trading": False,
    }
    if extra_history:
        hist.update(extra_history)
    return score, (hist if history else None)


def write_decision_source(
    source_dir: Path,
    *,
    decision_ts: str = "2026-12-26T12:00:00Z",
    generated_at: str = "2026-12-26T12:12:00Z",
    target_exposure: float = 0.25,
    previous_exposure: float = 0.0,
    append_history: bool = False,
    **kwargs,
):
    """Write score.json and history.jsonl atomically into a decision source dir."""
    source_dir.mkdir(parents=True, exist_ok=True)
    score, hist = decision_payload(
        decision_ts=decision_ts,
        generated_at=generated_at,
        target_exposure=target_exposure,
        previous_exposure=previous_exposure,
        **kwargs,
    )
    tmp = source_dir / ".score.tmp"
    tmp.write_text(json.dumps(score, indent=2), encoding="utf-8")
    tmp.replace(source_dir / "score.json")
    history_path = source_dir / "history.jsonl"
    if hist is not None:
        lines = []
        if append_history and history_path.is_file():
            existing = history_path.read_text(encoding="utf-8").splitlines()
            if any(
                json.loads(line).get("decision_ts") == decision_ts
                for line in existing
                if line.strip()
            ):
                lines = existing
            else:
                lines = existing + [json.dumps(hist)]
        else:
            lines = [json.dumps(hist)]
        tmp_h = source_dir / ".history.tmp"
        tmp_h.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp_h.replace(history_path)
    return score, hist


def valid_check(
    source_dir: Path,
    now_ms: int,
    *,
    decision_ts: str = "2026-12-26T12:00:00Z",
    generated_at: str = "2026-12-26T12:12:00Z",
    target_exposure: float = 0.25,
    previous_exposure: float = 0.0,
    append_history: bool = False,
    **kwargs,
):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision

    write_decision_source(
        source_dir,
        decision_ts=decision_ts,
        generated_at=generated_at,
        target_exposure=target_exposure,
        previous_exposure=previous_exposure,
        append_history=append_history,
        **kwargs,
    )
    loaded = read_decision_source(source_dir)
    return validate_decision(loaded, now_ms)
