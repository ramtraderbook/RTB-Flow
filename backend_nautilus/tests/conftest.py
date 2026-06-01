"""Pytest config for backend_nautilus tests."""

from __future__ import annotations


def pytest_configure(config):
    """Register custom markers used by this test suite."""
    config.addinivalue_line(
        "markers",
        "slow: marks tests as slow (deselect with '-m \"not slow\"')",
    )
