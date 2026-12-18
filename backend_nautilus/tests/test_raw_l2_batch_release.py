"""Lifetime checks for the CLI's chunked parquet Replay feed."""

from weakref import ref

import pandas as pd
import pytest

from backend_nautilus.backtest import engine_runner
from backend_nautilus.data import catalog_helpers
from scripts.run_backtest_nautilus import _run_day_chunked_by_subwindow


class _Snapshot:
    def __init__(self, number):
        self.number = number


class _Batch(list):
    """List with weak references so the batch and its contents can be tracked."""


class _Batches:
    def __init__(self, sizes):
        self.sizes = iter(sizes)
        self.calls = 0
        self.previous = ()

    def __iter__(self):
        return self

    def __next__(self):
        assert all(obj() is None for obj in self.previous), (
            f"batch {self.calls} is still reachable at the next iterator request"
        )
        self.calls += 1
        size = next(self.sizes)
        batch = _Batch(_Snapshot(self.calls * 10 + i) for i in range(size))
        self.previous = (ref(batch), *(ref(snapshot) for snapshot in batch))
        return batch


class _Engine:
    def __init__(self):
        self.pending = None
        self.events = []

    def add_data(self, batch, *, client_id, sort):
        assert self.pending is None
        self.pending = batch
        self.events.append(("add", str(client_id), sort))

    def sort_data(self):
        self.events.append("sort")

    def run(self, *, streaming):
        self.events.append(("run", streaming, tuple(s.number for s in self.pending)))

    def clear_data(self):
        self.pending = None
        self.events.append("clear")


@pytest.mark.parametrize("residual_sizes", [(), (2, 0)], ids=["exact", "residual"])
def test_raw_l2_releases_each_batch_before_requesting_the_next(monkeypatch, capsys, residual_sizes):
    # Two windows; no bars or trades so only raw-L2 owns engine data here.
    batches = _Batches((2, 1, *residual_sizes))
    monkeypatch.setattr(engine_runner, "_RAW_L2_ENGINE_BATCH_MS", 43_200_000)
    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", lambda *args: batches)
    monkeypatch.setattr(catalog_helpers, "bars_from_df", lambda *args: [])
    engine = _Engine()

    def run():
        return _run_day_chunked_by_subwindow(
            engine=engine, instrument=None, df=pd.DataFrame({"timestamp": []}),
            day_str="2026-10-05", day_start_ms=0, feed_bracket_quotes=False,
            depth_active=False, raw_l2_active=True, data_dir="unused", symbol="btcusdt",
            last_tick_price=None, last_tick_ts_ns=None,
        )

    if residual_sizes:
        with pytest.raises(RuntimeError) as exc:
            run()
        assert str(exc.value) == (
            "[Nautilus] day 2026-10-05: 2 raw-L2 engine batch(es) left unconsumed "
            "after 2 sub-window(s) — the sub-window grid and iter_raw_l2()'s internal "
            "20min grid drifted out of alignment (expected an exact 1:1 correspondence)."
        )
    else:
        assert run() == (None, None)

    assert batches.calls == 3 + len(residual_sizes)
    assert engine.events == [
        ("add", "BINANCE", False), "sort", ("run", True, (10, 11)), "clear",
        ("add", "BINANCE", False), "sort", ("run", True, (20,)), "clear",
    ]
    assert engine.pending is None
    assert capsys.readouterr() == ("", "")
