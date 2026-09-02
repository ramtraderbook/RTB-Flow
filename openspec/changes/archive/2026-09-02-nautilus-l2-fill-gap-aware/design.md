# Design: Producer-Native Gap-Aware Nautilus L2 Fills

## Approach

Retain the completed producer-to-engine lane: ReplayBundle v3, structural typed admission, bounded merge, and fresh segment engines. Phase 4 adds only the missing captured-evidence producer, durable audit handoff, and independent verifier. Trade-fill/compat behavior is unchanged; L2 remains backtest-only `EXPERIMENTAL` and never promotion evidence.

## Existing Runtime Decisions

- `bind_l2_composition` remains the sole ordinary issuer. Its closure-scoped, one-shot, exact-config admission rejects `None`, copy/deepcopy/pickle/serialization/reuse/reconstruction, retained-state mutation, and identity drift before discovery. This is structural integrity, not protection from hostile same-process introspection/monkeypatching.
- ReplayBundle binds ordered checkpoint/diff/aggTrade shards, loaded YAML, execution, sizing/brackets/fees/latency, and `macro_entry_gate_enabled`. Missing macro authority defaults true; exact false alone yields contextless `BYPASSED`; risk, freshness, sizing, execution, and exits remain enforced.
- Sources remain checkpoint/diff/aggTrade plus deterministic derived ticks/bars. No OI, kline, directory discovery, bucketed-depth fill input, fallback, or parallel replay pipeline. Actor order is `OHLCVActor -> TechnicalIndicatorsActor -> YAMLSignalStrategy`.
- Eligibility is `duration_ms >= warmup_ms + safety_margin_ms` from exchange timestamps. Ordering is `CLEAR -> auxiliary/bar -> callback/order -> L2`. Every post-clear cycle has new source L2; gaps suppress until genuine checkpoint reseed. Fresh `L2_MBP` engines use `OrderBookDelta(s)` and censor boundaries without synthetic closes.
- `MacroEntryDecision` remains deterministic across evaluations, carriers, live/native/L2 audit, and metrics. BLOCKED creates no trade; evaluation/entry counts differ; no empty regime bucket.

## Captured Evidence Chain

Captured preparation trusts one pre-existing, out-of-band maintainer/operator document at `PROJECT_ROOT/data/authorities/l2_capture_root_authority.json`; neither CLI nor producer may choose, emit, rewrite, or approve it. Its exact schema is `{version, project_id, issuer, revision, root:{id,path,project_id,kind}}`, with `kind` exactly `captured_recorder` or `fixture`. Production captured preparation requires the configured `captured_recorder` root and exact project/issuer/revision. This is structural local-operator trust, not a security boundary against a hostile filesystem administrator.

`scripts/prepare_l2_replay_bundle.py acquire` composes only existing `DataDownloader.download_agg_trades` into explicit isolated staging. `--estimate` writes/downloads nothing; `--execute-download` is required. `snapshot` consumes the configured authority, exchange-time bounds, and acquisition receipt; callers cannot pass raw files. It selects only closed Parquet files below the exact root, excludes the writer-lock target/current open shard, rechecks recorder metadata/schema/time and stable bytes, clips matching aggTrades, and emits a canonical hash-bound capture receipt. It never chmods/renames/writes the recorder root. A same-volume sibling temp is atomically renamed and only destination files freeze read-only. No overlap, 42-bar viability, symlink/escape, source change, or nonidentical destination fails closed. Gaps remain CLEAR/reseed boundaries; no 100-day corpus is required.

The script's `emit` subcommand is the sole ReplayBundle v3/replay-authority emitter. It consumes recorder-root authority plus receipt; it does not emit root authority. A separate canonical read-only `--input-authority` operator prerequisite is versioned and exact: project, immutable roots, root-relative strategy/execution bytes/hash/size, full execution identity/derivation, predecessor capture-authority SHA-256, `prepared_by=operator_authorized_prerequisite`, `self_approved=false`, and EXPERIMENTAL/backtest-only/non-promotable scope. The accepted PR4C contract requires emitter and validator to consume the same document and reject redirects, writable inputs, unknown fields, and projection disagreement before strategy loading; the input-authority schema slice is not a completed replay-bundle/runtime artifact. Canonical JSON binds project, producer/schema versions, source/frozen hashes/sizes/bounds, ordered mapping, gaps, YAML/execution, and receipt. IDs/hashes are SHA-256 of canonical content excluding wall clock; identical reruns are byte-idempotent. `captured_recorder` derives `captured_market`; fixture authority derives fixture. Caller text cannot classify. `validate_replay_bundle` rechecks authority, receipt, bundle, and class before engine construction.

`scripts/run_backtest_nautilus.py` canonicalizes an API/UI-compatible envelope: all existing computed summary fields remain, required top-level execution/result fields agree, and `l2_experimental_audit` is exactly the normalized replay audit. It writes `<output>/metrics.json`, never a naked audit. The authority is those exact bytes consumed by `_load_result` and verifier.

Windows persistence uses an owned temp and last-good backup in the target directory/volume: write, flush, `os.fsync`, close, and exact temp readback; then sharing-sensitive atomic `os.replace`; then target readback. Flush/replace/sharing failures leave the old target. Post-replace mismatch restores the fsynced backup with `os.replace` and fails. Cleanup removes only owned temp/backup after verified success; failed restoration retains the backup and rejects API consumption.

`scripts/verify_l2_replay.py` accepts only the explicit bundle/authority/project/audit tuple. It independently rehashes producer receipt and files, refuses fixture authority before engine work, reruns the admitted replay twice, compares canonical audit bytes, and reconciles gaps/reseeds, eligibility/exclusions, fills/native ledger, and censorship. One bounded captured observation proves real input plus real Nautilus mechanics, not exchange FIFO truth or promotion.

```text
approved recorder authority + active raw + bounded aggTrade download
  -> isolated immutable snapshot/receipt -> ReplayBundle v3
  -> admitted fresh-segment replay -> atomic CLI audit -> API
                                      \-> independent verifier
```

## Phase 4 Units and Rollback

`4.0a` acquisition -> `4.0b` authority-bound snapshot -> `4.0c` bundle/classification -> `4.0d` metrics persistence/API -> `4.1` verifier/observation -> `4.2` docs -> `4.3` terminal gates. Forecasts are respectively 180-300, 260-390, 240-380, 220-360, 260-390, 80-180, and <=40 authored lines. Each is a stacked-to-main PR; rollback is reverse. Reverting snapshot tooling never removes recorder data; frozen output retirement is explicit operator action.

## Threats and Evidence

Executable-document cases remain applicable: `requirements.txt`, `CMakeLists.txt`, `README.sh`, executable `.md`, and `.mdx` reject before spawn/import with the existing parametrized RED. Metacharacter paths remain one argv token; acquisition uses Python APIs, never shell composition. Git/commit/push/PR selection is N/A to product code. Fixture tests prove contracts; real engine tests prove mechanics; only the bounded authority-backed observation is captured-market evidence. External download and captured replay require a cost/side-effect forecast before launch and are not planning evidence.
