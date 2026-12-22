"""Standalone research-only BTC trend-pullback study."""
from .engine import Config, StudyResult, Window, run_study, validate_windows

__all__ = ['Config', 'StudyResult', 'Window', 'run_study', 'validate_windows']
