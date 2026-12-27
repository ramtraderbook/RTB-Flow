"""Plain configuration for the model paper bot (frozen values as defaults).

Everything specific to one model lives in ``decisions.py``; this module only
holds the bot id, display name, two accounts, leverage, loss limits, fees and
path layout. No third account exists. No exchange credentials exist here.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
import json

BOT_ID = "btc_multi_signal_v1"
DISPLAY_NAME = "MAREA"
ACCOUNT_IDS = ("A", "B")
DEFAULT_STATE_ROOT = Path("D:/RTB-Flow/results/multi_signal/paper")
DEFAULT_DECISION_SOURCE = Path("D:/RTB-Flow/results/multi_signal/live")

INSTRUMENT_ID = "BTCUSDT-PERP.BINANCE"
SYMBOL = "BTCUSDT"
MAKER_FEE_RATE = 0.0002   # 0.02%
TAKER_FEE_RATE = 0.0005   # 0.05%
SIZE_INCREMENT = 0.001    # BTC step
PRICE_INCREMENT = 0.1     # USDT tick
MIN_NOTIONAL_USDT = 50.0
PENETRATION_BPS = 0.5
DECISION_MAX_AGE_MS = 60 * 60 * 1000
MARKET_DATA_STALE_MS = 60 * 1000
DEFAULT_POLL_INTERVAL_S = 2.0
HEARTBEAT_INTERVAL_MS = 5_000
FUNDING_SETTLEMENT_HOURS_UTC = (0, 8, 16)


@dataclass(frozen=True)
class AccountConfig:
    account_id: str
    display_name: str
    initial_capital: float
    leverage: int
    day_loss_pause_pct: float
    drawdown_warn_pct: float
    drawdown_pause_pct: float
    drawdown_end_pct: float
    # A target worth less than the exchange minimum is taken up to it.
    minimum_order_floor: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "initial_capital": self.initial_capital,
            "leverage": self.leverage,
            "day_loss_pause_pct": self.day_loss_pause_pct,
            "drawdown_warn_pct": self.drawdown_warn_pct,
            "drawdown_pause_pct": self.drawdown_pause_pct,
            "drawdown_end_pct": self.drawdown_end_pct,
            "minimum_order_floor": self.minimum_order_floor,
        }


DEFAULT_ACCOUNTS: dict[str, AccountConfig] = {
    "A": AccountConfig(
        account_id="A",
        display_name="A",
        initial_capital=10_000.0,
        leverage=1,
        day_loss_pause_pct=8.0,
        drawdown_warn_pct=10.0,
        drawdown_pause_pct=15.0,
        drawdown_end_pct=20.0,
    ),
    "B": AccountConfig(
        account_id="B",
        display_name="B",
        initial_capital=500.0,
        leverage=2,
        day_loss_pause_pct=16.0,
        drawdown_warn_pct=20.0,
        drawdown_pause_pct=30.0,
        drawdown_end_pct=40.0,
        minimum_order_floor=True,
    ),
}


@dataclass(frozen=True)
class PaperPaths:
    state_root: Path
    bot_id: str
    account_id: str

    @property
    def root(self) -> Path:
        return Path(self.state_root) / self.bot_id / self.account_id

    @property
    def state_path(self) -> Path:
        return self.root / "state.json"

    @property
    def events_path(self) -> Path:
        return self.root / "events.jsonl"

    @property
    def decisions_path(self) -> Path:
        return self.root / "decisions.jsonl"

    @property
    def orders_path(self) -> Path:
        return self.root / "orders.jsonl"

    @property
    def fills_path(self) -> Path:
        return self.root / "fills.jsonl"

    @property
    def equity_path(self) -> Path:
        return self.root / "equity.jsonl"

    @property
    def limits_path(self) -> Path:
        return self.root / "limits.jsonl"

    @property
    def control_dir(self) -> Path:
        return self.root / "control"

    @classmethod
    def from_config(
        cls,
        config: "BotConfig",
        account_id: str,
        *,
        state_root: str | Path | None = None,
        bot_id: str | None = None,
    ) -> "PaperPaths":
        if account_id not in ACCOUNT_IDS:
            raise ValueError(f"unknown paper account: {account_id!r}")
        return cls(
            state_root=Path(state_root if state_root is not None else config.state_root),
            bot_id=str(bot_id if bot_id is not None else config.bot_id),
            account_id=account_id,
        )


@dataclass(frozen=True)
class BotConfig:
    bot_id: str = BOT_ID
    display_name: str = DISPLAY_NAME
    accounts: dict[str, AccountConfig] = field(default_factory=lambda: dict(DEFAULT_ACCOUNTS))
    decision_source: str = str(DEFAULT_DECISION_SOURCE)
    state_root: str = str(DEFAULT_STATE_ROOT)
    maker_fee: float = MAKER_FEE_RATE
    taker_fee: float = TAKER_FEE_RATE
    size_increment: float = SIZE_INCREMENT
    price_increment: float = PRICE_INCREMENT
    min_notional_usdt: float = MIN_NOTIONAL_USDT
    penetration_bps: float = PENETRATION_BPS
    decision_max_age_ms: int = DECISION_MAX_AGE_MS
    market_data_stale_ms: int = MARKET_DATA_STALE_MS
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S
    heartbeat_interval_ms: int = HEARTBEAT_INTERVAL_MS
    funding_settlement_hours_utc: tuple[int, ...] = FUNDING_SETTLEMENT_HOURS_UTC

    def account(self, account_id: str) -> AccountConfig:
        if account_id not in self.accounts:
            raise ValueError(f"unknown paper account: {account_id!r}")
        return self.accounts[account_id]

    def account_paths(
        self,
        account_id: str,
        *,
        state_root: str | Path | None = None,
        bot_id: str | None = None,
    ) -> PaperPaths:
        return PaperPaths.from_config(
            self, account_id, state_root=state_root, bot_id=bot_id
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "bot_id": self.bot_id,
            "display_name": self.display_name,
            "decision_source": self.decision_source,
            "state_root": self.state_root,
            "maker_fee": self.maker_fee,
            "taker_fee": self.taker_fee,
            "size_increment": self.size_increment,
            "price_increment": self.price_increment,
            "min_notional_usdt": self.min_notional_usdt,
            "penetration_bps": self.penetration_bps,
            "decision_max_age_ms": self.decision_max_age_ms,
            "market_data_stale_ms": self.market_data_stale_ms,
            "accounts": {k: v.as_dict() for k, v in self.accounts.items()},
        }


def _accounts_from_dicts(raw: dict[str, Any]) -> dict[str, AccountConfig]:
    out: dict[str, AccountConfig] = {}
    for account_id in ACCOUNT_IDS:
        base = DEFAULT_ACCOUNTS[account_id]
        data = raw.get(account_id, {}) if isinstance(raw, dict) else {}
        if not isinstance(data, dict):
            data = {}
        out[account_id] = replace(
            base,
            initial_capital=float(data.get("initial_capital", base.initial_capital)),
            leverage=int(data.get("leverage", base.leverage)),
            day_loss_pause_pct=float(data.get("day_loss_pause_pct", base.day_loss_pause_pct)),
            drawdown_warn_pct=float(data.get("drawdown_warn_pct", base.drawdown_warn_pct)),
            drawdown_pause_pct=float(data.get("drawdown_pause_pct", base.drawdown_pause_pct)),
            drawdown_end_pct=float(data.get("drawdown_end_pct", base.drawdown_end_pct)),
            minimum_order_floor=bool(data.get("minimum_order_floor", base.minimum_order_floor)),
        )
    return out


def default_bot_config(**overrides: Any) -> BotConfig:
    """Return the frozen default configuration with optional plain overrides."""
    cfg = BotConfig()
    if overrides:
        accounts = overrides.pop("accounts", None)
        if accounts:
            cfg = replace(cfg, accounts=_accounts_from_dicts(accounts))
        if overrides:
            allowed = set(BotConfig.__dataclass_fields__) - {"accounts"}
            unknown = set(overrides) - allowed
            if unknown:
                raise ValueError(f"unknown config option(s): {sorted(unknown)}")
            for key, value in overrides.items():
                if key == "funding_settlement_hours_utc" and value is not None:
                    value = tuple(int(x) for x in value)
                elif key == "display_name" and value is not None:
                    value = str(value)
                elif key == "bot_id" and value is not None:
                    value = str(value)
                cfg = replace(cfg, **{key: value})
    # Ensure exactly accounts A and B.
    if set(cfg.accounts) != set(ACCOUNT_IDS):
        cfg = replace(cfg, accounts={k: cfg.accounts[k] for k in ACCOUNT_IDS})
    return cfg


def load_bot_config(path: str | Path | None = None, **overrides: Any) -> BotConfig:
    """Load plain JSON configuration overrides (defaults otherwise)."""
    data: dict[str, Any] = {}
    if path is not None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("config file must contain a JSON object")
        data = dict(data)
        data.pop("bot_id", None) if "bot_id" not in overrides else None
    data.update(overrides)
    return default_bot_config(**data)
