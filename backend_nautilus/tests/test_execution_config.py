"""Maker execution YAML admission and phase-one lane boundaries."""
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import sys

import pytest
import yaml

from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.strategy_validator import StrategyValidationError


STRATEGIES = Path(__file__).resolve().parents[2] / "backend/signals/strategies"
BASE_YAML = """
name: candidate
direction: LONG
required_conditions:
  - {module: general, indicator: price, operator: '>', value: 1, description: price}
stop_loss: {type: percentage, value: 1.0}
"""
TIMEOUT_RANGE_ERROR = (
    "execution.entry_timeout_seconds must be <= 18446744073 (uint64 nanosecond clock)"
)
LIMIT_CASES = [
    ('{entry_order: limit, entry_timeout_seconds: 1}', 'execution.entry_order=limit'),
    ('{tp_order: limit_post_only}', 'execution.tp_order=limit_post_only'),
    ('{entry_order: limit, entry_timeout_seconds: 1, tp_order: limit_post_only}',
     'execution.entry_order=limit, execution.tp_order=limit_post_only'),
]


def _save(tmp_path, execution, name="candidate"):
    path = tmp_path / f"{name}.yaml"
    path.write_text(BASE_YAML.replace("name: candidate", f"name: {name}") + f"execution: {execution}\n", encoding="utf-8")
    return path


def _load(tmp_path):
    return load_strategies(str(tmp_path), strategy_name="candidate", strict=True)["candidate"]


def _refusal(lane, strategy_name, feature):
    return f"{lane} does not support maker execution for strategy '{strategy_name}' ({feature}). Run a fresh Replay Nautilus instead."


@pytest.mark.parametrize(("block", "detail"), [
    ("null", "execution must be a mapping"),
    ("[]", "execution must be a mapping"),
    ("market", "execution must be a mapping"),
    ("{unknown: 1, another: 2}", "execution has unknown keys: 'another', 'unknown'"),
    ("{entry_order: stop}", "execution.entry_order must be 'market' or 'limit'"),
    ("{entry_order: []}", "execution.entry_order must be 'market' or 'limit'"),
    ("{tp_order: market}", "execution.tp_order must be 'limit' or 'limit_post_only'"),
    ("{tp_order: null}", "execution.tp_order must be 'limit' or 'limit_post_only'"),
    *[(f"{{entry_offset_bps: {v}}}", "execution.entry_offset_bps must be a finite number >= 0")
      for v in ("-0.01", ".nan", ".inf", "-.inf", "true", "'1.5'", "null", str(10**400))],
    ("{entry_offset_bps: 1000.0001}", "execution.entry_offset_bps must be <= 1000"),
    ("{entry_order: limit}", "execution.entry_timeout_seconds is required when execution.entry_order is 'limit'"),
    *[(f"{{entry_order: limit, entry_timeout_seconds: {v}}}", "execution.entry_timeout_seconds must be an integer > 0")
      for v in ("0", "-1", "1.5", "1.0", "true", "'2'", ".inf", "null")],
    ("{entry_timeout_seconds: 0}", "execution.entry_timeout_seconds must be an integer > 0"),
    *[(f"{{entry_order: limit, entry_timeout_seconds: {v}}}", TIMEOUT_RANGE_ERROR)
      for v in (18446744074, 10**400)],
])
def test_loader_refuses_invalid_execution(tmp_path, block, detail):
    _save(tmp_path, block)
    with pytest.raises(StrategyValidationError) as exc:
        _load(tmp_path)
    assert str(exc.value) == f"Strategy 'candidate': {detail}"


