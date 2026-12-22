"""Standalone research-only BTC swing-horizon study."""
from .engine import Config, StudyResult, Window, run_study, validate_windows

__all__ = ['Config', 'StudyResult', 'Window', 'run_study', 'validate_windows']
