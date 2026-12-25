"""T1/S3 — mainnet requires latency + robustness receipts, no bypass flags.

No network, no orders, no real credentials. main() is stopped at mocks/sentinels.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner


class _Reached(Exception):
    pass


def _patch_mainnet_strategy(monkeypatch, *, precheck=None):
    monkeypatch.setattr(runner, "_load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_find_strategy_file", lambda *_a, **_k: "fake.yaml")
    import backend_nautilus.signals.strategy_loader as loader
    monkeypatch.setattr(
        loader, "load_loaded_strategy",
        lambda *_a, **_k: SimpleNamespace(strategies={}, sha256="sha"),
    )
    monkeypatch.setattr(runner, "_intrabar_run_requires_native_brackets", lambda *_a, **_k: False)
    monkeypatch.setattr(runner, "_reject_replay_only_depth_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_reject_intrabar_depth_lane_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_required_depth_actors_live", lambda *_a, **_k: ())
    monkeypatch.setattr(runner, "_reject_intrabar_evaluation_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_check_live_feed_coverage", lambda *_a, **_k: None)
    if precheck is not None:
        monkeypatch.setattr(runner, "_precheck_market_data_or_exit", precheck)


def _argv(monkeypatch, *extra):
    monkeypatch.setattr(
        sys, "argv",
        ["run_live_nautilus.py", "--strategy", "s", "--real", "--session-id", "m1", *extra],
    )


def test_mainnet_checks_latency_and_robustness_before_any_network(monkeypatch):
    calls = []
    _patch_mainnet_strategy(
        monkeypatch,
        precheck=lambda *_a, **_k: (_ for _ in ()).throw(_Reached("network")),
    )
    monkeypatch.setattr(
        runner, "_check_latency_receipt",
        lambda strategy, **kw: calls.append(("latency", strategy, kw)),
    )
    monkeypatch.setattr(
        runner, "_check_robustness_receipt",
        lambda strategy, **kw: calls.append(("robustness", strategy, kw)),
    )
    _argv(monkeypatch)
    with pytest.raises(_Reached):
        runner.main()
    assert [c[0] for c in calls] == ["latency", "robustness"]
    assert all(c[2]["lane"] == "mainnet-exec" for c in calls)


def test_mainnet_refuses_without_receipts_before_network(monkeypatch, tmp_path):
    _patch_mainnet_strategy(
        monkeypatch,
        precheck=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network touched")),
    )
    monkeypatch.setattr(runner, "PROJECT_ROOT", str(tmp_path))
    _argv(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("flag", [
    "--allow-latency-unvalidated",
    "--allow-robustness-unvalidated",
])
def test_allow_unvalidated_flags_refused_with_mainnet(monkeypatch, capsys, flag):
    monkeypatch.setattr(runner, "_load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setattr(
        runner, "_find_strategy_file",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("strategy loaded")),
    )
    _argv(monkeypatch, flag)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "mainnet" in err
    assert flag in err


def test_allow_flag_still_allowed_on_paper(monkeypatch):
    monkeypatch.setattr(runner, "_load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setattr(
        runner, "_find_strategy_file",
        lambda *_a, **_k: (_ for _ in ()).throw(_Reached("paper reached strategy load")),
    )
    monkeypatch.setattr(
        sys, "argv",
        ["run_live_nautilus.py", "--strategy", "s", "--allow-latency-unvalidated"],
    )
    with pytest.raises(_Reached):
        runner.main()
