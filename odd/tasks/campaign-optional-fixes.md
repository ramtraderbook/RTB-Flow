# Campaign optional fixes (remaining Judgment Day warnings)

Branch `feat/campaign-optional-fixes` from origin/master, worktree `campaign-operational`.

## Specs

- S1: "Si falla la firma del snapshot final, solo queda registrado en el log."
- S2: "El mensaje al cargar evidencia sin firma no explica la causa."
- S3: "El cableado de los nuevos tiempos límite tiene solo tests de cálculo."
- S4: "Una sesión vieja cuya carpeta ya no existe bloquea la aprobación para real."
- S5: "La comprobación del rechazo no mira la configuración vinculada; en la práctica solo la cambia la propia optimización."

## Tasks

- T1 [S1, S2, S4] live signing error record + ingest explanation + tolerant legacy path matching. Route: worker. Commit: 0cf046c7 + JD5 follow-up.
- T2 [S3] wiring tests for stage budgets through execute_library. Route: worker. Commit: 0cf046c7 + JD5 follow-up.
- T3 [S5] optimization FAIL transition CAS on the config link. Route: worker. Commit: 0cf046c7 + JD5 follow-up.

## Log

- L1 (2026-11-24, user): "resuelve: Mejoras opcionales, de las advertencias de los Días del Juicio (no bloquean): [the five items above]"
- L2 (decisions): S1 when signing a snapshot fails, the live runner writes a durable sibling `snapshot.json.signing_error.json` {schema, snapshot_sha256, error, key_id} (atomic, fsync) and removes it after a later successful signature of the same path; mainnet untouched; trading behaviour unchanged. S2 ingest keeps reason code 'unsigned' (logic unchanged) but the message explains the cause from the snapshot's `evidence_signing` block and/or the signing_error sidecar (never trusting them to accept anything). S4 verify_stored_snapshot resolves candidate rows lazily and ignores rows whose stored path is unusable only when they are legacy unsigned rows; signed rows with unusable paths still fail closed. S5 the optimization FAIL transition is CAS-bound to the candidate's current config link (expected_config_id) in the same store transaction as state + approval hash; a mismatch raises StaleStateError and leaves rows unchanged.
- L3 (JD5): initial discovery A 1 CRITICAL (A-401 sidecar written through realpath, link followed) + 8 WARNING; B 1 CRITICAL (B-401 missing legacy folder raised 'stored signature binding unavailable' instead of 'unsigned_legacy') + 4 WARNING + 2 SUGGESTION. Round 1: sidecar written by temp file + os.replace on the name; verify_stored_snapshot matches rows by normalized path text without filesystem access (unusable rows no longer block unrelated rows; signed rows keep strict checks); config-link CAS mismatch on optimization FAIL records INCONCLUSIVE with dispatches and returns BLOCKED (B-405). B-401 verified by both; A-401 regression (temp file leaked when replace failed). Round 2: temp removed in finally; both verified -> APPROVED. Remaining informational warnings kept: API 409 returns only the reason code; directory fsync of the sidecar; sidecar read without size/FIFO guard; Path destination; sidecar I/O log dedupe; keyless sessions rewrite the sidecar each publish.
