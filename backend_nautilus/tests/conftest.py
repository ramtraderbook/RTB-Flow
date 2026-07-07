"""Pytest config for backend_nautilus tests."""

from __future__ import annotations

import os

# Finding #9 (env-less legacy import): several cross-engine parity tests import
# legacy `backend.config`, which instantiates a pydantic `Settings()` requiring
# BINANCE_API_KEY / BINANCE_API_SECRET. In an env-less worktree/CI these tests
# ERROR at collection, silently disabling the INVIOLABLE Legacy<->Nautilus
# byte-parity guardrail. These are calc-parity tests only (no Binance network
# calls), so injecting placeholder credentials is safe. `setdefault` NEVER
# clobbers a real environment value.
os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

import pytest


def pytest_configure(config):
    """Register custom markers used by this test suite."""
    config.addinivalue_line(
        "markers",
        "slow: marks tests as slow (deselect with '-m \"not slow\"')",
    )


@pytest.fixture(scope="session", autouse=True)
def _nautilus_logging_guard():
    """Inicializa el logging nativo de nautilus una sola vez por sesión.

    El logger Rust de nautilus_trader aborta con "Fatal Python error: Aborted"
    (`logging_init`) cuando se re-inicializa a lo largo de los múltiples
    ``BacktestEngine`` creados dentro de un mismo proceso pytest — el modo en
    que corre el gate de fidelidad en CI (Python 3.14 + nautilus 1.227.0, un
    solo proceso). Sostener un único ``LogGuard`` durante toda la sesión deja
    el logger global inicializado, de modo que la inicialización de logging por
    engine reusa el guard existente en lugar de re-inicializar y abortar.
    """
    from nautilus_trader.common.component import init_logging

    guard = init_logging(bypass=True)
    try:
        yield
    finally:
        # Mantener la referencia viva hasta el teardown de la sesión.
        del guard
