"""Startup warning coverage for live API exposure."""

import asyncio
from unittest.mock import Mock

import pytest

import backend.main as main


def test_warns_when_non_loopback_host_has_no_live_api_token(monkeypatch) -> None:
    logger = Mock()
    monkeypatch.setattr(main, "logger", logger)

    main.warn_if_live_api_unprotected("0.0.0.0", "")

    logger.warning.assert_called_once()
    assert "RTB_LIVE_API_TOKEN" in logger.warning.call_args.args[0]


def test_does_not_warn_when_host_is_loopback(monkeypatch) -> None:
    logger = Mock()
    monkeypatch.setattr(main, "logger", logger)

    main.warn_if_live_api_unprotected("127.0.0.1", "")

    logger.warning.assert_not_called()


def test_does_not_warn_when_live_api_token_is_configured(monkeypatch) -> None:
    logger = Mock()
    monkeypatch.setattr(main, "logger", logger)

    main.warn_if_live_api_unprotected("0.0.0.0", "configured-token")

    logger.warning.assert_not_called()


def test_lifespan_reads_live_api_token_from_environment(monkeypatch) -> None:
    warn_if_unprotected = Mock()
    monkeypatch.setenv("RTB_LIVE_API_TOKEN", "configured-token")
    monkeypatch.setattr(main, "warn_if_live_api_unprotected", warn_if_unprotected)
    monkeypatch.setattr(main, "Database", Mock(side_effect=RuntimeError("stop after warning")))

    async def enter_lifespan() -> None:
        async with main.lifespan(Mock()):
            pass

    with pytest.raises(RuntimeError, match="stop after warning"):
        asyncio.run(enter_lifespan())

    warn_if_unprotected.assert_called_once_with(
        main.settings.backend_host,
        "configured-token",
    )
