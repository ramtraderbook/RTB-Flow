"""Producer-to-Campaign gate binding for staged candidate receipts (no real Replay)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from backend_nautilus.analysis.wfo.contracts import SegmentMetrics
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.gates.analysis_gates import LatencyGate, ScenariosGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.store import CampaignStore

ROOT = Path(__file__).resolve().parents[2]


def _script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def minted(tmp_path):
    name = "staged_candidate"
    stage = tmp_path / "staging"
    stage.mkdir()
    yaml_bytes = b"name: staged_candidate\nparameters: {}\n"
    (stage / f"{name}.yaml").write_bytes(yaml_bytes)
    digest = hashlib.sha256(yaml_bytes).hexdigest()
    store = CampaignStore(str(tmp_path / "campaign.db"))
    store.ensure_schema()
    with sqlite3.connect(str(tmp_path / "campaign.db")) as con:
        con.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)", ("camp1", "2026-01-01", "2026-04-30", "2026-05-01", "2026-05-31"))
    ctx = GateContext(campaign_id="camp1", candidate_id="cand1", strategy_name=name,
                      results_root=str(tmp_path), now_ms=int(time.time() * 1000), minted_yaml_sha256=digest)
    return stage, ctx, store


def _scenarios_receipt(tmp_path, stage, ctx, monkeypatch):
    cli = _script("run_scenarios_nautilus")
    metrics = SegmentMetrics(10.0, 100.0, 10, 60.0, 1.0, "nautilus_trade_fill", "VALIDATED", "stub")
    seen = []
    def replay(identity, specs, out_root, **kwargs):
        seen.append((out_root, kwargs["strategies_dir"]))
        return metrics, [(spec, metrics) for spec in specs]
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)
    monkeypatch.setattr(cli, "run_all_scenarios", replay)
    work = tmp_path / "replay-work"
    output = tmp_path / f"scenarios_{ctx.strategy_name}_fixture" / "scenarios.json"
    rc = cli.main(["--strategy", ctx.strategy_name, "--from", "2026-03-01", "--to", "2026-03-05", "--strategies-dir", str(stage), "--work-root", str(work), "--output", str(output), "--yes"])
    assert rc == 0
    assert seen == [(str(work), str(stage))]
    assert work.is_dir()
    return output


def _latency_receipt(tmp_path, stage, ctx, monkeypatch):
    cli = _script("latency_stress_sweep")
    calls = []
    def replay(args, latency, out_dir):
        calls.append((args.strategy, args.strategies_dir, latency))
        (out_dir / "metrics.json").write_text(json.dumps({"total_pnl": 100.0, "total_trades": 10, "result_class": "VALIDATED", "cache_source": "none", "gate_status": "passed", "latency_model_ms": {"base": latency}}), encoding="utf-8")
    monkeypatch.setattr(cli, "_run_cell", replay)
    output = tmp_path / "latency" / f"{ctx.strategy_name}_fixture"
    monkeypatch.setattr(sys, "argv", ["latency_stress_sweep.py", "--strategy", ctx.strategy_name, "--from", "2026-03-01", "--to", "2026-03-05", "--strategies-dir", str(stage), "--output-base", str(output), "--latencies", "0,80"])
    assert cli.main() == 0
    assert calls == [(ctx.strategy_name, str(stage), 0.0), (ctx.strategy_name, str(stage), 80.0)]
    return output / "summary.json"


@pytest.mark.parametrize("kind", ["scenarios", "latency"])
@pytest.mark.parametrize("mismatch", ["none", "hash", "strategy"])
def test_staged_producer_receipts_bind_to_campaign_candidate(tmp_path, minted, monkeypatch, kind, mismatch):
    stage, ctx, store = minted
    if kind == "scenarios":
        receipt = _scenarios_receipt(tmp_path, stage, ctx, monkeypatch)
        gate = ScenariosGate(store, accept_caution=False)
        root = tmp_path
    else:
        receipt = _latency_receipt(tmp_path, stage, ctx, monkeypatch)
        gate = LatencyGate()
        root = tmp_path / "latency"
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    assert payload["meta"]["strategy"] == ctx.strategy_name
    assert payload["meta"]["strategy_yaml_sha256"] == ctx.minted_yaml_sha256
    if mismatch == "hash":
        payload["meta"]["strategy_yaml_sha256"] = hashlib.sha256(b"different YAML").hexdigest()
    elif mismatch == "strategy":
        payload["meta"]["strategy"] = "other_candidate"
    if mismatch != "none":
        receipt.write_text(json.dumps(payload), encoding="utf-8")
    ctx = replace(ctx, now_ms=int(time.time() * 1000))
    result = gate.evaluate(ctx, results_root=str(root))
    assert result.verdict == (Verdict.PASS if mismatch == "none" else Verdict.INCONCLUSIVE)
    assert result.campaign_id == "camp1"
    assert result.candidate_id == "cand1"
    if mismatch == "none":
        assert Path(result.artifact_path) == receipt
