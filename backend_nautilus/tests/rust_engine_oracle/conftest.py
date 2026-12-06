import pytest


def pytest_addoption(parser):
    parser.addoption("--run-oracle-real-day", action="store_true", default=False,
                     help="Run the expensive real-day indicator oracle comparisons")


def pytest_configure(config):
    config.addinivalue_line("markers", "oracle_real_day: expensive real-day oracle replay")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-oracle-real-day"):
        return
    skip = pytest.mark.skip(reason="requires --run-oracle-real-day")
    for item in items:
        if "oracle_real_day" in item.keywords:
            item.add_marker(skip)
