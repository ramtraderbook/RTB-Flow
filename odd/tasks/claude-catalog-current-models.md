# Claude catalog: current models only

Keep only the current Claude generation (Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5) and make Sonnet 5.5 the Anthropic default. Branch `chore/claude-catalog-current-models`.

## Specs

- S1 (user, verbatim): "Sí, por favor cambia a todos de estos modelos. Cambio el modelo perfecto a las últimas versiones y los anteriores borran todo el cuerpo. Punto seis cuatro punto cinco borra saca ya debiemos haber hecho desde antes.Sí, claro. Hablemos para andrópico, es decir para los modelos de Claudia."
- S2 (interpretation of S1, owner's own words above): for Claude models, the default becomes the latest version (Sonnet 5.5, recommended and approved), and the previous generations (4.6, 4.5 and older) are removed from the catalog and the selectors.
- S3 (context): current Claude lineup shown by the owner: Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5. Real runs on 2026-12-10 confirmed Sonnet 5.5, Opus 5.5 and Haiku 5.5 work in the Generator.

## Tasks

- T1 — S1-S3 — remove old Claude ids, set Sonnet 5.5 as default everywhere a Claude default lives, keep historical runs readable — worker — commit: see PR (753bc426, ea02a495, final commit)

## Log

- L1 (user, verbatim): S1 above.
