**Tanda 5: FAIL on L19 at `8553c71f`.** All five other checks passed. The launcher recognizes today’s `NativeEngineActor`, but it still requires that exact Python class name before checking `_native_slot`. A renamed subclass with slot `oi_tracker` and component ID `NativeEngine-OITrackerActor` was not discovered.

### Checks

`<py>` is the requested interpreter. `T` is `/c/Users/ADMINI~1/AppData/Local/Temp/2/gpVJeB6a/gaTjMjQx/t5.z2Pxz4`; logs below are under `T/work/results/verify_tanda5/`.

| # | Command and observed result |
|---|---|
| 1 — **PASS** | `<py> -B -m pytest -q -p no:cacheprovider backend_nautilus/tests -k "native_engine or imbalance_reseed" --ignore=backend_nautilus/tests/test_native_engine_changepoint.py --ignore=backend_nautilus/tests/test_native_engine_oi_signals.py --ignore=backend_nautilus/tests/test_native_engine_liquidation.py --ignore=backend_nautilus/tests/test_native_engine_technical.py`: exit 0, **1,374 passed**, 8,777 deselected (`suite-corrected.log`). First attempt exited 2 before running tests because the clean environment lacked `LOCALAPPDATA`; corrected with a scratch-local value. `<py> -B -m pytest -q -p no:cacheprovider backend_nautilus/tests/rust_engine_oracle`: exit 0, **24 passed, 6 skipped, 2 expected xfails** (`oracle-bounded.log`). The first oracle attempt hit the tool timeout; the longer bounded run completed. |
| 2 — **PASS** | `<py> -B -c …` using `file_digest(PYD_PATH.open("rb"), "sha256")` and `source_sha256()`: exit 0. Artifact `0fd083e2e58776959cb34320bb1f4ea837ea15943434184c3910709a5b55b36b` and source `42c0c1598d25bf6269f1944fcd1dd1ba20281dafaf4d42b370cd5d23faf7bf43` match both pins (`provenance.log`). |
| 3 — **PASS** | `<py> -B T/harness.py T/work/results/rust_engine/pilot_input off 4096`, from both `T/base` (`cc33e356`) and `T/work`, with the switch unset: exits 0/0. **1,079,789 ordered writes** per checkout, identical BLAKE2b digest; neither process loaded any shared native-engine module (`off-base.log`, `off-head.log`). |
| 4 — **PASS** | `<py> -B -u T/harness.py T/netroot pair 1000000`: exit 0. All **23 slots** on one engine; **1,000,002 trades**, 31 bars, active funding and recorded net-position feeds, one checkpoint/restore, six worker-thread OI attempts. **116,720,673 ordered entries** per side, including 1,874 Data publications; zero write, exception-class, or observed post-error state mismatches. Two exceptions per side (`pair-million.log`). `<py> -B T/overlap.py T/netroot overlap 0`: exit 0. OI injection overlapped the BarStats lookup **23 times per lane**, with **12,141 identical ordered writes** and identical final registries. Both invalid-type injections left the native checkpoint bytes unchanged and emitted no writes (`overlap.log`). |
| 5 — **PASS** | `RTB_NATIVE_ENGINE=<all 23 requested slots> <py> -B backend_nautilus/tests/rust_engine_oracle/record_oracle.py 2026-08-01 results/verify_tanda5/native_0801.json`: exit 0, **399,219 ticks**, **91,788,993 registry writes**, zero unattributed. `compare_golden(native_0801.json, golden/2026-08-01.json)`: exit 0, **`None` / MATCH** (`real.log`, `real-compare.log`, `native_0801.json`). |
| 6 — **FAIL** | `<py> -B T/harness.py T/work/results/rust_engine/pilot_input l19 0`: exit 1, `RenamedOIHost oi_tracker NativeEngine-OITrackerActor matched: False` (`l19.log`). `scripts/run_live_nautilus.py:5889–5890` adds a new native class-name gate. The Layering lookup at `:5871` also uses an exact name, but that behavior already existed at `cc33e356`. No actor lookup by class name found in `backend_nautilus/live/`. |

### Spec verdicts

- **S1 — PASS for tanda 5:** Aug 1 and synthetic parity passed, including checkpoint/restore and the 18 existing hosted slots. Aug 2/4 real-day runs were not in this handoff.
- **S2 — FAIL for tanda 5:** Shared builder and overlapping OI injection passed, but live discovery fails L19. No real venue session was run.
- **S3 — PASS for tanda 5:** The oracle passed its repeated fresh-process synthetic comparisons. Repeated full Replay and Cribado builds remain final-feature checks.
- **S4 — PASS for the requested tanda-5 checks:** Focused suite and Aug 1 registry oracle passed. Fresh Replay trades, equity and metrics, independent Cribado snapshot equality, full suite and PR fidelity gates were not run.
- **S5 — Out of scope:** The instrumented oracle took 1,716 s; that is not a cache-build or Replay speed measurement.
- **S6 — PASS:** OFF matched the pinned baseline, and the per-slot rollback switch remains available.

The standalone clone stayed clean, and all 13 pilot parquet files matched the isolated copy by SHA-256. No tracked files were edited. `T` is the only scratch root created.

### Regression test to hand to the writer

Append to `backend_nautilus/tests/test_native_engine_oi_tracker.py` (**S2/L19**). It fails on the verified candidate without starting a node or contacting Binance:

```python
def test_live_oi_discovery_ignores_native_host_class_name(tmp_path):
    import ast
    from pathlib import Path

    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class RenamedOIHost(NativeEngineActor):
        pass

    registry = RegistryAdapter()
    oi = RenamedOIHost(registry, data_dir=tmp_path, slot="oi_tracker")
    other = NativeEngineActor(registry, data_dir=tmp_path, slot="funding")
    launcher = Path(__file__).resolve().parents[2] / "scripts/run_live_nautilus.py"
    tree = ast.parse(launcher.read_text(encoding="utf-8"))
    expression = next(
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_oi_actor_inst" for t in node.targets)
    )
    discovery = compile(ast.Expression(expression), str(launcher), "eval")
    assert eval(discovery, {"actors_all": [other, oi]}) is oi
```

---
Parent follow-up: the single FAIL (L19) was fixed in b3917726 (backend_nautilus/live/actor_lookup.py, isinstance + slot). The verifier's regression case was re-run by the parent at a651fef5 against the launcher's real `_oi_actor_inst` expression: renamed native OI host found: True. The durable regression test is queued for the next test-touching writer.
