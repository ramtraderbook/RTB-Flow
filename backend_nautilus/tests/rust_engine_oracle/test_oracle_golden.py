"""Tests for the oracle's attribution accounting."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import pandas as pd

from backend_nautilus.tests.rust_engine_oracle.tapes import CASES, generate_tape

from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder, RecordingDict
from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS


def test_v2_conversion_and_mismatch_diagnostics():
    from backend_nautilus.tests.rust_engine_oracle.golden_format import to_v2, compare_golden

    full = {"day": "sample", "actors": {"A": {"writes": 2_000_001,
            "callback_writes": {"on_bar": 2_000_001}, "sha256": "final",
            "checkpoints": [{"write": i, "sha256": str(i)}
                            for i in range(10_000, 2_000_001, 10_000)]}},
            "coverage": {"registry_writes": 2_000_001}}
    golden = to_v2(full)
    assert golden["format_version"] == 2
    assert [c["write"] for c in golden["actors"]["A"]["checkpoints"]] == [1_000_000, 2_000_000]
    assert compare_golden(full, golden) is None
    changed = json.loads(json.dumps(full))
    changed["actors"]["A"]["checkpoints"][199]["sha256"] = "different"
    message = compare_golden(changed, golden)
    assert "A" in message and "1000001-2000000" in message
    assert "record_oracle.py" in message and "results/rust_engine/golden_full/" in message
    changed = json.loads(json.dumps(full))
    changed["actors"]["A"]["sha256"] = "different"
    assert "2000001-2000001" in compare_golden(changed, golden)
    changed = json.loads(json.dumps(full))
    changed["actors"]["A"]["callback_writes"]["on_bar"] -= 1
    assert compare_golden(changed, golden) is not None
    changed = json.loads(json.dumps(full))
    changed["coverage"]["registry_writes"] -= 1
    assert compare_golden(changed, golden) is not None


@pytest.fixture(params=["", ",".join(sorted(SUPPORTED_NATIVE_SLOTS))], ids=["python", "native"])
def engine_selection(request, monkeypatch):
    monkeypatch.setenv("RTB_NATIVE_ENGINE", request.param)
    return request.param


def test_fixture_selection_covers_all_supported_slots(engine_selection):
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
    if engine_selection:
        assert frozenset(engine_selection.split(",")) == SUPPORTED_NATIVE_SLOTS
    else:
        assert engine_selection == ""


@pytest.mark.oracle_real_day
@pytest.mark.parametrize("day", ["2026-08-01", "2026-08-02", "2026-08-04"])
def test_real_day_golden(day, engine_selection):
    golden = Path(__file__).with_name("golden") / f"{day}.json"
    if not golden.exists():
        pytest.skip(f"golden absent: {golden}")
    script = Path(__file__).with_name("record_oracle.py")
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "oracle.json"
        result = subprocess.run([sys.executable, "-B", str(script), day, str(output)],
                                capture_output=True, text=True, timeout=3600)
        assert result.returncode == 0, result.stdout + result.stderr
        actual = json.loads(output.read_text(encoding="utf-8"))
        expected = json.loads(golden.read_text(encoding="utf-8"))
        from backend_nautilus.tests.rust_engine_oracle.golden_format import compare_golden
        error = compare_golden(actual, expected)
        assert error is None, error


@pytest.mark.parametrize("case", CASES)
def test_tape_golden_in_two_fresh_processes(case, engine_selection):
    script = Path(__file__).with_name("run_tape.py")
    for _ in range(2):
        completed = subprocess.run([sys.executable, "-B", str(script), case, "--check"],
                                   capture_output=True, text=True, timeout=240)
        assert completed.returncode == 0, completed.stdout + completed.stderr


def test_native_engine_enabled_boundary_oracle(monkeypatch):
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv")
    script = Path(__file__).with_name("run_tape.py")
    completed = subprocess.run([sys.executable, "-B", str(script), "boundaries", "--check"],
                               capture_output=True, text=True, timeout=240)
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("case", CASES)
def test_tape_layout_and_determinism(tmp_path, case):
    first = generate_tape(tmp_path / "first", case)
    second = generate_tape(tmp_path / "second", case)
    assert first == second
    for day in first:
        left = pd.read_parquet(tmp_path / "first" / "btcusdt" / "aggTrades" / f"{day}.parquet")
        right = pd.read_parquet(tmp_path / "second" / "btcusdt" / "aggTrades" / f"{day}.parquet")
        pd.testing.assert_frame_equal(left, right)
        assert left.timestamp.is_monotonic_increasing
        if case == "weekend" and day in ("2026-03-07", "2026-03-08"):
            assert left.empty
        else:
            assert 1000 <= len(left) <= 3000
        if case == "gaps":
            offsets = left.timestamp % 86_400_000
            assert offsets.min() >= 3_600_000
            assert not ((offsets >= 7_200_000) & (offsets < 9_000_000)).any()
        if case == "boundaries":
            offsets = set(left.timestamp % 86_400_000)
            assert {300_000, 900_000, 3_600_000} <= offsets


def test_checkpoint_comparison_reports_all_actors_and_snapshot_mismatches():
    from backend_nautilus.tests.rust_engine_oracle.checkpoint_compare import compare_records

    def write(key, value):
        return [key, json.dumps([1, "on_bar", "registry", ["str", key], ["int", str(value)]], separators=(",", ":"))]
    left = {"daily": {"2026-03-08": {"A": [write("k", 1)]}}, "snapshots": {"2026-03-08": [["int", "1"]]}}
    right = {"daily": {"2026-03-08": {"A": [write("k", 2)], "B": [write("z", 3)]}}, "snapshots": {"2026-03-08": [["int", "2"]]}}
    result = compare_records(left, right, ["2026-03-08"], ["A", "B", "C"])
    assert result["actors"]["2026-03-08"]["A"]["first"] == {"index": 0, "key": "k", "continuous": ["int", "1"], "resumed": ["int", "2"]}
    assert result["actors"]["2026-03-08"]["B"]["first"]["continuous"] == "<missing>"
    assert result["actors"]["2026-03-08"]["C"]["status"] == "EQUAL"
    assert result["snapshots"]["2026-03-08"]["different"] == 1


def test_weekend_checkpoint_resume_oracle(engine_selection):
    script = Path(__file__).with_name("checkpoint_compare.py")
    completed = subprocess.run([sys.executable, "-B", str(script)], capture_output=True, text=True, timeout=300)
    assert not completed.stderr, completed.stderr
    assert completed.returncode in (0, 1), completed.stdout
    report = json.loads(completed.stdout)
    different = {(day, actor): row for day, actors in report["actors"].items()
                 for actor, row in actors.items() if row["status"] == "DIFFERENT"}
    expected = {
        ("2026-03-08", "FundingActor"): ("funding_rate_current", 10),
        ("2026-03-08", "LiquidationActor"): ("liq_cascade_active", 145),
        ("2026-03-08", "NetPositionsActor"): ("net_ls_ratio", 8),
    }
    assert report["restored_funding"] == {"present": True, "value": ["none"]}
    for day in ("2026-03-08", "2026-03-09"):
        assert report["snapshots"][day] == {"continuous_count": 288, "resumed_count": 288, "different": 0, "indices": []}
        assert len(report["actors"][day]) == 27
    if not different and completed.returncode == 0:
        pytest.fail("XPASS(strict): startup write divergence resolved; remove the expected failure")
    assert completed.returncode == 1
    assert set(different) == set(expected)
    for actor, (key, count) in expected.items():
        row = different[actor]
        assert row["continuous_count"] == 0 and row["resumed_count"] == count
        assert row["first"] == {"index": 0, "key": key, "continuous": "<missing>", "resumed": ["none"]}
    pytest.xfail("resume startup adds 10 Funding, 145 Liquidation and 8 NetPositions writes; all 576 snapshots match")


def test_mixed_dispatch_order(tmp_path, request):
    # Use the existing full-engine tape path in isolated processes, with no
    # dependency on committed real-day goldens or the caller's selection.
    script = """
