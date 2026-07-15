"""FIX 3 (JD round-1, WARNING, Judge A, confirmed) — WU6 imbalance threading
incomplete.

``compare_entry_times``'s cache-eval call to ``evaluate_from_nautilus_cache``
used to omit ``symbol``/``imbalance_warmup_enabled``/
``imbalance_warmup_lookback_days`` entirely, so for an imbalance-built cache
the evaluator resolved its OWN default ``CacheContext`` (``symbol="btcusdt"``,
``imbalance_warmup_enabled=False``) — a ``CacheKey`` MISS against an
imbalance-built artifact's real ``actor_plan_hash`` before the already-correct
threaded resolution (``_resolve_chunk_start_day`` / ``_assert_single_chunk_range``,
which DID already receive these params) even mattered.

This test proves the CALL SITE now threads all three params through, by
monkeypatching ``evaluate_from_nautilus_cache`` and capturing the kwargs
``compare_entry_times`` actually passes it — no ``nautilus_trader`` needed
since the fake raises nothing and returns a benign stub, and the request is a
single-day range so FIX 2's hoisted multi-chunk guard is a no-op and the
function proceeds to the (also faked-out) ``_run_fresh_replay_via_engine``
call, which is monkeypatched too so the test never touches the engine.
"""
from __future__ import annotations

import pytest


def test_compare_entry_times_threads_symbol_and_imbalance_params(monkeypatch, tmp_path):
    import backend_nautilus.backtest.cache_verify as cv
    import backend_nautilus.backtest.nautilus_cache_evaluator as nce

    captured: dict = {}

    def _fake_evaluate_from_nautilus_cache(*args, **kwargs):
        captured.update(kwargs)
        fake_strategy = type("FakeStrategy", (), {"_sim": None})()
        fake_metrics = {
            "eval_clean": True,
            "eval_errors": 0,
            "dropped_values": 0,
            "cache_stats": {"warmup_days": []},
        }
        return [], fake_metrics, fake_strategy

    def _fake_run_fresh_replay_via_engine(*args, **kwargs):
        return type("FakeStrategy", (), {"_sim": None})()

    monkeypatch.setattr(
        nce, "evaluate_from_nautilus_cache", _fake_evaluate_from_nautilus_cache
    )
    monkeypatch.setattr(
        cv, "_run_fresh_replay_via_engine", _fake_run_fresh_replay_via_engine
    )
    # No on-disk cache artifact -> _resolve_chunk_start_day returns None ->
    # _WARMUP_GATE_NO_METADATA -> warmup_mismatch=True -> must pass
    # allow_warmup_mismatch=True to avoid WarmupMismatchError short-circuiting
    # before we can observe the call. This does not affect what we're
    # asserting (the kwargs threaded into evaluate_from_nautilus_cache).
    cv.compare_entry_times(
        "fake_strategy",
        date_from="2026-03-10",
        date_to="2026-03-10",
        cache_dir=tmp_path,
        data_dir=tmp_path,
        strategies_dir=str(tmp_path),
        symbol="ethusdt",
        fresh_lane="engine",
        allow_warmup_mismatch=True,
        imbalance_warmup_enabled=True,
        imbalance_warmup_lookback_days=7,
    )

    assert captured.get("symbol") == "ethusdt", (
        "compare_entry_times must thread its own `symbol` argument into "
        "evaluate_from_nautilus_cache — got "
        f"{captured.get('symbol')!r}, evaluator would otherwise resolve its "
        "own default context and CacheKey-miss against the real artifact."
    )
    assert captured.get("imbalance_warmup_enabled") is True, (
        "compare_entry_times must thread `imbalance_warmup_enabled` into "
        f"evaluate_from_nautilus_cache — got {captured.get('imbalance_warmup_enabled')!r}."
    )
    assert captured.get("imbalance_warmup_lookback_days") == 7, (
        "compare_entry_times must thread `imbalance_warmup_lookback_days` "
        f"into evaluate_from_nautilus_cache — got "
        f"{captured.get('imbalance_warmup_lookback_days')!r}."
    )
