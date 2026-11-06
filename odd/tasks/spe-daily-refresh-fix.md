# SPE daily refresh fix

Root cause: the scheduled task RTB-SPE-DailyRefresh has an empty Start-in directory, so the refresh runs from C:\Windows\System32; importing the runner pulls backend.config whose Settings reads a RELATIVE .env, raising a pydantic ValidationError before refresh_study's try block, so the process exits 1 without logging. Secondary: B0 downloads OI/net positions from 2020 nightly and times out after 30 min.

## Specs
- S1: refresh_study reports an import failure as result.error ("<ExceptionName>: ...") and never raises; main logs "Study X: FAILED" and returns 1 for it.
- S2: main never dies silently: any uncaught exception is logged with traceback through the refresh logger and main returns 1.
- S3: main changes its working directory to PROJECT_ROOT before any engine import, so Start-in no longer matters; dry-run plan unaffected.
- S4: new option --klines-tail-days N (default 7, must be > 0): B0 downloads only [max(date_from, date_to-(N-1)), date_to]; mining still uses the full --from/window; the summary reports the B0 window.
- S5: backend.config Settings locates .env by absolute path (project root), independent of cwd.
- S6: previous behavior preserved: --dry-run, --no-klines-refresh, --enrich-flow, B0 degraded-not-fatal, idempotent re-save.
- S7 (ops, outside git): scheduled task Start-in set to the project root; one manual rebuild with --no-klines-refresh from the project root at low CPU priority; verify via GET /api/research/books (data_range ..2026-11-05) and live scenarios not stale.

## Isolation and authority
- Feature branch fix/spe-daily-refresh from origin/master 6e93c2d; worktree C:/Users/Administrator/Desktop/RTB-Flow-worktrees/fix-spe-daily-refresh.
- Do not touch the production checkout working tree (other session migrating L2 indicators) nor the supervisor. Never read .env.
- User authorized fix, scheduled task change, manual rebuild, PR. Merge is the user's decision.

## Tasks
- [x] T1 (S1-S4,S6): RED 6 failed, GREEN 87 passed (refresh + research routes tests, Python 3.14.4). Commit 7dade31.
- [x] T2 (S5): absolute env_file + test. Commit b0d6721. Dry-run from System32: exit 0.
- [x] T3 (S7): task WorkingDirectory set to project root (next run 2026-11-06 21:00). Manual rebuild BelowNormal from project root: B in 6 min, A/C/D/E/F in 24 min, exit 0, no FAILED. Six books data_range 2020-01-01_2026-11-05 in GET /api/research/books; live scenarios degraded=false, book_stale=false, INSIDE_PRIOR_VA n=868.
- [x] T4: branch pushed; PR #267. Merge is the user's decision; the task runs the production checkout script, so the B0 tail fix lands only after merge.

## Log
- L1 (user, verbatim): "si quiero que arreglar.  pero el supervisor esta corriendo y tengo otra sesión migrando indicadores L2. como hacemos sin interferir? y que psara con la data que no tenemos desdeel fallo?" then "vamos soluciona, y luego retomamos los trabajode RTB-FLOW Public, es decir los proptotipos, diseños......."
- L2: klines complete 2501/2501 days 2020-01-01..2026-11-05; no data loss; full deterministic rebuild covers the gap.
- L3: before the fix LastTaskResult was 1 every night since 2026-09-04; first proof of the task fix is tonight's run (expect LastTaskResult 0 and books dated 2026-11-06).
