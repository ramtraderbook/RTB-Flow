"""Walk-forward training matching v3.py, with variant hooks.

Imports scikit-learn and LightGBM lazily inside the fit functions so pure tests do not
need them.
"""

import numpy as np
import pandas as pd

MONTH_STARTS = pd.date_range("2023-07-01", "2026-12-01", freq="MS")

FROZEN_GBM = dict(
    n_estimators=150,
    learning_rate=0.03,
    max_depth=4,
    num_leaves=12,
    min_child_samples=500,
    subsample=0.7,
    subsample_freq=1,
    colsample_bytree=0.5,
    reg_lambda=50,
    verbose=-1,
)


def _train_mask(ok, t, m, purge_hours, n, train_months=None):
    tr = ok & (t <= m - pd.Timedelta(hours=purge_hours)) & (np.arange(n) % 2 == 0)
    if train_months is not None:
        tr = tr & (t >= m - pd.DateOffset(months=train_months))
    return tr


def fit_ridge(M0, yv, t, ok, alpha=5000.0, purge_hours=73, month_starts=MONTH_STARTS,
              train_months=None):
    from sklearn.linear_model import Ridge

    n = len(t)
    pr = np.full(n, np.nan)
    for m in month_starts:
        tr = _train_mask(ok, t, m, purge_hours, n, train_months)
        te = (t > m) & (t <= m + pd.offsets.MonthBegin(1))
        if tr.sum() < 1000 or not te.any():
            continue
        pr[te] = Ridge(alpha=alpha).fit(M0[tr], yv[tr]).predict(M0[te])
    return pr


def fit_gbm(M, yv, t, ok, gbm_params=None, purge_hours=73, month_starts=MONTH_STARTS,
            train_months=None, seeds=5, n_jobs=4):
    import lightgbm as lgb

    params = dict(FROZEN_GBM)
    if gbm_params:
        params.update(gbm_params)
    params["n_jobs"] = n_jobs
    n = len(t)
    out = [np.full(n, np.nan) for _ in range(seeds)]
    for m in month_starts:
        tr = _train_mask(ok, t, m, purge_hours, n, train_months)
        te = (t > m) & (t <= m + pd.offsets.MonthBegin(1))
        if tr.sum() < 1000 or not te.any():
            continue
        for sd in range(seeds):
            out[sd][te] = (
                lgb.LGBMRegressor(random_state=sd + 1, **params)
                .fit(M[tr], yv[tr])
                .predict(M[te])
            )
    return out
