# Price identity integration and bounded memory verification
Baseline master753d7b902fdac1878750ae71a4c5bf52e5329695; work on feat/identity-memory-integration.
No production checkout/process/data access, cache invalidation, deployment or external market traffic.

## Specs
S1. "Qué haría: revisar su compatibilidad con master, conservar lo útil e integrarlo si pasa las verificaciones. No volver a programarlo desde cero."
S2. "Hay herramientas de diagnóstico existentes; no corresponde empezar otra investigación desde cero sin revisar sus resultados."
S3. "Qué haría: una medición acotada para identificar qué crece y después corregir esa causa."

## Tasks
T1 | S1 | done | parent integrates existing branch9b6a498 preserving history; isolated tests + independent verifier | merge8eb8b46 | Risk: item2 (private API peer guard), item3 (shared parser/WS contracts), item4 (generation/queue lifecycles).
T2 | S2,S3 | in_progress | parent reuses existing profiling functions with synthetic inputs in unique in-project scratch | evidence pending.
T3 | S3 | pending, conditional | fix only a reproduced current cause; otherwise record negative evidence and correct stale diagnosis documentation | no speculative source edits.
T4 | S1-S3 | pending | independent verification and local integration when checks pass | no deployment or production evidence claim.

## Log
L1. User request verbatim:
> trabaja en solucionar: ### A. Revisar la rama de identidad del precio — prioridad alta                                  
>                                                                                                   
>  Todavía no está integrada: feat/public-mark-source-identity.                                     
>                                                                                                   
>  Tiene cambios para identificar y validar de dónde viene el precio, junto con sus tests. Su       
>  registro indica verificación local anterior, pero eso no demuestra que esté lista para desplegar 
>  junto con los últimos cambios.                                                                   
>                                                                                                   
>  Qué haría: revisar su compatibilidad con master, conservar lo útil e integrarlo si pasa las      
>  verificaciones. No volver a programarlo desde cero.         y. E. Investigar el crecimiento de memoria — trabajo técnico útil                               
>                                                                                                   
>  El supervisor conserva el mecanismo que reinicia el backend cuando consume demasiada memoria.    
>  Eso es una protección, no una demostración de que desapareció la causa.                          
>                                                                                                   
>  Hay herramientas de diagnóstico existentes; no corresponde empezar otra investigación desde cero 
>  sin revisar sus resultados.                                                                      
>                                                                                                   
>  Qué haría: una medición acotada para identificar qué crece y después corregir esa causa.         
>  Evidencia: scripts/supervisor.py:176 y :4277.                                                    
>                                                                            yy

L2. Corrected initial premise before implementation: memory observations2405/2407/2414 and docs/archive/SUPERVISOR_12H_HEALTH_REPORT.md show original root causes already fixed: O(1) aggregator, append-only recorder shards, stacking key prune. Actual master code confirms. Stale supervisor comments are not evidence of a present leak. New bounded measurements must distinguish retained Python heap, transient peaks and allocator RSS; no whole-backend/12h conclusion from synthetic components.
L3. Identity branch9b6a498 contains accepted55975ba behavior/test unit plus tracking and DOM merge commits. Preserve history rather than rewrite2216imported lines. Its latest tracker supersedes historical failed attempts with independent85helper/42integration PASS, but integration must be rechecked on current master. Existing isolated tests use --noconftest, no plugin autoload/cache/bytecode, fake runtime imports. No public counterpart or proxy/authentication guarantees implied by loopback-only route.

L4. Parent127identity tests passed on merged tree. Independent verifier mw3lrow4-h-5zf8 PASS S1:127existing tests,129with proposed cross-shutdown regression;14cross-feature probes versus12baseline tests. Initial scratch collection errors and overly specific reason assertion corrected only in scratch harness; source unchanged. ASTdiff preservedP1shutdown/flush/UIhandlers. Merge committed preserving original branch history; production untouched. NativeASSESS high item2, RDDoff, independent verifier satisfied. Follow-up test-only regression will pin interaction. T1complete, T2active.

L5. Measurement preflight found a real diagnostic bug: benchmark_c sends wall-clock seconds to a detector that consumes event milliseconds and prunes by event time. Publicbenchmark regression RED1failed (229keys after360updates, incorrect timestamps), fix uses DAY_START_MS+simulatedelapsedms, GREEN19passed (benchmark+stackingprune+aggregator fidelity), no production algorithm changed. T2stillactive until actualbounded measurements complete. New test initial pytest temporary output used inherited defaulttmp; subsequent checks explicitly set in-project basetemp. T3 will correct stale diagnosis and record measured scope, not invent a production leak.
