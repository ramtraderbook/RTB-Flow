from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from backend_nautilus.approval.fallback_bundle import (
    CodexFallbackBundle,
    load_fallback_bundle,
)
from backend_nautilus.approval.contracts import UnsafeArtifact


def _payload() -> dict:
    return {
        "schema_version": "1.0",
        "provider": "none",
        "operation_id": "operation",
        "failed_candidate_id": "failed",
        "wfo_receipt_sha256": "a" * 64,
        "request_sha256": "b" * 64,
        "brief_sha256": "c" * 64,
        "candidates": [
            {
                "name": "candidate_one",
                "yaml": "direction: LONG\