def test_replay_cli_refuses_unrepresentable_timeout(tmp_path, monkeypatch, capsys, caplog):
    from backend_nautilus.backtest import actor_planner
    from scripts import run_backtest_nautilus as cli

    _save(tmp_path, "{entry_order: limit, entry_timeout_seconds: 18446744074}")
    caplog.set_level(logging.CRITICAL, logger="signals.strategy_loader")
    output = tmp_path / "output"
    monkeypatch.setattr(sys, "argv", ["run_backtest_nautilus.py", "--strategy", "candidate",
                        "--strategies-dir", str(tmp_path), "--from", "2026-03-10",
                        "--to", "2026-03-10", "--output", str(output)])
    monkeypatch.setattr(actor_planner, "plan_for_strategies", lambda *a, **k: pytest.fail("reached replay planning"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    captured = capsys.readouterr()
    rule = "=" * 60
    assert captured.out == (
        f"\n{rule}\nBACKTEST BLOCKED — invalid strategy\n{rule}\n"
        f"  Strategy:  candidate\n  Reason:    Strategy 'candidate': {TIMEOUT_RANGE_ERROR}\n"
        f"\n  Fix the YAML (or pick a valid --strategy) and re-run.\n{rule}\n\n"
    )
    assert captured.err == ""
    assert not output.exists()


@pytest.mark.parametrize(("block", "expected"), [
    ("{}", ("market", 0.0, None, "limit")),
    ("{entry_order: market, entry_offset_bps: 0, tp_order: limit}", ("market", 0.0, None, "limit")),
    ("{entry_order: limit, entry_timeout_seconds: 1}", ("limit", 0.0, 1, "limit")),
    ("{entry_order: limit, entry_timeout_seconds: 1, entry_offset_bps: 1000}", ("limit", 1000., 1, "limit")),
    ("{entry_order: limit, entry_timeout_seconds: 18446744073}", ("limit", 0.0, 18446744073, "limit")),
    ("{entry_order: limit, entry_offset_bps: 1.25, entry_timeout_seconds: 60, tp_order: limit_post_only}",
     ("limit", 1.25, 60, "limit_post_only")),
    ("{tp_order: limit_post_only}", ("market", 0.0, None, "limit_post_only")),
])
def test_loader_returns_typed_config(tmp_path, block, expected):
    _save(tmp_path, block)
    execution = _load(tmp_path).execution
    from backend_nautilus.signals.execution_config import ExecutionConfig
    assert isinstance(execution, ExecutionConfig)
    assert (execution.entry_order, execution.entry_offset_bps, execution.entry_timeout_seconds, execution.tp_order) == expected
    assert type(execution.entry_offset_bps) is float


def test_loader_preserves_every_repo_yaml(tmp_path):
    baseline_fields = {}
    for path in sorted(STRATEGIES.iterdir()):
        if path.suffix not in {".yaml", ".yml"}:
            continue
        original = path.read_text(encoding="utf-8")
        assert "execution" not in yaml.safe_load(original)
        default_path = tmp_path / path.name
        default_path.write_text(original.rstrip() + "\nexecution: {entry_order: market, entry_offset_bps: 0, tp_order: limit}\n", encoding="utf-8")
        implicit, = load_strategies(str(STRATEGIES), strategy_name=path.stem, strict=True).values()
        explicit, = load_strategies(str(tmp_path), strategy_name=path.stem, strict=True).values()
        assert implicit == explicit, path.name
        old_fields = asdict(implicit)
        old_fields.pop("execution", None)
        baseline_fields[path.name] = old_fields
    assert baseline_fields
    serialized = json.dumps(baseline_fields, sort_keys=True, ensure_ascii=False).encode("utf-8")
    # Fingerprint captured from the pre-change strict parser for all repo YAMLs.
    assert hashlib.sha256(serialized).hexdigest() == "d94b8645fb4057c18a31c854f2dd329c356c51bbada300c82262b85f64f80097"


@pytest.mark.parametrize("mode", [(), ("--testnet",), ("--testnet-exec",), ("--real",), ("--mainnet-exec",)])
@pytest.mark.parametrize(("block", "feature"), LIMIT_CASES)
def test_live_refuses_before_depth_feed_or_node(tmp_path, monkeypatch, capsys, mode, block, feature):
    from nautilus_trader.live import node
    from scripts import run_live_nautilus as live

    _save(tmp_path, block)
    monkeypatch.setattr(live, "_load_dotenv", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "candidate",
                        "--strategies-dir", str(tmp_path), "--session-id", "maker-test", *mode])
    monkeypatch.setattr(live, "_reject_replay_only_depth_live", lambda *_: pytest.fail("reached depth gate"))
    monkeypatch.setattr(node, "TradingNode", lambda *_a, **_kw: pytest.fail("attempted node construction"))

    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "ERROR: " + _refusal("Live execution", "candidate", feature) + "\n"


@pytest.mark.parametrize("route", ["single", "batch", "parallel"])
@pytest.mark.parametrize(("block", "feature"), LIMIT_CASES)
def test_cache_evaluator_refuses_before_cache_resolution(tmp_path, monkeypatch, route, block, feature):
    from backend_nautilus.backtest import nautilus_cache_evaluator as cache
    from backend_nautilus.backtest import nautilus_cache_parallel as parallel

    _save(tmp_path, block)
    monkeypatch.setattr(cache, "_resolve_cache_context", lambda **_: pytest.fail("accessed cache context"))
    routes = {
        "single": lambda **kw: cache.evaluate_from_nautilus_cache("candidate", **kw),
        "batch": lambda **kw: cache.batch_evaluate_from_nautilus_cache(["candidate"], **kw),
        "parallel": lambda **kw: parallel.batch_evaluate_parallel(["candidate"], workers=1, **kw),
    }
    with pytest.raises(ValueError) as exc:
        routes[route](date_from="2026-03-10", date_to="2026-03-10", strategies_dir=str(tmp_path))
    assert str(exc.value) == _refusal("Cribado (cache)", "candidate", feature)


@pytest.mark.parametrize(("block", "feature"), LIMIT_CASES)
@pytest.mark.parametrize(("mode", "live", "lane"), [
    ("compat_fixed_slippage", False, "compat_fixed_slippage"),
    ("nautilus_l2_fill", False, "nautilus_l2_fill"),
    ("nautilus_trade_fill", True, "Live"),
])
def test_yaml_signal_start_refuses_maker_outside_replay(tmp_path, block, feature, mode, live, lane):
    from types import SimpleNamespace
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.execution_config import MakerExecutionUnsupportedError
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    _save(tmp_path, block)
    # Stand in for a validated capability to exercise startup AFTER L2 binding.
    capability = SimpleNamespace(validate_config=lambda _: (object(), ())) if mode == "nautilus_l2_fill" else None
    strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path), registry=RegistryAdapter(), execution_mode=mode,
        live_mode=live, l2_binding_capability=capability,
        preloaded_strategies={"candidate": _load(tmp_path)},
    ))
    with pytest.raises(MakerExecutionUnsupportedError) as exc:
        strategy.on_start()
    assert str(exc.value) == _refusal(lane, "candidate", feature)


