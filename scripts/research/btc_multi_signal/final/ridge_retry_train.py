"""Train the missing cached B_H predictions with frozen fit_ridge/fit_gbm.

Operational workaround only (no model, hyperparameter or data change): the frozen
`stress.train.fit_ridge` (sklearn Ridge default cholesky -> OpenBLAS safe_sparse_dot)
intermittently livelocks in this process environment. The child subprocess calls the
exact same frozen function with the same arguments on the same matrix and labels,
retrying on timeout; the GBM fits use the frozen `fit_gbm` here (5 seeds, n_jobs=4).
The saved prediction parquet has exactly the fit_or_load_schedule columns.
"""

from pathlib import Path
import subprocess
import sys
import tempfile
import time

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import run_v13 as r  # noqa: E402

WORKER = r'''
import sys
import numpy as np
import pandas as pd
sys.path.insert(0, sys.argv[3])
import train as trmod

inp = np.load(sys.argv[1])
out_path = sys.argv[2]
M0 = inp["M0"]
t = pd.DatetimeIndex(inp["t_ns"])
months = pd.DatetimeIndex(inp["months_ns"])
out = {}
for h in (8, 24, 72):
    yv = inp[f"y{h}"]
    ok = inp[f"ok{h}"].astype(bool)
    out[f"r{h}"] = trmod.fit_ridge(M0, yv, t, ok, alpha=5000.0,
                                   purge_hours=73, month_starts=months)
np.savez(out_path, **out)
'''


def main():
    r.OUT.mkdir(parents=True, exist_ok=True)
    r.LOG_FH = open(r.LOG_PATH, "a", encoding="utf-8")
    r.log("ridge_retry_train B_H start")
    r.check_protocol()
    r.set_low_priority()
    r.load_base_data()
    r.build_or_load_plan()
    T = r.MEM["T"]
    prefix = "B_H"
    if r.load_cached_pred("B_H", prefix, r.fc.HORIZONS, 5, T) is not None:
        r.log("pred_B_H already cached; nothing to do")
        return
    fp_p = r.build_or_load_fp("perp")
    fp64, _ = r.build_families(T, r.MEM["z"], fp_p, r.day_dates_for("perp"))
    fams = {k: v.astype("float32") for k, v in fp64.items()}
    X = pd.concat([r.MEM["base_dom"], fams["H"]], axis=1)
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    months = r.B_MS
    t_ns = pd.DatetimeIndex(T).as_unit("ns").asi8.astype(np.int64)
    m_ns = pd.DatetimeIndex(months).as_unit("ns").asi8.astype(np.int64)
    payload = {"M0": M0, "t_ns": t_ns, "months_ns": m_ns}
    for h in (8, 24, 72):
        payload[f"y{h}"] = r.MEM["Y3"][h].to_numpy()
        payload[f"ok{h}"] = r.MEM["ok3"][h].astype(np.uint8)
    ridge_arrays = None
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        inp = td / "inp.npz"
        np.savez(inp, **payload)
        worker = td / "worker.py"
        worker.write_text(WORKER, encoding="utf-8")
        outp = td / "out.npz"
        for attempt in range(1, 16):
            t0 = time.time()
            try:
                res = subprocess.run(
                    [sys.executable, "-X", "utf8", "-B", str(worker),
                     str(inp), str(outp), str(HERE.parent / "stress")],
                    timeout=90, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True)
            except subprocess.TimeoutExpired:
                r.log(f"ridge attempt {attempt} TIMEOUT (livelock); retrying")
                if outp.exists():
                    outp.unlink()
                continue
            if res.returncode == 0 and outp.exists():
                z = np.load(outp)
                ridge_arrays = {h: z[f"r{h}"] for h in (8, 24, 72)}
                r.log(f"ridge attempt {attempt} ok in {time.time()-t0:.1f}s")
                break
            r.log(f"ridge attempt {attempt} failed rc={res.returncode} "
                  f"{(res.stderr or '')[-300:]}")
    if ridge_arrays is None:
        raise RuntimeError("ridge retries exhausted: STOP")
    out = {}
    t0 = time.time()
    for h in (8, 24, 72):
        out[f"{prefix}|{h}|ridge"] = ridge_arrays[h]
        gbms = r.trmod.fit_gbm(M, r.MEM["Y3"][h].to_numpy(), T,
                               r.MEM["ok3"][h], purge_hours=73,
                               month_starts=months, seeds=5, n_jobs=r.N_JOBS)
        for s in range(5):
            out[f"{prefix}|{h}|gbm{s}"] = gbms[s]
        r.log(f"  B_H h={h} gbm done elapsed={time.time()-t0:.1f}s")
    Q = pd.DataFrame(out, index=T)
    r.atomic_write_parquet(Q, r.PRED_DIR / "pred_B_H.parquet")
    r.log("pred_B_H saved:", Q.shape)


if __name__ == "__main__":
    main()
