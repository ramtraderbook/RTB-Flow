"""scripts/run_batch_nautilus.py must refuse a batch that names a strategy whose
YAML carries ``enabled: false``.

``YAMLSignalStrategy`` skips a disabled strategy before evaluating it, so the
batch used to report it as "0 trades" — indistinguishable from a strategy whose
conditions never fire. The runner now fails closed before evaluating anything.
"""
from __future__ import annotations

import sys

import pytest

_ENABLED_YAML = "name: enabled_strategy\nenabled: true\n"
_DISABLED_YAML = "name: disabled_strategy\nenabled: false\n"
_IMPLICIT_YAML = "name: implicit_strategy\n"


def _fake_metrics() -> dict:
    return {
        "total_trades": 0,
        "win_rate": 0.0,
        "total_pnl": 0.0,
        "final_capital": 500.0,
        "result_class": "SCREENING",
        "cache_source": "nautilus_native",
    }


def _run(monkeypatch, tmp_path, names: list[str]) -> list[dict]:
    import scripts.run_batch_nautilus as run_batch_nautilus
    from backend_nautilus.backtest import nautilus_cache_evaluator

    calls: list[dict] = []

    def fake_evaluate(**kwargs):
        calls.append(kwargs)
        return {name: ([], _fake_metrics(), object()) for name in kwargs["strategy_names"]}

    strategies = tmp_path / "strategies"
    strategies.mkdir()
    (strategies / "enabled_strategy.yaml").write_text(_ENABLED_YAML, encoding="utf-8")
    (strategies / "disabled_strategy.yaml").write_text(_DISABLED_YAML, encoding="utf-8")
    (strategies / "implicit_strategy.yaml").write_text(_IMPLICIT_YAML, encoding="utf-8")

    monkeypatch.setattr(run_batch_nautilus, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        nautilus_cache_evaluator, "batch_evaluate_from_nautilus_cache", fake_evaluate
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_batch_nautilus.py",
            "--strategy-list", *names,
            "--from", "2026-03-10",
            "--to", "2026-03-10",
            "--strategies-dir", str(strategies),
        ],
    )
    run_batch_nautilus.main()
    return calls


def test_disabled_strategy_aborts_batch_before_evaluation(tmp_path, monkeypatch, capsys):
    import scripts.run_batch_nautilus as run_batch_nautilus
    from backend_nautilus.backtest import nautilus_cache_evaluator

    calls: list[dict] = []
    monkeypatch.setattr(
        nautilus_cache_evaluator,
        "batch_evaluate_from_nautilus_cache",
        lambda **kwargs: calls.append(kwargs) or {},
    )
    strategies = tmp_path / "strategies"
    strategies.mkdir()
    (strategies / "enabled_strategy.yaml").write_text(_ENABLED_YAML, encoding="utf-8")
    (strategies / "disabled_strategy.yaml").write_text(_DISABLED_YAML, encoding="utf-8")
    monkeypatch.setattr(run_batch_nautilus, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_batch_nautilus.py",
            "--strategy-list", "enabled_strategy", "disabled_strategy",
            "--from", "2026-03-10",
            "--to", "2026-03-10",
            "--strategies-dir", str(strategies),
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        run_batch_nautilus.main()

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert captured.err == (
        "ERROR: 1 requested strategy/ies have 'enabled: false' and would be "
        "skipped by the engine (reported as 0 trades): disabled_strategy\n"
        "  Set 'enabled: true' in the YAML, or remove them from --strategy-list.\n"
    )
    assert calls == []
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize("extension", [".yaml", ".yml"])
def test_guard_covers_canonical_loader_extensions(tmp_path, extension):
    """The loader accepts both extensions, so the guard must see both."""
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.tests.test_nautilus_batch_worker import _VALID_YAML
    from scripts.run_batch_nautilus import _disabled_strategies

    path = tmp_path / f"requested{extension}"
    path.write_text(_VALID_YAML + "\nenabled: false\n", encoding="utf-8")
    before = path.read_bytes()

    loaded = load_strategies(str(tmp_path), strategy_name="requested")
    assert len(loaded) == 1
    assert next(iter(loaded.values())).enabled is False
    assert _disabled_strategies(["requested"], str(tmp_path)) == ["requested"]
    assert path.read_bytes() == before


def test_enabled_and_implicitly_enabled_strategies_still_run(tmp_path, monkeypatch, capsys):
    calls = _run(monkeypatch, tmp_path, ["enabled_strategy", "implicit_strategy"])

    assert [call["strategy_names"] for call in calls] == [
        ["enabled_strategy", "implicit_strategy"]
    ]
    assert capsys.readouterr().err == ""
    out_dir = next((tmp_path / "results").glob("batch_*"))
    assert (out_dir / "enabled_strategy.json").exists()
    assert (out_dir / "implicit_strategy.json").exists()
