"""Small deterministic synthetic market inputs for the indicator oracle."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

CASES = {
    "weekend": ("2026-03-06", 4),
    "gaps": ("2026-03-10", 1),
    "quarter": ("2026-03-31", 2),
    "week": ("2026-03-08", 2),
    "boundaries": ("2026-03-10", 1),
}


def generate_tape(root: Path, case: str) -> list[str]:
    """Write aggTrades beneath root and return UTC days; other feeds are absent."""
    first, count = CASES[case]
    start = datetime.fromisoformat(first).replace(tzinfo=timezone.utc)
    rng = np.random.default_rng(20261202)
    days = []
    for index in range(count):
        day = start + timedelta(days=index)
        name = day.strftime("%Y-%m-%d")
        days.append(name)
        midnight = int(day.timestamp() * 1000)
        empty = case == "weekend" and day.weekday() in (5, 6)
        offsets = rng.choice(np.arange(0, 86_400_000, 30_000, dtype="int64"), size=1800, replace=False) if not empty else np.array([], dtype="int64")
        if case == "gaps":
            offsets = offsets[(offsets >= 3_600_000) & ~((offsets >= 7_200_000) & (offsets < 9_000_000))]
        if case == "boundaries":
            offsets = np.unique(np.concatenate((offsets, np.array([300_000, 900_000, 3_600_000]))))
        offsets.sort()
        size = len(offsets)
        price = (100_000 + np.cumsum(rng.integers(-10, 11, size=size)) / 10).astype("float64")
        quantity = (rng.integers(1, 200, size=size) / 1000).astype("float64")
        frame = pd.DataFrame({"agg_trade_id": np.arange(size, dtype="int64"), "price": price,
                              "quantity": quantity, "first_trade_id": np.arange(size, dtype="int64"),
                              "last_trade_id": np.arange(size, dtype="int64"), "timestamp": midnight + offsets,
                              "is_buyer_maker": rng.integers(0, 2, size=size).astype(bool)})
        directory = Path(root) / "btcusdt" / "aggTrades"
        directory.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return days
