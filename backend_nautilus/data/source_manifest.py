"""Compatibility exports for observational source manifests."""
from backend_nautilus.audit.source_manifest import (
    CACHE_BUILD_REQUIRED_FEEDS,
    REQUIRED_COLUMNS,
    build_dataset_manifest,
    build_source_manifest,
    classify_legacy_cache_artifact,
    verify_manifest,
    write_sidecar,
)

__all__ = [
    'CACHE_BUILD_REQUIRED_FEEDS',
    'REQUIRED_COLUMNS',
    'build_dataset_manifest',
    'build_source_manifest',
    'classify_legacy_cache_artifact',
    'verify_manifest',
    'write_sidecar',
]
