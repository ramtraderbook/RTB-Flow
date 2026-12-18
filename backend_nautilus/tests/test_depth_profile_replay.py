from datetime import datetime, timezone
import json
import sys

import pandas as pd
import pytest

from backend.recorder import depth_l2_providers
from backend.tests.test_depth_l2_live_like_profile import write_books
from backend_nautilus.backtest import data_loader, engine_runner
from backend_nautilus.tests.test_depth_provider_replay import _DAY, _run_cli
from scripts import run_backtest_nautilus as cli


@pytest.mark.parametrize(("args", "error"), [
    (["--depth-profile", "other"], "argument --depth-profile: invalid choice: 'other'"),
    (["--depth-profile", "live-like"], "--depth-profile live-like requires --depth-provider"),
    (["--depth-profile", "full", "--execution-mode", "nautilus_l2_fill"],
     "--depth-profile is not supported with nautilus_l2_fill"),
    (["--depth-levels", "1"], "--depth-levels requires --depth-profile live-like"),
    (["--depth-profile", "full", "--depth-levels", "2000"], "--depth-levels requires --depth-profile live-like"),
    (["--depth-provider", "live", "--depth-profile", "live-like", "--depth-levels", "0"],
     "--depth-levels must be between 1 and 100000"),
    (["--depth-provider", "live", "--depth-profile", "live-like", "--depth-levels", "100001"],
     "--depth-levels must be between 1 and 100000"),
])
def test_depth_profile_validation(args, error, capsys):
    with pytest.raises(SystemExit) as exc:
        cli._parse_args(args)
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert error in stderr.splitlines()[-1]


@pytest.mark.parametrize("levels", [1, 100000, None])
def test_valid_depth_levels(levels):
    argv = ["--depth-provider", "cryptohftdata", "--depth-profile", "live-like"]
    if levels is not None:
        argv += ["--depth-levels", str(levels)]
    assert cli._parse_args(argv).depth_levels == (2000 if levels is None else levels)


@pytest.mark.parametrize("provider", ["cryptohftdata", "live"])
def test_profile_projects_before_conversion_and_is_labeled(provider, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", tmp_path)
    live = tmp_path / "data"
    historical = tmp_path / "results/data-recovery/historical/cryptohftdata"
    root = historical if provider == "cryptohftdata" else live
    start = int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp() * 1000)
    write_books(root, start)
    tick_file = live / "btcusdt" / "aggTrades" / f"{_DAY}.parquet"
    tick_file.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([dict(timestamp=start + 1000, price=70_000., quantity=0.01,
                       is_buyer_maker=False)]).to_parquet(tick_file)
    strategy_dir = tmp_path / "strategies"
    strategy_dir.mkdir()
    (strategy_dir / "layering_probe.yaml").write_text("""
name: layering_probe
direction: LONG
enabled: true
primary_timeframe: 5m
required_conditions:
  - {module: depth, indicator: layering_static_bid, operator: "==", value: true, description: Test raw-L2 dependency}
stop_loss: {type: fixed_pct, value: 1.0}
take_profit: {type: rr_ratio, value: 2.0}
""", encoding="utf-8")
    monkeypatch.setattr(data_loader, "_DAY_MS", 800)
    observed = []

    def raw_batches(data_dir, symbol, start_day, end_day):
        observed.append(list(data_loader.DataLoader(data_dir).iter_raw_l2(start_day, end_day, symbol)))
        return iter(())

    convert = data_loader.DataLoader._raw_l2_snapshot_from_book
    before_conversion = []

    def record_book(book, *args):
        before_conversion.append((len(book["bids"]), len(book["asks"])))
        return convert(book, *args)

    monkeypatch.setattr(engine_runner, "iter_raw_l2_engine_batches", raw_batches)
    monkeypatch.setattr(data_loader.DataLoader, "_raw_l2_snapshot_from_book", staticmethod(record_book))
    runs = []
    label = "depth live-like top-N (approximation)"
    for extra in ([], ["--depth-profile", "live-like", "--depth-levels", "2"], []):
        out = tmp_path / f"out{len(runs)}"
        monkeypatch.setattr(sys, "argv", ["run_backtest_nautilus.py", "--strategy", "layering_probe",
            "--strategies-dir", str(strategy_dir), "--from", _DAY, "--to", _DAY,
            "--data-dir", str(live), "--output", str(out), "--no-funding-settlement",
            "--depth-provider", provider, *extra])
        _run_cli()
        stdout, stderr = capsys.readouterr()
        files = {p.name: p.read_bytes() for p in out.iterdir()}
        runs.append(files)
        metrics = json.loads(files["metrics.json"])
        report = files["report.txt"].decode()
        if extra:
            assert (metrics["depth_profile"], metrics["depth_levels"]) == ("live-like", 2)
            assert metrics["validation_status"] == "WARNING"
            assert metrics["result_class"] == "EXPERIMENTAL"
            assert metrics["is_promotable"] is False
            for message in (stdout, report):
                assert f"Depth profile: live-like (2 levels per side) · {label}" in message
                if provider == "cryptohftdata":
                    assert "fidelity not certified" in message
            assert label in stderr
        else:
            assert "depth_profile" not in metrics
            assert "depth_levels" not in metrics
            assert all(label not in message for message in (stdout, stderr, report))
    assert runs[0] == runs[2]
    full, small, _ = observed
    assert len(full) == len(small) == 8
    assert any(s.gap for s in full) and any(s.no_data for s in full) and any(s.reseed for s in full)
    assert any(len(s.bid_prices) > 2 and len(s.ask_prices) > 2 for s in full)
    assert all(max(counts) <= 2 for counts in before_conversion[8:16])
    for f, s in zip(full, small, strict=True):
        assert (s.ts_init, s.ts_event, s.gap, s.no_data, s.reseed) == (
            f.ts_init, f.ts_event, f.gap, f.no_data, f.reseed)
        for key in ("bid_prices", "bid_qtys", "ask_prices", "ask_qtys"):
            assert getattr(s, key) == getattr(f, key)[:2]
