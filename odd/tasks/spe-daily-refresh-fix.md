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
- [ ] T1 (S1-S4,S6): tests RED then script changes, focused pytest file with Python314. Commit.
- [ ] T2 (S5): config.py absolute env_file + test. Commit.
- [ ] T3 (S7): set task Start-in; manual rebuild B then all; API verification.
- [ ] T4: push branch, open PR, record evidence.

## Log
- L1 (user, verbatim): "si quiero que arreglar.  pero el supervisor esta corriendo y tengo otra sesión migrando indicadores L2. como hacemos sin interferir? y que psara con la data que no tenemos desdeel fallo?" then "vamos soluciona, y luego retomamos los trabajode RTB-FLOW Public, es decir los proptotipos, diseños......."
- L2: klines complete 2501/2501 days 2020-01-01..2026-11-05; no data loss; full deterministic rebuild covers the gap.
