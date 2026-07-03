# Design — Paso 6 Familia B: Walk-Forward Optimization SPIKE (fixed params)

**Change:** `paso6-wfo-spike`
**Phase:** Design (HOW — architectural)
**Status:** Draft for review
**Artifact store:** hybrid (engram `sdd/paso6-wfo-spike/design` + this file)
**Inputs:** proposal (`sdd/paso6-wfo-spike/proposal`), exploration (`sdd/paso6-wfo-spike/explore`), Familia A reuse (`loader.py`, `contracts.py`, `runner.py`).

---

## 0. Architecture approach & dependency rule

**Pattern:** the same **pure-core / orchestrator-shell** layering that Familia A already uses.
The statistical backbone is pure (no I/O, no RNG, deterministic date math), the expensive
side-effectful orchestration (subprocess replays) is isolated in one module, and the report is
a pure assembler. `scripts/run_wfo_nautilus.py` is the only entry point that wires them —
mirroring `scripts/run_robustness.py::main()` (`scripts/run_robustness.py:126-155`).

**Dependency direction (inward only, no cycles):**

```
purged_folds.py  ──▶ contracts.py (stdlib only)          [pure: datetime math]
report.py        ──▶ contracts.py                        [pure: assemble + verdict]
fold_runner.py   ──▶ purged_folds, contracts, loader.py  [side effects: subprocess + load_run]
run_wfo_nautilus.py (script) ──▶ all of the above        [CLI wiring only]
```

- `wfo/*` imports **only** `backend_nautilus.analysis.contracts`,
  `backend_nautilus.analysis.loader`, and its own siblings. It NEVER imports from
  `indicators/`, `signals/`, `depth/`, `backtest/`, or `run_backtest_nautilus.py` (the latter
  is invoked as a **subprocess**, never imported — `main()` has 19 `sys.exit` calls and heavy
  global side effects; exploration seam confirmed NOT importable).
- `contracts.py` and `loader.py` are **reused unchanged** from Familia A. `wfo/` adds new
  dataclasses to a **new file** `wfo/contracts.py` (see §2) so Familia A's frozen
  `RobustnessReport` contract is untouched — no shared-file churn, no risk to the just-merged
  Familia A tests.
- The numpy→python cast rule from `contracts.py:7-18` does **not** bind `wfo/` directly (WFO
  reads metrics that are already JSON-native floats from `metrics.json`), but we still apply
  `float()`/`int()` on every value entering a WFO dataclass, for the same byte-identity reason
  the determinism test needs (§7).

---

## 1. Module layout

```
backend_nautilus/analysis/wfo/
├── __init__.py          # exports: FoldSpec, FoldResult, WfoReport, generate_folds,
│                        #          run_fold, build_report ; SCHEMA_VERSION = "familia_b_wfo/1"
├── contracts.py         # NEW dataclasses: FoldSpec, SegmentMetrics, FoldResult, WfoRunIdentity,
│                        #          WfoReport ; WfoError(Exception). stdlib-only imports.
├── purged_folds.py      # B1 — pure datetime fold generator → list[FoldSpec]
├── fold_runner.py       # B2 — subprocess-per-segment orchestrator → FoldResult (uses loader)
└── report.py            # B3 — FoldResult[] → WfoReport (decay_pct, verdict)

scripts/
└── run_wfo_nautilus.py  # B4 — argparse CLI, dry-run, wall-time estimate, confirmation gate

backend_nautilus/tests/
├── test_wfo_folds.py    # B5 — fold-math determinism + purge/embargo invariant
├── test_wfo_runner.py   # B5 — MOCKED subprocess: argv construction + read-back guards
└── test_wfo_report.py   # B5 — decay_pct + verdict rules + JSON round-trip
```

Rationale for splitting `contracts.py` out of Familia A's file: Familia A's `contracts.py`
is `@dataclass(frozen=True)` and its determinism test asserts byte-identity on
`RobustnessReport`. Co-locating WFO dataclasses there would couple two independent contracts
in one file. A sibling `wfo/contracts.py` keeps the blast radius at zero.

---

