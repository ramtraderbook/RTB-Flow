# Delta for Cache Resilience

## ADDED Requirements

### Requirement: Structurally Corrupt Cache Payload Is Treated as a Miss

`_is_corrupt` MUST validate that a gzip-readable cache pickle's `snapshots` payload is a
well-formed list of 3-tuples `(ts, vals, meta)` where `vals` and `meta` are dicts. A pickle
that is gzip-readable but structurally malformed (wrong tuple arity, non-dict `vals`/`meta`)
MUST be classified as corrupt, causing `dates_missing_in_cache()` to treat the day as absent
(cache MISS, triggering rebuild) rather than present.

(Previously: `_is_corrupt` only provoked an exception via `_raw_key(...)` and never
validated the `snapshots` structure, so a structurally malformed but gzip-readable pickle
passed `_is_corrupt() == False` and was treated as present.)

#### Scenario: Malformed snapshot tuple arity is detected as corrupt

- GIVEN a gzip-readable pickle whose `snapshots` entries have the wrong tuple arity (not
  exactly 3 elements)
- WHEN `_is_corrupt` evaluates that pickle
- THEN it returns `True` (corrupt)
- AND `dates_missing_in_cache()` reports that day as missing

#### Scenario: Non-dict values/meta in snapshot tuple is detected as corrupt

- GIVEN a gzip-readable pickle whose `snapshots` entries have a 3-tuple shape but `vals` or
  `meta` is not a dict
- WHEN `_is_corrupt` evaluates that pickle
- THEN it returns `True` (corrupt)
- AND `dates_missing_in_cache()` reports that day as missing

#### Scenario: Well-formed legacy pickle is still treated as present

- GIVEN a gzip-readable pickle with a structurally valid `snapshots` list (3-tuples,
  dict-typed `vals` and `meta`) built by a prior, currently-valid cache version
- WHEN `_is_corrupt` evaluates that pickle
- THEN it returns `False` (not corrupt)
- AND `dates_missing_in_cache()` continues to treat that day as present, preserving the
  no-hard-reject-on-read contract

### Requirement: `load()` and `load_strict()` Do Not Crash on Corrupt-but-Readable Payloads

`load()` and `load_strict()` MUST NOT raise an unhandled exception when given a cache file
whose payload passes gzip/pickle deserialization but fails snapshot structural validation.
Such a file MUST be handled as a cache miss for `load()`, and as an explicit, caught failure
for `load_strict()` (not an unhandled crash propagating from tuple-unpacking).

(Previously: `_build_day_cache()`, used by both `load()` and `load_strict()`, raised an
unhandled exception when unpacking `for ts, vals, meta in data.get("snapshots", [])` against
a structurally corrupt payload.)

#### Scenario: load() returns a miss instead of crashing

- GIVEN a structurally corrupt but gzip-readable cache pickle on disk for a requested day
- WHEN `load()` is called for that day
- THEN `load()` does NOT raise
- AND `load()` returns the same "not present" signal it returns for a genuinely missing day

#### Scenario: load_strict() fails explicitly instead of crashing

- GIVEN a structurally corrupt but gzip-readable cache pickle on disk for a requested day
- WHEN `load_strict()` is called for that day
- THEN `load_strict()` does NOT raise an unhandled tuple-unpacking exception
- AND it surfaces an explicit, catchable failure consistent with its existing strict-mode
  error contract
