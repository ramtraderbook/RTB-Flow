"""Tests H4 — aislamiento de logs/estado del supervisor bajo pytest.

Prueban que ningún test puede escribir en ``logs/supervisor.log`` ni
``logs/supervisor_state.json`` de producción: los paths del supervisor se
redirigen vía ``RTB_SUPERVISOR_LOGS_DIR`` (seteada por el conftest a un
tmpdir) y la redirección sobrevive a ``importlib.reload``.
"""

import importlib
import json
import os
from pathlib import Path

import scripts.supervisor as sup

# Producción se computa desde la ubicación de este archivo, NUNCA desde
# sup.LOGS_DIR (que es justamente lo redirigido).
REPO_LOGS = Path(__file__).resolve().parent.parent.parent / "logs"


def _snap(path: Path) -> tuple[int, int] | None:
    """(size, mtime_ns) del archivo, o None si no existe."""
    try:
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


class TestLogsDirRedirection:
    def test_logs_dir_is_not_production_under_pytest(self):
        # (a) bajo pytest, el conftest exporta RTB_SUPERVISOR_LOGS_DIR y el
        # supervisor la respeta al computar sus constantes de path.
        assert os.environ.get("RTB_SUPERVISOR_LOGS_DIR"), (
            "el conftest debe exportar RTB_SUPERVISOR_LOGS_DIR a import-time"
        )
        assert sup.LOGS_DIR == Path(os.environ["RTB_SUPERVISOR_LOGS_DIR"])
        assert sup.LOGS_DIR.resolve() != REPO_LOGS.resolve()
        # Todos los paths derivados tienen que colgar del LOGS_DIR overrideado.
        for derived in (sup.LOG_PATH, sup.BACKEND_LOG_PATH,
                        sup.FRONTEND_LOG_PATH, sup.STATE_PATH):
            assert derived.parent == sup.LOGS_DIR


class TestSingletonHandlerLeak:
    def test_setup_logging_canary_lands_in_tmp_not_production(self):
        # (b) reproduce el leak de la auditoría: _setup_logging() + una línea
        # sintética de emergencia. Con el fix, aterriza bajo el tmpdir y
        # producción no cambia ni de tamaño ni de mtime.
        prod_before = _snap(REPO_LOGS / "supervisor.log")

        sup._setup_logging()
        sup.logger.error("canary-H4-%d", 321)
        for handler in sup.logger.handlers:
            handler.flush()

        assert sup.LOG_PATH.exists()
        assert "canary-H4-321" in sup.LOG_PATH.read_text(encoding="utf-8")
        assert _snap(REPO_LOGS / "supervisor.log") == prod_before

    def test_reload_resilience_canary_still_lands_in_tmp(self):
        # (c) importlib.reload(sup) recomputa las constantes de módulo — un
        # monkeypatch de atributo revertiría a producción acá; la env var no.
        importlib.reload(sup)
        prod_before = _snap(REPO_LOGS / "supervisor.log")

        assert sup.LOGS_DIR.resolve() != REPO_LOGS.resolve()
        sup._setup_logging()
        sup.logger.error("canary-H4-reload")
        for handler in sup.logger.handlers:
            handler.flush()

        assert "canary-H4-reload" in sup.LOG_PATH.read_text(encoding="utf-8")
        assert _snap(REPO_LOGS / "supervisor.log") == prod_before


class TestStateIsolation:
    def test_save_state_lands_in_tmp_not_production(self):
        # (d) _save_state escribe bajo el tmpdir; el estado real (que gobierna
        # los guards fail-closed de start/stop) queda intacto.
        prod_before = _snap(REPO_LOGS / "supervisor_state.json")

        sup._save_state({"probe": "canary-H4-state"})

        assert sup.STATE_PATH.exists()
        loaded = json.loads(sup.STATE_PATH.read_text(encoding="utf-8"))
        assert loaded == {"probe": "canary-H4-state"}
        assert _snap(REPO_LOGS / "supervisor_state.json") == prod_before