@pytest.mark.parametrize(("block", "_feature"), LIMIT_CASES)
def test_yaml_signal_start_refuses_legacy_maker_without_paired_feed(tmp_path, block, _feature):
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.execution_config import MakerExecutionUnsupportedError
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    _save(tmp_path, block)
    strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path), registry=RegistryAdapter(), execution_mode="nautilus_trade_fill",
        backtest_config=BacktestConfig(strategy_file="", native_bracket_exits=False),
        preloaded_strategies={"candidate": _load(tmp_path)},
    ))
    with pytest.raises(MakerExecutionUnsupportedError) as exc:
        strategy.on_start()
    assert str(exc.value) == "Maker execution requires the synthetic Replay quote feed; use the fresh Replay CLI."


@pytest.mark.parametrize(("block", "feature"), LIMIT_CASES)
def test_l2_bundle_refuses_maker_yaml_at_strategy_binding(tmp_path, block, feature):
    from backend_nautilus.backtest import l2_manifest

    path = _save(tmp_path, block)
    path.chmod(0o444)
    try:
        raw = dict.fromkeys(l2_manifest._FILE_KEYS)
        raw.update(kind="strategy_yaml", schema="yaml/v1", source_type="load_loaded_strategy",
                   path=path.name, root_id="root", size=path.stat().st_size,
                   sha256=hashlib.sha256(path.read_bytes()).hexdigest(), loaded_identity={
                       "file_stem": "candidate", "yaml_name": "candidate",
                       "strategy_names": ["candidate"], "macro_entry_gate_enabled": False,
                   })
        with pytest.raises(l2_manifest.ManifestError) as exc:
            l2_manifest._strategy(raw, {"root": tmp_path})
        assert str(exc.value) == _refusal("nautilus_l2_fill", "candidate", feature)
    finally:
        path.chmod(0o644)