import json, os, sys
from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder
from backend_nautilus.tests.rust_engine_oracle.run_tape import run

os.environ['RTB_NATIVE_ENGINE'] = sys.argv[1]
publications = {}
original = Recorder.write
def record(self, channel, key, value):
    if channel == 'publish_data':
        name = key[0].rsplit('.', 1)[-1]
        publications[name] = publications.get(name, 0) + 1
    return original(self, channel, key, value)
Recorder.write = record
result = run('boundaries', joint=True)
with open(sys.argv[2], 'w', encoding='utf-8') as output:
    json.dump({'result': result, 'publications': publications}, output)
"""
    recordings = []
    for selection in ("", "delta,footprint"):
        output = tmp_path / ("mixed.json" if selection else "python.json")
        completed = subprocess.run([sys.executable, "-B", "-c", script, selection, str(output)],
                                   capture_output=True, text=True, timeout=240)
        assert completed.returncode == 0, completed.stdout + completed.stderr
        recordings.append(json.loads(output.read_text(encoding="utf-8")))

    python, mixed = recordings
    for recording in recordings:
        result = recording["result"]
        assert result["global_registry"]["writes"] > 0
        assert result["joint"]["registry"] > 0
        assert result["joint"]["publish_data"] > 0
        assert result["coverage"]["unattributed_registry_writes"] == 0
        assert result["coverage"]["registry_writes_by_actor"]["DeltaActor"] > 0
        assert recording["publications"].get("DeltaSnapshot", 0) > 0
    assert mixed["publications"] == python["publications"]
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"mixed tape coverage: {python['result']['joint']}, "
                            f"DeltaSnapshot={python['publications']['DeltaSnapshot']}")
    from backend_nautilus.tests.rust_engine_oracle.golden_format import compare_golden, to_v2
    assert mixed["result"]["joint"] == python["result"]["joint"]
    error = compare_golden(mixed["result"], to_v2(python["result"]))
    assert error is None, error


def test_joint_dispatch_order_detects_cross_channel_interleaving():
    def recording(order):
        recorder = Recorder(joint=True)
        for channel in order:
            with recorder.callback("A", "on_bar", 1):
                recorder.write(channel, channel, 1)
        return recorder.joint_results()
    # The registry-only and publication-only subsequences are unchanged.
    left = ["registry", "publish_data", "registry"]
    right = ["publish_data", "registry", "registry"]
    for channel in ("registry", "publish_data"):
        assert [x for x in left if x == channel] == [x for x in right if x == channel]
    assert recording(left) != recording(right)
    assert recording(left) == recording(left)


def test_global_write_order_detects_interleaving():
    def recording(order):
        recorder = Recorder()
        for actor, key in order:
            with recorder.callback(actor, "on_bar", 1):
                recorder.write("registry", key, 1)
        return recorder.global_results()
    assert recording([("A", "a"), ("B", "b")]) != recording([("B", "b"), ("A", "a")])
    assert recording([("A", "a")]) == recording([("A", "a")])


def test_publication_metadata_and_shared_wrapper(monkeypatch):
    from nautilus_trader.model.data import DataType
    from nautilus_trader.core.data import Data
    import backend_nautilus.backtest.engine_runner as runner
    monkeypatch.setattr(runner, "_canonical_actor_name", lambda actor: actor.slot)
    class Clock:
        def timestamp_ns(self): return 1
    class Base:
        clock = Clock()
        def publish_data(self, data_type, data): pass
        def on_bar(self, data_type): self.publish_data(data_type, 42)
    class First(Base):
        on_bar = Base.on_bar
    class Second(Base):
        on_bar = Base.on_bar
    a, b = First(), Second()
    a.slot, b.slot = "A", "B"
    recorder = Recorder()
    recorder.instrument_actors([a, b])
    try:
        a.on_bar(DataType(Data, {"tf": "5m"}))
        b.on_bar(DataType(Data, {"tf": "1h"}))
        results = recorder.results(["A", "B"])
        assert results["A"]["writes"] == results["B"]["writes"] == 1
        assert results["A"]["sha256"] != results["B"]["sha256"]
    finally:
        recorder.close()


def test_registry_coverage_counts_writes_separately_from_publications():
    recorder = Recorder()
    registry = RecordingDict({}, recorder)
    with recorder.callback("ExampleActor", "on_trade_tick", 123):
        registry["price"] = 1.0
        recorder.write("publish_data", "ExampleData", 2.0)
    with recorder.callback("restore", "restore", 0):
        registry["restored"] = True
    assert recorder.coverage(["ExampleActor"]) == {
        "registry_writes": 2,
        "attributed_registry_writes": 2,
        "unattributed_registry_writes": 0,
        "registry_writes_by_actor": {"ExampleActor": 1, "restore": 1, "engine": 0},
    }


def test_unattributed_registry_write_fails_and_is_counted():
    recorder = Recorder()
    registry = RecordingDict({}, recorder)
    with pytest.raises(RuntimeError, match="unattributed"):
        registry["price"] = 1.0
    assert recorder.unattributed_registry_writes == 1
    assert recorder.registry_writes == 1
