# WU4E Evidence Revision Recipe

This non-self-referential record binds only the WU4E executable verifier/test pair and immutable replay evidence. This recipe and OpenSpec status records are excluded from executable hashing.

## Immutable retained runtime

Canonical retained metrics are `results/wu4d-runtime-20260822-v1/metrics.json`: 8245 bytes, one trailing LF, SHA-256 `59182fed2138bd94855dbcfc48600f94081e5bbe6200796a281bc47c701914a6`. Its nested canonical audit is SHA-256 `d7346c6a1f1daf8cbbf8136a00042b988dfdde514b58eea38e66a3f1ca7da331`, with canonical JSON `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")`.

The superseded PR4D fixture metrics/audit identities are `fb2fdf6761efa3c4c12682558071991fec88a98e215282309de7472aa12c2496` and `705da84b68728a3dd7f8fa00f52f4fdb785f18c5d9a31daa87ae77635b7f4f1b`; neither is a certification input.

## Forward executable scope and accounting

HEAD `73db546` contains neither path. Ordered executable scope is:

1. `scripts/verify_l2_replay.py` — 6914 bytes, SHA-256 `cec0561fc68bddc2a92a7c2dfd71b17551fe995b47e68346c1e7594a0601a1ce`, 139 physical lines.
2. `backend_nautilus/tests/test_verify_l2_replay.py` — 6713 bytes, SHA-256 `5f493e7a28530d4dca4bbbf4bbeb8194851c0af0c1a50b30d0929d18100fbccb`, 163 physical lines.

Executable total is 302 physical lines. This 26-line recipe yields 328 physical lines including the recipe, within the <=400 PR4E cap. No production, runtime, or test source changed during evidence synchronization.

## Acceptance evidence

Recorded focused matrices: 16 verifier cases; 29 coordinator+CLI cases; 35 CLI/API cases; and 5 determinism cases. The canonical verifier command is `python scripts/verify_l2_replay.py --bundle <bundle> --authority <authority> --project-id rtb --audit <metrics.json> --repeat 2`; both reruns use `evidence_class="captured_market"`, persisted gate evidence, and equal canonical audit bytes matching the retained audit hash.

The 11-class rehashed tamper matrix rejects `bundle_authority`, `capture_relationship`, `segment_range`, `strategy_identity`, `execution_invocation`, `source_inventory`, `nested_scope`, `gap_reseed`, `native_fills`, `censorship`, and `fixture_bypass`. Independent reconciliation covers immutable bundle/authority/strategy/execution/source tuple, audit hash, gap/reseed, native fills, and censorship without mutation.

The main-repository `_trades_new.json` is ambient outside this exact worktree/task and was untouched. No bundle, authority, snapshot, metrics, verifier residue, backup, or tamper copy is retained by this record.
