from __future__ import annotations

import pytest

from backend_nautilus.approval.bridge import project_parameters, stage_validated_yaml, verify_staged_yaml
from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes


YAML = b"name: alpha\
