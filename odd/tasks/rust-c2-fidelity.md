# C2 — exact Python flat-profile semantics
Use exp/rust-replay-poc only. Preserve C and results. No production, cache, push or merge.
## Specs
S1 «volúmenes = [1.0, 1.0, NaN]» — reproduce against original binary, correct only related experimental semantics.
S2 «DIFFERENTIAL_PARITY_EXACT_PASS» — full typed ordered result, float bits, nonfinite permutations, previous synthetic and historical cases, publications and resets.
S3 «REPLAY_PARITY_EXACT_PASS» — March 9–11 instrumented A/C2 incl timestamps and events before 3 alternating timing pairs. If justified, preselect March 12–21 as second window subject to coverage.
S4 «No sacrifiques el caché para conseguir una medición.» Keep 12 GiB reserve, isolate C2 binary, independent review and Judgment Day before favorable decision.
## Tasks
T1 S1–2 — reproduce, patch, build and differential tests; parent.
T2 S3 — fidelity instrumentation and controlled comparisons; experimental only.
T3 S4 — review, economics and report.
## Log
Owner requests minimal correction, not deployment. Previous HEAD 6ccee4f8, C SHA256 c8d119df689ae460ffb1b94cab0ed7584d0e10f0235dd24b08644154c1d4a591. Initial free RAM 4.45 GiB; builders active; no build or Replay admitted.
