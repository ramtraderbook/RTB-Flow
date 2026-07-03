"""Walk-Forward Optimization spike (Familia B, Paso 6) — 3-fold, fixed params.

Capa desacoplada bajo `backend_nautilus/analysis/wfo/`, hermana de la Familia
A (`backend_nautilus/analysis/{contracts,loader,runner,stats}`). Reusa
`loader.load_run` sin modificarlo. Ver `openspec/changes/paso6-wfo-spike/
design.md` para la arquitectura completa.
"""

from __future__ import annotations

from backend_nautilus.analysis.wfo.contracts import (
    SCHEMA_VERSION,
    FoldResult,
    FoldSpec,
    SegmentMetrics,
    WfoError,
    WfoReport,
    WfoRunIdentity,
)
from backend_nautilus.analysis.wfo.fold_runner import run_fold
from backend_nautilus.analysis.wfo.purged_folds import generate_folds
from backend_nautilus.analysis.wfo.report import build_report

__all__ = [
    "SCHEMA_VERSION",
    "FoldResult",
    "FoldSpec",
    "SegmentMetrics",
    "WfoError",
    "WfoReport",
    "WfoRunIdentity",
    "generate_folds",
    "run_fold",
    "build_report",
]
