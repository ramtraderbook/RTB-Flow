"""Cross-engine footprint parity + the ONE intentional boundary divergence.

Imbalance/Footprint forensic audit (Track B), finding #1: the Legacy and Nautilus
FootprintCalculators were asserted "byte-identical" but no test compared them
across engines, and they DO differ at the exact TF boundary:

    Legacy  : period_start_ms <= ts <  period_end_ms   (half-open)
    Nautilus: period_start_ms <= ts <= period_end_ms   (Nautilus live delivers a
                                                         tick at period_end_ms)

This test locks BOTH facts: (1) for every non-boundary trade the two engines are
byte-identical, and (2) a trade at exactly period_end_ms is the sole allowed
divergence — Legacy excludes it, Nautilus includes it. If either engine's core
footprint math drifts, test (1) fails; if the boundary convention silently
changes, test (2) fails.
"""
from __future__ import annotations

import os

# Legacy footprint import pulls backend.config (Settings) at module load.
os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.footprint import FootprintCalculator as LegacyFootprint  # noqa: E402
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator as NautilusFootprint  # noqa: E402

TF = "5m"
PERIOD_START = 0
PERIOD_END = 300_000  # 5m = 300s = 300_000 ms


def _trade(ts_ms: int, price: float, qty: float, *, buyer_maker: bool) -> dict:
    return {"timestamp": ts_ms, "price": price, "quantity": qty, "is_buyer_maker": buyer_maker}


# Interior trades (all strictly inside the bar) building a non-trivial profile:
# several price levels, mixed aggressor sides, varied volume.
_INTERIOR = [
    _trade(1_000, 68_000.0, 1.0, buyer_maker=False),   # aggressive buy
    _trade(2_000, 68_000.0, 3.0, buyer_maker=True),    # aggressive sell
    _trade(3_000, 68_100.0, 2.0, buyer_maker=False),
    _trade(4_000, 68_200.0, 5.0, buyer_maker=False),   # heavy → VPOC candidate
    _trade(5_000, 68_200.0, 1.0, buyer_maker=True),
    _trade(6_000, 68_300.0, 1.0, buyer_maker=False),
    _trade(7_000, 68_500.0, 1.0, buyer_maker=True),    # gap 68_300→68_500 → single print
]

_KEYS = (
    f"footprint_vpoc_{TF}",
    f"footprint_vah_{TF}",
    f"footprint_val_{TF}",
    f"footprint_poc_delta_{TF}",
    f"footprint_single_prints_{TF}",
    f"footprint_high_vol_nodes_{TF}",
    f"footprint_low_vol_nodes_{TF}",
)


def _run(calc, trades: list[dict]) -> dict:
    calc.open_period(TF, PERIOD_START)
    for t in trades:
        calc.add_trade(t)
    calc.close_period(TF, float(PERIOD_START))
    return calc.get_all_indicators(TF)


def test_footprint_byte_identical_for_non_boundary_trades() -> None:
    legacy = _run(LegacyFootprint(), _INTERIOR)
    nautilus = _run(NautilusFootprint(), _INTERIOR)

    for key in _KEYS:
        assert legacy[key] == nautilus[key], (
            f"Legacy↔Nautilus footprint divergence on {key}: {legacy[key]!r} != {nautilus[key]!r}"
        )
    # Profile compared element-wise (list of dicts).
    assert legacy[f"footprint_profile_{TF}"] == nautilus[f"footprint_profile_{TF}"]


def test_boundary_trade_is_the_sole_intentional_divergence() -> None:
    # A heavy trade at EXACTLY period_end_ms, at a price that would become the
    # VPOC if counted. Legacy (half-open) excludes it; Nautilus (<=) includes it.
    boundary = _trade(PERIOD_END, 69_000.0, 100.0, buyer_maker=False)
    trades = _INTERIOR + [boundary]

    legacy = _run(LegacyFootprint(), trades)
    nautilus = _run(NautilusFootprint(), trades)

    # Legacy drops the boundary trade → VPOC stays at the interior heavy level.
    assert legacy[f"footprint_vpoc_{TF}"] == 68_200.0
    # Nautilus books it → the boundary level (100 BTC) becomes the VPOC.
    assert nautilus[f"footprint_vpoc_{TF}"] == 69_000.0
    # Documented, deliberate: this is the ONLY input for which the engines differ.
    assert legacy[f"footprint_vpoc_{TF}"] != nautilus[f"footprint_vpoc_{TF}"]
