# WU4D Evidence Revision Recipe

This recipe is intentionally non-self-referential. This recipe, `tasks.md`, and `apply-progress.md` are evidence records and are excluded from both the source-scope list and final payload; the final output is recorded outside this file.

## Canonical inputs

All JSON is UTF-8. A canonical JSON value uses `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")`: no BOM, no whitespace outside JSON strings, and no trailing newline. File bytes are hashed unchanged. Paths use repository-relative POSIX spelling, reject absolute paths and `..`, and are sorted by their exact UTF-8 byte spelling. The ordered source-scope entries have exactly these keys in this order: `{bytes,path,sha256}`. The source scope includes only these WU4D code/test files, in this path order:

1. `backend_nautilus/api/backtest_routes.py`
2. `backend_nautilus/tests/test_api_backtest.py`
3. `backend_nautilus/tests/test_l2_cli_audit.py`
4. `scripts/run_backtest_nautilus.py`

The canonical input is the canonical JSON byte string for that ordered list. `source_scope_sha256` is SHA-256 of those canonical-input bytes.

The deletion authorization input is the unchanged raw UTF-8 bytes of `wu4d-deletion-authorization.json`. It is canonical JSON with no hash field, so `deletion_authorization_sha256` is SHA-256 of every byte of the authorization record and has no self-reference. Its attestation class records the parent Pi structured-question transcript only; `cryptographic_ui_receipt_available` is false and the record does not claim stronger UI proof.

The retained metrics input is raw `metrics.json` bytes. It must end in exactly one LF (`0x0a`) and contain a JSON object whose `l2_experimental_audit` is an object. `metrics_sha256` is SHA-256 of raw metrics bytes. `l2_audit_sha256` is SHA-256 of the canonical JSON bytes of the nested audit, not a hash of its original formatting.

The final evidence payload has exactly these keys (canonical key ordering is lexicographic): `authority_sha256`, `bundle_sha256`, `canonical_input_sha256`, `deletion_authorization_sha256`, `l2_audit_sha256`, `metrics_bytes`, `metrics_sha256`, `source_scope_sha256`, and `strategy_sha256`. Its SHA-256 is the evidence revision. The final payload/output must be recorded in `apply-progress.md` or the parent settlement record, never in this recipe.

## Exact recomputation command

Run from the repository root, replacing the three external immutable input paths only when their bytes are the retained canonical inputs:

```text
C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -c "import hashlib,json,pathlib; root=pathlib.Path('.').resolve(); paths=['backend_nautilus/api/backtest_routes.py','backend_nautilus/tests/test_api_backtest.py','backend_nautilus/tests/test_l2_cli_audit.py','scripts/run_backtest_nautilus.py']; canonical=lambda v:json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8'); scope=[{'bytes':len((root/p).read_bytes()),'path':p,'sha256':hashlib.sha256((root/p).read_bytes()).hexdigest()} for p in paths]; assert paths==sorted(paths,key=lambda p:p.encode('utf-8')); source=canonical(scope); authorization=(root/'openspec/changes/nautilus-l2-fill-gap-aware/wu4d-deletion-authorization.json').read_bytes(); assert authorization==canonical(json.loads(authorization.decode('utf-8'))); metrics=(root/'results/wu4d-runtime-20260822-v1/metrics.json').read_bytes(); assert metrics.endswith(b'\n') and not metrics.endswith(b'\n\n'); audit=json.loads(metrics.decode('utf-8'))['l2_experimental_audit']; payload={'authority_sha256':hashlib.sha256(pathlib.Path('C:/Users/Administrator/AppData/Local/RTB-Flow/l2-operator-inputs/wu4c-production-aggtrade-strategy-v3.input-authority.json').read_bytes()).hexdigest(),'bundle_sha256':hashlib.sha256(pathlib.Path('C:/Users/Administrator/AppData/Local/RTB-Flow/l2-replay-bundles/wu4c-rtb-20260822-v3a/replay-bundle.json').read_bytes()).hexdigest(),'canonical_input_sha256':hashlib.sha256(source).hexdigest(),'deletion_authorization_sha256':hashlib.sha256(authorization).hexdigest(),'l2_audit_sha256':hashlib.sha256(canonical(audit)).hexdigest(),'metrics_bytes':len(metrics),'metrics_sha256':hashlib.sha256(metrics).hexdigest(),'source_scope_sha256':hashlib.sha256(source).hexdigest(),'strategy_sha256':'fb76dbf8e448831124a555091bb5d342f920c125fd406ff4b2e86a1f6ed7fb6a'}; print('authorization_sha256='+payload['deletion_authorization_sha256']); print('source_scope='+source.decode('utf-8')); print('canonical_input_sha256='+payload['canonical_input_sha256']); print('evidence_payload='+canonical(payload).decode('utf-8')); print('evidence_revision_sha256='+hashlib.sha256(canonical(payload)).hexdigest())"
```
