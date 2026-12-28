"""Refusal text of live_scope: says what is refused and what lifts it (T3)."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from backend_nautilus.live import live_scope


def _strategy(*, mode="bar_close", entry_order="market", name="probe"):
    return SimpleNamespace(
        name=name,
        evaluation=SimpleNamespace(mode=mode, interval_seconds=0.5),
        execution=SimpleNamespace(entry_order=entry_order),
    )


def test_testnet_exec_refusal_names_refused_modes_and_what_lifts_it():
    loaded = SimpleNamespace(
        strategies={
            "a": _strategy(mode="interval", name="probe_interval"),
            "b": _strategy(mode="on_change", entry_order="limit_fok", name="probe_tif"),
        }
    )
    # Present rule: supervised testnet accepts these modes with native brackets.
    assert live_scope.testnet_exec_unsupported_reason(loaded) is None
    assert live_scope.testnet_exec_unsupported_reason(loaded, native_brackets=True) is None
    # Without native brackets testnet refuses them and names modes and the lift.
    reason = live_scope.testnet_exec_unsupported_reason(
        loaded, native_brackets=False,
    )
    assert reason is not None
    assert "probe_interval" in reason
    assert "probe_tif" in reason
    assert "real order submission on TESTNET (--testnet-exec)" in reason
    assert "intrabar evaluation" in reason
    assert "taker LIMIT FOK/IOC entries" in reason
    assert "native bracket exits" in reason
    assert "--native-brackets" in reason
    assert "T8" not in reason


def test_mainnet_refusal_names_refused_modes_and_what_lifts_it():
    loaded = SimpleNamespace(
        strategies={
            "a": _strategy(mode="on_change", name="probe_on_change"),
            "b": _strategy(mode="bar_close", entry_order="limit_ioc", name="probe_ioc"),
        }
    )
    reason = live_scope.mainnet_unsupported_reason(loaded)
    assert reason is not None
    assert "probe_on_change" in reason
    assert "probe_ioc" in reason
    assert "not supported on MAINNET" in reason
    assert "intrabar evaluation" in reason
    assert "taker LIMIT FOK/IOC entries" in reason
    assert "supervised testnet session" in reason


def test_bar_close_market_is_still_accepted_by_both_scope_checks():
    loaded = SimpleNamespace(
        strategies={"a": _strategy(mode="bar_close", entry_order="market")}
    )
    assert live_scope.mainnet_unsupported_reason(loaded) is None
    assert live_scope.testnet_exec_unsupported_reason(loaded) is None


# What mainnet refuses, as one table: the same before and after the merge.
_MAINNET_REFUSALS = (
    ("interval", "interval", None, [], "intrabar evaluation"),
    ("on_change", "on_change", None, [], "intrabar evaluation"),
    ("limit_fok", "bar_close", "limit_fok", [], "limit_fok"),
    ("limit_ioc", "bar_close", "limit_ioc", [], "limit_ioc"),
    ("native_brackets", "bar_close", None, ["--native-brackets"],
     "--native-brackets is only allowed for paper or --testnet-exec"),
    ("depth", None, None, ["--allow-screening-depth-live"], "DepthSnapshotActor"),
)


@pytest.mark.parametrize("flag", ["--real", "--mainnet-exec"])
@pytest.mark.parametrize(
    "row", _MAINNET_REFUSALS, ids=[r[0] for r in _MAINNET_REFUSALS],
)
def test_mainnet_refusal_table(tmp_path, monkeypatch, capsys, flag, row):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml
    from backend_nautilus.tests.test_live_l2_paper_depth import _write_intrabar_yaml

    label, mode, entry_order, extra_args, expected = row
    name = f"mainnet_table_{label}"
    if mode is None:
        _write_intrabar_yaml(tmp_path, name, ["dom_mid_price"])
    else:
        evaluation = {"mode": mode}
        if mode == "interval":
            evaluation["interval_seconds"] = 0.5
        extra = None
        if entry_order:
            extra = {"execution": {"entry_order": entry_order, "max_slippage_bps": 10}}
        _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.delenv("MAINNET_NATIVE_PROTECTION_ENABLED", raising=False)
    for boundary in ("_check_live_feed_coverage", "_precheck_market_data_or_exit",
                     "_build_actors_and_strategy"):
        monkeypatch.setattr(
            live, boundary, lambda *a, **k: pytest.fail("crossed the refusal"),
        )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name, "--strategies-dir", str(tmp_path),
        "--session-id", "table-001", flag, *extra_args,
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    err = capsys.readouterr().err
    print(f"| {label} | {flag} | exit {exc.value.code} | refused |")
    assert exc.value.code == 2
    assert expected in err

# ── Full refusal table by lane and mode, before and after the setting ───────

_LANE_MODE_TABLE = []
for _lane in ("paper", "testnet", "testnet-exec", "mainnet-false", "mainnet-true"):
    for _mode in ("bar_close", "interval", "on_change", "limit_fok",
                  "limit_ioc", "native_brackets", "depth"):
        if _mode in ("limit_fok", "limit_ioc") and _lane == "paper":
            _refused = False
        elif _mode == "depth":
            # Only paper admits the non-Layering depth actors (with the flag).
            _refused = _lane != "paper"
        elif _lane == "mainnet-false":
            _refused = _mode in (
                "interval", "on_change", "limit_fok", "limit_ioc",
                "native_brackets",
            )
        else:
            _refused = False
        _LANE_MODE_TABLE.append((_lane, _mode, _refused))


@pytest.mark.parametrize(
    "lane,mode,refused", _LANE_MODE_TABLE,
    ids=[f"{lane}-{mode}" for lane, mode, _ in _LANE_MODE_TABLE],
)
def test_refusal_table_by_lane_and_mode_before_and_after(
    tmp_path, monkeypatch, capsys, lane, mode, refused,
):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml
    from backend_nautilus.tests.test_live_l2_paper_depth import _write_intrabar_yaml

    name = f"t4_table_{lane}_{mode}".replace("-", "_")
    flags = []
    if lane == "testnet":
        flags.append("--testnet")
    elif lane == "testnet-exec":
        flags.append("--testnet-exec")
    elif lane.startswith("mainnet"):
        flags += ["--real"]
    if mode == "native_brackets":
        flags.append("--native-brackets")
        _write_yaml(tmp_path, name, evaluation={"mode": "bar_close"})
    elif mode == "depth":
        flags.append("--allow-screening-depth-live")
        _write_intrabar_yaml(tmp_path, name, ["dom_mid_price"])
    elif mode in ("limit_fok", "limit_ioc"):
        _write_yaml(
            tmp_path, name,
            evaluation={"mode": "on_change"},
            extra={"execution": {"entry_order": mode, "max_slippage_bps": 10}},
        )
    else:
        evaluation = {"mode": mode}
        if mode == "interval":
            evaluation["interval_seconds"] = 0.5
        _write_yaml(tmp_path, name, evaluation=evaluation)

    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setenv(
        "MAINNET_NATIVE_PROTECTION_ENABLED",
        "true" if lane == "mainnet-true" else "false",
    )
    monkeypatch.setattr(
        live, "_check_live_feed_coverage",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("coverage")),
    )
    monkeypatch.setattr(
        live, "_precheck_market_data_or_exit",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("network")),
    )
    monkeypatch.setattr(
        live, "_build_actors_and_strategy",
        lambda *a, **k: (_ for _ in ()).throw(_Reached("build")),
    )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name,
        "--strategies-dir", str(tmp_path), "--session-id", "t4-table", *flags,
    ])
    if refused:
        with pytest.raises(SystemExit) as exc:
            live.main()
        assert exc.value.code == 2
    else:
        try:
            live.main()
        except _Reached:
            pass
        except SystemExit as exc:
            pytest.fail(f"{lane}/{mode} was refused with {exc.code}: {capsys.readouterr().err}")
        else:
            pytest.fail(f"{lane}/{mode} did not reach the post-check boundary")


class _Reached(RuntimeError):
    pass
