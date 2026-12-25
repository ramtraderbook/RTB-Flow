"""Clean rebuild of the frozen v1 features (model.py + v3.py), no exec.

Pure numpy/pandas (no LightGBM/scikit-learn), so it can be imported in the Nautilus
test venv. Column order, dtypes and formulas match the reference exactly.
"""

import numpy as np
import pandas as pd


def time_index(n):
    """Decision index: hour close (2020-01-01 01:00 + i hours), as in model.py."""
    return pd.date_range("2020-01-01", periods=n, freq="h") + pd.Timedelta(hours=1)


def build_features(z, dom_path, W=1440, min_periods=1000):
    """Return (A_flow, Bp_base, Dm_dom, t, vol, tb, ts) for the frozen model.

    W is the feature standardization window (1440 h frozen). It is applied everywhere
    the feature code uses W (rolling Z mean/std and the absorb rolling beta); the
    prediction scaling N() in evaluate.py is separate and stays at 1440.
    """
    n = len(z["pc"])
    t = time_index(n)
    s = lambda a: pd.Series(a, index=t)
    lp = np.log(s(z["pc"]))
    T = z["T"]
    B = [s(T[:, j]) for j in range(4)]
    K = [s(T[:, 4 + j]) for j in range(4)]
    X_ = z["ext"]
    e = [s(X_[:, j]) for j in range(4)]
    hi, lo = s(z["hi"]), s(z["lo"])
    r1 = lp.diff()
    vol = r1.rolling(720, min_periods=600).std()

    def Z(x):
        m = x.rolling(W, min_periods=min_periods).mean()
        d = x.rolling(W, min_periods=min_periods).std()
        return ((x - m) / d).clip(-4, 4)

    rat = lambda a, b, w: (
        (a.rolling(w).sum() - b.rolling(w).sum())
        / (a.rolling(w).sum() + b.rolling(w).sum() + 1e-9)
    )

    tb, ts = sum(B), sum(K)
    v = tb + ts
    F = {}
    for w in (1, 4, 12, 24, 72, 168):
        F[f"ret{w}"] = Z(lp.diff(w))
        F[f"d_all{w}"] = Z(rat(tb, ts, w))
        L = rat(B[2] + B[3], K[2] + K[3], w)
        S = rat(B[0], K[0], w)
        F[f"d_big{w}"] = Z(L)
        F[f"d_1m{w}"] = Z(rat(B[3], K[3], w))
        F[f"d_small{w}"] = Z(S)
        F[f"d_big_small{w}"] = Z(L - S)
        x, y = F[f"d_all{w}"], F[f"ret{w}"]
        b = (x.rolling(W).cov(y) / x.rolling(W).var()).shift(1)
        F[f"absorb{w}"] = y - b * x
        F[f"agg_lo{w}"] = Z(rat(e[0], e[1], w))
        F[f"agg_hi{w}"] = Z(rat(e[2], e[3], w))
        V = v.rolling(w).sum()
        F[f"vol{w}"] = Z(np.log(V + 1))
        F[f"share_big{w}"] = Z((B[2] + B[3] + K[2] + K[3]).rolling(w).sum() / (V + 1e-9))
        if w > 1:
            H, Lw = hi.rolling(w).max(), lo.rolling(w).min()
            F[f"pos{w}"] = ((np.exp(lp) - Lw) / (H - Lw) - 0.5) * 2
            F[f"rv{w}"] = Z(np.log(r1.rolling(w).std() + 1e-6))

    day = np.arange(n) // 24
    pd_ = np.maximum(day - 1, 0)
    sc = np.exp(lp) * vol * 24 ** 0.5
    for j, k in enumerate(("dVAL", "dVAH", "dVPOC", "dLOW", "dHIGH")):
        F["x_" + k] = ((np.exp(lp) - z["lev"][pd_, j]) / sc).clip(-6, 6)
    for j, k in enumerate(("wVAL", "wVAH", "wVPOC")):
        F["x_" + k] = ((np.exp(lp) - z["wk"][pd_, j]) / sc).clip(-8, 8)
    hh = t.hour
    dw = t.dayofweek
    for k, a in (
        ("hs", np.sin(hh / 24 * 2 * np.pi)),
        ("hc", np.cos(hh / 24 * 2 * np.pi)),
        ("ds", np.sin(dw / 7 * 2 * np.pi)),
        ("dc", np.cos(dw / 7 * 2 * np.pi)),
    ):
        F[k] = s(a)

    A = pd.DataFrame(F).astype("float32")
    P = {}
    fu = s(z["F"])
    P["fund24"] = Z(fu.rolling(24).sum())
    P["fund168"] = Z(fu.rolling(168).sum())
    oi, tt, gl = (s(z["M"][:, j]) for j in range(3))
    for w in (4, 24, 72, 168):
        P[f"oi{w}"] = Z(np.log(oi).diff(w))
        P[f"oixret{w}"] = (P[f"oi{w}"] * F.get(f"ret{w}")).clip(-8, 8)
    P["top"] = Z(np.log(tt))
    P["glob"] = Z(np.log(gl))
    P["top_glob"] = Z(np.log(tt) - np.log(gl))
    Bp = pd.concat([A, pd.DataFrame(P).astype("float32")], axis=1)

    # DOM features (v3.py). Uses the uncast F series for imb_ret/imb_delta.
    H = pd.read_parquet(dom_path).reindex(range(n))
    H.index = t
    G = {}
    im = lambda p: (H[f"b{p}"] - H[f"a{p}"]) / (H[f"b{p}"] + H[f"a{p}"])

    def Zd(x):
        m = x.rolling(W, min_periods=min_periods).mean()
        d = x.rolling(W, min_periods=min_periods).std()
        return ((x - m) / d).clip(-4, 4)

    for p in (1, 2, 3, 5):
        for w in (1, 4, 24, 72):
            G[f"imb{p}_{w}"] = Zd(
                im(p).rolling(w, min_periods=max(1, int(0.7 * w))).mean()
            )
    for q in "ba":
        for w in (4, 24):
            G[f"d{q}1_{w}"] = Zd(np.log(H[f"{q}1"]).diff(w))
            G[f"d{q}5_{w}"] = Zd(np.log(H[f"{q}5"]).diff(w))
    G["depth1"] = Zd(np.log(H.b1 + H.a1))
    G["depth5"] = Zd(np.log(H.b5 + H.a5))
    G["near"] = Zd((H.b1 + H.a1) / (H.b5 + H.a5))
    net = tb - ts
    for w in (4, 24):
        G[f"hit{w}"] = Zd(
            net.rolling(w).sum()
            / ((H.b1 + H.a1).rolling(w, min_periods=int(0.7 * w)).mean())
        )
    G["imb_ret"] = G["imb2_24"] - F["ret24"]
    G["imb_delta"] = G["imb2_24"] - F["d_all24"]
    Dm = pd.DataFrame(G).astype("float32")
    return A, Bp, Dm, t, vol, tb, ts


def build_targets(z, t, vol, horizons=(8, 24, 72)):
    """Forward open-to-open targets, volatility scaled and clipped, as in model.py."""
    o5 = pd.Series(z["o5"], index=t)
    ent = o5.shift(-1)
    return {
        h: (np.log(ent.shift(-h) / ent) / (vol * h ** 0.5)).clip(-5, 5)
        for h in horizons
    }


def ok_mask_for(A, y):
    """Frozen training validity mask for a target series y."""
    n = len(y)
    return (
        np.isfinite(y.to_numpy())
        & (np.arange(n) > 2200)
        & np.isfinite(A["ret168"].to_numpy())
    )
