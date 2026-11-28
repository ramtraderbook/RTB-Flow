# Cómo entregar este paquete a Codex / PI

El ZIP `RTB_FLOW_CACHE_HARDENING_Codex_PI.zip` incluye:

1. `RTB_FLOW_CACHE_BUILDER_HARDENING_SPEC.md` — **fuente de verdad operativa** para implementar hardening y rendimiento, con PR0–PR6, contratos inviolables, tests y métricas.
2. `AUDITORIA_CATALOGO_V4_CACHE_BUILDER_216.md` — inventario de los 216 proyectos del catálogo v4 (contiene v3), filtrado por relevancia para el cache builder. No confundir cribado de fichas con auditoría de código de los 216 repositorios.

## Recomendación

Pon ambos `.md` en el repositorio de RTB-Flow **dentro de una carpeta de documentación o instrucciones de la sesión** (por ejemplo `docs/research/`), sin tocar archivos de `data/`. Abre Codex/PI directamente en la raíz del checkout correcto. No es necesario compartir el enlace a este chat: el documento está redactado para ser autosuficiente y señalar los archivos que debe leer el agente.

Puedes iniciar con este mensaje:

> Lee `RTB_FLOW_CACHE_BUILDER_HARDENING_SPEC.md` y `AUDITORIA_CATALOGO_V4_CACHE_BUILDER_216.md`. Primero valida el commit, revisa `docs/OPERATIONS_RUNBOOK.md` y el código real actual, produce un diagnóstico y plan PR0→PR2 **sin modificar aún código o datos ni iniciar un build real**. Nunca alteres Data, bots, paper/live, los archivos brutos o cachés históricos. Cualquier propuesta de optimización debe conservar los contratos de fidelidad y demostrar paridad antes de cambiar el camino productivo. Devuélveme cuáles hipótesis confirmaste y qué pruebas faltan; una vez revisado, implementa por PRs aislados.

## Qué hacer después

Después de que el agente reporte su inventario y el plan, compárteme el **diff o informe de Codex/PI** para una revisión adversarial de fidelidad. Si compartes un enlace a una sesión que el sistema no pueda abrir, el informe o la transcripción exportada son alternativas adecuadas.

## Nota

La auditoría se realizó sobre `master` en commit `a94df45d7fa4fc91f9323354e9c14e9ebcc395e4` el 22 de noviembre de 2026; Codex/PI debe confirmar si tu rama ya es posterior.
