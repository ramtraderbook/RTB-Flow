"""Frozen btc_multi_signal v1: features, monthly models, rules and output (display only).

Features, the signal, the percentile and the 12 rules are executed from the untouched
reference sources so they cannot drift from the research pipeline.
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import re
import tempfile
import warnings
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

REFERENCE = Path(__file__).resolve().parents[1] / "reference"
REFERENCE_FILES = ("data.py", "dom.py", "model.py", "v3.py", "v3eval.py", "v4avg.py",
                   "evalu.py", "FROZEN_SPEC.md")
HORIZONS = (8, 24, 72)
SEEDS = range(5)
ENTRIES, EXITS = (.8, .85, .9, .95), (.4, .5, .6)
PURGE_HOURS = 73
RIDGE_ALPHA = 5000.0
GBM = dict(n_estimators=150, learning_rate=.03, max_depth=4, num_leaves=12,
           min_child_samples=500, subsample=.7, subsample_freq=1, colsample_bytree=.5,
           reg_lambda=50, n_jobs=6, verbose=-1)
COLUMNS = [f"base_dom|{h}|{k}" for h in HORIZONS for k in ("ridge", *(f"gbm{s}" for s in SEEDS))]
GROUPS = {
    "order_flow": r"(d_(all|big|1m|small|big_small)|absorb|agg_lo|agg_hi|vol|share_big)\d+",
    "order_book": r"imb\d_\d+|imb_ret|imb_delta|d[ba][15]_\d+|depth[15]|near|hit\d+",
    "positioning": r"fund\d+|oi\d+|oixret\d+|top|glob|top_glob",
    "price_volatility": r"ret\d+|pos\d+|rv\d+|hs|hc|ds|dc",
    "levels": r"x_\w+",
}


class ModelMismatch(RuntimeError):
    """Saved models that do not belong to the requested month, features or code."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _reference(name: str) -> str:
    return (REFERENCE / name).read_text(encoding="utf-8")


def _cut(source: str, marker: str) -> int:
    if source.count(marker) != 1:
        raise RuntimeError(f"reference source changed: marker {marker!r}")
    return source.index(marker)


def build_features(z: dict, dom: pd.DataFrame) -> SimpleNamespace:
    """Run model.py (base features, labels) and the v3.py DOM block on in-memory inputs."""
    model = _reference("model.py")
    base = model[_cut(model, "n=len(z['pc'])"):_cut(model, "ms=pd.date_range")]
    v3 = _reference("v3.py")
    block = v3[_cut(v3, "H=pd.read_parquet('dom_hourly.parquet')"):_cut(v3, "sets={")]
    block = block.replace("pd.read_parquet('dom_hourly.parquet')", "H_in")
    ns = {"np": np, "pd": pd, "z": z, "H_in": dom, "mode": "real"}
    with contextlib.redirect_stdout(io.StringIO()), np.errstate(all="ignore"), \
            warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # reference pandas usage
        warnings.filterwarnings("ignore", message=".*dayofweek.*")
        exec(base, ns)
        exec(block, ns)
    X = pd.concat([ns["Bp"], ns["Dm"]], axis=1)
    return SimpleNamespace(t=ns["t"], X=X, A=ns["A"], n=ns["n"],
                           Y={h: ns["Y"][h].to_numpy() for h in HORIZONS})


def group_of(feature: str) -> str:
    found = [g for g, pattern in GROUPS.items() if re.fullmatch(pattern, feature)]
    if len(found) != 1:
        raise ValueError(f"feature {feature!r} belongs to {found}")
    return found[0]


def month_of(hour_ts: pd.Timestamp) -> str:
    """Model month of a decision time: v3.py tests m < t <= m + 1 month."""
    return (hour_ts - pd.Timedelta(hours=1)).strftime("%Y-%m")


def training_mask(t, y: np.ndarray, ret168: np.ndarray, month: str) -> np.ndarray:
    n = len(t)
    ok = np.isfinite(y) & (np.arange(n) > 2200) & np.isfinite(ret168)
    limit = pd.Timestamp(f"{month}-01") - pd.Timedelta(hours=PURGE_HOURS)
    return ok & np.asarray(t <= limit) & (np.arange(n) % 2 == 0)


