# Generator Replay recovery

A Fresh child classifies and seals the digest of the same fidelity summary bytes read at startup. A later refresh cannot change that receipt; an unpassed or mismatched startup digest fails closed. Current authority is still independently verified.

Associated fresh Replay runs write a launch record and a terminal receipt in the
Nautilus results tracking area. After restart an intact terminal receipt permits
status/result reconstruction; promotion still passes the existing generator gates.
A run without a terminal receipt is `interrupted`: its process may have survived,
so the system does not restart it. Hashes detect accidental corruption, not a
malicious writer with filesystem access; this is the same local trust boundary as
live artifacts.

Associated launches with the same identity join an existing live in-memory
non-terminal Replay under a process-local lock. An interrupted historical run
remains visible and blocks a matching launch with `interrupted_replay_exists`, its
run ID and launch time (unknown for older IDs without a timestamp). Its process
may still be alive after restart. The operator can explicitly select “Relanzar de
todos modos”; `supersede_interrupted: true` launches another Replay and records
`supersedes` with the interrupted ID in the new tracking record and response.
The scan skips and logs unreadable or unrelated records; a corrupt record whose
readable identity matches rejects the launch with its record ID. Launch failures
write an error receipt; terminal receipt writes use a temporary file and atomic
rename, accept identical retries, and are retried once and logged on failure.
Incomplete temporary files are not receipts. This lock does not coordinate
multiple independent backend processes. Inspection and the identity-filtered
tracking scan run on worker threads; only identity matches are fully loaded and
artifact-hashed. Names requiring a safe tracking key receive a slug plus hash,
used for the output directory and inline YAML filename as well as the CLI file
selector. The YAML content and displayed strategy name remain unchanged; plain
valid names retain their prior paths.

The tracking identity includes slippage and taker/maker fee percentages. The server
checks these against the owning run when launching and resuming; promotion also
requires matching Replay economics. Missing historical fee/slippage configuration
uses the explicit defaults 0.055% taker, 0.02% maker and 0.01% slippage, recorded
by name in the approval. Missing Replay economics fail closed.

The browser stores the association and window/capital/leverage locally. It checks the
server association before resuming polling. A lost launch response remains
ambiguous and must not trigger automatic relaunch. A completed Replay stays
associated until promotion succeeds or receives a definitive HTTP rejection; a
network failure during promotion can therefore resume the same Replay. Local storage is browser-local,
not a cross-browser job coordinator.

New associated launches and server-owned Fresh milestone launches inspect canonical OI and liquidation Parquet files for
each requested UTC day. `verified` means a readable, nonempty file whose integer
millisecond timestamps all fall within that day and whose OI or liquidation
numeric payloads are non-null and finite; each observation includes row count,
timestamp range and file SHA-256. `empty` is distinct from `missing`;
corrupt, invalid-payload or out-of-day files are `unreadable`. At feed level,
`verified` means all days verified, `partial` means some but not all days verified,
`absent` means all days missing, `unusable` means no days verified and at least
one empty or unreadable, and `unknown` means inspection was inconclusive.
Inspection is bounded (366 days,
64 MiB per file, 256 MiB total, two million rows per file); exceeded limits or
unavailable readers yield `unknown`. These are launch-time observations, not
proof of complete sampling or of what the subprocess actually consumed. They do
not certify PnL, edge, parity or promotion. Old runs and caches remain unknown.


## Fresh process liveness after restart

Fresh dispatch recovery checks process liveness as alive, dead or unknown. Windows
uses non-destructive process queries, never `os.kill`; access denial or an
inconclusive query is unknown. A process created over five seconds after the
recorded start is treated as a reused PID. The start is recorded before spawn,
and the actual Python child may follow a Windows venv launcher, so the tolerance
allows normal startup latency. On POSIX a permission error indicates an existing
process. Unknown liveness is logged at a limited rate and remains recovered/running
for the next check: it does not mark the attempt orphaned or consume a retry.
A definitely dead process without a completion artifact remains orphaned.
Artifact binding and completion verification remain unchanged. When fidelity
summary evidence is stale, a previously launched DISPATCHING attempt is still
recovered by dispatch ID and its completion can be verified against its sealed
digest. A dispatch without existing artifacts waits for current passing evidence;
waiting does not launch a child or consume a retry.

## Deduplication cost and tracking retention

- **Dedup scan cost (pending).** Associated launches scan the tracking directory off the event loop. Records of other identities are skipped after reading their small launch context; records of the same identity are always fully validated, including terminal ones, so corrupt same-identity evidence fails closed with a named 409 instead of allowing a duplicate launch. The cost still grows with retained records; a finite bound is pending (an in-memory index was withdrawn because a cache keyed on the directory mtime could hide an edited same-identity corrupt record).
- **Retention.** Terminal `error`/`cancelled` tracking records older than 30 days are pruned, at most once per hour and off the event loop, only when their receipt validates against the launch record; any invalid or unreadable receipt is kept and logged, never deleted. Non-terminal, interrupted and `done` records are never pruned.
- **Launch races.** A run deleted or cancelled while its input inspection runs off-loop never spawns (`409 Replay launch cancelled before start`). An identical Fresh/milestone dispatch arriving while the first one prepares joins it and receives the same `run_id` and `fresh_artifact_dir` only if its sealed binding is identical (otherwise `409 Fresh dispatch identity conflict`); a waiting join gives up with `409 Fresh dispatch still preparing; retry` after about 60 s.

- **Retrying a Fresh dispatch.** A deterministic milestone dispatch whose spawn failed (or that was interrupted before preparing artifacts) can be retried with the same sealed binding: its stale `error`/`cancelled`/`interrupted` tracking record is archived as a hidden `.superseded-<run_id>-<ns>` directory (kept, never scanned or pruned) and the retry is tracked fresh. A completed or unreadable record still fails closed with a named 409.
- **Aborted launches never leave ghosts.** If a launch is cancelled while its reservation runs off-loop, or fails after reserving and before spawning, the reservation is released (no queued run left for dedup or joiners). `DELETE` of a run that has not started marks it `cancelled`, so waiting joiners stop immediately.
