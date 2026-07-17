"""PR1 (F1) — chunk-0 warmup-injection fidelity for scripts/build_cache_nautilus.py.

``_chunk_days`` injected ``warmup`` leading days into EVERY chunk, including
chunk 0. The facade (``backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache``)
only injects warmup into chunks where ``i > 0`` — chunk 0 starts cold, exactly
matching a fresh ``[date_from, date_to]`` replay with no warmup at all. The CLI's
behavior diverged from the facade's, so a chunk-0 cached day built via the CLI did
NOT match the canonical facade build for the same range — a build-fidelity bug,
not just a cosmetic one.

These are pure date-arithmetic unit tests on ``_chunk_days`` — no I/O, no replay,
no Nautilus engine. Fast tier.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.build_cache_nautilus import _chunk_days, _parse_dates

# WU8 (cribado-cache-hardening, ADR-0012 §4 checklist item "extend
# test_chunk_warmup_boundary.py") — the extension below (TestWarmup60Chunk30ConvergenceBoundary)
# needs TechnicalIndicatorsActor, which imports nautilus_trader.common.actor at
# module level. Guarded behind an availability probe + skipif so the file's
# EXISTING pure date-arithmetic tests above stay sys-py-runnable (no engine
# needed) on hosts without .venv-nautilus — only the new class is VENV-GATED.
try:
    import nautilus_trader  # noqa: F401

    _NAUTILUS_AVAILABLE = True
except ImportError:
    _NAUTILUS_AVAILABLE = False


def _days(date_from: str, date_to: str) -> list[tuple[str, int]]:
    return _parse_dates(date_from, date_to)


def test_chunk_zero_has_no_injected_warmup_prefix():
    """Chunk 0 must start cold — no warmup days prepended, mirroring the facade's
    ``i > 0`` guard. A fresh [date_from, date_to] replay never has pre-range warmup
    for its first segment, so the CLI's chunk 0 must not either.
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks = _chunk_days(days, chunk_size=5, warmup=3)

    assert len(chunks) == 2
    chunk0, chunk1 = chunks

    # Chunk 0: exactly the 5 requested days, no warmup prefix.
    assert len(chunk0) == 5
    assert chunk0[0][0] == "2026-03-01"
    assert chunk0[-1][0] == "2026-03-05"


