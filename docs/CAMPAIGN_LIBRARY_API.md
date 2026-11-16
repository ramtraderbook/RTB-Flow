# Campaign library read views

`list_library(store)` returns ordered strategy objects `{strategy_id, versions}`.
Each version has `yaml_sha256` and `configurations`, including an empty list for
unconfigured imports. Configuration objects contain `config_id`, `symbol`,
`primary_timeframe`, `entry_cadence` (`5m`) and `links`. Each link contains
`campaign_id`, `candidate_id` and its existing `REQUESTED_UNVERIFIED` or
`YAML_HASH_MATCH` status. These are association checks, **not approval**;
approval is never inherited by other configurations or versions. Timeframes
are request metadata, not a change to the 5m entry cadence. Indicator
conditions retain their own timeframe in the exported YAML.

`read_library_yaml(store, strategy_id=..., yaml_sha256=...)` returns the exact
immutable bytes, not a parsed or reconstructed YAML and never a path read.
Missing identity/version pairs raise `LookupError`; detected corruption raises
`ReportIntegrityError`. The index enumerates every stored association before grouping it by configuration:
orphan configuration references are refused with 409, never silently dropped.
Both views revalidate existing library relationships;
they do not expose raw briefs, evidence, configuration blobs or reserved OOS
dates. Identifiers and timeframe metadata remain strings accepted by the
existing contracts, including Unicode identities and timeframes such as `30s`;
this projection introduces no new token grammar. Invalid typed metadata is
refused rather than silently omitted.

The caller must own a `CampaignStore(read_only=True).read_snapshot()` for the
whole call. These helpers are read-only and do not evaluate gates or confer
promotion.

## HTTP access

- `GET /api/campaigns/library` returns the projection above.
- `GET /api/campaigns/library/{strategy_id}/versions/{yaml_sha256}/yaml`
  exports `application/yaml` with a hash-only download filename. URL-encode
  the strategy identity as one value; identities containing `/` are supported.
  There is no arbitrary artifact-path or filesystem-download parameter.
- Missing identity/version: 404. Integrity refusal: 409. Database/schema
  unavailable: 503, without creating or migrating a database.

These endpoints are read-only; they do not approve parameters, consume OOS,
run backtests, or arm paper/testnet/real trading.
