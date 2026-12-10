# Generator LLM transcripts

Persist what each LLM call was asked, compactly and outside the main database, so the owner can audit what the models do. Branch `feat/generator-llm-transcripts`.

## Specs

- S1 (user, verbatim): "Deberíamos guardar para ver qué es lo que están haciendo los modelos, el elep y si están corriendo, tonteras o guardar. Estos bloques es demasiada carga, demasiados archivos y necesarios para el futuro. Cuál es tu recomendación?"
- S2 (user, verbatim, approving the recommendation): "Sí implementa incrementa lo mejor sin entorpecer al al programa sin dañarlo y sin. Sin hacer cosas innecesarias. La cuestión es encontrar. La solución es arreglar los problemas y hacer que todo fluya y trabaje perfectamente y alcanzar los objetivos del problema."
- S3 (approved recommendation): only the variable part per call (brief, activity target, rejection tally, feedback, added history, response); system prompt and catalog stay once per run (already stored with `system_prompt_sha256` and `catalog_snapshot`); one compressed file per run `logs/llm_transcripts/<run_id>.jsonl.gz` outside `rtbflow.db` (7.4 GB); ~3-5 KB per iteration; automatic retention (full transcripts for the last 90 days or the last 200 runs, whichever keeps more); readable from the Lab ("ver conversación" per iteration). Writing a transcript must never break or slow a run (fail-soft, off the hot path where possible).

## Tasks

- T1 — S1-S3 — transcript writer + hooks on designer/planner/repair/critic calls + retention + read API + Lab viewer + docs — worker — commit: `8b8cac03`, `cf137888`, next commit

## Log

- L1 (user, verbatim): S1 and S2 above.
