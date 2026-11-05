"""Regresión A002: una parada rechazada alcanza monitoreo sano, no solo cooldown."""
from types import SimpleNamespace

from scripts import supervisor as sup


def test_refused_shutdown_reaches_healthy_monitoring(monkeypatch):
    state = {"supervisor_pid": 202, "backend_pid": 101}
    events = []
    monkeypatch.setattr(sup, "_stop_flag", True)
    monkeypatch.setattr(sup.signal, "signal", lambda *a: None)
    for name in ["_save_state", "_boot_detect_and_stamp", "_ensure_frontend",
                 "_log_periodic_status"]:
        monkeypatch.setattr(sup, name, lambda *a, **k: None)
    monkeypatch.setattr(sup, "_load_state", lambda: state)
    monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda s: 0)
    monkeypatch.setattr(sup, "_probe_port",
                        lambda p: SimpleNamespace(state="free", pid=None))
    monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda **k: [])
    monkeypatch.setattr(sup, "_get_hot_path_if_trusted", lambda: (
        SimpleNamespace(status="trusted" if events else "untrusted", pid=101),
        {"healthy": True} if events else None))
    monkeypatch.setattr(sup, "_ensure_recorder", lambda s: events.append("hf"))
    monkeypatch.setattr(sup, "_ensure_l2_raw_recorder", lambda s: events.append("l2"))
    monkeypatch.setattr(sup, "_maybe_rss_recycle", lambda s: False)
    monkeypatch.setattr(sup, "_check_and_update_cooldown", lambda s: (False, 0))
    monkeypatch.setattr(sup, "HEALTH_INTERVAL_S", 0)

    def stop(s):
        events.append("stop")
        assert events.count("stop") <= 2
        return events.count("stop") == 2

    def beat(s, now):
        events.append("beat")
        assert events.count("beat") == 1

    def monitor(s):
        events.append("monitor")
        sup._stop_flag = True

    monkeypatch.setattr(sup, "_graceful_shutdown", stop)
    monkeypatch.setattr(sup, "_beat_and_detect_loop_gap", beat)
    monkeypatch.setattr(sup, "_monitor_recorders", monitor)
    sup._run_supervisor_loop()
    assert events == ["stop", "hf", "l2", "beat", "monitor", "stop"]
    assert state["backend_pid"] == 101
