"""Paper-vs-Replay session comparison package (S9 / T7a).

Pure data model + deterministic comparison; replay tracing lives in
`replay_trace.py`, paper-log parsing in `paper.py`, data assembly in `data.py`.
"""
from __future__ import annotations

from .compare import compare_sessions, render_markdown
from .models import (
    ConditionSample,
    Decision,
    EvalPoint,
    ReplaySession,
    SessionData,
    PaperSession,
    TradeLeg,
)

__all__ = [
    "ConditionSample",
    "Decision",
    "EvalPoint",
    "PaperSession",
    "ReplaySession",
    "SessionData",
    "TradeLeg",
    "compare_sessions",
    "render_markdown",
]
