# Hallazgos de Cribado — primera tanda de 14 estrategias

## Conclusión

El primer Cribado real de 14 estrategias, sobre 39 días, produjo **0 candidatos operativos de 14**. La fuente es `results/batch_20260903T130558/`: las 14/14 ejecuciones fueron válidas, `flagged=[]` y todas tienen semántica **SCREENING**. SCREENING solo responde si se generan señales; no valida ni habilita promoción. PnL/WR no son evidencia y se omiten intencionadamente de este informe.

## Seis estrategias que emitieron señales: no son candidatas operativas

Las seis estrategias emitieron señales, pero sus propios YAML las declaran fixtures, diagnósticos o experimentos no promocionables:

| Estrategia | Declaración del YAML | Conclusión |
|---|---|---|
| `enginetest_a_vwap_long` | `Engine-test fixture (NOT an edge strategy)` — [`backend/signals/strategies/enginetest_a_vwap_long.yaml:3`](../backend/signals/strategies/enginetest_a_vwap_long.yaml#L3) | No es candidata operativa. |
| `enginetest_b_cvd_long` | `Engine-test fixture (NOT an edge strategy)` — [`backend/signals/strategies/enginetest_b_cvd_long.yaml:3`](../backend/signals/strategies/enginetest_b_cvd_long.yaml#L3) | No es candidata operativa. |
| `enginetest_c_rsi_long` | `Engine-test fixture (NOT an edge strategy)` — [`backend/signals/strategies/enginetest_c_rsi_long.yaml:3`](../backend/signals/strategies/enginetest_c_rsi_long.yaml#L3) | No es candidata operativa. |
| `05142026_test_generator_manual_vah_position_only` | `TEST DIAGNOSTICO: estrategia minima para verificar si generator/backtester emite trades con solo vah_1D_position == ABOVE en RANGE. No operar.` — [`backend/signals/strategies/05142026_test_generator_manual_vah_position_only.yaml:3`](../backend/signals/strategies/05142026_test_generator_manual_vah_position_only.yaml#L3) | No es candidata operativa. |
| `05152026_diagnostic_vwap_tap_fidelity` | `TEST FIDELITY: verifica que vwap_session_tap se activa correctamente en backtest con sim-time. Pre-fix de wall-clock leak (commit 4332ee0) este tap quedaba siempre activo o siempre inactivo. Post-fix debe disparar trades en momentos plausibles (cada vez que precio toca VWAP de sesion con cooldown de 180s). No operar — solo diagnostico.` — [`backend/signals/strategies/05152026_diagnostic_vwap_tap_fidelity.yaml:3`](../backend/signals/strategies/05152026_diagnostic_vwap_tap_fidelity.yaml#L3) | No es candidata operativa. |
| `l2_aggtrade_rsi_sensitivity_long` | `non-promotable, and not evidence of edge` — [`backend/signals/strategies/l2_aggtrade_rsi_sensitivity_long.yaml:3`](../backend/signals/strategies/l2_aggtrade_rsi_sensitivity_long.yaml#L3) | No es candidata operativa. |

## Ocho estrategias sin señales

Las siguientes estrategias produjeron cero señales:

- `p1b_vwap_session_reclaim_reference`
- `p2_cvd_hidden_divergence_reference`
- `p2b_cvd_confluence_reference`
- `p2c_profile_shape_p_reference`
- `p3_flow_confluence_reference`
- `vpin_toxicity_gate_scalp_long`
- `vpoc_4h_breakout_long`
- `vpoc_daily_breakout_weekly_vwap_long`

El veredicto ya asentado es que sus condiciones son sobre-restrictivas, no que falten datos.

## Evidencia de claves y cobertura

Los YAML actuales resuelven **16 claves distintas de condiciones requeridas** y **25 claves distintas de entrada en total** (`required + optional`); las salidas no agregan claves únicas. Las 25 claves están estructuralmente presentes en los 11.232 snapshots y cada una tuvo valores reales no-`None` al menos una vez.

Esto no equivale a que todas sean no-`None` en cada snapshot: 19 claves lo son siempre. Las seis claves de evento/estado son intermitentes:

| Clave | Valores no-`None` de 11.232 |
|---|---:|
| `cvd_divergence_hidden_1h` | 2.364 |
| `cvd_divergence_hidden_1h_strength` | 2.364 |
| `profile_shape_4h` | 11.190 |
| `vpoc_1D_position` | 11.214 |
| `vpoc_4h_position` | 11.194 |
| `vwap_session_reclaim` | 236 |

La resolución verificó los sufijos temporales como `indicator + '_' + timeframe`; no se limitó a inspeccionar nombres crudos sin sufijo.

## Distribuciones medidas independientemente

Las distribuciones siguientes cubren 11.232 snapshots de los 39 días:

| Indicador | Distribución |
|---|---|
| `vwap_weekly_position` | ABOVE: 5,642 (50.2315%); BELOW: 5,590 (49.7685%); sin otro/`None`. |
| `vpoc_4h_position` | ABOVE: 6,075 (54.0865%); BELOW: 5,119 (45.5751%); `None`: 38 (0.3383%). |
| `vpoc_1D_position` | ABOVE: 6,223 (55.4042%); BELOW: 4,991 (44.4355%); `None`: 18 (0.1603%). |
| `price_high_daily_breakout` | `True`: 2,525 (22.4804%); `False`: 8,707 (77.5196%). |
| `trades_15m_vol_divergence` | NEUTRAL: 11,187 (99.5994%); WHALE: 33 (0.2938%); RETAIL: 12 (0.1068%). |
| `vwap_session_reclaim` | `None`: 10,996 (97.8989%); LONG_RECLAIM: 129 (1.1485%); SHORT_RECLAIM: 107 (0.9526%). |

## Interpretación del resultado cero

En YAML v2.0 las condiciones requeridas se evalúan con AND. Exigir simultáneamente varios eventos independientemente infrecuentes compone probabilidades pequeñas y tiende a cero. Esta evidencia respalda el veredicto de condiciones sobre-restrictivas, no de datos ausentes.
