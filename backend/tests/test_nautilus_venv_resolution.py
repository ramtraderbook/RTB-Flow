"""Tests for backend.config._resolve_nautilus_venv_path.

Covers the resolution contract:
  1. explicit configured path that EXISTS  -> returned as-is
  2. configured path MISSING but repo venv present -> auto-detected candidate
  3. configured path MISSING and no repo venv -> configured returned AS-IS
     (possibly stale/non-empty); the caller must validate with os.path.isfile.
"""
from __future__ import annotations

import os

import backend.config as cfg


def test_explicit_existing_path_is_used(monkeypatch):
    monkeypatch.setattr(cfg.settings, "nautilus_venv_path", "/some/explicit/python.exe")
    monkeypatch.setattr(cfg.os.path, "isfile", lambda p: p == "/some/explicit/python.exe")
    assert cfg._resolve_nautilus_venv_path() == "/some/explicit/python.exe"


def test_stale_explicit_path_falls_back_to_repo_venv(monkeypatch):
    """Configured path missing, repo-local venv present -> the auto-detected wins."""
    monkeypatch.setattr(cfg.settings, "nautilus_venv_path", "/stale/missing/python.exe")
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(cfg.__file__)))
    win = os.path.join(repo_root, ".venv-nautilus", "Scripts", "python.exe")
    posix = os.path.join(repo_root, ".venv-nautilus", "bin", "python")
    monkeypatch.setattr(cfg.os.path, "isfile", lambda p: p in (win, posix))
    resolved = cfg._resolve_nautilus_venv_path()
    assert resolved in (win, posix)
    assert resolved != "/stale/missing/python.exe"


def test_stale_path_with_no_repo_venv_returns_configured_for_caller_validation(monkeypatch):
    """Neither configured nor repo venv exist -> configured returned AS-IS (truthy,
    stale). Contract: callers MUST validate with os.path.isfile, never treat
    truthiness as 'valid'."""
    monkeypatch.setattr(cfg.settings, "nautilus_venv_path", "/stale/missing/python.exe")
    monkeypatch.setattr(cfg.os.path, "isfile", lambda p: False)
    assert cfg._resolve_nautilus_venv_path() == "/stale/missing/python.exe"


def test_no_config_and_no_repo_venv_returns_empty(monkeypatch):
    monkeypatch.setattr(cfg.settings, "nautilus_venv_path", "")
    monkeypatch.delenv("NAUTILUS_VENV_PATH", raising=False)
    monkeypatch.setattr(cfg.os.path, "isfile", lambda p: False)
    assert cfg._resolve_nautilus_venv_path() == ""
