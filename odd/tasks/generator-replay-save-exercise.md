# Generator candidate Replay and save exercise
Exercise through the live API the two Generator paths never run for real: approved-candidate Replay Nautilus verdict and save. Program correctness only; no edge claims.

## Specs
S1. "detalle como haras lo que sigue pendiente" -> approved plan "vamos aprobado!!!": generate a candidate with permissive filters (test material, non-promotable), verify it is persisted with YAML/metrics.
S2. Fresh full-window Replay Nautilus of that candidate (no cache, SimulatedExchange fills), verdict persisted; audit by opening real trades against ticks.
S3. Save the approved candidate: expect robustness "unvalidated" / reason "no_receipt"; YAML written and loadable. A rejected-verdict candidate must not be savable.
S4. Cleanup: test strategy disabled or removed. Any defect: reproducing test, fix, verify, deploy.

## Tasks
T1 [S1] done - parent: data check, permissive LLM run on a short window, inspect candidate. Commit: n/a unless defect.
T2 [S2] in_progress - parent: Replay via /api/nautilus/backtest/run (cache none, nautilus_trade_fill), promote, trade audit.
T3 [S3] pending - parent: save positive path, rejected negative path.
T4 [S4] pending - parent: cleanup, record evidence, deliver fixes if any.

## Log
L1. User: "detalle como haras lo que sigue pendiente"; then "vamos aprobado!!!".
L2. Explorer mwjgfb2m-h-zz3y: flow is classic LLM run -> generator_strategies id -> POST /api/nautilus/backtest/run -> POST /api/generator/strategies/{id}/promote {nautilus_run_id} -> POST /api/generator/strategies/{id}/save. Docs estimate ~1 h Replay per data day, so the window is shortened from the announced 14 days to 2 days (plumbing, not edge). No delete endpoint for saved YAML found; saved YAML keeps the LLM's enabled value. Constraints: no cache-hash surface edits, no campaign paths, no .env reads, no PnL-based ranking.
L3. Desktop aggTrades cover only 2026-01-01..2026-09-01 (244 days) although the Cribado cache covers to 2026-10-26: Replay after 2026-09-01 is impossible there until ticks are brought in (follow-up, not touched). Window chosen 2026-08-31..2026-09-01. Body: results/cache300_ckpt_2x150_4129023/independent_verification/generator_exercise_body_2d.json (permissive fitness_targets, capital 1000, leverage 1).
L4. T1: run llm_25346aa48ea1, openai/gpt-6.1-sol, 3 iterations, $0.097: iter1 fail_validate (syntactic, operator 'between'), iter2 fail_validate (fire_rate), iter3 pass -> generator_strategies id 14 long_5m_delta_high_participation, 2 Cribado trades, YAML+metrics+screening_evidence persisted (copy results/generator_exercise/candidate_14.yaml). replay-approval-preflight ready. TEST MATERIAL, non-promotable.
L5. T2 started: Replay naut_1794845271_e1652e (yaml of id 14, same window, capital 1000, leverage 1, fees 0.055/0.02, slippage 0.01, cache none, nautilus_trade_fill). Do NOT restart the backend while it runs: promote fails closed if the run is evicted.
L6. Replay naut_1794845271_e1652e done in 985.8 s (2 days; docs' ~1 h/day estimate did not hold here). Result: 0 trades, result_class EXPERIMENTAL, validation_status VALIDATED, gate_status untested. Finding A (defect at default-config level): every entry rejected `notional 78.67 USDT < required 100.10 USDT`: native lane quantizes qty to 0.001 BTC then enforces min_notional*1.001 (yaml_signal_strategy.py ~1978-2003); compat/Cribado lane books raw USDT notional without quantization by documented design (simulator.py JD-002 comment ~408-413), so fixed_usd 100 passes Cribado (2 trades) and can never trade in Replay at any BTC price. Web default is capital 1000 / leverage 1 / fixed_usd 100. Finding B (operational): fidelity_gates_summary.json in Desktop is 75 d old (limit 7 d) -> untested -> EXPERIMENTAL -> promote would 422 PROMOTION_RUN_NOT_VALIDATED. Re-running scripts/run_fidelity_gates.py in Desktop (job-25).
L7. Second candidate with fixed_usd 250: run llm_305fe9fa9d16 ($0.098, 3 iterations) -> generator_strategies id 18 long_5m_delta_volume_percentile, 2 Cribado trades, preflight ready. Waiting for gates before launching its Replay. Owner asked to decide the web default sizing (recommended 250). Do not change the compat simulator quantization without owner decision: it is a documented design choice and would shift every Cribado result.
