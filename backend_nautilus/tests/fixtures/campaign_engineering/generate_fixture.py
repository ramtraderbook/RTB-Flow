"""B12 engineering fixture generator. Not a production strategy and never promotable.

Explicit diagnostic runs may read data/btcusdt/klines_1m for 2026-07-25..2026-08-31.
Writes only results/b12-engineering/inputs/ and, when replacing bytes, a revision
under results/b12-engineering/revisions/. Never writes under data/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml


def _checkout() -> Path:
    return Path(__file__).resolve().parents[4]


def _ensure_checkout_on_path() -> None:
    root = str(_checkout())
    if root not in sys.path:
        sys.path.insert(0, root)

WINDOW_START = "2026-07-25"
WINDOW_END = "2026-08-31"
INPUTS_RELATIVE = "results/b12-engineering/inputs"
NAME = "engineering_fixture_b12_nonpromotable"
SL_PCT = 0.40
TP_PCT = 0.8
MAX_HOLD_S = 6 * 3600
AXIS = {"step": 1, "n_steps": 1, "min": -3, "max": -1}
AXIS_VALUE = -2
OPTIMIZATION = {
    "parameters": {"required_conditions.0.value": AXIS},
    "max_points": 3,
    "shortlist_k": 2,
    "min_trades": 10,
}
TRUE_WFO = {"holding_bound_days": 1, "purge_days": 1, "embargo_days": 1, "budget_margin": 0}
OAT = {"parameters": {"required_conditions.0.value": AXIS}, "max_points": 3}
# CLI defaults: --fees-pct 0.055, --maker-fees-pct 0.02, --slippage-pct 0.01.
# fixed_pct uses value/100. Haircut uses slippage_pct/100 on each scored leg.
TAKER_PCT = 0.055
MAKER_PCT = 0.02
SLIP_LEG_PCT = 0.01
HAIRCUT_ROUNDTRIP_PCT = SLIP_LEG_PCT * 2
NATIVE_TP_COST_PCT = TAKER_PCT + MAKER_PCT + HAIRCUT_ROUNDTRIP_PCT
LEGACY_COST_PCT = TAKER_PCT * 2 + HAIRCUT_ROUNDTRIP_PCT
# Additional, on top of net Replay PnL and its haircut, not replacement rates.
MC_ADDED_LEGACY_PCT = round(TAKER_PCT * 2 * 2 + SLIP_LEG_PCT * 5 * 2, 4)
CLEARANCE_PCT = LEGACY_COST_PCT + MC_ADDED_LEGACY_PCT
COST = {
    "fixed_pct_unit": "value/100 price fraction",
    "taker_fee_pct": TAKER_PCT,
    "maker_fee_pct": MAKER_PCT,
    "slippage_pct_per_leg": SLIP_LEG_PCT,
    "native_tp_roundtrip_pct": NATIVE_TP_COST_PCT,
    "legacy_taker_roundtrip_pct": LEGACY_COST_PCT,
    "mc_added_if_2x_fees_and_5x_slip_pct": MC_ADDED_LEGACY_PCT,
    "clearance_pct": CLEARANCE_PCT,
    "stated_parent_worst_pct": 0.32,
}


def _dates() -> list[date]:
    cursor, last = date.fromisoformat(WINDOW_START), date.fromisoformat(WINDOW_END)
    days = []
    while cursor <= last:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _windows() -> list[tuple[str, str]]:
    _ensure_checkout_on_path()
    from backend_nautilus.analysis.wfo.purged_folds import generate_folds
    from backend_nautilus.campaign.true_wfo import folds as true_wfo_folds
    windows = []
    for fold in generate_folds(WINDOW_START, WINDOW_END, k_folds=3, is_days=10, oos_days=5, purge_days=1, embargo_days=1):
        windows.extend(((fold.is_from, fold.is_to), (fold.oos_from, fold.oos_to)))
    for fold in true_wfo_folds(WINDOW_START, WINDOW_END, purge_days=1, embargo_days=1):
        windows.extend(((fold.is_from, fold.is_to), (fold.oos_from, fold.oos_to)))
    return windows


def _load_minutes(root: Path) -> pd.DataFrame:
    frames = []
    for day in _dates():
        path = root / "data" / "btcusdt" / "klines_1m" / f"{day.isoformat()}.parquet"
        frame = pd.read_parquet(path, columns=["open_time", "high", "low", "close"]).sort_values("open_time")
        start = int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()) * 1000
        if frame["open_time"].tolist() != list(range(start, start + 86_400_000, 60_000)):
            raise RuntimeError(f"not a complete UTC minute series: {path.name}")
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def _token(value: float | int) -> str:
    token = yaml.safe_dump(value).splitlines()[0]
    if yaml.safe_load(token) != value or type(yaml.safe_load(token)) is not type(value):
        raise RuntimeError(f"YAML cannot round-trip {value!r}")
    return token


def _stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _outcome(i: int, entry: float, times, high, low) -> tuple[str, int] | None:
    stop, target = entry * (1 - SL_PCT / 100), entry * (1 + TP_PCT / 100)
    entry_ms = int(times[i]) + 60_000
    day_end = (entry_ms // 86_400_000 + 1) * 86_400_000
    limit = min(entry_ms + MAX_HOLD_S * 1000, day_end - 300_000)
    j = i + 1
    while j < len(times) and int(times[j]) < limit:
        bucket = int(times[j]) // 300_000
        hit_stop = hit_target = False
        while j < len(times) and int(times[j]) // 300_000 == bucket and int(times[j]) < limit:
            hit_stop = hit_stop or float(low[j]) <= stop
            hit_target = hit_target or float(high[j]) >= target
            j += 1
        if hit_stop and hit_target:
            return None
        if hit_target or hit_stop:
            return ("win" if hit_target else "loss", (bucket + 1) * 300_000)
    return None


def _candidates(frame: pd.DataFrame) -> list[tuple]:
    times = frame["open_time"].to_numpy()
    high, low, close = frame["high"].to_numpy(), frame["low"].to_numpy(), frame["close"].to_numpy()
    five_idx = [i for i, ts in enumerate(times) if int(ts) % 300_000 == 240_000]
    counts: dict[float, int] = {}
    closes = []
    for i in five_idx:
        value = float(close[i])
        closes.append(value)
        counts[value] = counts.get(value, 0) + 1
    blocked: set[float] = set()
    for interval in (900_000, 3_600_000, 14_400_000, 86_400_000):
        last: dict[int, float] = {}
        for i, ts in enumerate(times):
            last[int(ts) // interval] = float(close[i])
        blocked.update(last.values())
    found = []
    for i, entry in zip(five_idx, closes):
        bar_close = int(times[i]) + 60_000
        if bar_close % 900_000 == 0 or counts[entry] != 1 or entry in blocked:
            continue
        if yaml.safe_load(_token(entry)) != entry:
            continue
        outcome = _outcome(i, entry, times, high, low)
        if outcome is None:
            continue
        moment = datetime.fromtimestamp(bar_close / 1000, timezone.utc)
        found.append((moment.date().isoformat(), bar_close, entry, *outcome))
    return found


def _fits(pick: tuple, chosen: list[tuple]) -> bool:
    # Space by the proxy exit, plus 30 minutes. Replay can still hold longer.
    buffer_ms = 30 * 60_000
    return all(pick[1] >= other[4] + buffer_ms or other[1] >= pick[4] + buffer_ms for other in chosen)


def _select(pool: list[tuple]) -> list[tuple]:
    by_day: dict[str, list[tuple]] = {}
    for row in sorted(pool, key=lambda item: item[1]):
        by_day.setdefault(row[0], []).append(row)
    chosen: list[tuple] = []
    windows = _windows()

    def covered(window: tuple[str, str]) -> list[tuple]:
        return [row for row in chosen if window[0] <= row[0] <= window[1]]

    for window in windows:
        if any(row[3] == "loss" for row in covered(window)):
            continue
        losses = [row for day, rows in by_day.items() if window[0] <= day <= window[1] for row in rows if row[3] == "loss" and _fits(row, chosen)]
        if not losses:
            raise RuntimeError(f"no separated loss inside {window[0]}..{window[1]}")
        chosen.append(losses[len(losses) // 2])
    for window in windows:
        days = [day for day in by_day if window[0] <= day <= window[1]]
        while len(covered(window)) < 10:
            progressed = False
            for day in days:
                if sum(row[0] == day for row in chosen) >= 2:
                    continue
                spare = [row for row in by_day[day] if row not in chosen and _fits(row, chosen) and row[3] == "win"]
                if spare:
                    chosen.append(spare[0])
                    progressed = True
                    if len(covered(window)) >= 10:
                        break
            if progressed:
                continue
            spare = [row for day in days for row in by_day[day] if row[3] == "win" and _fits(row, chosen)]
            if not spare:
                spare = [row for day in days for row in by_day[day] if _fits(row, chosen)]
            if not spare:
                raise RuntimeError(f"cannot place 10 separated entries in {window[0]}..{window[1]}")
            chosen.append(spare[0])
    for day, rows in by_day.items():
        for row in rows:
            if row[3] == "win" and sum(pick[0] == day for pick in chosen) < 2 and _fits(row, chosen):
                chosen.append(row)
    for window in windows:
        rows = covered(window)
        wins = sum(row[3] == "win" for row in rows)
        if len(rows) < 10 or len({row[0] for row in rows}) < 3 or not 0 < wins < len(rows):
            raise RuntimeError(f"fold coverage failed for {window[0]}..{window[1]}")
    return sorted(chosen, key=lambda row: row[1])


def _yaml(picks: list[tuple]) -> bytes:
    per_day: dict[str, int] = {}
    for row in picks:
        per_day[row[0]] = per_day.get(row[0], 0) + 1
    lines = [
        f"# {NAME}: engineering fixture only. Never promotable. Not a trading strategy.",
        f"name: {NAME}",
        'version: "2.0"',
        "description: >-",
        "  Engineering fixture only, never promotable. Diagnostic LONG equalities on unique",
        f"  observed 5m closes inside {WINDOW_START}..{WINDOW_END}. TP {TP_PCT}% and SL {SL_PCT}%",
        "  are price moves (value/100), not fills or evidence that costs were covered.",
        "  not edge, and not a forward or gate result. Do not export or promote.",
        "direction: LONG",
        "enabled: true",
        "primary_timeframe: 5m",
        "cooldown_seconds: 300",
        f"max_daily_trades: {max(per_day.values())}",
        "macro_entry_gate_enabled: false",
        "tags: [engineering-fixture, nonpromotable, diagnostic-only]",
        "allowed_market_modes: [TRENDING_BULLISH, TRENDING_BEARISH, RANGE, TRANSITION]",
        "required_conditions:",
        "  - module: orderflow",
        "    indicator: delta_ratio",
        "    timeframe: 5m",
        '    operator: ">="',
        f"    value: {AXIS_VALUE}",
        "    description: Numeric axis strictly below the [0, 1] domain, including 0.0.",
        "optional_conditions:",
        "  min_required: 1",
        "  conditions:",
    ]
    for day, close_ms, entry, outcome, _hour in picks:
        lines.extend([
            "    - module: general",
            "      indicator: ohlcv_close",
            '      operator: "=="',
            f"      value: {_token(entry)}",
            f"      description: Fixture equality {_stamp(close_ms)} hindsight-{outcome} on {day}.",
        ])
    lines.extend([
        "exit_conditions: []",
        "stop_loss:",
        "  type: fixed_pct",
        f"  value: {SL_PCT}",
        "take_profit:",
        "  type: fixed_pct",
        f"  value: {TP_PCT}",
        "position_size:",
        "  sizing_mode: fixed_usd",
        "  fixed_usd_amount: 150",
        "exit_config:",
        "  trailing:",
        "    enabled: false",
        "  tp1_close_pct: 100",
        "  context_invalidation: false",
        f"  max_hold_seconds: {MAX_HOLD_S}",
        "  exit_on_exhaustion: false",
        "",
    ])
    return "\n".join(lines).encode("utf-8")


def _examples(picks: list[tuple], digest: str) -> bytes:
    counts: dict[str, int] = {}
    for row in picks:
        counts[row[0]] = counts.get(row[0], 0) + 1
    smoke_day = next(day for day in counts if counts[day] > 0)
    quiet_day = next((day.isoformat() for day in _dates() if day.isoformat() not in counts), None)
    if quiet_day is None:
        raise RuntimeError("no full IS day without engineered equalities")

    def day_window(day: str) -> dict[str, str]:
        next_day = date.fromisoformat(day) + timedelta(days=1)
        return {"from": f"{day}T00:00:00Z", "to": f"{next_day.isoformat()}T00:00:00Z"}

    examples = [{
        "example_id": "smoke-signal-day",
        "description": "Design target for engineered equalities. Not engine-verified. Never promotable.",
        "window": day_window(smoke_day),
        "expectation": "signal_emitted",
        "side": "long",
    }, {
        "example_id": "smoke-no-signal-gap",
        "description": "Design target for a full IS day without engineered equalities. Not engine-verified.",
        "window": day_window(quiet_day),
        "expectation": "no_signal",
    }]
    payload = {
        "schema_version": 1,
        "meta": {"strategy_yaml_sha256": digest, "generated_at": "2026-08-31T00:00:00Z"},
        "examples": examples,
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _manifest(picks: list[tuple], yaml_sha: str, examples_sha: str) -> bytes:
    rows = [{"day": day, "close_time": _stamp(ms), "close": entry, "outcome": outcome,
             "proxy_exit_bar_close": _stamp(exit_ms)} for day, ms, entry, outcome, exit_ms in picks]
    payload = {
        "fixture": NAME,
        "promotable": False,
        "window": {"from": WINDOW_START, "to": WINDOW_END},
        "yaml_sha256": yaml_sha,
        "examples_sha256": examples_sha,
        "smoke": {"day": rows[0]["day"], "example_id": "smoke-signal-day", "close": rows[0]["close"]},
        "optimization": OPTIMIZATION,
        "true_wfo": TRUE_WFO,
        "oat": OAT,
        "cost": COST,
        "delta_ratio_domain": [0.0, 1.0],
        "axis_values": [AXIS_VALUE + offset * AXIS["step"] for offset in (-1, 0, 1)],
        "selections": rows,
        "assumptions": [
            "5m close is the last 1m close in the UTC bucket, and lookahead stays inside 2026-07-25..2026-08-31.",
            "delta_ratio_5m is buy/total, or 0.0 when the bar has no volume. The axis values -3, -2 and -1 are all below that domain.",
            "Hindsight labels use later 1m highs and lows. They are not fills, Cribado PnL, or a forecast that a gate will pass.",
        ],
        "limitations": [
            "A kline excursion can miss a native fill; overlaps are excluded using proxy exits plus 30 minutes, not actual holdings.",
            "Same-5m-bar stop and target touches are skipped, not resolved into a fill.",
            "Approximate equal-notional round trips: 0.095% native maker TP including haircut, 0.13% two taker legs including haircut, 0.32% under replacement rates (2x fee, 5x slip), or 0.45% if that stress is additive. None is a measured fill.",
            "This artifact must not be copied into strategy exports or promoted.",
        ],
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _output_dir(root: Path) -> Path:
    root = root.resolve()
    out = (root / INPUTS_RELATIVE).resolve()
    data = (root / "data").resolve()
    if out != root / INPUTS_RELATIVE or out == data or data in out.parents:
        raise RuntimeError("refusing to write the fixture outside results/b12-engineering/inputs")
    return out


def _preserve(out: Path, new_body: bytes) -> None:
    current = out / f"{NAME}.yaml"
    if not current.exists() or current.read_bytes() == new_body:
        return
    old = current.read_bytes()
    revision = out.parent / "revisions" / hashlib.sha256(old).hexdigest()
    if revision.resolve() != revision:
        raise RuntimeError(f"refusing redirected revision path: {revision}")
    revision.mkdir(parents=True, exist_ok=True)
    names = (f"{NAME}.yaml", "acceptance_examples.json", "input_manifest.json")
    for name in names:
        src = out / name
        if not src.exists():
            continue
        dest = revision / name
        data = src.read_bytes()
        if dest.is_symlink() or (dest.exists() and dest.read_bytes() != data):
            raise RuntimeError(f"refusing to overwrite changed revision bytes at {dest}")
        if not dest.exists():
            dest.write_bytes(data)


def generate(root: Path | str) -> dict[str, str]:
    """Write the current fixture. Previous different input bytes are revisioned first."""
    root = Path(root)
    picks = _select(_candidates(_load_minutes(root)))
    body = _yaml(picks)
    digest = hashlib.sha256(body).hexdigest()
    examples = _examples(picks, digest)
    manifest = _manifest(picks, digest, hashlib.sha256(examples).hexdigest())
    out = _output_dir(root)
    out.mkdir(parents=True, exist_ok=True)
    yaml_path = out / f"{NAME}.yaml"
    examples_path = out / "acceptance_examples.json"
    manifest_path = out / "input_manifest.json"
    outputs = {yaml_path: body, examples_path: examples, manifest_path: manifest}
    for path in outputs:
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise RuntimeError(f"refusing redirected fixture file: {path}")
    if yaml_path.exists() and yaml_path.read_bytes() == body:
        for path, data in outputs.items():
            if path.exists() and path.read_bytes() != data:
                raise RuntimeError(f"refusing to overwrite changed fixture companion: {path}")
    _preserve(out, body)
    for path, data in outputs.items():
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    return {"yaml": str(yaml_path), "examples": str(examples_path), "manifest": str(manifest_path), "yaml_sha256": digest}


def check_fixture(root: Path | str) -> dict:
    """Validate a generated fixture without writing. Reads only its inputs and named klines."""
    root = Path(root)
    out = _output_dir(root)
    raw = (out / f"{NAME}.yaml").read_bytes()
    document = yaml.safe_load(raw)
    digest = hashlib.sha256(raw).hexdigest()
    example_bytes = (out / "acceptance_examples.json").read_bytes()
    manifest_bytes = (out / "input_manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest["yaml_sha256"] != digest or manifest["examples_sha256"] != hashlib.sha256(example_bytes).hexdigest():
        raise RuntimeError("fixture artifact hashes do not match manifest")
    if document["name"] != NAME or "fixture" not in document["description"].lower() or "never promotable" not in document["description"].lower():
        raise RuntimeError("fixture identity missing")
    if document["direction"] != "LONG" or "parameters" in document or document["macro_entry_gate_enabled"] is not False:
        raise RuntimeError("fixture strategy shape is not portable")
    if document["required_conditions"][0]["value"] != AXIS_VALUE or document["stop_loss"]["value"] != SL_PCT or document["take_profit"]["value"] != TP_PCT:
        raise RuntimeError("exit or axis values drifted")
    if TP_PCT <= CLEARANCE_PCT or not 0.30 <= SL_PCT <= 0.50 or not 0.70 <= TP_PCT <= 1.20:
        raise RuntimeError("exit distances do not clear the verified cost band")
    if document["exit_config"]["max_hold_seconds"] != MAX_HOLD_S or document["exit_config"]["context_invalidation"] is not False:
        raise RuntimeError("fixed hold or invalidation drifted")
    modules = {row["module"] for row in document["required_conditions"]}
    modules.update(row["module"] for row in document["optional_conditions"]["conditions"])
    if not modules <= {"general", "orderflow"} or document["optional_conditions"]["min_required"] != 1:
        raise RuntimeError("condition modules are not fixture-only")
    _ensure_checkout_on_path()
    from backend.signals.semantic_validator import validate_strategy_semantics
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.analysis.sensitivity_oat import build_oat_plan
    from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs
    from backend_nautilus.campaign.optimization_policy import validate_declaration, validate_true_wfo
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy
    strategy = parse_strategy_dict(document, source=str(out / f"{NAME}.yaml"))
    validate_and_normalize_strategy(strategy, document, source=str(out / f"{NAME}.yaml"))
    semantics = validate_strategy_semantics(document)
    if not semantics.is_valid:
        raise RuntimeError(str([str(issue) for issue in semantics.errors]))
    declaration = validate_declaration(manifest["optimization"], for_approval=True)
    validate_true_wfo(manifest["true_wfo"], declaration, document)
    grid, points = build_grid_plan(raw, declaration["parameters"], declaration["max_points"], load_strategy=parse_strategy_dict)
    oat, oat_points = build_oat_plan(raw, manifest["oat"]["parameters"], manifest["oat"]["max_points"], load_strategy=parse_strategy_dict)
    def thresholds(variants):
        return sorted(yaml.safe_load(point)["required_conditions"][0]["value"] for point in variants.values())
    axis_values = thresholds(points)
    if axis_values != thresholds(oat_points):
        raise RuntimeError("OAT and grid axis values differ")
    if [point["point_id"] for point in grid["points"]] != ["p0000", "p0001", "p0002"] or len(oat["points"]) != 3 or axis_values != [-3, -2, -1]:
        raise RuntimeError("optimization grid is not the single inert axis")
    if any(not (0.0 >= value and 1.0 >= value) for value in axis_values):
        raise RuntimeError("axis is not strictly below the delta_ratio domain")
    class ISOnlyStore:
        def assert_window_is_in_sample(self, *, campaign_id, window_from, window_to):
            if not (WINDOW_START <= window_from <= window_to <= WINDOW_END):
                raise ValueError("semantic example outside inspected IS")

    semantic = load_semantic_inputs(ISOnlyStore(), campaign_id="fixture", path=str(out / "acceptance_examples.json"),
                                    expected_yaml_sha256=digest, read_bytes=lambda path: Path(path).read_bytes())
    examples = semantic.examples_file
    raw_examples = json.loads((out / "acceptance_examples.json").read_bytes())["examples"]
    if any("count_min" in item or "count_max" in item for item in raw_examples):
        raise RuntimeError("examples claim an engine count that was not executed")
    if examples.examples[0].expectation != "signal_emitted" or examples.examples[0].side != "long":
        raise RuntimeError("smoke example is not an honest long design target")
    closes = [row["value"] for row in document["optional_conditions"]["conditions"]]
    if len(closes) != len(set(closes)) or {row["close"] for row in manifest["selections"]} != set(closes):
        raise RuntimeError("equality values are not unique")
    observed = {}
    frame = _load_minutes(root)
    expected_picks = _select(_candidates(frame))
    if (raw != _yaml(expected_picks) or example_bytes != _examples(expected_picks, digest)
            or manifest_bytes != _manifest(expected_picks, digest, manifest["examples_sha256"])):
        raise RuntimeError("generated bytes differ from the deterministic IS fixture")
    last = frame[frame["open_time"] % 300_000 == 240_000]
    for open_ms, value in zip(last["open_time"], last["close"]):
        observed[_stamp(int(open_ms) + 60_000)] = float(value)
    quiet = next(window for window in semantic.day_windows if window.example_id == "smoke-no-signal-gap")
    if any(quiet.date_from <= stamp[:10] <= quiet.date_to and value in closes for stamp, value in observed.items()):
        raise RuntimeError("no-signal day contains an engineered equality")
    previous = None
    for row in manifest["selections"]:
        if row["close"] != observed[row["close_time"]] or int(row["close_time"][14:16]) % 15 == 0:
            raise RuntimeError("selection is not a non-aligned observed 5m close")
        if previous is not None and _epoch(row["close_time"]) - _epoch(previous) < 30 * 60:
            raise RuntimeError("selections overlap the proxy exit buffer")
        previous = row["proxy_exit_bar_close"]
    for window in _windows():
        chosen = [row for row in manifest["selections"] if window[0] <= row["day"] <= window[1]]
        if len(chosen) < 10 or len({row["day"] for row in chosen}) < 3 or not any(row["outcome"] == "loss" for row in chosen):
            raise RuntimeError(f"fold {window} is underfilled")
    exported = root / "backend" / "signals" / "strategies" / f"{NAME}.yaml"
    if exported.exists():
        raise RuntimeError("fixture was exported as a general strategy")
    return {
        "yaml_sha256": hashlib.sha256(raw).hexdigest(),
        "take_profit_pct": TP_PCT,
        "stop_loss_pct": SL_PCT,
        "cost": COST,
        "axis_values": axis_values,
        "examples": raw_examples,
        "selection_count": len(manifest["selections"]),
        "min_fold_count": min(sum(window[0] <= row["day"] <= window[1] for row in manifest["selections"]) for window in _windows()),
        "smoke": manifest["smoke"],
    }


def _epoch(stamp: str) -> int:
    return int(datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def main() -> None:
    parser = argparse.ArgumentParser(description="Write or check the B12 engineering fixture. Not a strategy.")
    parser.add_argument("--check", action="store_true", help="Validate existing inputs without writing.")
    args = parser.parse_args()
    root = _checkout()
    result = check_fixture(root) if args.check else generate(root)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
