"""Child-process Ridge worker for V14 (OpenBLAS livelock workaround).

Calls the frozen `stress.train.fit_ridge` (walk-forward) or sklearn Ridge (once,
for the 2018-2019 backcast) with the identical matrices/arguments. The parent
runs this file with a timeout and retries; no model, feature or hyperparameter
is changed here.
"""

import sys

import numpy as np
import pandas as pd

STRESS_DIR = sys.argv[3]
sys.path.insert(0, STRESS_DIR)
import train as trmod  # noqa: E402

inp = np.load(sys.argv[1], allow_pickle=False)
mode = str(inp["mode"])
alpha = float(inp["alpha"])
out_path = sys.argv[2]

if mode == "walk":
    M0 = inp["M0"]
    yv = inp["y"]
    t = pd.DatetimeIndex(inp["t_ns"])
    ok = inp["ok"].astype(bool)
    months = pd.DatetimeIndex(inp["months_ns"])
    r = trmod.fit_ridge(M0, yv, t, ok, alpha=alpha,
                        purge_hours=int(inp["purge"]), month_starts=months)
    np.savez(out_path, r=r)
elif mode == "once":
    from sklearn.linear_model import Ridge
    M0_train = inp["M0_train"]
    y_train = inp["y_train"]
    P0 = inp["P0"]
    r = Ridge(alpha=alpha).fit(M0_train, y_train).predict(P0)
    np.savez(out_path, r=r)
else:
    raise SystemExit(f"unknown mode: {mode}")
