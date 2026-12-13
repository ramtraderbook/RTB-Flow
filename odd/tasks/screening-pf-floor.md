# Screening PF floor (experiments only)

Separate the approximate Cribado financial prefilter PF floor from the Replay approval PF, as an opt-in per-run setting whose default keeps today's behaviour. Branch `feat/screening-pf-floor`.

## Specs

- S1 (evidence): fresh Replay Nautilus of the two best near-candidates (window 2026-09-02..10-12) gave higher PF than the Cribado approximation: X3 0.92 → 1.00 (80 trades), X5 0.76 → 0.92 (64 trades). Today the Cribado prefilter and the Replay approval share the same `fitness_targets.min_pf` (1.0), so near-candidates never reach Replay.
- S2 (assistant proposal, quoted): "Te propongo bajar el piso de PF del filtro del Cribado de 1,0 a 0,85. Así las casi-candidatas pasan al Replay, y la aprobación sigue dependiendo solo del Replay fresco, con PF ≥ 1."
- S3 (owner choice, verbatim option selected): "Solo para estas pruebas" — "Mismo ajuste separado, pero el valor por defecto queda en 1,0 (sin cambios); lo bajo a 0,85 solo en las corridas de experimento."
- S4 (project rule, CLAUDE.md exception 1): the Cribado may only discard; approval comes exclusively from a fresh Replay Nautilus. The new floor must never approve, rank or promote anything.

## Tasks

- T1 — S1-S4 — opt-in `screening_gates` PF floor applied only to the approximate financial prefilter; default absent = current behaviour and unchanged admission identity; Replay approval keeps `fitness_targets.min_pf` — worker — commit: pending

## Log

- L1 (owner): selected "Solo para estas pruebas".
