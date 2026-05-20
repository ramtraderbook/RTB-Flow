# Proposal — Lote 4a: port VWAP + PriceLevels + Footprint to Nautilus Actors

**Change name:** `port-lote-4a-vwap-pricelevels-footprint`
**Phase:** Fase 2, Lote 4a (3 indicadores)
**Artifact store:** hybrid
**Worktree (write):** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` · branch `migrate/nautilus`
**Master (read-only):** `C:\Users\ramir\Desktop\RTB-Flow-v1.0`

---

## 1. Intent

### Problema

La migración a NautilusTrader avanza indicador por indicador. Tras Lote 3 (Order Flow
detectors: Imbalance, Absorption, Trapped, Sweep), faltan los indicadores de **price/levels**
que dan contexto estructural a las estrategias y, crucialmente, son la base de
`level_rejection` (diferido). Sin estos, ninguna estrategia que use VWAP de sesión, niveles
high/low por período, o el footprint VPOC/VAH/VAL puede backtestearse sobre el motor Nautilus.

### Por qué ahora

Lote 3 dejó probado el patrón de Actor standalone con seed de klines y bar-close (absorption)
y el patrón tick-driven con throttle sim-time (sweep). Los 3 indicadores de Lote 4a encajan
**exactamente** en patrones ya probados — no introducen mecánica nueva salvo el payload
anidado de footprint. Es el momento de menor riesgo para portarlos: la infra de seed +
bar-type + RegistryAdapter ya existe y está validada con 75/75 suite.

### Cómo se ve el éxito

- Los 3 Actors publican TODOS sus keys con parity byte-exact (synthetic) y `< 1e-9` (real-day
  2026-03-10) contra el calculador master alimentado con los mismos datos.
- `git diff master -- backend/` vacío (master intacto; toda escritura va a `backend_nautilus/`).
- Footprint VPOC/VAH/VAL + estructura per-price (`profile` = `list[dict]`) con parity
  element-wise.
- VWAP std bands + PriceLevels period levels (seeded) con parity.
- Suite completa verde, incluyendo re-runs de los 3 nuevos Actors.

---

## 2. Scope

### In-scope (3 indicadores)

1. **VWAP** — `backend/indicators/general/vwap.py` (228L). Clase `VWAPMultiPeriod` +
   `_VwapTapTracker`. VWAP de sesión (reset diario), VWAP 1m/6m/1y desde klines diarios,
   bandas std de sesión, taps sobre los 5 niveles de sesión. `initialize_from_klines`,
   `update_trade`, `on_daily_close`, `get_indicators`.
2. **PriceLevels** — `backend/indicators/general/price_levels.py` (444L). Clase
   `PriceLevelTracker` (+ `_BreakoutTracker`, `_TapTracker`). 6 períodos (daily/weekly/
   monthly/quarterly/semiannual/annual). high/low por período, prev high/low, range,
   position pct, taps, breakout state machine confirmado en bar-close.
   `initialize_from_klines(period)`, `update(price, ts_ms)`, `get_breakout_indicators(ts_ms)`,
   `on_bar_close(tf, close, high, low, ts)`.
3. **Footprint** — `backend/indicators/orderflow/footprint.py` (629L). Clase
   `FootprintCalculator` (+ `NakedVPOCTracker` interno). Volume profile por barra: per-price
   bid/ask, VPOC/VAH/VAL (value area 70%), single prints, high/low vol nodes, dominant_side.
   `add_trade`, `open_period`, `close_period`, `seed_live_bar_from_klines`,
   `get_all_indicators`, `get_live_indicators`, `get_current_vpoc`.

### Out-of-scope (DIFERIDO a Lote 4b)

- **volume_profile** (981L) — seed multi-source (1d / 1h / trade_based 4h/1D/1W) + naked VPOC
  cross-TF. Es el más complejo. Provee `naked_vpoc` que necesita `level_rejection`.
- **vwap_multiperiod** (568L) — anchors daily/weekly/monthly/semiannual/annual; calculador
  DISTINTO del `vwap.py` de este lote (ver Decisión D0).

### Explícitamente fuera

- `level_rejection` — bloqueado hasta 4b (necesita `naked_vpoc` de volume_profile).
- Cualquier cambio en master (`backend/`). Solo lectura.
- Live/forward wiring (este lote es solo backtest Nautilus; live se aborda en su fase).
- `get_live_indicators` / `get_current_vpoc` / panel UI — se portan los métodos para no
  romper el calculador, pero la verificación de parity se centra en `get_all_indicators`
  (lo que consume el signal engine). Los live se cubren como best-effort.

---

## 3. Approach

### D0 — Aclaración: `vwap.py` ≠ `vwap_multiperiod.py`

El explore original (id 1050) etiquetó mal `vwap.py`. La realidad confirmada leyendo el
fuente: `vwap.py` tiene UNA clase `VWAPMultiPeriod` que cubre sesión + 1m/6m/1y. El
`vwap_multiperiod.py` (4b) es otro calculador con anchors. **Lote 4a porta `vwap.py`
completo; no toca `vwap_multiperiod.py`.** Esto evita el riesgo de confundir keys solapadas
(ambos publican `vwap_*` con sufijos distintos — coexisten sin colisión).

### D1 — Granularidad de Actor (uno por indicador)

| Indicador | Base class | Razón |
|---|---|---|
| **VWAP** | **standalone `Actor`** | El reset diario de sesión es INTERNO (comparación `now.date()` dentro de `update_trade`). NO necesita el reset scheduling de `BaseAccumulatorActor` (ese maneja daily/weekly/quarterly via timers para CVD/Delta). Replicar el reset interno preserva parity exacto sin timers redundantes. Seed de klines 1D al `on_start`. Patrón = absorption (standalone + seed). |
| **PriceLevels** | **standalone `Actor`** | El rollover de período es INTERNO (`_current_period_start` comparado en `update`). Como VWAP, no encaja en el reset scheduler. Seed de klines per-período al `on_start`. tick-driven (`update` + `get_breakout_indicators` en `on_trade_tick`) + bar-driven (`on_bar_close` en `on_bar`). |
| **Footprint** | **standalone `Actor`** | Patrón idéntico a absorption: `add_trade` en `on_trade_tick`, `open_period`/`close_period` en `on_bar`, seed en `on_start`. El agregador (Nautilus Bar) es la autoridad del cambio de período. |

**Decisión global:** los 3 son standalone `Actor`, NO `BaseAccumulatorActor`. Ninguno usa el
patrón daily/weekly/quarterly-timer de CVD. Sus resets son boundary-internos y se preservan
verbatim del calculador. Esto es CLAVE para fidelity: replicar el reset en el Actor (con
timers) en vez de dejarlo en el calculador introduciría una segunda fuente de verdad y riesgo
de drift. Mantener el reset DENTRO del calculador copiado = parity por construcción.

### D2 — Warmup / seed design (por indicador)

Todos seedean leyendo klines parquet en `on_start` (patrón CVD `_seed_all_from_parquet`),
ANTES de que arranque el replay, respetando invariante **I-8**: solo seedean klines que
cierran ESTRICTAMENTE antes de `replay_start_ms` (evita doble conteo de la primera barra que
el replay va a cerrar).

| Indicador | Fuente de seed | Detalle |
|---|---|---|
| **VWAP** | klines 1m → agregadas a **1D** | `initialize_from_klines(klines_1d)` espera dicts con high/low/close/volume ordenados antiguo→reciente. Necesita ≥365 velas 1D para el deque 1y. Resample 1m→1D igual que CVD resamplea 1m→TF. La sesión intradiaria arranca vacía (se llena con trades del replay). |
| **PriceLevels** | klines 1m → agregadas a **1D** | 4 llamadas: `initialize_from_klines("annual", k[-365:])`, `("semiannual", k[-180:])`, `("monthly", k[-30:])`, `("weekly", k[-7:])`. quarterly y daily NO se seedean (master tampoco; se construyen live con los primeros trades). El seed setea high/low/period_start del período. |
| **Footprint** | klines 1m (raw, sin resample) | `seed_live_bar_from_klines(tf, klines_1m_del_periodo_actual)` por cada TF. Distribuye volumen de cada kline 1m proporcionalmente sobre bins de $10 entre low y high; fracción buy/sell de `taker_buy_base_vol/volume`. Solo klines del período activo del TF al momento del replay_start. Idempotente. Requiere `open_period` previo (abrir el bucket del período activo antes de seedear). |

**Nota sobre agregación 1m→1D:** master pedía klines 1D directo a la REST API. En backtest
Nautilus no hay REST; agregamos los 470 días de klines_1m a 1D (group by `open_time //
86400000`). El TP de VWAP usa `(high+low+close)/3` por vela 1D — el resample debe producir
high=max, low=min, close=last, volume=sum por día. Esto es determinístico y reproducible.

### D3 — Footprint payload (estructura anidada)

`get_all_indicators(tf)` publica 8 keys por TF, dos de ellas anidadas:
- `footprint_profile_{tf}` = `list[dict]` — cada dict: `{price, buy_vol, sell_vol, total_vol,
  trade_count, delta, buy_pct, sell_pct, share_pct, dominant_side, is_vpoc}`.
- `footprint_single_prints_{tf}` = `list[dict]` — `{from, to}`.
- `footprint_high_vol_nodes_{tf}` / `footprint_low_vol_nodes_{tf}` = `list[float]`.
- escalares: `footprint_vpoc_{tf}`, `footprint_vah_{tf}`, `footprint_val_{tf}`,
  `footprint_poc_delta_{tf}`.

**Cómo se publica:** igual que absorption — flat keys al `RegistryAdapter.set(key, val)`,
donde `val` puede ser `list[dict]`. El RegistryAdapter ya almacena valores arbitrarios. El
`FootprintSnapshot(NautilusData)` lleva `indicators: dict` con la estructura completa
(mismo molde que `AbsorptionSnapshot`).

**Cómo se testea parity:** element-wise sobre el `profile` ordenado por price. Para cada
nivel: igualar `price` exacto (son múltiplos de $10), `buy_vol`/`sell_vol` con `< 1e-9`,
`trade_count` exacto (int), `dominant_side` string exacto, `is_vpoc` bool exacto. VPOC/VAH/VAL
deben matchear byte-exact (son precios discretos del grid de $10 — no hay tolerancia de float,
deben ser idénticos). El algoritmo de value area (70%) es determinístico → mismo input, mismo
VAH/VAL.

### D4 — Referencia de parity (self-contained, sin OI-degenerate-bug)

Los 3 son self-contained: cada uno se valida contra su propio calculador master alimentado con
el MISMO stream. No hay dependencia de OI (el bug degenerado de Lote 2 no aplica). Dos datasets:
1. **Synthetic** — stream de trades + barras determinístico → parity byte-exact en TODOS los keys.
2. **Real-day 2026-03-10** — un día completo de aggTrades reales → parity `< 1e-9` en escalares,
   element-wise en estructuras anidadas. Footprint VPOC/VAH/VAL byte-exact.

El harness alimenta master-calc y Actor con la MISMA secuencia (trades en orden, bar-closes en
los boundaries correctos) y compara `get_all_indicators` / `get_indicators` /
`get_breakout_indicators` al final de cada barra cerrada.

### D5 — Desbloqueo parcial de level_rejection

Lote 4a entrega 2 de los 3 inputs de `level_rejection`: `vwap_session` (VWAP) +
`footprint VPOC/VAH/VAL` (Footprint). Falta `naked_vpoc`, que lo provee **volume_profile**
(Lote 4b), NO price_levels ni el `NakedVPOCTracker` interno de footprint (ese es para naked
VPOCs del footprint, distinto del de volume_profile que consume level_rejection). →
**`level_rejection` se porta DESPUÉS de 4b.** Documentado en carry-forward.

---

## 4. Risks

| # | Riesgo | Mitigación |
|---|---|---|
| R1 | **Agregación 1m→1D para seed introduce drift vs el 1D que master pedía a REST.** El VWAP 1y/6m/1m y los annual/semiannual levels dependen de la calidad del 1D agregado. | El test de parity alimenta AMBOS (master-calc y Actor) con el MISMO 1D agregado desde el mismo 1m parquet. El "ground truth" es el calculador master con ese input, no la REST API. Así parity es por construcción; lo que se valida es que el Actor no altere la lógica. Documentar que el seed es "klines-agregadas", no "REST 1D". |
| R2 | **Footprint payload anidado (`list[dict]`) rompe parity element-wise por orden o por floats.** | Ordenar `profile` por `price` antes de comparar (master ya lo hace en `_build_profile`). Comparar floats con `< 1e-9`, ints/strings/bools exacto. VPOC/VAH/VAL byte-exact (grid discreto). Test dedicado element-wise, no `dict ==`. |
| R3 | **Bar-close timing en PriceLevels.** `on_bar_close` necesita close/high/low de la barra cerrada en el TF de confirmación (5m/15m/1h según período). Si el Bar de Nautilus llega desalineado con el `update` tick-driven, el breakout SM puede confirmar en el tick equivocado. | Nautilus garantiza orden: trades (`on_trade_tick`) y barras (`on_bar`) llegan time-ordered. El Bar carga OHLC directo — no se necesita un OHLCV calculator separado (mejora sobre master, que leía `ohlcv.on_period_close`). Test con secuencia que cruza un boundary de breakout para validar confirmación en el bar-close correcto. |

---

## 5. Acceptance criteria

- Todos los keys byte-exact en synthetic, por indicador.
- `< 1e-9` en real-day (2026-03-10), por indicador.
- Footprint VPOC/VAH/VAL + estructura per-price parity element-wise.
- VWAP std bands parity.
- PriceLevels period levels (seeded) parity.
- `git diff master -- backend/` vacío.
- `< 5s` por Actor en el harness (o documentar límite del for-loop harness si aplica).

---

## 6. Carry-forward

- **Lote 4b:** volume_profile (981L) + vwap_multiperiod (568L) — los 2 pesados.
- **level_rejection:** después de 4b (necesita `naked_vpoc` de volume_profile).
- Mantener fallbacks `datetime.now()` defensivos como dead-paths para parity byte-exact.

---

## 7. Next recommended

`sdd-spec` + `sdd-design` en paralelo (spec = keys/criterios por indicador; design =
estructura de los 3 Actors, snapshots, seed harness, parity test layout).
