# L2 historical storage
Tracked in `D:/RTB-Flow` · Prior evidence: [CryptoHFT L2 conversion — L36](../../.worktrees/rtb-l2-alignment/odd/tasks/cryptohft-l2-conversion.md#L127).

## Specs

1. S1 (owner correction, L9; supersedes the `500` GiB target in L2): Set the split live recorder cap to `400` in the existing GiB setting, keeping purging enabled. Unsplit retains `90` GiB.
2. S2 (user, verbatim):
   ```text
   luego vamos con 1. Consolidar los 180 días corregidos en un único directorio histórico.
   ```
3. S3 (user, verbatim):
   ```text
    2. Resolver la validación de fidelidad pendiente.
   ```
4. S4 (user, verbatim):
   ```text
    3. Conectar RTB-Flow al histórico sin mezclarlo con la grabación en vivo.
   ```
   Owner follow-up (L17), verbatim: «continua peus resuelve todo, para que sirve la data descargada sino la puede utilizar rtb flow?»
5. S5 (user, verbatim):
   ```text
    4. Eliminar únicamente las copias temporales que ya no sean necesarias.
   ```
   Owner correction (L14), verbatim: «ok continua, elimina lo que debas eliminar sin comprometer elprogrma o su data...no quiero archivos duplicados o sin utilidad»
6. S6 (user, verbatim):
   ```text
    5. Continuar con los siguientes 180 días.

   el ultimo punto (5) lo ahces con mi autorizacion!!
   ```

## Tasks

The tracking-only, no-source-changes limit applied only to the initial tracking delegation, not to the owner's implementation request. Implementation must not change hashed surfaces, restart services, commit, edit production data, or download. Do not lower the prior conversion's S6/T8 fidelity criteria or treat its failed validation as passed.

- T1 [done; active in Data] S1, L9–L10, L19 — the split live recorder is running with `config.max_gb=400.0` GiB and purging enabled after the owner-authorized restart; unsplit retains `90` GiB. **Active risk: items 1/3.** Monitor D: capacity. Route: bounded writer; verification: parent. Commit: none.
- T2 [done; historical consolidation only] S2, L4, L8, L11–L12 — consolidated all 180 corrected days under `results/data-recovery/historical/cryptohftdata/btcusdt/depth_l2_raw`, separate from the live recorder root. The original pinned audit was reproduced; this does not clear T3 or T4. Raw inputs and nonselected variants remain protected. **Risk: item 1.** Route: bounded writer; verification: parent. Commit: none.
- T3 [blocked; awaiting independent exact evidence] S3, L5 — resolve the outstanding fidelity validation with independent historical evidence under the prior conversion's unchanged S6/T8 criteria. A staged composite audit is not fidelity approval, and the previous T8 attempt does not authorize a retry. Route: bounded writer; verification: parent. Commit: none.
- T4 [done; active in Data and Lab] S4, L17–L19 — Replay selects the separate read-only historical provider via `--depth-provider cryptohftdata` (CLI) or `depth_provider` (Lab); the heatmap has a Live|Histórico toggle. Live remains the default and is not mixed with historical data. Both historical surfaces carry `CryptoHFTData · fidelity not certified` and WARNING/EXPERIMENTAL labeling; historical output is non-promotable and the robustness loader refuses it. Data and Lab were restarted with owner authorization; L19 records the heatmap probes and Lab health check, not a post-restart Replay run. T3 remains blocked under unchanged criteria. No Cribado-hashed edits without explicit owner authorization. **Risk: item 3.** Route: bounded writer; verification: parent. Commit: none.
- T5 [done; verified duplicates and caches only] S5, L6, L13–L16 — archived 12,183 verified exact duplicates and removed 8 recoverable caches. Preserve unmatched and unique files, originals, the program and its data, and all prior evidence. Do not apply again; restore before using retired trials. **Risk: item 1.** Route: bounded writer; verification: parent. Commit: none.
- T6 [blocked: awaiting new explicit owner permission to download] S6 — do not start the next 180 days. Prior audit, fidelity and disk guards still apply; completing them does not grant download permission. Route: none. Commit: none.

## Log

- L1 User request verbatim:
  ```text
  RTB-Flow tiene una purga
   automática de 90 GB que podría terminar borrando los días más antiguos.... desactiva la purga o subamos a 500GB
  luego vamos con 1. Consolidar los 180 días corregidos en un único directorio histórico.
   2. Resolver la validación de fidelidad pendiente.
   3. Conectar RTB-Flow al histórico sin mezclarlo con la grabación en vivo.
   4. Eliminar únicamente las copias temporales que ya no sean necesarias.
   5. Continuar con los siguientes 180 días.

  el ultimo punto (5) lo ahces con mi autorizacion!!
  ```
- L2 Owner decision verbatim: «Subir la grabación en vivo a 500 GB»
- L3 (T1, reported evidence) — 110 tests passed on an intermediate version. Independent verification found that direct split startup with the cap unset still used `90`, then recovery used `500`. Correction is in progress. Live GET reported `config.max_gb=90` and `running=True`; the new cap was not activated.
- L4 (T2, reported evidence) — read-only preflight started. Real migration remains on HOLD while the synthetic control-path bug is fixed; no real migration is evidenced.
- L5 (T3, reported evidence) — blocked pending independent exact evidence for 465 IDs and six inconsistencies. The additional `2026-12-14` `depth_snapshots` data has 84,286 rows with timestamps, `mark_price`, and 20 levels, but no sequence IDs. It does not resolve the exact-ID fidelity gap.
- L6 (T4–T6) — read-only integration remains gated on fidelity; no copies have been verified safe to delete; the next download remains blocked pending new explicit owner permission. This update was tracking only.
- L7 (T1, reported final evidence) — 111 tests passed on the final version. Independent verification covered 12 launcher executions and 34 state observations: direct split startup, the split launcher, and the split watchdog used `500` GiB; unsplit used `90` GiB. No restart or activation occurred; the running recorder remains at `90` GiB. D: has 477 GiB total and 199 GiB available. Resolve capacity before activation.
- L8 (T2, reported evidence) — 31 synthetic tests passed, and independent verification confirmed the lock fix. Real dry-run `job-32` stopped with exit code 2 on the `09-08` marker counts; no moves occurred. Investigation is in progress. The verification criteria are unchanged, and real migration remains on HOLD.
- L9 (S1/T1) User correction verbatim:
  ```text
  «Retención: el límite de 500 GiB quedó configurado y verificado, incluido el reinicio automático. El grabador actual
   sigue en 90 GiB. El disco tiene 477 GiB en total, así que hay que ampliar la capacidad antes de activar el nuevo
   límite.. entonces sube el limite a 400 gb!!!»
  ```
- L10 (T1, reported evidence for the 400 GiB correction) — `job35`: 112 tests passed. Independent verification covered 14 launcher executions and 54 state observations and verified the split `400` GiB configuration. No restart or activation occurred; the live recorder remains at `90` GiB and uses 2.86 GiB. D: has 198 GiB free.
- L11 (T2, reported evidence) — September 8–13 markers contained `1/1/1/1/1/2` extra pre-dedup checkpoints, respectively. Exact actual footer counts match the pinned audit for all six days. 38 synthetic tests passed. The supplemental all-days footer scan timed out at 250 seconds; it did not establish all-days coverage. Full read-only preflight `job36` is underway. No data moved.
- L12 (T2, reported completion evidence) — `job36` read-only preflight returned ready. `job37` published the consolidated historical directory (exit 0) and reproduced the original pinned audit. The 143 + 7 + 30 date directories total 113,336,078,787 bytes. The parent confirmed all 180 date directories with their diff, checkpoint, and reports contents, and confirmed the live root is distinct and contains zero conversion markers. Journal SHA-256: `318df94fcbf17b90e1f01bbd1d9ada749b26aa14bda70679b25a0481830611d0`. T3 remains blocked and T4 remains gated on T3.
- L13 (T5, reported status) — independent inventory of potentially safe temporary copies is underway. No deletion has occurred.
- L14 (S5/T5) User correction verbatim: «ok continua, elimina lo que debas eliminar sin comprometer elprogrma o su data...no quiero archivos duplicados o sin utilidad»
- L15 (T5, reported evidence; in progress) — 8 ignored, recoverable cache files were removed (484,395 bytes); sources were unchanged. `job38` validated `results/data-recovery/.archive-l2-duplicates.json` (digest `a57a293db7f498d7bbe6c97ab90d0e5e1a3ac4b5adb097259a6a9792bcca0b01`), covering 12,183 identical temporary Parquet files (19,454,056,475 bytes), 57 groups, and 11 restoration proofs. `job39` checked permissions for 23,900 entries and found no special permissions. The synthetic rollback blocker was fixed; 21 tests and independent verification passed for candidate SHA `cef396bfeea5eadce8b4ec9479198938627c04140139d12d6b475b4b66e66d09`. `job40` is running verify → apply → verify; its outcome is not yet known. Do not infer completion or repeat the job. Before using old trials, restore any archived trial files using `tools/L2_TEMPORARIES.md`. This tracking update performed no real data operations and made no commits.
- L16 (T5, reported completion evidence) — `job40` exited 0: first verify reported `intact` (12,183 present), apply reported `archived`, and final verify reported `archived` (0 present, 12,183 absent from their original paths). Exact duplicate bytes: 19,454,056,475. Free bytes on D: went from 212,589,903,872 to 232,058,904,576. The parent confirmed all 180 date directories, unchanged journal, manifest and audit hashes, and a live API response of HTTP 200 with `running=true` and `config.max_gb=90`. T5 is complete only for the verified duplicates and recoverable caches; unmatched and unique files and prior evidence remain protected. Do not apply again. Restore before using retired trials per `results/data-recovery/tools/L2_TEMPORARIES.md`.
- L17 (S4/T4) User follow-up verbatim: «continua peus resuelve todo, para que sirve la data descargada sino la puede utilizar rtb flow?»
- L18 (T4, reported code completion evidence) — Replay final GREEN: 41 passed; PRESERVE: 79 passed. Default artifacts remained byte-identical, including `data/replay-results`; independent verification recorded MET a–e (4/4 probes). Heatmap GREEN: 52 backend and 41 frontend tests passed; the earlier full frontend run passed 1,898 tests. Independent heatmap verification passed: 46 HTTP requests, 121/121 columns from the real archive, HTTP 400 for duplicate providers, and purge isolation verified. The baseline diff for Cribado-hashed surfaces was empty. Replay CLI works now; no service activation occurred. The heatmap awaits a controlled Data restart and the Replay API a controlled Lab restart. T3 and T6 remain blocked. No commits.
- L19 (T1/T4, reported service activation) — Owner choice verbatim: «Reiniciar Data y Lab ahora». Lab and Data were idle (generator idle; no backtest processes). Lab stopped first; Data stopped at 17:23:11 UTC. Data restarted via `scripts/start_data_split.cmd`; the indicator node was already running and was left untouched. Lab restarted via `scripts/start_lab.cmd`. Services were healthy after approximately 39 seconds; the capture gap was about one minute. The L2 recorder was running with `config.max_gb=400.0`. Historical `GET /api/dom/depth-history?provider=cryptohftdata` returned HTTP 200, provider `cryptohftdata`, fidelity uncertified, and 121 columns. Duplicate providers returned HTTP 400; live default returned HTTP 200. `indicator_source` was `node` and fresh; Lab `GET /api/lab/health` returned HTTP 200. T1 and T4 are active in services; T3 and T6 remain blocked. No commits.
