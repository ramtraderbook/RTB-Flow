# Campaign status CLI

`python scripts/run_campaign.py status --db DB --config-id ID --campaign-id ID --candidate-id ID`

Reads an existing explicit database in SQLite read-only mode, including its WAL. Link validation and the candidate report share one read snapshot. Invalid bindings or evidence are refused with exit 2. JSON presents persisted state and stage presence, verdict, transition linkage and integrity-check flag; `present: false` means no evidence, not approval. Arbitrary gate details, artifact paths and report errors are not exposed: this is progress, not a full evidence report. It does not execute gates, mint, grant approval, create a database, or reveal the reserved OOS window. It is not pipeline execution or resumption.

A report describes persisted progress, not a fresh gate evaluation. The candidate link can be `REQUESTED_UNVERIFIED`; even a matching YAML hash is not approval. Entry cadence remains 5m; configuration timeframe does not change the engine cadence.
