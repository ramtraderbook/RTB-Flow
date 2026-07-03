# Design — Paso 6 Robustness Module (Familia A)

Change: `paso6-robustness-familia-a`
Project: RTB-Flow-v1.0
Status: DESIGNED
Artifact store: hybrid (engram `sdd/paso6-robustness-familia-a/design` + this file)
Depends on: `proposal.md` (PROPOSED), exploration #2366 (verified seams)

---

## 0. Architectural stance (the one-paragraph HOW)

Familia A is a **pure, offline, deterministic post-processing library** living at
`backend_nautilus/analysis/`. It reads the three JSON artifacts the canonical engine
already writes (`trades.json` / `metrics.json` / `equity.json` from
`scripts/run_backtest_nautilus.py::_save_outputs()`, L574-609), computes five families of
robustness statistics with **numpy + Python stdlib only**, and writes a single
`robustness.json` next to its source artifacts. It imports NOTHING from
`indicators/`, `signals/`, or `depth/`, runs NO backtests, and touches NO sim-time
pipeline. Its only inviolable obligation is **determinism**: every RNG-using stat is fed
one seed, and that seed is echoed into the output so any run is byte-reproducible
(mirrors `backend/tests/test_backtest_determinism.py`).

Dependency rule (enforced by review, not tooling): the arrows point **inward only**.

```
scripts/run_robustness.py ─┐
backend_nautilus/api/       │→ runner.py ─→ stats/*.py ─→ contracts.py
  robustness_routes.py ─────┘        └────→ loader.py ──→ contracts.py
                                                              ▲
   (stats/*.py and loader.py depend ONLY on contracts.py + numpy + stdlib)
   (contracts.py depends on NOTHING but stdlib dataclasses)
   (NO module here imports from indicators/ signals/ depth/ backtest/)
```

---

## 1. Module layout

```
backend_nautilus/analysis/
├── __init__.py            # empty; marks package
├── contracts.py           # A1 — dataclasses: report shape + parsed input models
├── loader.py              # A1 — read+validate trades.json/metrics.json/equity.json → dataclasses
├── returns.py             # A1 — the ONE returns convention (mirrors metrics.py:128)
├── stats/
│   ├── __init__.py
│   ├── bootstrap.py       # A2 — seeded CI on PnL & max drawdown
│   ├── montecarlo.py      # A3 — trade-order permutation null distribution
│   ├── dsr.py             # A4 — Deflated / Probabilistic Sharpe (math.erf CDF)
│   ├── whatif.py          # A5 — trade-level what-if scenarios (deterministic, no RNG)
│   └── pbo.py             # A6 — PBO / CSCV combinatorial + insufficient-data guard
└── runner.py              # A7 — orchestrator: loader → stats → RobustnessReport → dict

scripts/run_robustness.py          # A7 — argparse CLI (mirrors run_backtest_nautilus.py)
backend_nautilus/api/
    robustness_routes.py           # A8 — launch/poll/result routes (mirrors backtest_routes.py)
backend_nautilus/tests/
    test_robustness_determinism.py # mirrors test_backtest_determinism.py
    test_robustness_loader.py      # loader schema + edge cases
    test_robustness_stats.py       # per-stat unit tests on synthetic + a real results/ dir
    fixtures/robustness_min_run/   # a tiny frozen trades/metrics/equity triple for CI
```

**Why `returns.py` is split out of `stats/`:** every stat that needs a returns series
(bootstrap, montecarlo, dsr, pbo) must consume the SAME definition
(`pnl_net / initial_capital`, `ddof=1`, `sharpe * sqrt(250)` — `metrics.py:128,132,138`).
Centralizing it in one 30-line module guarantees Familia A never invents a second returns
definition, per proposal §2.

**Purity contract for `stats/*.py`:** each stat module exposes ONE top-level function that
takes plain inputs (`list[Trade]` or `np.ndarray` of returns, plus a
`numpy.random.Generator` and scalar params) and returns a plain result dataclass. No file
I/O, no global state, no `datetime.now()`, no reading from the registry. This makes every
stat independently unit-testable and trivially deterministic.

