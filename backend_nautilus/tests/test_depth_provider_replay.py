import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
import sys

import pandas as pd
import pytest

from backend_nautilus.analysis.loader import RobustnessInputError, load_run
from backend_nautilus.backtest import engine_runner
from scripts import run_backtest_nautilus as cli


_DAY = "2026-10-05"
_WARNING = "WARNING: CryptoHFTData is research/backtest only; fidelity not certified; not promotion evidence."


def _loggers():
    root = logging.getLogger()
    return [root, *(logger for logger in root.manager.loggerDict.values()
                    if isinstance(logger, logging.Logger))]


def _run_cli():
    # Lazy imports can install app handlers on capsys's streams. Undo the CLI's
    # logging changes in the call phase, before pytest switches captures.
    before = {logger: (tuple(logger.handlers), logger.level, logger.propagate)
              for logger in _loggers()}
    try:
        cli.main()
    finally:
        for logger in _loggers():
            handlers, level, propagate = before.get(logger, ((), logging.NOTSET, True))
            for handler in tuple(logger.handlers):
                if handler not in handlers:
                    logger.removeHandler(handler)
                    handler.close()
            logger.setLevel(level)
            logger.propagate = propagate


@pytest.mark.parametrize("label", [None, "live", "cryptohftdata"])
@pytest.mark.parametrize("output_relative", [
    pytest.param("replay", id="outside"),
    pytest.param("data/replay-results", id="live_sibling"),
])
def test_replay_keeps_aggtrades_root_and_labels_only_explicit_depth_provider(
    label, monkeypatch, tmp_path, capsys, output_relative,
):
    from backend.recorder import depth_l2_providers

    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", tmp_path)
    live = tmp_path / "data"
    historical = tmp_path / "results/data-recovery/historical/cryptohftdata"
    live.mkdir()
    historical.mkdir(parents=True)
    agg_root = tmp_path / "custom-market-data"
    tick_file = agg_root / "btcusdt" / "aggTrades" / f"{_DAY}.parquet"
    tick_file.parent.mkdir(parents=True)
    start_ms = int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp() * 1000)
    pd.DataFrame([{
        "timestamp": start_ms + 1000, "price": 70_000.0,
        "quantity": 0.01, "is_buyer_maker": False,
    }]).to_parquet(tick_file)

    strategy_dir = tmp_path / "strategies"
    strategy_dir.mkdir()
    (strategy_dir / "layering_probe.yaml").write_text("""
name: layering_probe
direction: LONG
enabled: true
primary_timeframe: 5m
required_conditions:
  - module: depth
    indicator: layering_static_bid
    operator: "=="
    value: true
    description: Test raw-L2 dependency
stop_loss: {type: fixed_pct, value: 1.0}
take_profit: {type: rr_ratio, value: 2.0}
""", encoding="utf-8")
    out = tmp_path / output_relative
    args = [
        "--strategy", "layering_probe", "--strategies-dir", str(strategy_dir),
        "--from", _DAY, "--to", _DAY, "--data-dir", str(agg_root),
        "--output", str(out), "--no-funding-settlement",
    ]
    if label is not None:
        args += ["--depth-provider", label]
    monkeypatch.setattr(sys, "argv", ["run_backtest_nautilus.py", *args])

    raw_calls = []
    parquet_calls = []
    read_parquet = pd.read_parquet

    def read_ticks(path, *args, **kwargs):
        parquet_calls.append(Path(path))
        return read_parquet(path, *args, **kwargs)

    def raw_batches(data_dir, symbol, start, end):
        raw_calls.append((Path(data_dir), symbol, start, end))
        return iter(())

    monkeypatch.setattr(pd, "read_parquet", read_ticks)
    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", raw_batches)
    _run_cli()

    root = {None: agg_root, "live": live, "cryptohftdata": historical}[label]
    expected_root = root if label is None else root.resolve()
    assert raw_calls == [(expected_root, "btcusdt", _DAY, _DAY)]
    assert parquet_calls == [tick_file]
    stdout, stderr = capsys.readouterr()
    assert _WARNING not in stdout
    assert stderr.splitlines().count(_WARNING) == (label == "cryptohftdata")

    report = (out / "report.txt").read_text(encoding="utf-8")
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    evidence = json.loads((out / "execution_evidence.json").read_text(encoding="utf-8"))
    if label is None:
        assert "depth_provider" not in metrics
        assert "depth_provider" not in evidence
        assert "Depth provider:" not in report
        assert "Depth provider:" not in stdout
        assert metrics["validation_status"] == "VALIDATED"
    else:
        expected = {"provider": label, "root": str(root.resolve()),
                    "fidelity": "uncertified" if label == "cryptohftdata" else "native"}
        assert metrics["depth_provider"] == evidence["depth_provider"] == expected
        display_label = "CryptoHFTData" if label == "cryptohftdata" else "live"
        assert f"Depth provider: {display_label}" in report
        summary = stdout.split("RTB-Flow Nautilus Backtester — Result", 1)[1]
        assert f"Depth provider: {display_label}" in summary
        if label == "cryptohftdata":
            assert metrics["is_promotable"] is False
            assert metrics["result_class"] == "EXPERIMENTAL"
            assert metrics["validation_status"] == "WARNING"
            assert "fidelity not certified" in summary
            assert "fidelity not certified" in report and "not promotion evidence" in report
            with pytest.raises(RobustnessInputError, match="CryptoHFTData.*fidelity not certified"):
                load_run(str(out))
            assert load_run(str(out), require_fidelity=False).metrics["depth_provider"] == expected
        for name in ("trades", "equity"):
            content = (out / f"{name}.json").read_bytes()
            assert isinstance(json.loads(content), list)
            assert metrics["companion_sha256"][name] == hashlib.sha256(content).hexdigest()