def train_month(built, month: str, models_dir: Path, input_hashes: dict) -> dict:
    import lightgbm as lgb
    from sklearn.linear_model import Ridge

    folder = Path(models_dir) / month
    folder.mkdir(parents=True, exist_ok=True)
    M = built.X.to_numpy()
    M0 = np.nan_to_num(M)
    ret168 = built.A["ret168"].to_numpy()
    files, rows, data_hashes, train_end = {}, {}, {}, None
    for h in HORIZONS:
        mask = training_mask(built.t, built.Y[h], ret168, month)
        if mask.sum() < 1000:
            raise RuntimeError(f"only {int(mask.sum())} training rows for {month} h={h}")
        y = built.Y[h][mask]
        rows[str(h)] = int(mask.sum())
        data_hashes[str(h)] = hashlib.sha256(M[mask].tobytes() + y.tobytes()).hexdigest()
        last = built.t[np.flatnonzero(mask)[-1]]
        train_end = last if train_end is None else max(train_end, last)
        ridge = Ridge(alpha=RIDGE_ALPHA).fit(M0[mask], y)
        name = f"ridge_{h}.json"
        write_json(folder / name, {
            "dtype": str(ridge.coef_.dtype), "coef": [float(c) for c in ridge.coef_],
            "intercept": float(ridge.intercept_)})
        files[name] = sha256_file(folder / name)
        for s in SEEDS:
            gbm = lgb.LGBMRegressor(random_state=s + 1, **GBM).fit(M[mask], y)
            name = f"gbm_{h}_{s}.txt"
            write_text(folder / name, gbm.booster_.model_to_string())
            files[name] = sha256_file(folder / name)
    manifest = {
        "month": month, "train_end": train_end.isoformat(), "purge_hours": PURGE_HOURS,
        "rows": rows, "features": list(built.X.columns), "ridge_alpha": RIDGE_ALPHA,
        "gbm": GBM, "files": files, "input_hashes": input_hashes,
        "training_data_sha256": data_hashes,
        "reference": {name: sha256_file(REFERENCE / name) for name in REFERENCE_FILES},
        "versions": {p: metadata.version(p) for p in
                     ("numpy", "pandas", "scikit-learn", "lightgbm", "pyarrow")},
    }
    write_json(folder / "manifest.json", manifest)
    return manifest


def load_models(models_dir: Path, month: str, features: list[str]) -> dict:
    folder = Path(models_dir) / month
    path = folder / "manifest.json"
    if not path.is_file():
        raise ModelMismatch(f"no models for {month}: run `train --month {month}`")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["month"] != month:
        raise ModelMismatch(f"manifest month {manifest['month']} is not {month}")
    if manifest["features"] != list(features):
        raise ModelMismatch("manifest feature list does not match the computed features")
    expected = {f"ridge_{h}.json" for h in HORIZONS} | {
        f"gbm_{h}_{s}.txt" for h in HORIZONS for s in SEEDS}
    if set(manifest["files"]) != expected:
        raise ModelMismatch("manifest model file list is incomplete")
    for name, digest in manifest["files"].items():
        if not (folder / name).is_file() or sha256_file(folder / name) != digest:
            raise ModelMismatch(f"model file {name} does not match the manifest")
    for name, digest in manifest["reference"].items():
        if sha256_file(REFERENCE / name) != digest:
            raise ModelMismatch(f"reference {name} changed since training")

    import lightgbm as lgb

    ridge, gbm = {}, {}
    for h in HORIZONS:
        raw = json.loads((folder / f"ridge_{h}.json").read_text(encoding="utf-8"))
        dtype = np.dtype(raw["dtype"])
        ridge[h] = (np.array(raw["coef"], dtype), dtype.type(raw["intercept"]))
        gbm[h] = [lgb.Booster(model_str=(folder / f"gbm_{h}_{s}.txt").read_text(encoding="utf-8"))
                  for s in SEEDS]
    return {"month": month, "features": list(features), "ridge": ridge, "gbm": gbm,
            "manifest": manifest}


def predict_month(models: dict, X: pd.DataFrame) -> pd.DataFrame:
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    out = {}
    for h in HORIZONS:
        coef, intercept = models["ridge"][h]
        out[f"base_dom|{h}|ridge"] = M0 @ coef + intercept
        for s, booster in enumerate(models["gbm"][h]):
            out[f"base_dom|{h}|gbm{s}"] = booster.predict(M, num_threads=6)
    return pd.DataFrame(out, index=X.index).astype("float64")


def splice_predictions(research: pd.DataFrame, live: pd.DataFrame, t, seam) -> pd.DataFrame:
    """Research history up to `seam`, live predictions after it, on the hourly index `t`."""
    after = t[t > seam]
    absent = after.difference(live.index)
    if len(absent):
        raise ValueError(f"no live prediction for {len(absent)} hours from {absent[0]}")
    out = research.reindex(index=t, columns=COLUMNS).astype("float64")
    out.loc[after] = live.loc[after, COLUMNS].to_numpy()
    return out


