# Cache state checkpoints and memory backpressure

Durable per-day state checkpoints for the Nautilus cache builder, so an interrupted build (RAM guard, power loss, crash) resumes from the last completed simulated day instead of replaying the whole chunk and its 60-day warmup. Plus a pause-instead-of-abort memory policy applied BEFORE loading the next day. No hashed producer file is edited; checkpoint restore is injected by an additive actor, like BarSnapshotActor.

## Specs

- S1. After every successfully replayed day of a chunk (warmup days included), the builder writes an atomic checkpoint file (temp + fsync + os.replace) containing: schema version, build context (code_hash, actor_plan_hash, execution_mode, engine_order_hash, symbol, chunk_start_day, chunk day list, chunk_warmup_count, save_from, cache_dir), the index of the next day to replay, script counters (warmup_days_achieved, days_cached, total_ticks, days_skipped_missing_parquet, days_failed, errors, warmup_days_missing_parquet), and the serialized Python state of every actor, the BarSnapshotActor and the registry store. The file embeds a SHA-256 of the state bytes verified before any unpickling.
- S2. When a chunk starts and a checkpoint exists for its exact context, the builder resumes: it constructs a fresh engine and fresh actors, restores the saved state after the actors' own on_start seeding (via an additive RestoreActor registered last), and continues from the saved next-day index. The resumed build must produce cache artifacts bit-identical (snapshots, values, metadata except volatile keys) to an uninterrupted build of the same chunk. Daily cache files already written before the interruption are kept and not rewritten.
- S3. A checkpoint whose context differs from the current build (any field), whose SHA-256 does not match, or whose file is truncated/corrupt is refused: the builder prints the exact reason, renames the file with a .stale suffix, and starts the chunk fresh. It never partially restores.
- S4. Memory backpressure runs BEFORE reading the next day's parquet: with --memory-pause-gib P and --memory-resume-gib R (R >= P), when available RAM < P the builder waits (polling every --memory-poll-s seconds, default 15) until available RAM >= R, printing one pause line and one resume line with the measured values. If the wait exceeds --memory-pause-max-s, the chunk aborts with a clear error; the last checkpoint on disk is already complete so the loss is bounded by one day. Defaults are 0 = disabled, so existing behaviour is unchanged unless the flags are passed.
- S5. Checkpointing is on by default (--no-checkpoint disables it); the checkpoint path is <cache_dir>/_checkpoints/<chunk_start>__<chunk_end>.ckpt. A successful chunk end deletes its checkpoint. Help text and docs/NAUTILUS_BACKTESTER_USAGE.md describe the flags, the resume behaviour and the guarantees honestly.
- S6. The producer hash surface (indicators/, cache_build_core.py, actor_planner.py, engine_runner.py, ...) is NOT edited. The checkpoint module lives in backend_nautilus/backtest/state_checkpoint.py; the CLI integration lives in scripts/build_cache_nautilus.py. The user's words: "No corrompas el programa, no dañes. No hagas que el proceso sea más lento."

## Tasks

- [ ] T1 (S1, S2, S6) Spike + checkpoint module + RestoreActor + round-trip test (interrupt after day N, resume, bit-identical artifacts). Route: inline, test-first. Commit: pending
- [ ] T2 (S3) Refusal paths: context mismatch, SHA mismatch, truncated file; .stale rename; exact messages. Route: inline, test-first. Commit: pending
- [ ] T3 (S4) Memory backpressure before parquet load with injected memory probe and patched sleep; abort message. Route: inline, test-first. Commit: pending
- [ ] T4 (S5) CLI flags, default checkpoint path, cleanup on chunk success, help text, docs. Route: inline. Commit: pending
- [ ] T5 Focused regression: existing determinism/cache tests + full build_cache test files. Route: inline. Commit: n/a

## Log

- L1 (user, verbatim): "vamos soluciona aplia"
- L2 (user, verbatim, prior message): "Problema, la causa raíz del problema y cómo solucionar. ... No corrompas el programa, no dañes. No hagas que el proceso sea más lento. No quiero entorpecer todo. ... para evitar que el programa se corrompa, para evitar perder datos, para evitar perder tiempo y energías, para ver cómo podemos mejorar el tiempo. Y para que esto no vuelva a suceder."
- L3 (evidence): job87 lost 24h21 with 0/90 days; cause: own RAM guard abort (<8GiB) with RAM-only warmup state. Cache artifacts with current hash 1f15e06d72896c4a outside pytest tmp: 2 audit days in results/selection_audit_20260831_20260901_90b0801/cache. No operating cache is invalidated by this feature (no hashed file edited).
- L4 (design): actor state is plain Python (__dict__ of Python Actor subclasses); bars come from parquet per day; engine reused with run(streaming=True)+clear_data; seeding happens in on_start, so restore must run after on_start → RestoreActor registered last. Shared registry handled via pickle persistent_id. Nautilus identifiers (InstrumentId, BarType) serialized by string and rebuilt.