def test_replay_rejects_unknown_depth_provider_before_io(capsys):
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(["--depth-provider", "other"])
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert "argument --depth-provider: invalid choice: 'other'" in stderr


@pytest.mark.parametrize("second", ["--depth-provider=live", "--depth-provider=cryptohftdata"])
def test_replay_rejects_any_repeated_depth_provider(second, capsys):
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(["--depth-provider", "cryptohftdata", second])
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr.splitlines()[-1].endswith("argument --depth-provider: may only be specified once")


@pytest.mark.parametrize("provider_path", [
    "data/btcusdt/depth_l2_raw",
    "data/btcusdt/depth_l2_raw/diff/new-output",
    "results/data-recovery/historical/cryptohftdata",
    "results/data-recovery/historical/cryptohftdata/out",
    "results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw",
    "results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw/checkpoint/out",
    "archive-alias/reports/new-output",
])
def test_replay_rejects_output_under_either_raw_provider(provider_path, monkeypatch, tmp_path, capsys):
    from backend.recorder import depth_l2_providers

    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", tmp_path)
    live = tmp_path / "data/btcusdt/depth_l2_raw"
    history = tmp_path / "results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw"
    for raw in (live, history):
        raw.mkdir(parents=True)
    if provider_path.startswith("archive-alias"):
        pytest.importorskip("_winapi").CreateJunction(str(history.resolve()), str(tmp_path / "archive-alias"))
    sentinel = history / "sentinel"
    sentinel.write_bytes(b"preserve")
    output = tmp_path / provider_path
    monkeypatch.setattr(sys, "argv", [
        "run_backtest_nautilus.py", "--depth-provider", "cryptohftdata", "--output", str(output),
    ])
    try:
        with pytest.raises(SystemExit) as exc:
            _run_cli()
        assert exc.value.code == 2
        stdout, stderr = capsys.readouterr()
        assert stdout == ""
        assert stderr == f"Error: --output must be outside raw-L2 depth providers: {output.resolve()}\n"
        assert set(live.iterdir()) == set()
        assert list(history.iterdir()) == [sentinel]
        assert sentinel.read_bytes() == b"preserve"
    finally:
        if provider_path.startswith("archive-alias"):
            (tmp_path / "archive-alias").rmdir()

