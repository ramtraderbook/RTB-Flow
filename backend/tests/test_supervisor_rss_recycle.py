"""Fix A: proactive RSS-based graceful recycle of a bloated backend.

_maybe_rss_recycle recycles a healthy-but-leaking backend once its RSS crosses
BACKEND_RSS_RECYCLE_MB, but only while it is still responsive (graceful restart),
after an uptime grace, and never when the feature is disabled or RSS is unreadable.
"""
from datetime import datetime, timezone


OLD_TS = "2020-01-01T00:00:00+00:00"  # long past → uptime grace satisfied


def _base_mocks(monkeypatch, rss_mb, restart_ok=True):
    import scripts.supervisor as sup

    calls = {"restart": 0, "ensure_hf": 0, "ensure_l2": 0}
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: True)
    monkeypatch.setattr(sup, "_get_process_rss_mb", lambda pid: rss_mb)
    monkeypatch.setattr(sup, "_save_state", lambda state: None)

    def fake_restart(state, reason=None):
        calls["restart"] += 1
        state["restart_count"] = state.get("restart_count", 0) + 1
        return restart_ok

    monkeypatch.setattr(sup, "_restart_backend", fake_restart)
    monkeypatch.setattr(sup, "_ensure_recorder", lambda state: calls.__setitem__("ensure_hf", calls["ensure_hf"] + 1))
    monkeypatch.setattr(sup, "_ensure_l2_raw_recorder", lambda state: calls.__setitem__("ensure_l2", calls["ensure_l2"] + 1))
    return calls


def test_recycle_fires_when_rss_over_threshold(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=2600.0)

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is True
    assert calls["restart"] == 1
    assert calls["ensure_hf"] == 1 and calls["ensure_l2"] == 1
    assert state["last_rss_recycle_at"] is not None
    assert state["rss_recycle_count"] == 1
    assert state["last_restart_reason"] == "rss_recycle"


def test_no_recycle_when_started_at_missing(monkeypatch):
    """Fail-safe: unknown uptime → never recycle blindly."""
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=9999.0)  # way over, but no start time

    state = {"backend_pid": 123}  # no backend_started_at
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_no_recycle_when_pid_untrusted(monkeypatch):
    """Never recycle based on a PID that isn't our project-owned backend."""
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=9999.0)
    monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: False)  # not ours

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_rss_recycle_reports_true_but_records_nothing_when_restart_fails(monkeypatch):
    """Failed restart: returns True (a recycle was attempted → caller continues),
    logs an error, but does NOT record it as a successful recycle."""
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=2600.0, restart_ok=False)

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is True
    assert calls["restart"] == 1
    assert calls["ensure_hf"] == 0 and calls["ensure_l2"] == 0  # no re-ensure on failure
    assert state.get("last_rss_recycle_at") is None              # not recorded as success
    assert state.get("rss_recycle_count", 0) == 0


def test_no_recycle_below_threshold(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=2400.0)

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_no_recycle_within_uptime_grace(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=9999.0)  # way over, but too young

    just_started = datetime.now(timezone.utc).isoformat()
    state = {"backend_pid": 123, "backend_started_at": just_started}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_disabled_when_threshold_zero(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 0)  # disabled
    calls = _base_mocks(monkeypatch, rss_mb=9999.0)

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_no_recycle_when_rss_unreadable(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MIN_UPTIME_S", 1800)
    calls = _base_mocks(monkeypatch, rss_mb=None)  # metrics read failed

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_no_recycle_when_backend_not_alive(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.setattr(sup, "BACKEND_RSS_RECYCLE_MB", 2500)
    calls = _base_mocks(monkeypatch, rss_mb=9999.0)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)  # dead

    state = {"backend_pid": 123, "backend_started_at": OLD_TS}
    assert sup._maybe_rss_recycle(state) is False
    assert calls["restart"] == 0


def test_env_nonneg_int_parsing(monkeypatch):
    import scripts.supervisor as sup

    monkeypatch.delenv("RTB_TEST_VAR", raising=False)
    assert sup._env_nonneg_int("RTB_TEST_VAR", 2500) == 2500  # missing → default
    monkeypatch.setenv("RTB_TEST_VAR", "0")
    assert sup._env_nonneg_int("RTB_TEST_VAR", 2500) == 0     # explicit disable
    monkeypatch.setenv("RTB_TEST_VAR", "3200")
    assert sup._env_nonneg_int("RTB_TEST_VAR", 2500) == 3200
    monkeypatch.setenv("RTB_TEST_VAR", "-5")
    assert sup._env_nonneg_int("RTB_TEST_VAR", 2500) == 2500  # negative → default
    monkeypatch.setenv("RTB_TEST_VAR", "abc")
    assert sup._env_nonneg_int("RTB_TEST_VAR", 2500) == 2500  # garbage → default


def test_get_process_rss_mb_parses_raw_int_bytes(monkeypatch):
    """Regression for the locale bug: RSS is read as raw int64 bytes (no decimal
    separator), so a comma-decimal Windows culture (es-*) can't break float().
    Empty output → None; subprocess failure → None (never raises)."""
    import types

    import scripts.supervisor as sup

    # 2500 MB expressed as bytes = 2500 * 1024 * 1024 = 2621440000
    monkeypatch.setattr(
        sup.subprocess, "run",
        lambda *a, **k: types.SimpleNamespace(stdout="2621440000\n", returncode=0),
    )
    assert sup._get_process_rss_mb(123) == 2500.0

    monkeypatch.setattr(
        sup.subprocess, "run",
        lambda *a, **k: types.SimpleNamespace(stdout="", returncode=0),
    )
    assert sup._get_process_rss_mb(123) is None

    def _raise(*a, **k):
        raise OSError("powershell missing")

    monkeypatch.setattr(sup.subprocess, "run", _raise)
    assert sup._get_process_rss_mb(123) is None