---

## 2. Data contracts (`contracts.py`)

### 2a. Input models (parsed by `loader.py`)

The loader parses the raw JSON into typed dataclasses so stats never touch dict keys
directly. Fields mirror the verified schemas (exploration #2366).

Note: `spec.md` (Artifact Loader requirement) is authoritative on the full `Trade`
field list — this block mirrors it, not the other way around.

```python
@dataclass(frozen=True)
class Trade:
    id: int
    strategy_name: str
    direction: str            # "long" | "short"
    entry_time: int           # ms
    exit_time: int            # ms
    entry_price: float
    exit_price: float
    exit_reason: str
    pnl_gross: float
    pnl_net: float            # ← the field returns are built from
    pnl_pct: float
    duration_seconds: float | None
    max_favorable: float | None
    max_adverse: float | None
    convergence_score: int
    market_mode: str
    position_size_usdt: float
    leverage: int
    entry_fee: float
    exit_fee: float
    is_partial: bool
    # Tolerant parse: unknown keys ignored; missing optional → None.

@dataclass(frozen=True)
class EquityPoint:
    trade_id: int
    timestamp: int            # ms
    equity: float
    peak: float
    drawdown_pct: float
    pnl_net: float

@dataclass(frozen=True)
class RunInputs:
    trades: list[Trade]
    equity: list[EquityPoint]
    initial_capital: float    # from metrics.json["capital"] (metrics.py save L601)
    strategy: str             # metrics.json["strategy"]
    date_from: str
    date_to: str
    source_dir: str           # absolute path of the results/nautilus_*/ dir
    metrics: dict             # raw metrics.json, kept for echo / cross-checks
```

`initial_capital` resolution order: `metrics.json["capital"]` (written at
`run_backtest_nautilus.py:601`) → else `--capital` CLI override → else hard error. There is
NO per-trade `initial_capital` (exploration #2366), so this is a run-level scalar.

### 2b. Output model — `RobustnessReport`

Familia-A-only shape (aligns to plan §8 `report.json` contract but drops the `wfo` block —
Familia B territory). One frozen dataclass tree; sub-blocks are their own dataclasses.

```python
@dataclass(frozen=True)
class RunIdentity:
    strategy: str
    date_from: str
    date_to: str
    source_dir: str
    n_trades: int
    initial_capital: float
    observed_sharpe: float          # recomputed via returns.py, NOT read from metrics.json
    observed_pnl_net: float

@dataclass(frozen=True)
class BootstrapBlock:
    n_resamples: int
    pnl_ci_low: float; pnl_ci_high: float           # 2.5 / 97.5 pct
    maxdd_ci_low: float; maxdd_ci_high: float
    pnl_median: float; sharpe_ci_low: float; sharpe_ci_high: float

@dataclass(frozen=True)
class MonteCarloBlock:
    n_permutations: int
    method: str                     # "trade_order_permutation"
    null_sharpe_mean: float; null_sharpe_std: float
    observed_sharpe: float
    percentile_rank: float          # observed vs null, 0..100
    p_value: float                  # fraction of null ≥ observed
    maxdd_p95: float; maxdd_p99: float   # tail DD from permuted equity paths

@dataclass(frozen=True)
class OverfitStats:                 # DSR + PBO under one roof
    n_trials: int                   # ECHOED user input, never defaulted
    sharpe: float
    skew: float; kurtosis: float
    dsr: float                      # Deflated Sharpe Ratio (probability, 0..1)
    psr_benchmark: float            # SR* threshold used
    pbo: float | None               # None when insufficient data
    pbo_status: str                 # "computed" | "insufficient_data"
    pbo_n_splits: int | None

@dataclass(frozen=True)
class WhatIfBlock:
    baseline_pnl_net: float
    ex_worst_trade_pnl: float
    ex_best_trade_pnl: float
    ex_top3_winners_pnl: float
    high_fee_pnl: float             # fees x fee_multiplier
    high_fee_multiplier: float
    missed_signal_pnl: float        # drop a deterministic 10% of trades by index stride
    missed_fraction: float

@dataclass(frozen=True)
class RobustnessReport:
    schema_version: str             # "familia_a/1"
    seed: int                       # ECHOED
    generated_at: str               # ISO8601 — metadata only, NOT used in any computation
    run: RunIdentity
    bootstrap: BootstrapBlock
    montecarlo: MonteCarloBlock
    overfit_stats: OverfitStats
    whatif: WhatIfBlock
```

### 2c. Serialization

```python
import dataclasses, json
report_dict = dataclasses.asdict(report)          # nested dataclasses → nested dicts
json.dump(report_dict, fh, indent=2, sort_keys=True, default=str)
```

- `asdict` recurses the whole tree → plain dict of primitives.
- `sort_keys=True` is the determinism anchor (mirrors the existing determinism test).
- `default=str` mirrors `_save_outputs` (L592) for any stray non-serializable (e.g. numpy
  scalars are cast; but stats MUST cast `np.float64 → float` before building the dataclass
  so the JSON has bare numbers, not `"np.float64(..)"` strings — see §4).
- `generated_at` is the ONLY non-deterministic field; the determinism test compares
  `json.dumps` with that key removed (or the report is built with a fixed clock in tests).
  Decision: the determinism test strips `generated_at` before byte-comparison — cheaper and
  clearer than injecting a fake clock.

---

## 3. Loader (`loader.py`)

```python
def load_run(source_dir: str, capital_override: float | None = None) -> RunInputs
```

- Reads the three files with `json.load`; raises `RobustnessInputError` (a local
  exception, not a framework one) with an actionable message if a file is missing or
  malformed. A `results/` dir that has `trades.json` but no `metrics.json` is a hard error.
- Tolerant field parsing: iterate known dataclass fields, `.get(key)` from each raw dict,
  ignore extra keys (trade schema has ~21 keys; we bind ~15). This makes the loader robust
  to engine metadata additions.
- Sorts trades by `entry_time` then `id` to guarantee a **canonical input order** — the
  Monte Carlo permutation and PBO splits must start from a deterministic baseline
  regardless of how the JSON happened to be ordered on disk.
- Empty-trades guard: `n_trades == 0` → the runner emits a report where every stat block is
  a well-formed "insufficient_data" shell (status strings, `None` numerics), never a crash.

---

## 4. Stat algorithms (design level)

All returns come from `returns.py::trade_returns(trades, initial_capital) -> np.ndarray`
= `np.array([t.pnl_net / initial_capital for t in trades], dtype=float)` — the exact
`metrics.py:128` series. Sharpe helper reuses `ddof=1` + `* sqrt(250)` (`metrics.py:132,138`).

**Numpy→python casting rule (determinism-critical):** every numeric that lands in a
dataclass is wrapped `float(x)` / `int(x)`. numpy scalars stringify unpredictably across
versions under `default=str`; bare Python floats format identically. This is a hard rule
for all five stats.

### 4a. Bootstrap (`bootstrap.py`) — A2

- **Method:** i.i.d. bootstrap over the per-trade returns vector. For each of
  `n_resamples` (default 10_000) draws, `rng.integers(0, n, size=n)` indexes with
  replacement, then recompute PnL sum and the Sharpe of that resample.
- **Drawdown CI:** for each resample, rebuild an equity path by cumulative-summing the
  resampled per-trade `pnl_net` from `initial_capital`, compute max drawdown %
  (`(peak - equity)/peak` running max), collect the distribution.
- **CI:** `np.percentile(dist, [2.5, 97.5])` for a 95% band; median = `np.percentile(50)`.
- **Determinism:** the single `rng` is passed in; `np.percentile` with default
  linear interpolation is deterministic given a fixed sample.
- **Guard:** `n < 2` → block filled with observed value as a degenerate point (low==high).

### 4b. Monte Carlo (`montecarlo.py`) — A3

- **Permutation strategy:** shuffle **trade ORDER** (not returns values) — `rng.permutation(n)`
  reindexes the returns/pnl vector. This is the "defensible half" of MCPT per proposal §4b:
  it tests whether the equity *path shape* (drawdown sequencing, streak clustering) is a
  fluke of ordering, WITHOUT synthesizing fake price (which would break microstructure
  fidelity — that is Familia B).
- **Null distribution:** for each of `n_permutations` (default 10_000) shuffles, rebuild the
  cumulative equity path and record (i) the path's Sharpe and (ii) its max drawdown.
  Because Sharpe of a fixed return set is order-invariant, the **Sharpe null collapses to a
  point** — so the informative MC signal here is the **max-drawdown distribution** and the
  **terminal-path ordering statistics**. Decision: report `null_sharpe_*` for completeness
  (they document the invariance) but base the headline `p_value` / `percentile_rank` on the
  observed max-drawdown vs the permuted max-DD distribution: `p_value = mean(null_maxdd <=
  observed_maxdd)` (fraction of orderings that were at least as benign as reality). `maxdd_p95`
  / `maxdd_p99` expose the tail an unlucky ordering could have produced.
- **Rationale for keeping Sharpe fields:** they make the invariance explicit to a reader and
  prevent a future contributor from "fixing" MC to permute returns values (which would be a
  different, weaker test). A code comment states this.

### 4c. Deflated Sharpe Ratio (`dsr.py`) — A4

- **Formula choice — RECOMMENDED: full Bailey & López de Prado DSR with skew/kurtosis
  correction** (not Sharpe-only PSR). Justification: the whole product point of this block
  is to catch a strategy whose Sharpe is inflated by non-normal returns (a few fat outlier
  trades — exactly the RTB-Flow failure mode called out in the manual, "delayed momentum on
  a few trades"). The skew/kurtosis term is what distinguishes DSR from a naive
  significance test; dropping it would gut the block's value, and we already have skew/kurt
  cheaply from numpy moments.
- **Steps:**
  1. `SR = sharpe_per_trade` (non-annualized, per-observation) computed from the returns
     vector; `n = len(returns)`.
  2. `skew = m3/m2**1.5`, `kurt = m4/m2**2` (Fisher, so excess = kurt-3), via numpy central
     moments — no scipy.
  3. **Expected max Sharpe under the null** across `n_trials` independent trials (Bailey-LdP):
     `SR* = sqrt(Var_SR) * ((1-γ)·Z⁻¹(1 - 1/N) + γ·Z⁻¹(1 - 1/(N·e)))`, γ = Euler-Mascheroni,
     `Var_SR` estimated from trial dispersion (with only one observed track we use the
     analytic SR standard error `sqrt((1/(n-1)))` scaled — documented approximation, echoed
     as `psr_benchmark`).
  4. **PSR/DSR probability:** `DSR = Φ( ((SR - SR*) · sqrt(n-1)) / sqrt(1 - skew·SR +
     ((kurt-1)/4)·SR²) )` where `Φ` is the standard normal CDF via
     `0.5*(1 + math.erf(x / sqrt(2)))`.
- **CDF implementation:** `def _norm_cdf(x): return 0.5*(1.0 + math.erf(x / math.sqrt(2.0)))`
  and its inverse `Z⁻¹` via a rational approximation (Acklam/Beasley-Springer, ~1e-9 abs
  error, pure stdlib) — a ~25-line helper in `dsr.py`. No scipy.
- **n_trials:** REQUIRED positional to the function; the runner sources it from the mandatory
  `--n-trials` CLI arg. There is NO default (proposal §4a). Echoed into `OverfitStats.n_trials`.
- **Guard:** `n < 3` → `dsr=None`, status noted; `SR*` degenerate for `N==1` handled
  (Z⁻¹(0) → the formula reduces, documented).

### 4d. What-if (`whatif.py`) — A5

Fully deterministic (NO RNG). All scenarios are arithmetic over the trade list:

- **`ex_worst_trade` / `ex_best_trade`:** baseline PnL minus the single min/max `pnl_net`
  trade — "does the edge survive removing the luckiest/unluckiest fill?"
- **`ex_top3_winners`:** baseline minus the 3 largest positive `pnl_net` — concentration test.
- **`high_fee`:** recompute each trade's net as `pnl_gross - (entry_fee+exit_fee) *
  fee_multiplier` (default 1.5×), sum. Uses the per-trade fee fields already in the schema —
  no re-simulation.
- **`missed_signal`:** drop a deterministic stride of trades (every k-th by canonical order
  so ~10% are removed), recompute PnL — "what if we missed a slice of entries?" Deterministic
  index selection, no RNG, so it needs no seed.

### 4e. PBO / CSCV (`pbo.py`) — A6, sequenced LAST

- **Construction:** split the canonically-ordered per-trade returns into `S` equal
  contiguous sub-blocks (default `S=8`, even). Enumerate all `C(S, S/2)` ways to choose the
  IS half via `itertools.combinations`; the complement is OOS. For each split: pick the
  "best config" IS — but Familia A has ONE config (one strategy), so the CSCV degenerates.
  **Decision:** in the single-config Familia-A world, PBO is computed as the fraction of
  splits where the strategy's OOS rank/median performance falls in the lower half of its own
  IS-vs-OOS relative performance (a self-consistency overfit proxy), and this limitation is
  documented in a module docstring and in `pbo_status`. The full multi-config CSCV is a
  Familia B input (needs the optimizer's trial matrix). Familia A ships the machinery + guard.
- **Insufficient-data guard (proposal §5.6, resolved §6 below):** require
  `n_trades >= MIN_TRADES_FOR_PBO` (empirically set — see §6 decision) AND `S` sub-blocks
  each non-empty. If not met → `pbo=None`, `pbo_status="insufficient_data"`,
  `pbo_n_splits=None`. This is an explicit verdict, never a misleading number.
- **Combinatorics bound:** `C(8,4)=70` splits — trivial. If a future `S` is raised, cap at a
  documented max and note it; no risk at `S=8`.

---

## 5. Determinism strategy

1. **Single seed in, threaded everywhere.** `runner.run(inputs, seed, n_trials,
   n_resamples, n_permutations)` creates ONE `rng = numpy.random.default_rng(seed)` and
   passes the SAME `rng` object sequentially to `bootstrap` then `montecarlo` (the only two
   RNG consumers). Because they run in a fixed order on one generator, the stream is fully
   determined by `seed`. dsr/whatif/pbo are RNG-free.
   - Alternative considered & rejected: giving each stat its own
     `default_rng(seed)` (independent streams). Rejected because a single threaded generator
     is simpler to reason about and still byte-reproducible; documented so nobody "improves"
     it into per-stat seeds without updating the golden fixture.
2. **Seed echoed** into `RobustnessReport.seed` (proposal success-criterion 1).
3. **Determinism test** (`test_robustness_determinism.py`) mirrors
   `backend/tests/test_backtest_determinism.py`: run `runner.run(...)` twice with identical
   inputs+seed, `asdict` both, strip `generated_at`, assert
   `json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)` byte-for-byte. A second
   assertion runs against a real frozen `fixtures/robustness_min_run/` to catch schema drift.
4. **No wall-clock leaks:** the module NEVER calls `datetime.now()` inside a computation;
   the sole timestamp (`generated_at`) is metadata excluded from the determinism contract.

---

## 6. Resolved open questions (proposal §5) — firm decisions

| # | Question | DECISION |
|---|----------|----------|
| 1 | CLI single-dir vs batch | **Single `--input <results/nautilus_*/ dir>` per invocation.** Batch is a trivial shell/`for` loop later; not worth the arg surface now. |
| 2 | Where `report.json` lives | **`results/<run>/robustness.json`** written INTO the source dir (travels with the backtest it describes). `--output` overrides. Filename is `robustness.json`, not `report.json`, to avoid colliding with the engine's `report.txt` and to be self-describing. |
| 3 | Route file location | **`backend_nautilus/api/robustness_routes.py`** — the canonical engine owns analysis of its own artifacts; mirrors `backtest_routes.py` structure. |
| 4 | Pytest discovery tree | **`backend_nautilus/tests/`** under its own `pytest.ini` (root `pytest.ini` collects only `backend/tests`). |
| 5 | Fan chart component | **NEW `MonteCarloFanChart`** (deferred frontend). Recorded here so the later UI change knows `equity.json` is a list of dicts, not `[ts,equity]` tuples that `EquityCurveChart.tsx` expects. Not built in this change. |
| 6 | PBO min trade-count | **Empirical guard: `MIN_TRADES_FOR_PBO = 40`** (5 trades × 8 sub-blocks as a floor) as the DEFAULT, validated during A6 against the 104 local dirs before locking; below it → `pbo_status="insufficient_data"`. The constant lives in `pbo.py` and is overridable via runner param so the A6 empirical check can retune it without a code fork. |

---

## 7. CLI + API design

### 7a. CLI — `scripts/run_robustness.py` (A7)

argparse mirroring `run_backtest_nautilus.py` style (L99-249):

```
--input     PATH   (required)  results/nautilus_*/ source dir
--n-trials  INT    (required)  DSR/PBO deflation trial count — NO default (proposal §4a)
--seed      INT    default 42  seeded RNG, echoed into output
--n-resamples INT  default 10000  bootstrap draws
--n-permutations INT default 10000 Monte Carlo shuffles
--capital   FLOAT  optional   override initial_capital if metrics.json lacks it
--output    PATH   optional   default: <input>/robustness.json
--verbose   flag
```

Flow: `load_run(input) → runner.run(...) → asdict → json.dump(sort_keys, default=str)` →
print a short human summary (verdict-ish: observed Sharpe, DSR probability, MC p-value,
worst what-if delta) to stdout, exit 0. Missing/malformed input → nonzero exit +
`RobustnessInputError` message. `--n-trials` omitted → argparse error (honesty guard).

### 7b. API — `backend_nautilus/api/robustness_routes.py` (A8)

Mirror `backtest_routes.py` subprocess-worker pattern (POST /run L503, `subprocess.Popen`
L676 with `CREATE_NEW_PROCESS_GROUP` on Windows, GET status L749, GET result L863):

```
POST /api/robustness/run
  body: { source_dir, n_trials, seed?, n_resamples?, n_permutations?, capital? }
  → spawn: python scripts/run_robustness.py --input ... --n-trials ...
    via subprocess.Popen (same CREATE_NEW_PROCESS_GROUP flag on win32)
  → { job_id, status: "running" }

GET /api/robustness/status/{job_id}
  → { job_id, status: "running"|"done"|"error", returncode?, error? }

GET /api/robustness/result/{job_id}
  → the parsed robustness.json (or 404 until done)
```

- Reuse the same in-memory job dict + poll cadence the backtest routes use; do NOT invent a
  new job store. `n_trials` is REQUIRED in the POST body (mirrors the CLI honesty guard);
  its absence → 422.
- The route is registered but the frontend that consumes it is deferred (proposal §3); A8
  exists precisely to freeze the contract.

---

## 8. Ordering & dependencies for the tasks phase

```
A1 (contracts + loader + returns)   ← foundation; everything imports contracts
   │
   ├─ A2 bootstrap ─┐
   ├─ A3 montecarlo ┤  (A2..A6 are INDEPENDENT of each other; can land in any order,
   ├─ A4 dsr        ┤   but each depends ONLY on A1. Parallelizable in the tasks plan.)
   ├─ A5 whatif     ┤
   └─ A6 pbo ───────┘  (sequenced LAST by burden + the §6 empirical min-trade check)
   │
A7 (runner + CLI)   ← depends on A1..A6 (imports every stat + emits RobustnessReport)
   │
A8 (API routes)     ← depends on A7 (shells out to scripts/run_robustness.py)
```

- **Hard prerequisite:** A1 must land first — it defines the dataclasses and the returns
  series every stat consumes.
- **A2–A6 are peers:** each is a self-contained pure module depending only on A1. The tasks
  phase can slice them as independent work units. Recommended landing order A2→A3→A4→A5→A6
  (ascending complexity; A6 last so the empirical min-trade retune has all other stats to
  compare against).
- **A7 depends on A2–A6** (the orchestrator wires them). Do not start A7's report assembly
  until at least bootstrap+montecarlo+dsr+whatif exist; A7 can integrate A6 with the
  insufficient-data path as a no-op-friendly block.
- **A8 depends on A7** (it launches the CLI as a subprocess).
- The **determinism test** should be written alongside A7 (first point where a full report
  exists) and re-run in CI after every subsequent slice.

---

## 9. Risks & fidelity notes

1. **Fidelity — not applicable in the usual sense, and that is the point.** This module runs
   OUTSIDE the sim-time/wall-clock indicator/signal pipeline (proposal §2), so the
   `_now_ms()` / throttle-by-sim-time rules do not bind here. The ONLY inviolable rule that
   applies is **determinism**: seeded RNG + echoed seed + `sort_keys` JSON. Reaffirmed:
   zero imports from `indicators/`, `signals/`, `depth/`, `backtest/`; zero fresh backtests.
2. **n_trials honesty guard.** DSR/PBO deflate by trial count. There is no trials registry.
   `--n-trials` is REQUIRED (CLI argparse error / API 422 if absent) and echoed. NEVER
   default to 1 — a silent 1 yields a dishonestly inflated DSR (proposal §4a). This is the
   single most important product-correctness risk in the module.
3. **DSR single-track approximation.** With one observed backtest we approximate `Var_SR`
   analytically rather than from an empirical trial dispersion (which only Familia B's
   optimizer produces). The `psr_benchmark` is echoed so the number is auditable, and the
   docstring states the DSR is "conditioned on user-declared n_trials" until Familia B lands.
   Risk: over-interpreting DSR as a full multi-config deflation. Mitigated by documentation +
   the honesty of echoing inputs.
4. **PBO degeneracy with one config.** True CSCV needs a trial matrix; Familia A has one
   strategy, so PBO is a self-consistency proxy with an explicit `pbo_status`. Risk: reader
   assumes full PBO. Mitigated by the `insufficient_data`/status field and docstring; full
   PBO is a Familia B input.
5. **Monte Carlo Sharpe invariance.** Shuffling trade ORDER leaves the Sharpe of a fixed
   return set unchanged, so the MC headline is the max-drawdown/path distribution, not a
   Sharpe p-value. Risk: a contributor "fixes" MC to permute returns VALUES (a weaker,
   different test). Mitigated by a code comment and the retained `null_sharpe_*` fields that
   document the invariance intentionally.
6. **numpy scalar serialization.** `np.float64` under `default=str` can stringify as
   `"np.float64(..)"` on some numpy versions, breaking byte-identity. Mitigated by the hard
   `float()/int()` cast rule (§4) before any value enters a dataclass; enforced by the golden
   fixture in the determinism test.
7. **Windows subprocess parity.** A8 must pass `CREATE_NEW_PROCESS_GROUP` on win32 exactly as
   `backtest_routes.py:676` does, or job cancellation/cleanup diverges. Mirror, do not
   re-derive.

---

Module location (reaffirmed): `backend_nautilus/analysis/` — decoupled post-processing layer,
reads JSON artifacts only, numpy + stdlib only, deterministic by seed.