_RULE_CODE: dict = {}


def _reference_functions() -> dict:
    if not _RULE_CODE:
        for file, names in (("evalu.py", ("N",)), ("v3eval.py", ("sig",)),
                            ("v4avg.py", ("pct", "ps"))):
            source = _reference(file)
            found = {node.name: compile(ast.Module([node], []), file, "exec")
                     for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef) and node.name in names}
            if set(found) != set(names):
                raise RuntimeError(f"reference source changed: {file}")
            _RULE_CODE.update(found)
    return _RULE_CODE


def run_rules(Q: pd.DataFrame, pc: np.ndarray, t, *, start: str = "2024-01-01",
              blocked: np.ndarray | None = None) -> SimpleNamespace:
    """Replay the 12 frozen rules from `start`; a blocked decision holds the position."""
    ns = {"np": np, "pd": pd, "Q": Q}
    for code in _reference_functions().values():
        exec(code, ns)
    n = len(t)
    idx = np.arange(int(np.argmax(t >= pd.Timestamp(start))), n)
    idx = idx[t[idx].hour % 4 == 0]
    k4 = np.arange(n)
    ns.update(idx=idx, k4=k4[t[k4].hour % 4 == 0],
              av=(pd.Series(np.log(pc)).diff().rolling(720).std() * np.sqrt(8760)).to_numpy()[idx])
    with np.errstate(all="ignore"):
        signal = ns["sig"]("base_dom")
        pct = ns["pct"](signal)
        if blocked is not None:
            pct = np.where(blocked[idx], np.nan, pct)
        rules = np.array([ns["ps"](pct, e, x) for e in ENTRIES for x in EXITS])
    return SimpleNamespace(idx=idx, rules=rules, exposure=rules.mean(0), pct=pct, signal=signal)


def percentile_at(signal: np.ndarray, t, i: int) -> float | None:
    """v4avg percentile of any hour against its previous 1080 four-hour values."""
    k4 = np.flatnonzero(np.asarray(t.hour % 4 == 0))
    window = signal[k4[k4 < i][-1080:]]
    window = window[np.isfinite(window)]
    if len(window) < 180 or not np.isfinite(signal[i]):
        return None
    return float((window < signal[i]).mean() * 100)


def contributions(models: dict, row: np.ndarray, Q: pd.DataFrame, i: int) -> dict:
    """Ridge coefficient x feature per group, in units of the combined score."""
    x = np.nan_to_num(row)
    total = dict.fromkeys(GROUPS, 0.0)
    groups = [group_of(f) for f in models["features"]]
    for h in HORIZONS:
        std = Q[f"base_dom|{h}|ridge"].iloc[max(0, i - 1439):i + 1].std()
        for group, value in zip(groups, models["ridge"][h][0] * x):
            total[group] += float(value) / float(std) / 6
    return {g: round(v, 4) for g, v in total.items()}


def gate(trades_ok, depth_ok, klines_ok, i: int) -> list[str]:
    """Reasons why hour `i` cannot be scored (empty list: it can)."""
    reasons = []
    if not trades_ok[i]:
        reasons.append("last_hour_lacks_trades")
    if not klines_ok[i]:
        reasons.append("last_hour_lacks_klines")
    window = slice(max(0, i - 167), i + 1)
    if (~(trades_ok[window] & depth_ok[window])).sum() > 0.10 * 168:
        reasons.append("more_than_10pct_of_168h_lack_trades_or_depth")
    return reasons


def decision_times(hour_ts: pd.Timestamp) -> dict:
    decision = hour_ts.floor("4h")
    return {"decision": decision, "execution": decision + pd.Timedelta(minutes=5),
            "next": decision + pd.Timedelta(hours=4)}


def label(percentile: float | None) -> str:
    if percentile is None or not np.isfinite(percentile):
        return "not_available"
    if percentile >= 90:
        return "compra fuerte"
    if percentile <= 10:
        return "venta fuerte"
    return "neutral"


def write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(text.encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, payload: dict) -> None:
    write_text(path, json.dumps(payload, indent=2, allow_nan=False) + "\n")


def append_history(path: Path, row: dict) -> bool:
    """Append one line per decision; a decision already recorded is left untouched."""
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if any(json.loads(line)["decision_ts"] == row["decision_ts"]
           for line in text.splitlines() if line.strip()):
        return False
    write_text(path, text + json.dumps(row, allow_nan=False) + "\n")
    return True
