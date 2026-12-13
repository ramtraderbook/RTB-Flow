# Proposal mechanism diversity

The read-only `GET /api/generator/llm/runs/{run_id}/quality` report includes `mechanism_diversity`; it uses persisted iteration YAML, including rejected and screened proposals. This is descriptive proposal diversity, not financial evidence, a gate, or a ranking.

A signature comprises normalized direction and the sorted set of semantic catalog families of individually effectively required conditions. Required conditions are included; optional conditions are included only when every selection satisfying `min_required` includes that individual condition. Unknown indicators use `unknown`. Missing or malformed condition structure is represented by an unknown family. All required and optional indicator names contribute to `distinct_indicators`.

`yaml_count` counts parseable YAML mappings. `unparseable_count` counts non-mapping or invalid persisted responses and empty parse failures; provider failures without a response are not proposals. `distinct_mechanisms` counts signatures. `normalized_entropy` is Shannon entropy divided by log of `yaml_count` (the maximum occurs when every proposal has a distinct signature), zero for one signature and null for fewer than two YAML mappings. `dominant_mechanism` and `dominant_share` identify the most frequent signature and its fraction; ties resolve lexicographically by direction and family tuple. `mechanism_counts` contains signatures and counts, ordered by descending count then signature. With no YAML, the dominant signature and share are null.

These metrics describe persisted data, not necessarily every transient response (for example a repair response not retained by storage). The semantic catalog is the current installed catalog; historical runs can change interpretation if its metadata changes.
