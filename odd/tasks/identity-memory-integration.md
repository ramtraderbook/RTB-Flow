# Price identity integration and bounded memory verification
Baseline master753d7b902fdac1878750ae71a4c5bf52e5329695; work on feat/identity-memory-integration.
No production checkout/process/data access, cache invalidation, deployment or external market traffic.

## Specs
S1. "Qué haría: revisar su compatibilidad con master, conservar lo útil e integrarlo si pasa las verificaciones. No volver a programarlo desde cero."
S2. "Hay herramientas de diagnóstico existentes; no corresponde empezar otra investigación desde cero sin revisar sus resultados."
S3. "Qué haría: una medición acotada para identificar qué crece y después corregir esa causa."

## Tasks
T1 | S1 | done | parent integrates existing branch9b6a498 preserving history; isolated tests + independent verifier | merge8eb8b46 | Risk: item2 (private API peer guard), item3 (shared parser/WS contracts), item4 (generation/queue lifecycles).
T2 | S2,S3 | done | parent reuses existing profiling functions with synthetic inputs in unique in-project scratch | job6 exit0, bounded synthetic measurements below.
T3 | S3 | done for diagnostic clock bug and documentation; production leak NOT established | profile fix68ba079, regression and comment corrections | residual HF allocation cost remains explicitly outside a completed root-leak claim.
T4 | S1-S3 | done for verified code/diagnostic integration | independent identityPASS +167parenttests + supervisorASTparity; master fast-forward toff98db5 then metadata closure | no productionmemory certification/deployment.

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

L6. Bounded measurement runner reused existing profiler functions at68ba079 in unique in-project tmp/identity-memory-xulvtz9o. No service, process attach or real data. Initial job5 exited1 BEFORE measurement: blanket connect denial blocked Windows asyncio self-pipe. Corrected diagnostic initialization creates that private event-loop channel before denying subsequent connections; job6 exited0 after38.08s. No timeout/production intervention. Raw summary.json, CSVs and runner retained in that scratch directory.
L7. Inputs/results (not full-backend proof): aggregator300000trades, traced retention0.01MB and RSSdelta0.05MB; stacking2simulatedh at2updates/s×4levels,14400updates completed, max341executionkeys/last292, RSSdelta0.34MB. L2diff2000-row measured flush with prior0/12000/24000/36000/48000rows: tracemallocpeak8.5/8.5/8.6/8.6/8.6MiB; afterGC8.2MiB. Checkpoints100levels,60-rowbatch,0/720/1440priorrows: peak2.7MiB flat. HF300-rowbatch,0/3600/7200priorrows: peak3.7/6.8/9.1MiB; afterGC3.2/3.7/3.7MiB. PeakWSS335.8MiB includes growth-batch allocations; no claim wholeprocessRSSflat.
L8. HF is NOT sharded: depth_hf_recorder.py:395-398 reads/concats/sorts the daily file. This explains increasing transientflushcost, not proof of a current continuous leak. No speculative storage-format rewrite or hashedconsumer change. Remaining choices: a separate bounded HF optimization design and/or authorized long-running backend observation. Parent corrected previous blanketclaim that allrecorders were sharded. Supervisor stalecomments now say L2rootfixes shipped, HFcost remains, RSSrecycle is defense-in-depth; executablebehavior unchanged pending ASTproof. Currentmeasurements do not replace12hoperational validation.
L9. Durable cross-feature regression from independent verifier appended to test_mark_source_integration.py; parent129passed exit0 (original127+2shutdown/cancel interactions). Profiler regression is Windows-only because existing RSS profiler usesctypes.WinDLL. No meaningfulRED for imported unchangedbehavior or comments; existing127/129 verification reused, diagnosticbehavior had observedRED1→GREEN19.

L10. Final parent checks:129identity tests passed (no conftest/plugin autoload/cache/bytecode);38profiling/stacking/aggregator/determinism/supervisor tests passed in isolatedcwd with syntheticcredentials and explicit basetemp. Total167distinct parent tests, plus earlier independent cross-feature verification. Supervisor AST equality (docstrings removed) against68ba079 passed; no executable supervisorchange. git diffcheck clean. Existing pytest-asyncio default-loop-scope warning, no skips/failures in finalchecks. Original profilerRED and failed scratchbootstrap remain disclosed above; no fullsuite/build/livevalidation.
L11. Assessment: identity merge high item2 → independentPASS; profilerfix selfverification19green. Final test/doc slice nativehigh by supervisorpath but actualriskmedium/selfverification; reviewDuetrue and exact continuation relayed without execution becauseRDDoff. No source behavior follows from that metadata. Workunits preserve original55975ba/branchhistory, merge8eb8b46; profiler68ba079; subsequent test/doc additions stay below400authoredlines. Pending only localmasterintegration and bookkeeping; no productiondeployment or externalpubliccounterpart changes.

L12. Localmaster fast-forward753d7b9→ff98db5 observed; source tree matches verified feature, clean. No remaining local branches unmerged at this checkpoint. Production worktree still9b6a498 on feat/public-mark-source-identity; original integration worktree39ba45a unchanged. Final tracker closure committed on feature and fast-forwarded separately. No push, deployment, restart, cacheinvalidations or realdata changes. Authorized implementation and boundeddiagnosis complete; do NOT label allmemoryproblems solved. Remaining operator decision: authorize longer whole-backend observation and/or separately scope HF allocation optimization; neither is replaced by current synthetic evidence. Risk:item2(privatepeer guard),item4(generation/queue lifecycle); independent proof recorded above.
