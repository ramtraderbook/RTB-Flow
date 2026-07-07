"""Deriva `logs/mainnet_evidence.json` a partir de sesiones testnet REALES
grabadas por `run_live_nautilus.py` en `logs/sessions/<session-id>/snapshot.json`
(paso8-mainnet-hardening, item 4b).

Cierra la brecha "operator-curated / spoofable" del gate 3 de
`assert_mainnet_safe` (`validate_mainnet_evidence`): en vez de que un
operador edite `mainnet_evidence.json` a mano, este script LEE los
snapshots reales que `_PublisherThread` ya persiste cada 500ms (y su
escritura final `status="offline"` en el shutdown) y construye el
artefacto de evidencia SOLO con datos que realmente ocurrieron.

Nunca inventa datos: una sesion que no tenga TODOS los campos requeridos
(mode=="testnet", status=="offline", pnl_total numerico, heartbeat_ts
valido) se saltea con un motivo logueado.

Uso:
    python scripts/derive_mainnet_evidence.py \
        --sessions-dir logs/sessions --out logs/mainnet_evidence.json \
        [--min-net-pnl 0]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_log = logging.getLogger("derive_mainnet_evidence")


def _read_snapshot(session_dir: Path) -> Optional[dict]:
    """Lee y parsea `snapshot.json` para un directorio de sesion.

    Fail-closed: cualquier error de lectura/parseo retorna None (se
    saltea la sesion, nunca se propaga la excepcion).
    """
    snapshot_file = session_dir / "snapshot.json"
    try:
        with open(snapshot_file, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        _log.info("skip %s: could not read/parse snapshot.json (%s)", session_dir.name, exc)
        return None
    except Exception as exc:  # defense-in-depth: never raise from a derivation script
        _log.info("skip %s: unexpected error reading snapshot.json (%s)", session_dir.name, exc)
        return None
    if not isinstance(data, dict):
        _log.info("skip %s: snapshot.json is not a JSON object", session_dir.name)
        return None
    return data


def _derive_entry(session_dir: Path, snapshot: dict) -> Optional[dict]:
    """Extrae una entrada de evidencia desde un snapshot crudo, o None si la
    sesion no califica (con el motivo logueado).

    Criterios (TODOS obligatorios — nunca se inventa un dato faltante):
      - mode == "testnet" (paper/mainnet nunca son evidencia para el
        gate de mainnet).
      - status == "offline" (la sesion realmente termino — una sesion
        todavia corriendo no tiene PnL final).
      - pnl_total presente y numerico (se mapea a net_pnl_usdt).
      - heartbeat_ts presente y valido (epoch ms) — se usa como ended_at
        porque la escritura final ('status'='offline') se hace luego de
        node.stop(), y heartbeat_ts en ese momento es el timestamp de esa
        escritura final (proxy honesto de "cuando termino la sesion").
      - session_id: se usa el del snapshot si esta presente; si no, el
        nombre del directorio (que ES el session_id por construccion,
        ver `_validate_session_id` en scripts/run_live_nautilus.py).
    """
    mode = snapshot.get("mode")
    if mode != "testnet":
        _log.info(
            "skip %s: mode=%r (only 'testnet' sessions are mainnet evidence)",
            session_dir.name, mode,
        )
        return None

    status = snapshot.get("status")
    if status != "offline":
        _log.info(
            "skip %s: status=%r (session has not ended yet — no final PnL)",
            session_dir.name, status,
        )
        return None

    pnl_raw = snapshot.get("pnl_total")
    try:
        net_pnl_usdt = float(pnl_raw)
    except (TypeError, ValueError):
        _log.info("skip %s: pnl_total=%r is missing/non-numeric", session_dir.name, pnl_raw)
        return None

    heartbeat_ts = snapshot.get("heartbeat_ts")
    try:
        ended_at_dt = datetime.fromtimestamp(int(heartbeat_ts) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        _log.info("skip %s: heartbeat_ts=%r is missing/invalid", session_dir.name, heartbeat_ts)
        return None

    session_id = snapshot.get("session_id") or session_dir.name

    return {
        "session_id": str(session_id),
        "net_pnl_usdt": net_pnl_usdt,
        "ended_at": ended_at_dt.isoformat(),
        "mode": "testnet",
    }


def derive_sessions(sessions_dir: Path) -> tuple[list, int, int]:
    """Escanea `sessions_dir/*/snapshot.json` y deriva entradas de evidencia.

    Retorna `(entries, n_found, n_testnet_offline)`:
      - entries: lista de dicts con schema completo (mode/status validos +
        pnl/ended_at parseables), independientemente del signo del PnL.
      - n_found: cantidad total de subdirectorios escaneados.
      - n_testnet_offline: cuantos de esos tenian mode=='testnet' y
        status=='offline' (informativo, aunque les falte algun otro campo).
    """
    entries: list = []
    n_found = 0
    n_testnet_offline = 0

    if not sessions_dir.exists():
        _log.warning("sessions dir %s does not exist — nothing to derive", sessions_dir)
        return entries, n_found, n_testnet_offline

    for child in sorted(sessions_dir.iterdir()):
        if not child.is_dir():
            continue
        n_found += 1
        snapshot = _read_snapshot(child)
        if snapshot is None:
            continue
        if snapshot.get("mode") == "testnet" and snapshot.get("status") == "offline":
            n_testnet_offline += 1
        entry = _derive_entry(child, snapshot)
        if entry is not None:
            entries.append(entry)

    return entries, n_found, n_testnet_offline


def build_evidence(
    sessions_dir: Path, min_net_pnl: float = 0.0
) -> tuple[dict, int, int, int]:
    """Construye el dict de evidencia final (`{"sessions": [...]}`).

    Retorna `(evidence, n_found, n_testnet_offline, n_written)`.
    Solo las sesiones con `net_pnl_usdt > min_net_pnl` se incluyen en el
    artefacto final — el resto (negativas o exactamente en el umbral) se
    descarta sin fabricar datos: `validate_mainnet_evidence` ya exige
    `net_pnl_usdt > 0` para contar, asi que el default `min_net_pnl=0.0`
    mantiene el artefacto alineado 1:1 con lo que el gate realmente cuenta.
    """
    entries, n_found, n_testnet_offline = derive_sessions(sessions_dir)
    qualifying = [e for e in entries if e["net_pnl_usdt"] > min_net_pnl]
    return {"sessions": qualifying}, n_found, n_testnet_offline, len(qualifying)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sessions-dir", default="logs/sessions",
        help="Directorio raiz con logs/sessions/<session-id>/snapshot.json "
             "(default: logs/sessions).",
    )
    parser.add_argument(
        "--out", default="logs/mainnet_evidence.json",
        help="Ruta de salida del artefacto de evidencia "
             "(default: logs/mainnet_evidence.json).",
    )
    parser.add_argument(
        "--min-net-pnl", type=float, default=0.0,
        help="Umbral minimo EXCLUSIVO de net_pnl_usdt para incluir la sesion "
             "en el artefacto (default: 0.0 — solo sesiones net-positivas, "
             "igual que exige validate_mainnet_evidence).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    sessions_dir = Path(args.sessions_dir)
    out_path = Path(args.out)

    evidence, n_found, n_testnet_offline, n_written = build_evidence(
        sessions_dir, min_net_pnl=args.min_net_pnl,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(evidence, f, indent=2)

    print(f"Session dirs scanned:               {n_found}")
    print(f"Testnet + status=offline:           {n_testnet_offline}")
    print(f"Written to {out_path} (net_pnl > {args.min_net_pnl}): {n_written} session(s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
