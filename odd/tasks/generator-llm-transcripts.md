# Generator LLM transcripts

Persist what each LLM call was asked, compactly and outside the main database, so the owner can audit what the models do. Branch `feat/generator-llm-transcripts`.

## Specs

- S1 (user, verbatim): "Deberíamos guardar para ver qué es lo que están haciendo los modelos, el elep y si están corriendo, tonteras o guardar. Estos bloques es demasiada carga, demasiados archivos y necesarios para el futuro. Cuál es tu recomendación?"
- S2 (user, verbatim, approving the recommendation): "Sí implementa incrementa lo mejor sin entorpecer al al programa sin dañarlo y sin. Sin hacer cosas innecesarias. La cuestión es encontrar. La solución es arreglar los problemas y hacer que todo fluya y trabaje perfectamente y alcanzar los objetivos del problema."
- S3 (approved recommendation): only the variable part per call (brief, activity target, rejection tally, feedback, added history, response); system prompt and catalog stay once per run (already stored with `system_prompt_sha256` and `catalog_snapshot`); one compressed file per run `logs/llm_transcripts/<run_id>.jsonl.gz` outside `rtbflow.db` (7.4 GB); ~3-5 KB per iteration; automatic retention (full transcripts for the last 90 days or the last 200 runs, whichever keeps more); readable from the Lab ("ver conversación" per iteration). Writing a transcript must never break or slow a run (fail-soft, off the hot path where possible).

## Tasks

- T1 — S1-S3 — transcript writer + hooks on designer/planner/repair/critic calls + retention + read API + Lab viewer + docs — worker — commit: PR #347 (`e2db4da5`)

## Log

- L1 (user, verbatim): S1 and S2 above.
- L2 (deploy + live check): PR #347 merged as e2db4da5; Desktop fast-forwarded; only Lab restarted. Real run llm_6fad175b7f69 (OpenAI gpt-6.1-sol, LLM critic, 2 iterations, $0.068): transcript `logs/llm_transcripts/llm_6fad175b7f69.jsonl.gz` 13.7 KB for 3 calls (designer x2, critic x1 returning `{"issues": []}`), per-call cost and tokens recorded, system prompt absent, the v2 user message carries "Screening window 41 days, min 10 trades → ≥0.24 trades/day" and the run rejection tally. API: 200 for the new run, 404 for older runs and for a traversal attempt. Real-test series before the feature: A Zen milestone $0.102, B budget stop $0.0076 (`budget_reservation_exhausted`), C OpenAI $0.065, D Anthropic Sonnet 5.5 $0.116; no candidate reached PF ≥ 1. Minor open item: `/api/generator/llm/runs/active` only tracks milestone runs (classic runs visible through `/runs/{id}/status`).
