"""JD-A-002 (batch runner) — scripts/run_batch_nautilus.py must not crash the
whole batch when a strategy legitimately comes back UNRELIABLE (M3: unclean
eval) or INVALID (L2: contract/config error, e.g. an inactive-module
exit_condition). Before this fix, `main()` asserted
`metrics.get("result_class") == "SCREENING"` unconditionally — any
UNRELIABLE/INVALID strategy raised an AssertionError mid-loop and aborted
the entire batch run with no summary, even though these are expected,
correctly-classified outcomes, not evaluator bugs.
"""
from __future__ import annotations

import sys

import pytest


def _fake_metrics(result_class: str) -> dict:
    return {
        "total_trades": 0,
        "win_rate": 0.0,
        "total_pnl": 0.0,
        "final_capital": 500.0,
        "result_class": result_class,
        "cache_source": "nautilus_native",
    }


@pytest.fixture
def batch_result():
    return {
        "clean_strategy": ([], _fake_metrics("SCREENING"), object()),
        "unreliable_strategy": ([], _fake_metrics("UNRELIABLE"), object()),
        "invalid_strategy": ([], _fake_metrics("INVALID"), object()),
    }


def test_batch_completes_and_reports_unreliable_and_invalid(
    tmp_path, monkeypatch, batch_result, capsys
):
    import scripts.run_batch_nautilus as run_batch_nautilus
    from backend_nautilus.backtest import nautilus_cache_evaluator

    monkeypatch.setattr(run_batch_nautilus, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        nautilus_cache_evaluator,
        "batch_evaluate_from_nautilus_cache",
        lambda **kwargs: batch_result,
    )

    argv = [
        "run_batch_nautilus.py",
        "--strategy-list", "clean_strategy", "unreliable_strategy", "invalid_strategy",
        "--from", "2026-03-10",
        "--to", "2026-03-10",
    ]
    monkeypatch.setattr(sys, "argv", argv)

    # Must NOT raise — the batch must complete even with UNRELIABLE/INVALID
    # strategies present.
    run_batch_nautilus.main()

    out = capsys.readouterr().out
    assert "unreliable_strategy: UNRELIABLE" in out
    assert "invalid_strategy: INVALID" in out

    # Per-strategy metrics files still written for all 3, including the
    # flagged ones — a ranking consumer needs the artifact to exclude them.
    results_dirs = list((tmp_path / "results").glob("batch_*"))
    assert len(results_dirs) == 1
    out_dir = results_dirs[0]
    assert (out_dir / "clean_strategy.json").exists()
    assert (out_dir / "unreliable_strategy.json").exists()
    assert (out_dir / "invalid_strategy.json").exists()

    import json

    summary = json.loads((out_dir / "batch_summary.json").read_text())
    flagged = {row["strategy"]: row["result_class"] for row in summary["flagged_strategies"]}
    assert flagged == {
        "unreliable_strategy": "UNRELIABLE",
        "invalid_strategy": "INVALID",
    }


def test_batch_still_rejects_truly_unknown_result_class(tmp_path, monkeypatch):
    """An UNKNOWN result_class (neither SCREENING, UNRELIABLE, nor INVALID)
    is a real evaluator bug and must still fail loudly."""
    import scripts.run_batch_nautilus as run_batch_nautilus
    from backend_nautilus.backtest import nautilus_cache_evaluator

    monkeypatch.setattr(run_batch_nautilus, "PROJECT_ROOT", str(tmp_path))
    bogus_result = {"bogus_strategy": ([], _fake_metrics("TOTALLY_BOGUS"), object())}
    monkeypatch.setattr(
        nautilus_cache_evaluator,
        "batch_evaluate_from_nautilus_cache",
        lambda **kwargs: bogus_result,
    )

    argv = [
        "run_batch_nautilus.py",
        "--strategy-list", "bogus_strategy",
        "--from", "2026-03-10",
        "--to", "2026-03-10",
    ]
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(AssertionError, match="BUG"):
        run_batch_nautilus.main()
