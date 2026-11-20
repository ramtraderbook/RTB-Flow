"""Deterministic provenance for audited inputs."""
import hashlib
import json


def source_entry(root, path, kind, frame):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    timestamps = frame['timestamp'] if 'timestamp' in frame else []
    return {'path': path.relative_to(root).as_posix(), 'kind': kind,
            'size': path.stat().st_size, 'sha256': digest.hexdigest(),
            'rows': len(frame), 'first_ts': int(timestamps.iloc[0]) if len(timestamps) and timestamps.notna().iloc[0] else None,
            'last_ts': int(timestamps.iloc[-1]) if len(timestamps) and timestamps.notna().iloc[-1] else None}


def build_manifest(entries):
    body = {'files': sorted(entries, key=lambda item: item['path'])}
    canonical = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()
    return {**body, 'manifest_sha256': hashlib.sha256(canonical).hexdigest()}
