# Campaign execution and result indexes

`GET /api/campaigns/executions` and `GET /api/campaigns/results` expose
`list_executions(store)` and `list_results(store)` as read-only projections;
the caller owns a read-only snapshot. Execution identity is the existing
`campaign_id` and `candidate_id`, including unlinked and early-rejected
candidates. The execution index includes current state and the latest persisted
gate row (or `null`); the candidate's existing transitions and report endpoints
provide history and stage detail. No files or raw evidence are returned.

Results contain `candidate_result` rows for stored `CANDIDATE_REJECTED`,
`APPROVED_FOR_PAPER` and `APPROVED_FOR_REAL` states. Separate `gate_attempt`
rows enumerate every explicitly persisted `INCONCLUSIVE`, with its stable
`gate_result_id`, `currentness: unknown` and `candidate_outcome: null`.
They are historical attempts, not final outcomes or proof of a completed
pipeline. Missing evidence and engine errors are not inconclusive results.

All index rows have `integrity_checked: false`: these are state-only records,
not revalidated evidence, financial approval, or an arming path. Existing
on-demand reports perform their own detailed integrity checks. Reserved OOS
dates, raw payloads and filesystem paths are not included.

Each row's `configurations` array contains current validated associations:
`config_id`, `strategy_id`, `yaml_sha256`, `symbol`, `primary_timeframe`,
`entry_cadence` and `link_status`. Unlinked candidates have `[]`. These links
are not historical snapshots of gate execution, and neither link status proves
approval. Latest gate means last persisted gate row, not a final outcome.

HTTP reads own a coherent read-only snapshot, including existing report routes.
Missing/unopenable databases and missing schema return 503 without creation or
DDL; integrity refusals return 409. Existing successful response shapes remain
unchanged. This does not grant a mutation API or a global execution lease.

## Paged indexes

`GET /api/campaigns/executions/page` and `/api/campaigns/results/page` add
`{items, page, page_size, total, total_pages}` without changing legacy arrays.
`page` defaults to 1 and is bounded to 1..10000; `page_size` defaults to 25
and is bounded to 1..100. Empty sets have zero total pages; a page past the end
has no items. `q` (at most 128 characters) is a literal Unicode case-insensitive
substring of campaign, candidate, linked strategy or configuration ID. `state`
is an exact candidate state, including when filtering historical attempts.
`sort=newest|oldest` defaults to newest. Ordering uses candidate creation time,
then campaign and candidate identity, result kind and unique gate-result ID;
it is not gate-event chronology or a financial ranking. Times may originate in
independent caller clock domains, so this order does not prove temporal causality.

SQL performs filtering, counting and page selection in the same read snapshot.
Before filtering, SQL checks candidate state and gate metadata against the same
known domains used by legacy indexes: all gates for results, latest gate per
candidate for executions. Invalid metadata outside the requested page still
returns 409. This validation scans metadata, but returns at most one invalid row;
it does not hydrate evidence payloads. Execution rows fetch only the latest gate
metadata with `ORDER BY id DESC LIMIT 1`, never the full candidate history.
The existing library integrity validator still scans all linked configurations
and versions globally, including off-page and excluded links; corrupt associations
fail closed with 409. This unavoidable validation cost means request cost is not
constant in library size. No index/schema is created by these read-only routes.
Rows remain state-only (`integrity_checked: false`) and historical inconclusive
attempts remain of unknown currentness. Invalid parameters return 422 before a
database is opened.

## Candidates without a campaign

The indexes enumerate candidates through their campaign. If a candidate row exists whose campaign row is missing, all four routes (`/executions`, `/results` and both `/page` variants) return 409 `invalid candidate campaign` instead of silently omitting it.
