"""Reconoce ausencia explícita sin convertir fallos genéricos en estado seguro."""
from __future__ import annotations

_DETAILS = {
    "/recorder/depth-hf/status": "DepthHFRecorder no inicializado",
    "/recorder/depth-l2-raw/status": "DepthL2RawRecorder no inicializado",
}
_UNSAFE = ("running", "writer_lock", "dirty_buffer", "stop_failed",
           "pending_buffer_count", "pending_diff_count", "pending_checkpoint_count")


def uninitialized_recorder_status(path: str, code: int, body: object) -> dict | None:
    """Normaliza solo los contratos conocidos; no reemplaza el gate de identidad."""
    if path not in _DETAILS or code not in (200, 503) or not isinstance(body, dict):
        return None
    if any(body.get(key) for key in _UNSAFE):
        return None
    if "running" in body and body["running"] is not False:
        return None
    if code == 200:
        if body.get("status") != "not_initialized" or body.get("running") is not False:
            return None
    elif (body.get("detail") != _DETAILS[path]
          or body.get("status") not in (None, "not_initialized")):
        return None
    return {"status": "not_initialized", "running": False}
