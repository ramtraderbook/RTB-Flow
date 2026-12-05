"""Regression tests for Settings env loading in backend.config."""

from pydantic import ValidationError
import pytest

from backend.config import Settings


def test_settings_accepts_optional_binance_futures_testnet_keys(tmp_path, monkeypatch):
    for key in (
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BINANCE_FUTURES_TESTNET_API_KEY",
        "BINANCE_FUTURES_TESTNET_API_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "BINANCE_API_KEY=live-key\n"
        "BINANCE_API_SECRET=live-secret\n"
        "BINANCE_FUTURES_TESTNET_API_KEY=testnet-key\n"
        "BINANCE_FUTURES_TESTNET_API_SECRET=testnet-secret\n",
        encoding="utf-8",
    )

    loaded = Settings(_env_file=env_file)
    assert loaded.binance_api_key == "live-key"
    assert loaded.binance_api_secret == "live-secret"
    assert loaded.binance_futures_testnet_api_key == "testnet-key"
    assert loaded.binance_futures_testnet_api_secret == "testnet-secret"


def test_settings_defaults_testnet_keys_to_empty_and_rejects_unknown_extra(tmp_path, monkeypatch):
    for key in (
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "BINANCE_FUTURES_TESTNET_API_KEY",
        "BINANCE_FUTURES_TESTNET_API_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)

    minimal_env = tmp_path / "minimal.env"
    minimal_env.write_text(
        "BINANCE_API_KEY=live-key\n"
        "BINANCE_API_SECRET=live-secret\n",
        encoding="utf-8",
    )
    loaded = Settings(_env_file=minimal_env)
    assert loaded.binance_futures_testnet_api_key == ""
    assert loaded.binance_futures_testnet_api_secret == ""

    extra_env = tmp_path / "extra.env"
    extra_env.write_text(
        "BINANCE_API_KEY=live-key\n"
        "BINANCE_API_SECRET=live-secret\n"
        "UNEXPECTED_TYPO_KEY=boom\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        Settings(_env_file=extra_env)