def test_chunk_one_plus_has_exact_warmup_prefix():
    """Chunks after the first must have exactly ``warmup`` leading days prepended,
    ending the day before the chunk's first requested day (continuous backward).
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks = _chunk_days(days, chunk_size=5, warmup=3)

    chunk1 = chunks[1]
    # 3 warmup days + 5 requested days = 8 total.
    assert len(chunk1) == 8
    # Warmup days are 2026-03-03, 02-04(wait: continuous backward from 03-06)
    # First requested day of chunk 1 is 2026-03-06; warmup must be the 3 days
    # immediately preceding it: 03-03, 03-04, 03-05.
    assert chunk1[0][0] == "2026-03-03"
    assert chunk1[1][0] == "2026-03-04"
    assert chunk1[2][0] == "2026-03-05"
    # Then the requested days start.
    assert chunk1[3][0] == "2026-03-06"
    assert chunk1[-1][0] == "2026-03-10"


def test_chunk_days_returns_warmup_counts_per_chunk():
    """``_chunk_days`` must expose how many leading days in each chunk are
    injected warmup (not part of the user-requested range) — chunk 0 is always 0,
    chunks 1+ equal ``warmup``. Mirrors the facade's explicit ``chunk_warmup_counts``
    tracking (nautilus_cache.py) instead of inferring it from chunk length, which
    silently misclassifies real requested days as warmup whenever a chunk's own
    slice happens to be longer than ``warmup``.
    """
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks, warmup_counts = _chunk_days(days, chunk_size=5, warmup=3, return_warmup_counts=True)

    assert len(chunks) == len(warmup_counts) == 2
    assert warmup_counts[0] == 0
    assert warmup_counts[1] == 3


def test_chunk_zero_no_warmup_when_warmup_disabled():
    """warmup=0 must produce identical chunks regardless of chunk index (no-op)."""
    days = _days("2026-03-01", "2026-03-10")
    chunks, warmup_counts = _chunk_days(days, chunk_size=5, warmup=0, return_warmup_counts=True)

    assert len(chunks[0]) == 5
    assert len(chunks[1]) == 5
    assert warmup_counts == [0, 0]


# ── R1-001 — warmup_before_first (range-driver continuation fix) ──────────


def test_default_call_byte_identical_to_before_warmup_before_first():
    """warmup_before_first defaults to 0 — must NOT change existing behavior
    at all (chunk 0 stays cold, chunks 1+ unaffected)."""
    days = _days("2026-03-01", "2026-03-10")
    chunks_default, counts_default = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True
    )
    chunks_explicit_zero, counts_explicit_zero = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=0
    )
    assert chunks_default == chunks_explicit_zero
    assert counts_default == counts_explicit_zero
    assert counts_default[0] == 0


def test_warmup_before_first_injects_prefix_into_chunk_zero():
    """warmup_before_first > 0 must inject a leading warmup prefix into chunk 0,
    computed identically to the i>0 branch (continuous backward from chunk 0's
    first requested day), and warmup_counts[0] must reflect it."""
    days = _days("2026-03-01", "2026-03-10")  # 10 days
    chunks, counts = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=14
    )

    chunk0 = chunks[0]
    # 14 warmup days + 5 requested days = 19 total.
    assert len(chunk0) == 19
    assert counts[0] == 14
    # Warmup days are the 14 days immediately preceding 2026-03-01, i.e.
    # 2026-02-15 .. 2026-02-28.
    assert chunk0[0][0] == "2026-02-15"
    assert chunk0[13][0] == "2026-02-28"
    assert chunk0[14][0] == "2026-03-01"  # first requested day, unshifted
    assert chunk0[-1][0] == "2026-03-05"


def test_warmup_before_first_leaves_chunks_one_plus_unchanged():
    """Chunks i>=1 must be IDENTICAL whether or not warmup_before_first is set —
    only chunk 0 is affected."""
    days = _days("2026-03-01", "2026-03-10")
    chunks_a, counts_a = _chunk_days(days, chunk_size=5, warmup=3, return_warmup_counts=True)
    chunks_b, counts_b = _chunk_days(
        days, chunk_size=5, warmup=3, return_warmup_counts=True, warmup_before_first=14
    )

    assert chunks_a[1:] == chunks_b[1:]
    assert counts_a[1:] == counts_b[1:]
    # Only chunk 0 differs.
    assert chunks_a[0] != chunks_b[0]
    assert counts_a[0] != counts_b[0]


def test_warmup_before_first_single_chunk_branch():
    """chunk_size<=0 collapses to one chunk (CLI-only branch) — warmup_before_first
    must still inject a prefix into that single chunk and set its count."""
    days = _days("2026-03-01", "2026-03-05")  # 5 days
    chunks, counts = _chunk_days(
        days, chunk_size=0, warmup=0, return_warmup_counts=True, warmup_before_first=3
    )

    assert len(chunks) == 1
    assert counts == [3]
    chunk0 = chunks[0]
    assert len(chunk0) == 8  # 3 warmup + 5 requested
    assert chunk0[0][0] == "2026-02-26"
    assert chunk0[2][0] == "2026-02-28"
    assert chunk0[3][0] == "2026-03-01"


# ── WU8 (cribado-cache-hardening, ADR-0012 §4) — warmup=60/chunk=30 ──────────
# convergence-gate boundary extension. VENV-GATED: needs nautilus_trader
# (TechnicalIndicatorsActor imports nautilus_trader.common.actor). Skipped
# entirely on a host without .venv-nautilus; the tests ABOVE stay unaffected.
#
# Scope note: this does NOT drive the full chunk-days-worth of real calendar
# bars through the actual Nautilus BacktestEngine (that needs real aggTrades
# parquet + the full build pipeline, out of reach for a fast unit test). It
# drives TechnicalIndicatorsActor / ChangepointDetector directly with the
# EXACT bar/observation COUNTS a real 60-day-warmup chunk boundary would have
# produced per TF at the first save-window snapshot — the same "synthetic
# build" idiom already used by test_technical_convergence_gate.py /
# test_changepoint_convergence_gate.py (both proven correct, sys-py/no-engine
# for the detector, actor-direct for the technical indicators) — applied here
# specifically AT the chunk boundary the ADR describes, rather than at an
# arbitrary bar count.
#
# 1D bars close once per calendar day, so 60 warmup DAYS == exactly 60 fed 1D
# bars by the instant the first save day begins (the day-60 1D bar closes at
# 00:00 UTC of day 61, i.e. before/at that day's first 5m bar closes at
# 00:05). 5m fed-counts at that same instant are far larger than any 5m-scale
# converge threshold (the smallest, ema_20, is 60 FED 5m-bars == 5 hours) —
# represented here by a bar count comfortably past that threshold rather than
# a literal ~17.5k-bar (61-day) 5m replay, which would only slow the test
# without changing which side of the gate boundary the assertion lands on.

WARMUP_DAYS = 60
_ADR0012_MASKED_1D_KEYS = (
    "ema_1D_200",   # converge threshold 600 (1D bars) — 60 << 600
    "ema_1D_50",    # converge threshold 150 — 60 < 150
    "macd_1D",      # converge threshold 78 — 60 < 78
    "adx_1D",       # converge threshold 84 — 60 < 84
)


@pytest.mark.skipif(not _NAUTILUS_AVAILABLE, reason="nautilus_trader not importable — run under .venv-nautilus")
class TestWarmup60Chunk30ConvergenceBoundary:
    """ADR-0012 §4 regression: at the first save-window snapshot of a
    warmup=60/chunk=30 build, high-TF long-lookback keys stay masked (None)
    while a converged low-TF key (ema_5m_20) is already present — and the
    gate is bit-exact deterministic across two independent runs over the
    identical input (the actor-level gate is a SINGLE code path shared by
    the cache build and any fresh replay, so two runs over the same bar
    sequence stand in for cache-vs-fresh spot_check parity by construction,
    per ADR-0012 §3's design rationale)."""

    @staticmethod
    def _make_technical_actor(trader_id: str):
        from nautilus_trader.common.component import MessageBus, TestClock
        from nautilus_trader.model.identifiers import InstrumentId, TraderId
        from nautilus_trader.test_kit.stubs.component import TestComponentStubs

        from backend_nautilus.indicators.technical.technical_actor import (
            INSTRUMENT_ID_STR,
            TechnicalIndicatorsActor,
            _TF_TO_BAR_SPEC,
        )
        from backend_nautilus.registry.adapter import RegistryAdapter

        instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        clock = TestClock()
        msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
        cache = TestComponentStubs.cache()
        portfolio = TestComponentStubs.portfolio()
        registry = RegistryAdapter()
        actor = TechnicalIndicatorsActor(registry=registry)
        actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        from nautilus_trader.model.data import BarSpecification, BarType
        from nautilus_trader.model.enums import PriceType

        for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
            spec = BarSpecification(step, agg, PriceType.LAST)
            bt = BarType(instrument_id, spec)
            actor._bar_type_map[str(bt)] = tf
        return actor, registry, instrument_id

    @staticmethod
    def _make_bar(instrument_id, tf: str, close: float, ts_ms: int):
        from nautilus_trader.model.data import Bar, BarSpecification, BarType
        from nautilus_trader.model.enums import PriceType
        from nautilus_trader.model.objects import Price, Quantity

        from backend_nautilus.indicators.technical.technical_actor import _TF_TO_BAR_SPEC

        step, agg = _TF_TO_BAR_SPEC[tf]
        spec = BarSpecification(step, agg, PriceType.LAST)
        bar_type = BarType(instrument_id, spec)
        ts_ns = ts_ms * 1_000_000
        high = close + 1.0
        low = max(0.01, close - 1.0)
        return Bar(
            bar_type=bar_type,
            open=Price.from_str(f"{close:.2f}"),
            high=Price.from_str(f"{high:.2f}"),
            low=Price.from_str(f"{low:.2f}"),
            close=Price.from_str(f"{close:.2f}"),
            volume=Quantity.from_str("1.00000000"),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

    def _feed(self, actor, instrument_id, tf: str, n_bars: int, step_ms: int, start_price: float = 95_000.0) -> None:
        price = start_price
        ts_ms = 1_741_564_800_000  # fixed sim-time anchor (2025-03-10 00:00:00 UTC)
        for i in range(n_bars):
            price += 3.0 * ((i % 7) - 3)  # bounded oscillation, deterministic
            price = max(1_000.0, price)
            actor.on_bar(self._make_bar(instrument_id, tf, price, ts_ms))
            ts_ms += step_ms

    def test_masked_1D_keys_none_and_ema_5m_20_present_at_chunk_boundary(self):
        actor, registry, instrument_id = self._make_technical_actor("TECH-CHUNK-BOUNDARY-001")

        # 1D TF: exactly 60 fed bars == 60 warmup-day 1D closes.
        self._feed(actor, instrument_id, "1D", WARMUP_DAYS, step_ms=86_400_000)
        # 5m TF: comfortably past its own converge threshold (ema_20 == 60
        # fed 5m bars) — see module-level scope note above.
        self._feed(actor, instrument_id, "5m", 65, step_ms=300_000)

        ind_1d = actor.get_indicators("1D")
        ind_5m = actor.get_indicators("5m")

        for key in _ADR0012_MASKED_1D_KEYS:
            assert ind_1d[key] is None, (
                f"{key} must still be masked (None) at 60 fed 1D bars "
                "(warmup=60 chunk boundary) — ADR-0012 gate regressed"
            )
        assert registry.get("ema_5m_20") is not None, (
            "ema_5m_20 must already be published at the same chunk boundary "
            "(its converge threshold, 60 fed 5m bars, is far below the "
            "bar count reached in a real 61-day warmup+chunk-start window)"
        )

        # Non-vacuity guard (highTF-cache-convergence spec): this single
        # snapshot must show BOTH states — at least one masked (None) key
        # AND at least one present (non-None) key — never a vacuous run
        # where the gate never actually fires.
        masked_present = any(ind_1d[k] is None for k in _ADR0012_MASKED_1D_KEYS)
        converged_present = registry.get("ema_5m_20") is not None
        assert masked_present and converged_present, (
            "non-vacuity guard: this test must observe both an absent "
            "(masked) key and a present (converged) key in the same run — "
            "a run where the gate never fires must not pass as proof"
        )

    def test_changepoint_prob_1D_none_at_60_observations(self):
        """Same chunk-boundary bar count (60), for the BOCPD detector
        directly (ChangepointDetector — sys-py, no actor/engine dependency;
        exercised here in the SAME chunk-boundary scenario as the technical
        actor above, rather than duplicating test_changepoint_convergence_gate.py's
        broader n_obs=250 threshold sweep)."""
        from backend_nautilus.indicators.orderflow.changepoint import ChangepointDetector

        det = ChangepointDetector()
        ts = 0
        for i in range(WARMUP_DAYS):
            det.update("1D", 0.1 * ((i % 5) - 2), now_ts_ms=ts)
            ts += 86_400_000

        ind = det.get_all_indicators("1D")
        assert ind["changepoint_prob_1D"] is None, (
            "changepoint_prob_1D must stay masked at 60 obs (converge "
            "threshold 250) — matches ema_1D_*/macd_1D/adx_1D masking at "
            "the same warmup=60 chunk boundary"
        )
        assert ind["changepoint_detected_1D"] is None
        assert ind["changepoint_run_length_1D"] is None

    def test_two_independent_runs_over_identical_bars_are_bit_exact(self):
        """Determinism + cache-vs-fresh parity proxy: the actor-level gate is
        ONE code path shared by the cache build and any fresh replay
        (ADR-0012 §3) — so two independently-constructed actors fed the
        IDENTICAL bar sequence must publish bit-identical snapshots,
        including the masked/None keys, at the same chunk boundary."""
        actor_a, _reg_a, instrument_id = self._make_technical_actor("TECH-CHUNK-BOUNDARY-A")
        actor_b, _reg_b, _ = self._make_technical_actor("TECH-CHUNK-BOUNDARY-B")

        for actor in (actor_a, actor_b):
            self._feed(actor, instrument_id, "1D", WARMUP_DAYS, step_ms=86_400_000)
            self._feed(actor, instrument_id, "5m", 65, step_ms=300_000)

        assert actor_a.get_indicators("1D") == actor_b.get_indicators("1D"), (
            "two identical runs must be bit-exact, including None/masked keys"
        )
        assert actor_a.get_indicators("5m") == actor_b.get_indicators("5m")