def test_live_default_reaches_existing_depth_gate(tmp_path, monkeypatch, capsys):
    from scripts import run_live_nautilus as live

    _save(tmp_path, "{entry_order: market, tp_order: limit}")
    monkeypatch.setattr(live, "_load_dotenv", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["run_live_nautilus.py", "--strategy", "candidate",
                        "--strategies-dir", str(tmp_path)])

    def existing_depth_gate(loaded):
        assert loaded.yaml_name == "candidate"
        raise SystemExit(17)

    monkeypatch.setattr(live, "_reject_replay_only_depth_live", existing_depth_gate)
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 17
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("route", ["single", "batch", "parallel"])
def test_cache_evaluator_default_reaches_cache_resolution(tmp_path, monkeypatch, route):
    from backend_nautilus.backtest import nautilus_cache_evaluator as cache
    from backend_nautilus.backtest import nautilus_cache_parallel as parallel

    _save(tmp_path, "{entry_order: market, tp_order: limit}")

    class ReachedCacheBoundary(Exception):
        pass

    def reached_cache_boundary(**kwargs):
        assert kwargs["execution_mode"] == "compat_fixed_slippage"
        raise ReachedCacheBoundary

    monkeypatch.setattr(cache, "_resolve_cache_context", reached_cache_boundary)
    kwargs = dict(date_from="2026-03-10", date_to="2026-03-10", strategies_dir=str(tmp_path))
    with pytest.raises(ReachedCacheBoundary):
        if route == "single":
            cache.evaluate_from_nautilus_cache("candidate", **kwargs)
        elif route == "batch":
            cache.batch_evaluate_from_nautilus_cache(["candidate"], **kwargs)
        else:
            parallel.batch_evaluate_parallel(["candidate"], workers=1, **kwargs)


def test_generator_records_maker_skips_and_screens_default(tmp_path, monkeypatch):
    from backend_nautilus.backtest import nautilus_cache_parallel as parallel
    from backend_nautilus.generator.nautilus_batch_worker import _run
    from backend_nautilus.tests.test_nautilus_batch_worker import (
        _MockStrategy, _mock_metrics, _read_run, _read_strategies, _setup_test_db,
    )

    default = _save(tmp_path, "{}", "market_default")
    rejected = {}
    generated = [{"name": default.stem, "yaml": default.read_text(encoding="utf-8")}]
    for i, (block, feature) in enumerate(LIMIT_CASES):
        path = _save(tmp_path, block, f"maker_{i}")
        rejected[path.stem] = "NAUTILUS_UNSUPPORTED: " + _refusal("Cribado (cache)", path.stem, feature)
        generated.append({"name": path.stem, "yaml": path.read_text(encoding="utf-8")})
    db_path = str(tmp_path / "generator.db")
    _setup_test_db(db_path, "maker_run", generated)

    def fake_evaluate(*, strategy_names, **_):
        assert strategy_names == [default.stem]
        return {default.stem: ([], _mock_metrics(), _MockStrategy())}

    monkeypatch.setattr(parallel, "batch_evaluate_parallel", fake_evaluate)
    _run("maker_run", db_path, str(tmp_path / "cache"))
    assert _read_run(db_path, "maker_run")["status"] == "completed"
    rows = {r["strategy_name"]: r for r in _read_strategies(db_path, "maker_run")}
    assert set(rows) == {default.stem, *rejected}
    assert not any(reason.startswith("NAUTILUS_UNSUPPORTED:") for reason in json.loads(rows[default.stem]["filter_failures"]))
    for name, reason in rejected.items():
        assert rows[name]["passes_filters"] == 0
        assert rows[name]["result_class"] == "SCREENING"
        assert json.loads(rows[name]["filter_failures"]) == [reason]
