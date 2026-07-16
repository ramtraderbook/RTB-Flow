"""WU1 (cribado-r2-sibling-paths, G3) — identical ``taker_fee`` float across
the two parity lanes.

``compare_entry_times`` used to pass ``fees_pct=taker_fee * 100`` to the
cache-eval lane, which then did ``taker_fee=fees_pct / 100.0`` INSIDE
``evaluate_from_nautilus_cache`` — a round-trip through float multiplication
and division that can drift in the last bit(s) of precision from the fresh
lane, which always received ``taker_fee`` untouched. This kills that
round-trip: both ``evaluate_from_nautilus_cache`` and
``batch_evaluate_from_nautilus_cache`` gain an optional ``taker_fee: float |
None = None`` override that, when provided, is used DIRECTLY (no
``fees_pct`` involved at all), and ``compare_entry_times`` now passes
``taker_fee=taker_fee`` to the cache-eval lane, identical to the fresh lane.

Sys-py: no Nautilus engine import needed — ``_build_strategy_context`` is
monkeypatched to a fake that captures its kwargs, short-circuiting BEFORE any
day-cache load or engine work.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest import nautilus_cache_evaluator as nce
from backend_nautilus.signals.models import BacktestInvalidStrategyError


def _fake_no_depth_guard(strategy_names, strategies_dir):
    return None


def _fake_load_range_strict(self, keys):
    """No cached days — the day-cache loop below becomes a trivial no-op, but
    (per current call order) this is invoked BEFORE ``_build_strategy_context``
    in both ``evaluate_from_nautilus_cache`` and ``batch_evaluate_from_nautilus_cache``,
    so it must be stubbed too or the real ``CacheStorage`` would raise a
    ``CacheMissError`` on the default (non-existent-in-tests) cache dir before
    the fake ``_build_strategy_context`` ever runs."""
    return []


class _FakeStrategy:
    """Minimal stand-in so ``_finalize_strategy`` (reached by the BATCH
    entrypoint even for an invalid ctx — see its own code path) does not
    blow up on ``ctx.strategy.on_stop()`` / ``ctx.strategy._sim``."""

    _sim = None

    def on_stop(self) -> None:
        return None


def _make_capturing_build_strategy_context(captured: dict):
    def _fake(strategy_name, **kwargs):
        captured.update(kwargs)
        ctx = nce.StrategyContext(
            registry=None,
            bridge=None,
            strategy=_FakeStrategy(),
            invalid_strategy=True,
            invalid_error="sentinel-abort-before-day-cache-loop",
        )
        return ctx

    return _fake


def test_evaluate_from_nautilus_cache_uses_taker_fee_directly_when_provided(monkeypatch):
    """``taker_fee`` provided explicitly must reach ``_build_strategy_context``
    UNCHANGED — no ``fees_pct / 100.0`` derivation applied."""
    captured: dict = {}
    monkeypatch.setattr(nce, "_raise_if_depth_actors_required", _fake_no_depth_guard)
    monkeypatch.setattr(nce.CacheStorage, "load_range_strict", _fake_load_range_strict)
    monkeypatch.setattr(
        nce, "_build_strategy_context", _make_capturing_build_strategy_context(captured)
    )

    explicit_taker_fee = 0.00055
    with pytest.raises(BacktestInvalidStrategyError):
        nce.evaluate_from_nautilus_cache(
            "fake_strategy",
            date_from="2026-03-10",
            date_to="2026-03-10",
            fees_pct=0.999,  # deliberately WRONG — must be ignored when taker_fee is given
            taker_fee=explicit_taker_fee,
        )

    assert captured["taker_fee"] == explicit_taker_fee, (
        f"taker_fee override was not passed through unchanged: {captured.get('taker_fee')!r}"
    )


def test_evaluate_from_nautilus_cache_derives_taker_fee_from_fees_pct_by_default(monkeypatch):
    """Back-compat: omitting ``taker_fee`` keeps the old ``fees_pct / 100.0`` derivation."""
    captured: dict = {}
    monkeypatch.setattr(nce, "_raise_if_depth_actors_required", _fake_no_depth_guard)
    monkeypatch.setattr(nce.CacheStorage, "load_range_strict", _fake_load_range_strict)
    monkeypatch.setattr(
        nce, "_build_strategy_context", _make_capturing_build_strategy_context(captured)
    )

    with pytest.raises(BacktestInvalidStrategyError):
        nce.evaluate_from_nautilus_cache(
            "fake_strategy",
            date_from="2026-03-10",
            date_to="2026-03-10",
            fees_pct=0.055,
        )

    assert captured["taker_fee"] == pytest.approx(0.055 / 100.0)


def test_no_fee_round_trip_truncation_via_explicit_taker_fee(monkeypatch):
    """The historical bug: ``fees_pct=taker_fee*100`` then ``/100.0`` inside the
    evaluator can drift from the ORIGINAL float in the last bit(s) of
    precision. Passing ``taker_fee`` directly must be BIT-IDENTICAL to the
    value a caller (e.g. the fresh replay lane) already holds — never routed
    through a ``*100 // 100`` (or ``/100.0``) round-trip."""
    captured: dict = {}
    monkeypatch.setattr(nce, "_raise_if_depth_actors_required", _fake_no_depth_guard)
    monkeypatch.setattr(nce.CacheStorage, "load_range_strict", _fake_load_range_strict)
    monkeypatch.setattr(
        nce, "_build_strategy_context", _make_capturing_build_strategy_context(captured)
    )

    original_taker_fee = 0.00055
    # The old, now-dead round-trip this WU eliminates for the direct-taker_fee path:
    round_tripped = (original_taker_fee * 100) / 100.0

    with pytest.raises(BacktestInvalidStrategyError):
        nce.evaluate_from_nautilus_cache(
            "fake_strategy",
            date_from="2026-03-10",
            date_to="2026-03-10",
            taker_fee=original_taker_fee,
        )

    assert captured["taker_fee"] == original_taker_fee, (
        "taker_fee must reach _build_strategy_context bit-identical to the "
        "caller's original float, not the *100/100.0 round-tripped value "
        f"(original={original_taker_fee!r} round_tripped={round_tripped!r} "
        f"captured={captured['taker_fee']!r})"
    )


def test_batch_evaluate_from_nautilus_cache_uses_taker_fee_directly_when_provided(monkeypatch):
    """Same G3 fix mirrored on the batch entrypoint (its 'inner evaluator').

    Unlike the single-strategy path, an invalid ctx does NOT abort the batch
    call (JD-A-002 — one bad strategy must not abort the other N-1); it is
    instead reported as ``result_class="INVALID"``. So this asserts the
    captured kwarg directly rather than expecting a raise.
    """
    captured: dict = {}
    monkeypatch.setattr(nce, "_raise_if_depth_actors_required", _fake_no_depth_guard)
    monkeypatch.setattr(nce.CacheStorage, "load_range_strict", _fake_load_range_strict)
    monkeypatch.setattr(
        nce, "_build_strategy_context", _make_capturing_build_strategy_context(captured)
    )

    explicit_taker_fee = 0.00055
    results = nce.batch_evaluate_from_nautilus_cache(
        ["fake_strategy"],
        date_from="2026-03-10",
        date_to="2026-03-10",
        fees_pct=0.999,
        taker_fee=explicit_taker_fee,
    )

    assert captured["taker_fee"] == explicit_taker_fee
    _, metrics, _ = results["fake_strategy"]
    assert metrics["result_class"] == "INVALID"