## 2. Data contracts (`wfo/contracts.py`)

All `@dataclass(frozen=True)`. All fields are JSON-native (str / int / float / bool / None /
list). Serialization: `dataclasses.asdict(report)` →
`json.dump(d, fh, indent=2, sort_keys=True, default=str)` — **identical** to
`run_robustness.py:149-151`. `sort_keys=True` + `default=str` give byte-stable output.

```python
SCHEMA_VERSION = "familia_b_wfo/1"

class WfoError(Exception):
    """Raised on fidelity-guard violation or fold-config error. Never swallowed."""

@dataclass(frozen=True)
class FoldSpec:
    fold_id: int          # 0-based
    is_from: str          # "YYYY-MM-DD" inclusive
    is_to: str            # "YYYY-MM-DD" inclusive — ALREADY purge-trimmed
    oos_from: str         # "YYYY-MM-DD" inclusive
    oos_to: str           # "YYYY-MM-DD" inclusive
    purge_days: int       # echoed for audit
    embargo_days: int     # echoed for audit
    gap_days: int         # actual calendar gap between is_to and oos_from (audit)

@dataclass(frozen=True)
class SegmentMetrics:
    # Strict subset of metrics.json keys we trust for a verdict.
    total_pnl_pct: float
    total_pnl: float
    total_trades: int
    win_rate: float
    sharpe_ratio: float
    execution_mode: str       # read back — MUST be "nautilus_trade_fill"
    validation_status: str    # read back — MUST be "VALIDATED"
    source_dir: str           # abs path of the segment results dir (audit)

@dataclass(frozen=True)
class FoldResult:
    fold_id: int
    is_metrics: SegmentMetrics
    oos_metrics: SegmentMetrics
    decay_pct: float          # (oos - is)/abs(is) on the decay metric (§5)
    is_window: list[str]      # [is_from, is_to]
    oos_window: list[str]     # [oos_from, oos_to]
    gap_days: int

@dataclass(frozen=True)
class WfoRunIdentity:
    strategy: str
    date_from: str            # overall window start
    date_to: str              # overall window end
    k_folds: int
    is_days: int
    oos_days: int
    purge_days: int
    embargo_days: int
    anchored: bool            # False (rolling) — echoed to match full-6B contract

@dataclass(frozen=True)
class WfoReport:
    schema_version: str       # "familia_b_wfo/1"
    generated_at: str         # ISO8601 — metadata ONLY, never used in a calc
    run: WfoRunIdentity
    decay_metric: str         # "total_pnl_pct" (§5) — echoed so the number is self-describing
    folds: list[FoldResult]
    oos_profitable_count: int # folds with oos decay-metric > 0
    median_decay_pct: float
    verdict: str              # "PASS" | "WARNING" | "FAIL"
    dsr: None                 # ALWAYS null (documented) — see §5.3
```

### 2.1 Subset-of-6B proof

The full 6B `wfo` contract (`docs/PASO6_ROBUSTNESS_PLAN.md` §8) is a superset. This spike's
`wfo.json` is a **strict subset**: it omits `optuna_trials`, `best_params`, `param_grid`,
`dsr` (populated), and `mcpt_pvalue`. Every field emitted here (`folds[].is_metrics`,
`oos_metrics`, `decay_pct`, `oos_profitable_count`, `verdict`, `anchored`, per-fold purge/
embargo gaps) appears verbatim in the 6B shape. `dsr: null` is a placeholder key already in
the 6B contract, so 6B **extends** (fills trials + dsr + optimizer blocks) rather than
rewriting. `schema_version = "familia_b_wfo/1"` lets 6B bump to `/2` cleanly.

---

## 3. B1 — Purge/embargo date math (`wfo/purged_folds.py`)

**Signature (pure, deterministic, no I/O, no RNG):**

```python
def generate_folds(
    date_from: str, date_to: str, *,
    k_folds: int, is_days: int, oos_days: int,
    purge_days: int, embargo_days: int,
) -> list[FoldSpec]: ...
```

