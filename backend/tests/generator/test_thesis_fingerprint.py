"""JD-B-001: cross-run 'same thesis' must reflect the YAML v2.0 entry hypothesis."""
from pathlib import Path

import yaml

from backend.generator.screening_priority import thesis_fingerprint

STRATEGIES = Path(__file__).resolve().parents[2] / "signals" / "strategies"


def _text(name):
    return (STRATEGIES / name).read_text(encoding="utf-8")


def test_unrelated_same_direction_strategies_are_different_theses():
    assert thesis_fingerprint(_text("momentum_long.yaml")) != thesis_fingerprint(_text("absorption_fade_long.yaml"))


def test_name_thresholds_exits_and_order_do_not_change_the_thesis():
    base = yaml.safe_load(_text("momentum_long.yaml"))
    variant = yaml.safe_load(_text("momentum_long.yaml"))
    variant["name"] = "renamed"
    variant["required_conditions"] = list(reversed(variant["required_conditions"]))
    for cond in variant["required_conditions"]:
        if isinstance(cond.get("value"), (int, float)) and not isinstance(cond.get("value"), bool):
            cond["value"] = cond["value"] * 2
    variant["exit_config"] = {"stop_loss_pct": 9.9}
    assert thesis_fingerprint(yaml.safe_dump(base)) == thesis_fingerprint(yaml.safe_dump(variant))


def test_changing_an_indicator_or_timeframe_changes_the_thesis():
    base = yaml.safe_load(_text("momentum_long.yaml"))
    other = yaml.safe_load(_text("momentum_long.yaml"))
    other["required_conditions"][0]["indicator"] = "rsi_14"
    tf = yaml.safe_load(_text("momentum_long.yaml"))
    tf["primary_timeframe"] = "1h"
    fp = thesis_fingerprint(yaml.safe_dump(base))
    assert fp != thesis_fingerprint(yaml.safe_dump(other))
    assert fp != thesis_fingerprint(yaml.safe_dump(tf))
