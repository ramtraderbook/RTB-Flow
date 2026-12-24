import argparse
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


# Union of the pre-profile parser (8b708cc4) and PR #396's parser.
# Freeze this inventory so later additions cannot redefine working prefixes.
_BASE_OPTIONS = """
-h --help --strategy --from --to --signal-start --mode --capital --leverage
--slippage-pct --fees-pct --maker-fees-pct --symbol --data-dir --depth-provider
--data-quality-report --strategies-dir --output --verbose -v --progress --yes
-y --execution-mode --limit-fill-rule --l2-manifest-path --l2-authority-path
--l2-project-id --force-native --parity-report --latency-ms --insert-latency-ms
--cancel-latency-ms --prob-fill-on-limit --prob-slippage --fill-model-seed
--native-bracket-exits --legacy-bar-exits --no-liquidation-halt
--no-funding-settlement --max-ticks --info --use-catalog --use-nautilus-cache
--imbalance-warmup-days --cache-dir --catalog-dir --planner-mode
""".split()
_BASE_DEST_OVERRIDES = {"-h": "help", "-v": "verbose", "-y": "yes", "--from": "date_from", "--to": "date_to"}


def test_every_existing_unique_abbreviation_preserves_its_destination(monkeypatch, capsys):
    parsers = []
    original = argparse.ArgumentParser.parse_args

    def capture(parser, *args, **kwargs):
        parsers.append(parser)
        return original(parser, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(argparse.ArgumentParser, "parse_args", capture)
        cli._parse_args([])
    parser, = parsers
    assert {option for action in parser._actions for option in action.option_strings} == (
        set(_BASE_OPTIONS) | {"--l2-depth-profile", "--l2-depth-levels"}
    )
    errors = []
    for option in _BASE_OPTIONS:
        dest = _BASE_DEST_OVERRIDES.get(option, option.lstrip("-").replace("-", "_"))
        action = next(a for a in parser._actions if option in a.option_strings)
        assert action.dest == dest
        abbreviations = [option] + [
            option[:end] for end in range(3, len(option))
            if option.startswith("--") and sum(o.startswith(option[:end]) for o in _BASE_OPTIONS) == 1
        ]
        for prefix in abbreviations:
            if dest == "help":
                with pytest.raises(SystemExit) as exc:
                    parser.parse_args([prefix])
                assert exc.value.code == 0
                assert "usage:" in capsys.readouterr().out
                continue
            value = str(next(iter(action.choices))) if action.choices else "1"
            suffixes = [()] if action.nargs == 0 else [(value,), ("=" + value,)]
            for suffix in suffixes:
                if suffix and suffix[0].startswith("="):
                    full, abbrev = [option + suffix[0]], [prefix + suffix[0]]
                else:
                    full, abbrev = [option, *suffix], [prefix, *suffix]
                # Parse through the real ArgumentParser; leave unrelated CLI
                # cross-option requirements (e.g. signal-start dates) out.
                expected = vars(parser.parse_args(full))
                try:
                    assert vars(parser.parse_args(abbrev)) == expected
                except SystemExit as exc:
                    errors.append((abbrev, dest, exc.code, capsys.readouterr().err.splitlines()[-1]))
    assert not errors


_PROVIDER_PREFIXES = ("--de", "--dep", "--dept", "--depth", "--depth-", "--depth-p", "--depth-pr", "--depth-pro")


@pytest.mark.parametrize("prefix", _PROVIDER_PREFIXES)
@pytest.mark.parametrize("equals", [False, True])
def test_existing_provider_abbreviations_remain_full_depth(prefix, equals, capsys):
    argv = [f"{prefix}=live"] if equals else [prefix, "live"]
    args = cli._parse_args(argv)
    assert (args.depth_provider, args.depth_profile, args.depth_levels) == ("live", "full", None)
    assert args.depth_profile_explicit is False
    assert capsys.readouterr() == ("", "")
    with pytest.raises(SystemExit) as exc:
        cli._parse_args([*argv, "--depth-provider=live"])
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr.splitlines()[-1].endswith("argument --depth-provider: may only be specified once")


@pytest.mark.parametrize(("args", "error"), [
    (["--l2-depth-profile", "other"], "argument --l2-depth-profile: invalid choice: 'other'"),
    (["--l2-depth-profile", "live-like"], "--l2-depth-profile live-like requires --depth-provider"),
    (["--l2-depth-profile", "full", "--execution-mode", "nautilus_l2_fill"],
     "--l2-depth-profile is not supported with nautilus_l2_fill"),
    (["--l2-depth-profile", "full", "--use-nautilus-cache", "--limit-fill-rule", "touch"],
     "--l2-depth-profile requires a standalone Replay without cache, catalog, or parity report"),
    (["--depth-provider", "live", "--use-nautilus-cache", "--limit-fill-rule", "touch"],
     "--depth-provider requires a standalone raw-L2 Replay without cache, catalog, or parity report"),
    (["--l2-depth-profile", "full", "--l2-depth-levels", "2000"],
     "--l2-depth-levels requires --l2-depth-profile live-like or intrabar evaluation"),
    (["--depth-provider", "live", "--l2-depth-profile", "live-like", "--l2-depth-levels", "0"],
     "--l2-depth-levels must be between 1 and 100000"),
    (["--depth-provider", "live", "--l2-depth-profile", "live-like", "--l2-depth-levels", "100001"],
     "--l2-depth-levels must be between 1 and 100000"),
    (["--l2-depth-profile", "full", "--l2-depth-p=full"],
     "argument --l2-depth-profile: may only be specified once"),
    (["--l2-depth-levels", "2000", "--l2-depth-l=2000"],
     "argument --l2-depth-levels: may only be specified once"),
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
    argv = ["--depth-provider", "cryptohftdata", "--l2-depth-profile", "live-like"]
    if levels is not None:
        argv += ["--l2-depth-levels", str(levels)]
    assert cli._parse_args(argv).depth_levels == (2000 if levels is None else levels)


def test_depth_levels_without_profile_is_deferred_to_intrabar_validation():
    args = cli._parse_args(["--l2-depth-levels", "1"])
    assert args.depth_levels == 1
    assert args.depth_profile == "full"
    assert args.depth_profile_explicit is False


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
    for extra in ([], ["--l2-depth-profile", "live-like", "--l2-depth-levels", "2"], []):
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
