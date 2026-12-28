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
(mode=="testnet", status=="offline", gate_status probando un ExecutionGate
REAL armado -- enabled=True y dry_run=False --, pnl_total numerico,
heartbeat_ts valido) se saltea con un motivo logueado.

IMPORTANTE (judgment-day finding C2): mode=="testnet" por si solo NO prueba
que la sesion sometio ordenes reales al testnet -- se setea igual para runs
`--testnet` PLAIN (market data testnet, fills paper/Sandbox, sin ordenes
reales) y para dry-runs testnet-exec. El campo gate_status (publicado por
`_PublisherThread._build_snapshot` SOLO cuando la strategy tiene un
`execution_gate` inyectado) es la unica prueba de que hubo un intento real
de envio de ordenes al testnet.

Uso:
    python scripts/derive_mainnet_evidence.py \
        --sessions-dir logs/sessions --out logs/mainnet_evidence.json \
        [--min-net-pnl 0]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_log = logging.getLogger("derive_mainnet_evidence")


def _atomic_write_json(path: Path, payload: dict, *, indent: Optional[int] = 2) -> None:
    """Write JSON via a unique same-directory temp file + `os.replace`.

    Mirrors `_atomic_write_json` in `scripts/run_live_nautilus.py`: a crash
    or kill mid-write must never corrupt a previously-valid evidence file
    that a real-capital arming decision may depend on. The temp file lives
    in the SAME directory as the target so `os.replace` is an atomic rename
    on the same filesystem (never a cross-device copy).
    """
    target = os.path.realpath(str(path))
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            delete=False,
            dir=directory,
            prefix=f".{os.path.basename(target)}.",
            suffix=".tmp",
        ) as f:
            tmp_path = f.name
            json.dump(payload, f, indent=indent, default=str, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


def _validate_sessions_dir(raw: str) -> Path:
    """Resolve and validate the `--sessions-dir` argument.

    Fail-closed: raises `ValueError` (never proceeds silently) when the
    resolved path does not exist or is not a directory — an operator typo
    must produce a clear error, not a silent "0 sessions found".
    """
    resolved = Path(raw).resolve()
    if not resolved.exists():
        raise ValueError(f"--sessions-dir does not exist: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"--sessions-dir is not a directory: {resolved}")
    return resolved


def _validate_out_path(raw: str) -> Path:
    """Resolve and validate the `--out` argument.

    Ensures the parent directory exists (creating it if needed) and that
    the target itself is not an existing directory (which would make the
    atomic `os.replace` fail with a confusing OSError).
    """
    resolved = Path(raw).resolve()
    if resolved.is_dir():
        raise ValueError(f"--out points to an existing directory, not a file: {resolved}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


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


def _closed_trade_venue_order_ids(snapshot: dict) -> list[str]:
    """Venue order ids from CLOSED trades in the snapshot (S2 proof).

    A trade row must carry BOTH its venue entry order id and venue exit order
    id; a closed trade without venue ids cannot prove real venue fills.
    """
    ids: set[str] = set()
    trades = snapshot.get("trade_history")
    if not isinstance(trades, list):
        return []
    for trade in trades:
        if not isinstance(trade, dict) or trade.get("status") != "CLOSED":
            continue
        entry_id = trade.get("entry_order_id")
        exit_id = trade.get("exit_order_id")
        if isinstance(entry_id, bool) or isinstance(exit_id, bool):
            continue
        entry_text = str(entry_id).strip() if entry_id is not None else ""
        exit_text = str(exit_id).strip() if exit_id is not None else ""
        if entry_text and exit_text:
            ids.add(entry_text)
            ids.add(exit_text)
    return sorted(ids)


def _derive_entry(session_dir: Path, snapshot: dict) -> Optional[dict]:
    """Extrae una entrada de evidencia desde un snapshot crudo, o None si la
    sesion no califica (con el motivo logueado).

    Criterios (TODOS obligatorios — nunca se inventa un dato faltante):
      - mode == "testnet" (paper/mainnet nunca son evidencia para el
        gate de mainnet).
      - status == "offline" (la sesion realmente termino — una sesion
        todavia corriendo no tiene PnL final).
      - gate_status presente Y gate_status["enabled"] is True Y
        gate_status["dry_run"] is False (C2, judgment-day finding): prueba
        que la sesion tuvo un `ExecutionGate` real armado para SUBMITEAR
        ordenes al testnet (no solo `mode=="testnet"`, que tambien se
        setea para runs `--testnet` PLAIN de solo market-data/paper-fill
        con `testnet_exec=False`, o para dry-runs testnet-exec que jamas
        llegan a enviar una orden real). `gate_status` lo publica
        `_PublisherThread._build_snapshot` en run_live_nautilus.py SOLO
        cuando la strategy tiene un `execution_gate` inyectado — None en
        el path paper default. Sin este chequeo, N sesiones de puro
        paper-fill podrian satisfacer el gate de capital real.
      - execution_venue == "binance_testnet" (S2): el snapshot declara
        donde se construyo el execution client; solo el testnet real cuenta.
        Un snapshot viejo sin el campo no cuenta (y se loguea el motivo).
      - al menos un trade CLOSED con venue order ids (entry_order_id y
        exit_order_id no vacios): prueba que hubo fills reales en el venue.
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

    gate_status = snapshot.get("gate_status")
    if not isinstance(gate_status, dict):
        _log.info(
            "skip %s: gate_status=%r (no ExecutionGate was injected — this "
            "is a paper-fill session, not a real testnet-exec session)",
            session_dir.name, gate_status,
        )
        return None
    if gate_status.get("enabled") is not True:
        _log.info(
            "skip %s: gate_status.enabled=%r (gate was not armed — not a "
            "real testnet-exec session)",
            session_dir.name, gate_status.get("enabled"),
        )
        return None
    if gate_status.get("dry_run") is not False:
        _log.info(
            "skip %s: gate_status.dry_run=%r (dry-run session never "
            "submitted real testnet orders)",
            session_dir.name, gate_status.get("dry_run"),
        )
        return None

    execution_venue = snapshot.get("execution_venue")
    if execution_venue != "binance_testnet":
        _log.info(
            "skip %s: execution_venue=%r (a session only counts when its orders "
            "executed at the testnet venue, 'binance_testnet'; missing/old "
            "snapshots and simulated fills do not count)",
            session_dir.name, execution_venue,
        )
        return None

    venue_order_ids = _closed_trade_venue_order_ids(snapshot)
    if not venue_order_ids:
        _log.info(
            "skip %s: no CLOSED trade with venue order ids (entry_order_id/exit_order_id) "
            "— cannot prove orders really filled at the testnet venue",
            session_dir.name,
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
    strategy = snapshot.get("strategy")
    strategy_yaml_sha256 = snapshot.get("strategy_yaml_sha256")
    if (
        not isinstance(strategy, str) or not strategy.strip()
        or not isinstance(strategy_yaml_sha256, str)
        or not strategy_yaml_sha256.strip()
    ):
        _log.info(
            "skip %s for mainnet evidence: strategy=%r strategy_yaml_sha256=%r "
            "(evidence must carry the strategy identity that traded)",
            session_dir.name, strategy, strategy_yaml_sha256,
        )
        strategy = None
        strategy_yaml_sha256 = None

    return {
        "session_id": str(session_id),
        "net_pnl_usdt": net_pnl_usdt,
        "ended_at": ended_at_dt.isoformat(),
        "mode": "testnet",
        "execution_venue": "binance_testnet",
        "venue_order_ids": venue_order_ids,
        "strategy": strategy,
        "strategy_yaml_sha256": strategy_yaml_sha256,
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
    qualifying = [
        e for e in entries
        if e["net_pnl_usdt"] > min_net_pnl
        and isinstance(e.get("strategy"), str) and e["strategy"].strip()
        and isinstance(e.get("strategy_yaml_sha256"), str)
        and e["strategy_yaml_sha256"].strip()
    ]
    return {"sessions": qualifying}, n_found, n_testnet_offline, len(qualifying)


def build_candidate_evidence(sessions_dir: Path) -> dict:
    """Emit candidate references separately; legacy mainnet evidence is unchanged."""
    references: list[dict] = []
    for session_dir in sorted(sessions_dir.iterdir()) if sessions_dir.is_dir() else []:
        snapshot = _read_snapshot(session_dir) if session_dir.is_dir() else None
        if snapshot is None:
            continue
        gate = snapshot.get("gate_status")
        fields = ("campaign_id", "candidate_id", "strategy", "strategy_yaml_sha256")
        if not (snapshot.get("status") == "offline" and snapshot.get("mode") == "testnet"
                and snapshot.get("execution_venue") == "binance_testnet"
                and isinstance(gate, dict) and gate.get("enabled") is True
                and gate.get("dry_run") is False and all(isinstance(snapshot.get(k), str) and snapshot[k] for k in fields)
                and _closed_trade_venue_order_ids(snapshot)):
            continue
        path = session_dir / "snapshot.json"
        references.append({"session_id": str(snapshot.get("session_id") or session_dir.name),
                           "snapshot_path": f"{session_dir.name}/snapshot.json",
                           "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                           **{key: snapshot[key] for key in fields}})
    return {"schema": "candidate-testnet-evidence/v1", "sessions": references}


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

    try:
        sessions_dir = _validate_sessions_dir(args.sessions_dir)
        out_path = _validate_out_path(args.out)
    except ValueError as exc:
        _log.error("[derive_mainnet_evidence] invalid CLI argument: %s", exc)
        print(f"error: {exc}", file=sys.stderr)
        return 1

    evidence, n_found, n_testnet_offline, n_written = build_evidence(
        sessions_dir, min_net_pnl=args.min_net_pnl,
    )

    _atomic_write_json(out_path, evidence, indent=2)

    print(f"Session dirs scanned:               {n_found}")
    print(f"Testnet + status=offline:           {n_testnet_offline}")
    print(f"Written to {out_path} (net_pnl > {args.min_net_pnl}): {n_written} session(s)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
