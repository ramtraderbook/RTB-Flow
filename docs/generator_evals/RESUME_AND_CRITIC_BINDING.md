# Exploration resume and critic byte binding

These opt-in Generator behaviors do not change the Cribado cache, execution actors,
BacktestConfig or database schema. Existing flags remain OFF by default.

## Exploration recovery

With `exploration_progress_v1`, each completed iteration receives versioned
`exploration_checkpoint` evidence in the existing iteration audit JSON. This is
nonfinancial evidence, not a cached PnL decision or an approval.

A new iterator for the same run reads completed rows, restores known exploration
fingerprints and patience in iteration order, and continues after the last stored
iteration. It retains persisted cost/token totals before checking the budget.
Unknown evidence neither increments nor clears patience. Historical rows without
checkpoints, unsupported versions, wrong identities and changed YAML bytes cannot
supply progress. Rejected rows bind the checkpoint to the raw bytes actually
stored. Old mismatched checkpoints remain unknown; they are not repaired by guesswork.
An unfinished row prevents automatic restart without modifying the durable run;
it is not evidence that another provider call is safe.

Resume also restores the consecutive-failure and provider-error streaks with the
live loop rules, so restarting never grants extra attempts. The persisted outcome
always counts; transience is accepted only from a valid checkpoint. Persisted cost,
token, latency or fitness values that are nonfinite or negative refuse the resume
before any call or run mutation (a NaN cost would otherwise disable the budget
stop). A checkpoint write that fails or matches no final row is logged and the
run continues; on a later resume that iteration is unknown evidence.

### Operational entrypoint

`python scripts/llm_generator.py auto-run --run-id <id> --resume` is the only
resume path. It reuses the worker's persisted-configuration loader
(`backend/generator/designer_config_loader.py`) and `GeneratorEngine.run_llm`.
It refuses milestone runs, request-aware runs, the retired legacy engine, runs
without persisted designer configuration or with `exploration_progress_v1` OFF,
and runs that are active or owned by an API worker. Rows and totals are checked
read-only before the atomic terminal-to-`in_progress` claim. The CLI holds the
existing nonce-bound OS worker lease, so recovery refuses to resolve a live owner;
release and terminal cleanup are conditional on that same nonce. A failure before
loop entry restores the original terminal status and timestamps; an unfinished
loop is released as `interrupted`. After an abrupt CLI death, inspect processes
and logs before using `POST /api/generator/llm/runs/{id}/resolve-interrupted`.
Classic reconciliation then cleans a verified dead terminal lease (for example
on admission of a new run) before another CLI resume can claim it. A persisted
unfinished iteration still blocks resume and is not automatically repaired. The
web UI does not offer resume.

After the loop, the CLI records the resume's own `stop_reason` (and the matching
`completed`/`stopped` status, as the API worker does), bound to its nonce, so a
resumed run never keeps the previous run's stop reason. A run persisted with the
retired `backtest_mode='full'` is refused before the claim.

Known limits (not fixed): a CLI resume has no DB stop/pause watcher, so the web
Stop/Pause buttons do not control it — stop it with Ctrl+C in its terminal. While
it runs, the web blocks new classic launches as with any live classic owner. A run
killed during a Cribado evaluation leaves its early `backtesting` row and cannot be
resumed automatically; that row must be resolved by the owner first.

This recovery restores exploration accounting, not full conversational history,
planner context or a guarantee of identical provider responses after restart.

## Critic binding

With `hypothesis_critic_v1`, run-owned sizing is applied before inspection. The
critic parses the exact YAML text it hashes. Its audit includes
`critic_yaml_binding` with `inspected_sha256`, `persisted_sha256` and a status:

- `verified`: the inspected and persisted YAML bytes match.
- `mismatch`: persisted bytes differ from inspected bytes (including raw rejected
  responses); findings remain diagnostic only.
- `unavailable`: inspection failed or a legacy helper caller supplied only a dict.

A newline change changes the hash. Binding is not Replay validation, financial
approval, or permission to deploy. OFF runs retain their previous audit format.

When the run persisted `hypothesis_critic_v1` ON, `GET /llm/runs/{id}/iterations`
adds `critic_yaml_binding` (only with a known status), and the reasoning panel
shows whether the findings apply to the stored YAML bytes. Malformed or absent
bindings are omitted.

## Verification limits

Focused tests use fake providers and temporary databases. The independent verifier
preparer currently rejects the linked-worktree checkout before executing probes;
its missing proof must not be described as a pass. See the feature tracker for
actual test totals, correction budgets, and the subsequent review disposition.
