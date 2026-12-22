"""Frozen preset and exact catalog key map for flow-combination research."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProtocolPreset:
    """Predeclared, outcome-blind protocol constants (no tuning in T1/T2)."""

    decision_tfs: tuple[int, ...] = (5, 15, 60)
    tf_tokens: tuple[tuple[int, str], ...] = ((5, "5m"), (15, "15m"), (60, "1h"))
    horizons_minutes: tuple[int, ...] = (15, 30, 60)
    flow_threshold: float = 0.25
    continuation_displacement_atr: float = 0.5
    fade_price_response_limit: float = 0.0
    min_trades_design: int = 60
    min_trades_holdout: int = 30
    old_benchmark_design_active_days: int = 120
    old_benchmark_holdout_active_days: int = 90
    default_cost_bps: float = 13.0
    context_key_continuation: str = "delta_accum_zscore_4h"
    fade_context_method: str = "completed_4h_vwap"


PRESET = ProtocolPreset()

MECHANISMS: tuple[tuple[str, str], ...] = (
    ("impact_failure_fade", "fade"),
    ("efficient_impact_continuation", "continuation"),
)
LAYERS: tuple[str, ...] = ("base_price", "plus_flow", "plus_context")
SIDES: tuple[str, ...] = ("LONG", "SHORT")
WINDOWS: tuple[str, ...] = ("design", "holdout")

SOURCES = (
    (
        "Silantyev 2019 impact failure / fade: large aggressive flow with weak or "
        "opposite price response is absorbed and tends to fade. "
        "https://ideas.repec.org/a/spr/digfin/v1y2019i1d10.1007_s42521-019-00007-w.html"
    ),
    (
        "Cont et al. efficient impact / continuation: strong flow with compatible "
        "displacement tends to continue. https://arxiv.org/abs/1011.6402"
    ),
)


def tf_token(tf_minutes: int) -> str:
    for tf, token in PRESET.tf_tokens:
        if tf == tf_minutes:
            return token
    raise ValueError(f"unsupported decision timeframe: {tf_minutes}")


def old_benchmark_met(window: str, active_days: int) -> bool:
    """Old active-day benchmark, separate from current trade-count floors."""
    if window == "design":
        return active_days >= PRESET.old_benchmark_design_active_days
    if window == "holdout":
        return active_days >= PRESET.old_benchmark_holdout_active_days
    raise ValueError(f"unknown window: {window!r}")


def required_keys() -> tuple[str, ...]:
    """Exact numeric catalog keys read by the frozen protocol."""
    keys: set[str] = {PRESET.context_key_continuation}
    for _, token in PRESET.tf_tokens:
        keys.update(
            {
                f"atr_{token}",
                f"delta_buy_volume_{token}",
                f"delta_sell_volume_{token}",
            }
        )
    return tuple(sorted(keys))


def key_map_by_role() -> tuple[tuple[str, str], ...]:
    """Document exact key/data roles (used in SUMMARY.md)."""
    rows: list[tuple[str, str]] = []
    for tf, token in PRESET.tf_tokens:
        rows.extend(
            [
                (
                    f"{tf}m closed target price",
                    f"exact UTC 1m OHLC aggregation over [T-{tf}m, T), no missing minutes",
                ),
                (f"{tf}m volatility denominator", f"atr_{token} (closed target bar)"),
                (
                    f"{tf}m signed flow volume",
                    f"delta_buy_volume_{token} + delta_sell_volume_{token} (closed target bar)",
                ),
            ]
        )
    rows.extend(
        [
            (
                "fade structural context",
                "completed 4h UTC-aligned VWAP from exact 1m bars over "
                "[floor(T/4h)-4h, floor(T/4h)), volume-weighted typical price "
                "((high+low+close)/3), strict 240-minute completeness",
            ),
            (
                "continuation regime context",
                f"{PRESET.context_key_continuation} (closed 4h bar; above/at vs below "
                "trailing flow baseline, not net flow)",
            ),
        ]
    )
    return tuple(rows)
