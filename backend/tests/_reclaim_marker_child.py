"""Proceso hijo de los tests cross-process del reclaim del writer marker (C1/C2).

Ejecuta el reclaim REAL (`_replace_stale_writer_marker`) de un recorder en un
proceso SEPARADO, para demostrar (o refutar) la exclusión mutua inter-proceso
de la sección crítica del reclaim. No mockea nada: corre el mismo code path
que un backend real que intenta re-adquirir un marker stale.

Uso:
    python backend/tests/_reclaim_marker_child.py <kind> <marker_path> <raw_file> <tmpdir>

    kind        — "hf" | "l2" (qué recorder instanciar)
    marker_path — path absoluto del .writer_lock a reclamar
    raw_file    — archivo con el contenido EXACTO del marker que se sondeó
    tmpdir      — data_dir del recorder (irrelevante para el reclaim en sí)

Imprime "RESULT:True" o "RESULT:False" en stdout y "PID:<pid>" del hijo.
"""
from __future__ import annotations

import json
import os
import sys


def main() -> None:
    kind, marker_path, raw_file, tmpdir = sys.argv[1:5]
    with open(raw_file, encoding="utf-8") as f:
        expected_raw = f.read()
    if kind == "l2":
        from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
    else:
        from backend.recorder.depth_hf_recorder import DepthHFRecorder
        rec = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")
    ok = rec._replace_stale_writer_marker(marker_path, json, expected_raw=expected_raw)
    print(f"PID:{os.getpid()}")
    print(f"RESULT:{ok}")


if __name__ == "__main__":
    main()