**Model.** Dates are inclusive calendar days (matching `run_backtest_nautilus.py --from/--to`,
`:105-111`). Work in `datetime.date` via `date.fromisoformat` + `timedelta(days=...)`. One
fold's **stride** (how far the window origin advances between folds) is `oos_days` — the
classic rolling walk-forward step, so each fold's OOS is the next unseen slice.

**Per-fold layout (rolling, `anchored=False`).** For fold `k` (0-based), let
`fold_origin = date_from + k * oos_days`:

```
IS_raw   = [fold_origin,                       fold_origin + is_days - 1]
IS_purged= [fold_origin,                       fold_origin + is_days - 1 - purge_days]
OOS      = [fold_origin + is_days + embargo_days,
            fold_origin + is_days + embargo_days + oos_days - 1]
gap_days = (oos_from - is_to_purged).days      # = purge_days + embargo_days + 1
```

- **Purge** trims the *tail* of IS (`is_to`) by `purge_days`, dropping the trades whose
  lookback-window indicators (VWAP, delta accumulators, percentiles) would still be
  "contaminated" by data adjacent to OOS.
- **Embargo** inserts `embargo_days` of *dead space* after purged IS before OOS starts, so
  OOS entry indicators cannot see IS-tail bars through their warmup window.

**Hard invariant (fidelity guard #3), asserted inside `generate_folds`:**

```python
assert is_to_purged + timedelta(days=embargo_days) < oos_from   # strict <
```

If violated → raise `WfoError(f"fold {k}: purge/embargo overlap ...")`. This is the
off-by-one that would leak IS into OOS — a **statistical fidelity break**, so it fails loud,
never warns. `gap_days` is stored in `FoldSpec` for the `wfo.json` audit trail.

**Bounds check.** The last fold's `oos_to` must be `<= date_to`. Compute
`required_span = (k_folds - 1) * oos_days + is_days + embargo_days + oos_days`. If
`date_from + required_span - 1 > date_to` → `WfoError` with the exact overflow, printed by the
CLI *before* any replay launches (cost guard synergy).

**Determinism.** Pure arithmetic on `date` objects; no `datetime.now()`, no RNG, no
dict-ordering dependence. Same args → identical `list[FoldSpec]` (byte-identical after
`asdict`). Unit-tested in §7.

---

## 4. B2 — Fresh-replay orchestration (`wfo/fold_runner.py`)

**Signature:**

```python
def run_fold(
    spec: FoldSpec, *, strategy: str, capital: float, leverage: int,
    slippage_pct: float, fees_pct: float, symbol: str,
    data_dir: str, strategies_dir: str, out_root: str,
    seconds_per_day: float = 161.0, timeout_safety: float = 3.0,
    python_exe: str = sys.executable,
) -> FoldResult: ...
```

Runs **two** subprocess replays (IS segment, then OOS segment), loads each via
`loader.load_run`, and assembles a `FoldResult`. Mirrors
`_run_compat_baseline_for_parity` (`scripts/run_backtest_nautilus.py:1031-1066`), swapping
the execution mode to the canonical one.

### 4.1 argv builder (single source of truth for the fidelity guard)

A dedicated private builder guarantees the two argv fidelity invariants in ONE place:

```python
def _build_replay_argv(python_exe, script_path, *, strategy, date_from, date_to,
                       capital, leverage, slippage_pct, fees_pct, symbol,
                       data_dir, strategies_dir, output_dir) -> list[str]:
    argv = [
        python_exe, script_path,
        "--strategy", strategy,
        "--from", date_from,
        "--to", date_to,
        "--mode", "precise",
        "--capital", str(capital),
        "--leverage", str(leverage),
        "--slippage-pct", str(slippage_pct),
        "--fees-pct", str(fees_pct),
        "--symbol", symbol,
        "--data-dir", data_dir,
        "--strategies-dir", strategies_dir,
        "--output", output_dir,
        "--execution-mode", "nautilus_trade_fill",   # canonical, hard-coded
    ]
    # GUARD #1a — argv builder can NEVER emit the cache flag.
    assert "--use-nautilus-cache" not in argv
    assert "nautilus_trade_fill" in argv and "compat_fixed_slippage" not in argv
    return argv
```

`script_path` resolves to the absolute path of `scripts/run_backtest_nautilus.py`. The cache
flag is not a parameter of this builder at all — it *cannot* be injected. `--planner-mode`
is likewise never passed, so the warn escape hatch (`:1334`) can only be reached if the
subprocess self-classifies WARNING, which guard #2 (§4.3) catches on read-back.

### 4.2 Segment output dir naming

```
out_root = results/wfo_<run_id>/            # run_id = f"{strategy}_{date_from}_{date_to}_k{k}"
                                            #   sanitized (dashes ok, no path seps)
  fold_0_is/   trades.json metrics.json equity.json report.txt
  fold_0_oos/
  fold_1_is/  ...
```

`run_fold` creates `results/wfo_<run_id>/fold_<k>_is/` and `.../fold_<k>_oos/` with
`os.makedirs(..., exist_ok=True)` and passes each as `--output`. Deterministic, greppable,
and re-runnable (a re-run overwrites the same fold dir).

### 4.3 Timeout scaling + read-back guard

```python
seg_days = (date.fromisoformat(seg_to) - date.fromisoformat(seg_from)).days + 1
timeout_s = seg_days * seconds_per_day * timeout_safety   # 161 s/day baseline × 3× safety
result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s)
if result.returncode != 0:
    raise WfoError(f"fold {k} {is|oos} replay failed rc={rc}: {stderr[-1000:]}")

run_inputs = load_run(output_dir, capital_override=capital)     # REUSE Familia A loader
m = run_inputs.metrics

# GUARD #2 — post-run read-back, HARD FAIL (fidelity guard #2 from proposal §4)
if m.get("execution_mode") != "nautilus_trade_fill":
    raise WfoError(f"fold {k} {seg}: execution_mode={m.get('execution_mode')!r} "
                   f"— refusing Cribado/compat PnL in a WFO verdict")
if m.get("validation_status") != "VALIDATED":
    raise WfoError(f"fold {k} {seg}: validation_status={m.get('validation_status')!r} "
                   f"— warn/blocked run must not feed a WFO verdict")
```

- `execution_mode` is written by `_save_outputs` (`:598`); `validation_status` by
  `_annotate_result_class` (`:1553` / `:1981`). Both live in the segment's `metrics.json`,
  read via the Familia A loader (which surfaces the raw dict as `RunInputs.metrics`,
  `loader.py:133`). No new reader code.
- `SegmentMetrics` is built with explicit `float()`/`int()` casts on
  `total_pnl_pct/total_pnl/win_rate/sharpe_ratio/total_trades` (numpy-scalar JSON hazard,
  `contracts.py:7-18`), even though these arrive JSON-native — belt-and-suspenders for
  byte-identity.
- `subprocess.run(..., timeout=)` uses `subprocess.TimeoutExpired` → wrapped as `WfoError`
  so a hung replay surfaces as a loud failure, never a silent hour-burn.

`run_fold` returns a `FoldResult`; the report layer (§5) computes `decay_pct`. Keeping
`decay_pct` out of `run_fold` keeps the arithmetic in the pure report module and out of the
side-effectful runner (single-responsibility, easier to unit-test the math with mocks).

---

## 5. B3 — Report + verdict (`wfo/report.py`)

**Signature (pure):**

```python
def build_report(
    fold_results: list[FoldResult], *, identity: WfoRunIdentity,
    decay_metric: str = "total_pnl_pct",
) -> WfoReport: ...
```

### 5.1 Decay metric choice — `total_pnl_pct`

`decay_pct` uses **`total_pnl_pct`** (capital-normalized return), not Sharpe. Justification:
- Small OOS windows (5 days) produce **few trades** (proposal §7). Sharpe on ~3–8 trades is
  extremely noisy and its denominator (return stdev) can collapse toward zero, making the
  ratio explode — a fragile decay signal.
- `total_pnl_pct` is monotone in "did the edge make money OOS", which is exactly the
  survive/decay/die question the spike answers, and it is already capital-normalized so IS
  (10d) and OOS (5d) are comparable in sign even if not in magnitude.
- `sharpe_ratio` is still **carried** in `SegmentMetrics` for audit / future 6B use, just not
  the decay basis. `decay_metric` is echoed in `WfoReport` so the number is self-describing.

### 5.2 decay_pct formula (per fold)

```python
is_v  = getattr(fold.is_metrics,  decay_metric)
oos_v = getattr(fold.oos_metrics, decay_metric)
decay_pct = (oos_v - is_v) / abs(is_v) if is_v != 0 else 0.0   # guard div-by-zero
```

`decay_pct = 0.0` when `is_v == 0` (degenerate IS with no PnL — no edge to decay from);
documented, not an error. Positive `decay_pct` means OOS beat IS; negative means OOS decayed.

### 5.3 Verdict rule

```
oos_profitable_count = sum(1 for f in folds if getattr(f.oos_metrics, decay_metric) > 0)
median_decay_pct     = statistics.median(f.decay_pct for f in folds)

PASS    if oos_profitable_count >= 2 AND median_decay_pct > -0.40   # decay better than -40%
WARNING if oos_profitable_count >= 1 AND median_decay_pct > -0.60   # decay better than -60%
FAIL    otherwise
```

Thresholds are conservative spike defaults (proposal §4/§5); they encode "at least 2 of 3
OOS folds made money and the typical decay is not catastrophic". `decay_pct` is a fraction
(`-0.40` = −40%). These are **verdict heuristics for a mechanism spike**, not a promotion
gate — full 6B replaces them with DSR/PBO-backed criteria.

**`dsr = None` — documented reason.** DSR (Deflated Sharpe Ratio) deflates the observed
Sharpe by the number of **trials** tested (`overfit_stats.n_trials`, `runner.py:38-46`,
`contracts.py:142-146`). A fixed-param spike runs **zero** parameter trials, so there is no
trial count to deflate by — computing a DSR here would be a dishonest number (the same
"golden rule" A4 enforces by making `n_trials` a required no-default arg). We emit `dsr: null`
with this rationale in the field comment; 6B fills it once Optuna supplies a real trial count.

---

## 6. B4 — CLI (`scripts/run_wfo_nautilus.py`)

Mirrors `scripts/run_robustness.py` argparse style (`:47-97`), path setup (`:34-42`), and
`main(argv=None) -> int` shape (`:126-155`).

**Flags:**

| Flag | Default | Notes |
|------|---------|-------|
| `--strategy` | required | YAML name (no ext) |
| `--from` / `--to` | required | `date_from`/`date_to`; documented example `2026-02-13`→`2026-05-31` (OI-safe) — NOT hardcoded |
| `--k-folds` | `3` | |
| `--is-days` | `10` | |
| `--oos-days` | `5` | |
| `--purge-days` | `1` | |
| `--embargo-days` | `1` | |
| `--capital` / `--leverage` / `--slippage-pct` / `--fees-pct` / `--symbol` / `--data-dir` / `--strategies-dir` | same defaults as `run_backtest_nautilus.py` | forwarded to each replay |
| `--seconds-per-day` | `161.0` | wall-time estimate + timeout scaling |
| `--output` | `results/wfo_<run_id>/wfo.json` | |
| `--dry-run` | flag | print fold plan + estimate, exit 0, launch nothing |
| `--yes` / `-y` | flag | skip interactive confirmation (for scripted/manual one-off) |
| `--verbose` / `-v` | flag | DEBUG logging |

**Flow (`main`):**

1. Parse args, `logging.basicConfig`.
2. `folds = generate_folds(...)` — raises `WfoError` on bad config *before* any cost.
3. **Cost guard.** Print the fold plan (each fold's IS/OOS/gap) and:
   `total_days = sum over folds of (is_days_purged + oos_days)`;
   `est_wall_s = total_days * seconds_per_day`; print as `~{est/3600:.1f}h`.
4. If `--dry-run` → print plan + estimate, `return 0` (no replay).
5. **Confirmation gate.** If not `--yes`: `input(f"Launch {2*k} replays (~{h}h)? [y/N] ")`;
   abort (`return 1`) unless the answer is `y`/`yes`. (Non-interactive stdin → treat EOF as
   abort.)
6. For each fold: `run_fold(...)` (§4). Any `WfoError` → print to stderr, `return 1`
   (fail-loud, no partial verdict written).
7. `report = build_report(fold_results, identity=..., decay_metric="total_pnl_pct")`.
8. Write `wfo.json`: `json.dump(dataclasses.asdict(report), fh, indent=2, sort_keys=True,
   default=str)` to `--output` (default `results/wfo_<run_id>/wfo.json`).
9. Print an ASCII summary (per-fold decay + verdict), mirroring
   `run_robustness.py::_print_summary` (`:100-123`). ASCII-only (Windows cp1252).

---

## 7. B5 — Test strategy (`backend_nautilus/tests/test_wfo_*.py`)

Mirror `test_robustness_*.py` style: plain `pytest`, fixtures under
`backend_nautilus/tests/fixtures/`, ASCII assertions, deterministic. **No real replay in CI.**

### 7.1 `test_wfo_folds.py` (B1 — pure, fast)

- **Determinism:** `generate_folds(...)` called twice with identical known args →
  `asdict` byte-identical; assert exact `FoldSpec` list for a hand-computed known case
  (e.g. `from=2026-02-13, k=3, is=10, oos=5, purge=1, embargo=1` → assert every
  `is_from/is_to/oos_from/oos_to`).
- **Purge/embargo invariant:** for every generated fold assert
  `date(is_to) + timedelta(embargo) < date(oos_from)` and
  `gap_days == purge_days + embargo_days + 1`.
- **Rolling stride:** assert fold `k+1` origin = fold `k` origin + `oos_days`.
- **Overflow:** args whose last `oos_to > date_to` raise `WfoError`.
- **Edge:** `purge_days=0, embargo_days=0` still keeps `is_to < oos_from` (strict).

### 7.2 `test_wfo_runner.py` (B2 — mocked subprocess, fast)

- `monkeypatch.setattr(subprocess, "run", fake_run)` where `fake_run(argv, **kw)`:
  (a) **captures argv** and asserts `"--use-nautilus-cache" not in argv`,
  `"nautilus_trade_fill" in argv`, correct `--from/--to/--output`;
  (b) writes a synthetic `metrics.json` (+ empty `trades.json`/`equity.json`) into the
  `--output` dir so the subsequent `load_run` succeeds;
  (c) returns a `CompletedProcess(returncode=0)`.
- **Guard #1 test:** assert the argv-builder output never contains the cache flag and always
  the canonical mode (call `_build_replay_argv` directly).
- **Guard #2 read-back tests:** synthetic `metrics.json` with
  `execution_mode="compat_fixed_slippage"` → `run_fold` raises `WfoError`; with
  `validation_status="WARNING"` → raises `WfoError`; with both canonical → succeeds and
  `SegmentMetrics` populated.
- **Timeout scaling:** assert `fake_run` received `timeout == seg_days * spd * safety`.
- **Failure propagation:** `returncode=1` → `WfoError` with stderr tail.

### 7.3 `test_wfo_report.py` (B3 — pure, fast)

- `decay_pct` formula on hand-built `FoldResult`s (incl. `is_v == 0 → 0.0`).
- Verdict table: construct fold sets that land PASS / WARNING / FAIL and assert.
- `dsr` is `None`; `median_decay_pct` correct; `oos_profitable_count` correct.
- JSON round-trip: `asdict` → `json.dumps(sort_keys=True, default=str)` twice → identical.

### 7.4 e2e smoke — explicitly slow/manual

One `@pytest.mark.slow` (or `@pytest.mark.manual`, skipped by default in `pytest.ini` scope)
test that runs a **1-fold, 1-IS-day / 1-OOS-day** *real* replay via the CLI and asserts a
`wfo.json` with `execution_mode=nautilus_trade_fill` on both segments. Default CI path uses
the **mocked** end-to-end (`fake_run`) so the pipeline stays sub-second. The full ~2h 3-fold
run is a **manual, documented one-off** (decision §8.5), its wall-cost recorded in engram.

---

## 8. Open questions — firm decisions

1. **Anchored vs rolling → ROLLING.** `anchored=False`, stride = `oos_days`. Matches the 6B
   JSON contract (`"anchored": false`) and is the WFO default. Echoed in `WfoRunIdentity`.
2. **Window → documented example, NOT hardcoded.** CLI requires `--from/--to`. The docstring
   and help text advertise `2026-02-13 → 2026-05-31` (~108d, OI-safe) as the recommended
   example. No date literal in code paths.
3. **Split → defaults 10 IS / 5 OOS / 1 purge / 1 embargo**, all `argparse` defaults,
   overridable. ~45 replay-days at k=3 ≈ ~2h/strategy.
4. **Decay metric → `total_pnl_pct`** (§5.1). Sharpe carried but not the decay basis.
5. **Real run → manual one-off; CI → mocked smoke** (§7.4). The full-cost 3-fold run is
   executed by hand and its wall-cost + verdict recorded; CI only runs mocked + fold-math +
   an optional 1+1-day marked-slow smoke.
6. **Strategy → run-time `--strategy`**, no hardcoded strategy (1 strategy per spike run).

---

## 9. Task ordering & dependencies (for the tasks phase)

```
B1 purged_folds.py ─┐          (pure, no deps beyond contracts)
                    ├─▶ B2 fold_runner.py ─▶ B4 run_wfo_nautilus.py
B3 report.py ───────┘   (needs B1 FoldSpec        (needs B1+B2+B3)
   (pure, no deps         + loader.load_run)
    beyond contracts)
```

- **contracts.py (wfo)** first — every module imports it.
- **B1 and B3 are independent and pure** → can be built in parallel; both are unit-testable
  with zero I/O.
- **B2 depends on B1** (`FoldSpec`) **and** the reused `loader.load_run`. It is the only
  side-effectful module; its tests mock `subprocess.run`.
- **B4 depends on B1 + B2 + B3** (wires them + cost guard + JSON write).
- **B5 tests are written alongside each unit** (fold math with B1, argv/read-back with B2,
  decay/verdict with B3), not deferred to the end.

---

## 10. Fidelity & risk notes (reaffirmed)

- **No Cribado, ever.** The cache flag is not a parameter of `_build_replay_argv`; it cannot
  be injected. `nautilus_trade_fill` is hard-coded. Asserted in argv unit tests (guard #1).
- **Read-back guard is load-bearing.** `execution_mode != nautilus_trade_fill` OR
  `validation_status != VALIDATED` → hard `WfoError`, no verdict written. This closes the
  `--planner-mode warn` escape hatch (`run_backtest_nautilus.py:1334`) — a warn/approx run can
  never silently feed a WFO verdict (guard #2).
- **Purge/embargo off-by-one = statistical fidelity break.** OOS leaking IS through
  lookback-window indicators (VWAP, delta accumulators, percentiles) invalidates the whole
  premise. `assert is_to_purged + embargo < oos_from` (strict) is enforced in `generate_folds`
  and re-asserted in tests (guard #3).
- **Runaway cost.** Fold plan + `days × 161s` estimate + `--dry-run` + confirmation gate,
  plus per-segment `timeout = days × 161 × 3`, so a hung replay fails loud instead of burning
  hours (guard #4).
- **Subprocess brittleness (accepted).** The orchestrator depends on the CLI contract of
  `run_backtest_nautilus.py` (arg names, output layout, `metrics.json` keys). If that CLI
  changes, the read-back assertions fail loud rather than producing a wrong verdict. Making
  `main()` importable is explicitly out of scope.
- **Small-OOS noise (accepted for a spike).** 5-day OOS → few trades → noisy metrics.
  `total_pnl_pct` (not Sharpe) contains the fragility; the spike proves the *mechanism*, not a
  promotion verdict.
- **Doc-debt flagged (not fixed here):** `CLAUDE.md` L237 "69 days aggTrades" is stale — real
  data is ~516 contiguous days (2025-01-01→2026-05-31). Separate doc fix.
```

