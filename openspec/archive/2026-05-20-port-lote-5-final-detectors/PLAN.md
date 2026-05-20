# Plan consolidado — Fase 2 Lote 5 (port-lote-5-final-detectors)

**Consolidado (proposal+spec+design+tasks) escrito INLINE por el orquestador** — sub-agentes sin créditos (reset 5:10pm). Basado en explore (engram 1067).

## Scope
Portar **2 indicadores**: level_rejection + oi_signals. **liquidations DIFERIDO a forward** (sin data overlap: solo 3 días May 2026 vs ventana aggTrades Ene-Abr).

---

## PROPOSAL

### Indicadores
1. **LevelRejectionActor** (level_rejection.py 272L, S/M) — PRIMER indicador que consume output de otros. Lee del RegistryAdapter compartido: footprint VPOC/VAH/VAL + naked_vpoc_nearest (FootprintActor) + vwap_session (VWAPActor), arma reference_levels, los pasa al calc, llama `update(price, now_ts, passive_absorbed=False)` + `add_trade(trade)`. passive_absorbed siempre False (depth = Fase 5).
2. **OISignalsActor** (oi_signals.py 149L, S) — `on_period_close(tf, data, delta, price_open, price_close)` en bar close; data["oi"] vía OILookup (Lote 2), data["delta"] del DeltaActor (leer RegistryAdapter). `get_all_indicators(tf)` para publicar.

### Decisión cross-read
Mecanismo: **RegistryAdapter compartido**. El Actor consumidor lee las keys de los productores y las inyecta vía método del calc. En backtest single-thread Nautilus, registrar los consumidores DESPUÉS de los productores garantiza valores frescos (orden determinístico).

### Out of scope
liquidations (forward), depth confirmation de level_rejection (Fase 5).

---

## SPEC

### FRs LevelRejection
- FR-LR-1: Actor reúne reference_levels del RegistryAdapter (footprint vpoc/vah/val_{tf}, naked_vpoc_nearest, vwap keys) y los setea en el calc antes de update().
- FR-LR-2: add_trade(trade) con trade dict {price, quantity, is_buyer_maker, timestamp_ms}.
- FR-LR-3: update(price, now_ts=sim-time_s, passive_absorbed=False) con throttle ~5s sim-time.
- FR-LR-4: publica 6 keys: level_rejection_{long,short,level,type,watching,watch_type}.

### FRs OISignals
- FR-OI-1: on bar close, construye data={oi: OILookup.get(period_start), delta: registry delta_{tf}, ...}, llama on_period_close.
- FR-OI-2: publica oi_{longs,shorts}_{entering,exiting}_{tf} + squeeze/alignment/position keys (get_all_indicators).

### NFRs
- byte-exact synthetic; <1e-9 real-day (OI keys en [2026-02-13, 2026-03-10]); zero master changes; <5s/actor (o documentar).

### Scenarios
- LR: synthetic + real-day; proximidad→watching→rejection; TTL expiry; reference levels desde registry.
- OI: synthetic + real-day [2026-02-13+]; squeeze detection; longs/shorts entering/exiting; OI vía OILookup + delta vía registry.
- Cross-read: productor publica antes que consumidor lee (orden determinístico).

---

## DESIGN

### File layout
```
backend_nautilus/indicators/orderflow/level_rejection.py        (copia verbatim — sin backend imports, 0 edits esperados)
backend_nautilus/indicators/orderflow/level_rejection_actor.py
backend_nautilus/indicators/orderflow/oi_signals.py             (copia, 1 import edit TIMEFRAMES)
backend_nautilus/indicators/orderflow/oi_signals_actor.py
backend_nautilus/tests/test_level_rejection_parity.py
backend_nautilus/tests/test_oi_signals_parity.py
```

### LevelRejectionActor
- standalone. on_start: subscribe TradeTick + bar TFs.
- on_trade_tick: add_trade(sim-time dict); throttle 5s sim-time → reúne levels del RegistryAdapter, set en calc, update(price, now_ts_s, False), publica 6 keys.
- Reference levels: leer del RegistryAdapter las keys que el módulo viejo pasaba (footprint vpoc/vah/val_{tf}, naked_vpoc_nearest dict, vwap_weekly/session). Mapear exactamente leyendo cómo orderflow/module.py llama a level_rejection.update_reference_levels (buscar el método que setea _reference_levels).

### OISignalsActor
- standalone. on_bar close por TF: data = {oi: OILookup.get(period_start_ms), delta: registry.get(delta_{tf}), price_open, price_close}; on_period_close; publica get_all_indicators(tf).
- Reusa OILookup (Lote 2) + lee delta del RegistryAdapter (DeltaActor).

### A/B harness
- LR: old-calc y Actor reciben los MISMOS reference_levels (computados igual) + mismo stream. 6 keys byte-exact.
- OI: old-calc y Actor con MISMA OILookup + mismo delta. Keys byte-exact synthetic + real-day [2026-02-13+].

### Risks
- R1 cross-read ordering: consumidor registrado DESPUÉS de productores → assert valores frescos. Test dedicado.
- R2 reference_levels mapping: leer module.py para los keys exactos que level_rejection consume. Make-or-break.
- R3 OI window: parity solo [2026-02-13, 2026-03-10].

---

## TASKS

- [ ] T1: Copiar level_rejection.py + oi_signals.py verbatim; verify imports.
- [ ] T2: Leer orderflow/module.py — mapear EXACTO qué reference_levels recibe level_rejection (método + keys) y cómo se llama oi_signals.on_period_close (data dict shape).
- [ ] T3: Implementar OISignalsActor (bar-close, OILookup + delta del registry); test_oi_signals_parity.py (synthetic + real-day [2026-02-13+] + squeeze).
- [ ] T4: Implementar LevelRejectionActor (cross-read RegistryAdapter + add_trade + update 5s throttle); test_level_rejection_parity.py (synthetic + real-day + proximidad/watching/TTL + cross-read ordering).
- [ ] T5: closeout — git diff master vacío, suite GREEN, perf, checkboxes.

### Apply instructions
- PATH: cd worktree, absolutos, git rev-parse antes de commit, NUNCA master.
- Engram checkpoint por tarea (topic_key sdd/port-lote-5-final-detectors/apply-progress).
- Conventional commits, NO Co-Authored-By.
- T2 (mapping de module.py) es prerequisito de T3/T4 — el cross-read es el make-or-break.
