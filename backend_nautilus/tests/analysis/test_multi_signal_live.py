"""Synthetic tests for the live, display-only btc_multi_signal v1 score (T5).

unittest only, so it runs with pytest (production venv) or directly with the research
venv: ``python -B backend_nautilus/tests/analysis/test_multi_signal_live.py``.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
LIVE = ROOT / "scripts/research/btc_multi_signal/live"
REF = ROOT / "scripts/research/btc_multi_signal/reference"
sys.path.insert(0, str(LIVE))

import ms_core as core  # noqa: E402
import ms_inputs as inputs  # noqa: E402

HAS_ML = all(importlib.util.find_spec(m) for m in ("sklearn", "lightgbm"))
HOUR = 3_600_000
DAY0 = 1_798_761_600_000  # 2027-01-01 00:00 UTC


def synthetic_inputs(hours: int = 3000, seed: int = 1):
    g = np.random.default_rng(seed)
    days = hours // 24
    pc = 40000 * np.exp(np.cumsum(g.normal(0, 0.004, hours)))
    z = dict(
        pc=pc, hi=pc * 1.003, lo=pc * 0.997,
        T=g.gamma(2.0, 100.0, (hours, 8)), ext=g.gamma(2.0, 50.0, (hours, 4)),
        lev=pc[:days * 24:24, None] * np.array([0.99, 1.01, 1.0, 0.98, 1.02]),
        wk=pc[:days * 24:24, None] * np.array([0.98, 1.02, 1.0]),
        F=np.where(np.arange(hours) % 8 == 0, g.normal(1, 0.3, hours), 0.0),
        M=np.exp(g.normal(0, 0.05, (hours, 3))) * np.array([80000.0, 1.5, 1.8]),
        o5=pc * np.exp(g.normal(0, 0.001, hours)),
    )
    dom = pd.DataFrame(g.gamma(20.0, 200.0, (hours, 10)),
                       columns=[f"{s}{p}" for s in "ba" for p in range(1, 6)])
    return z, dom


class FeatureEquality(unittest.TestCase):
    def test_features_equal_reference_scripts(self):
        z, dom = synthetic_inputs()
        built = core.build_features(z, dom)
        with tempfile.TemporaryDirectory() as tmp:
            np.savez(Path(tmp) / "hourly.npz", **z)
            dom.to_parquet(Path(tmp) / "dom_hourly.parquet")
            # Independent execution of the untouched reference sources, ML libs stubbed.
            program = (
                "import sys,types\n"
                "for n in ('sklearn','sklearn.linear_model','lightgbm'):\n"
                "    sys.modules[n]=types.ModuleType(n)\n"
                "sys.modules['sklearn.linear_model'].Ridge=None\n"
                f"R=r'{REF}'\n"
                "m=open(R+'/model.py').read().split(\"ms=pd.date_range\")[0]\n"
                "sys.argv=['model.py','real'];exec(m)\n"
                "v=open(R+'/v3.py').read()\n"
                "exec(v[v.index('H=pd.read_parquet'):v.index('sets={')])\n"
                "pd.concat([Bp,Dm],axis=1).to_parquet('ref.parquet')\n"
            )
            subprocess.run([sys.executable, "-B", "-c", program], cwd=tmp, check=True,
                           capture_output=True)
            ref = pd.read_parquet(Path(tmp) / "ref.parquet")
        self.assertEqual(list(built.X.columns), list(ref.columns))
        np.testing.assert_array_equal(built.X.to_numpy(), ref.to_numpy())
        self.assertGreater(np.isfinite(built.X.to_numpy()[-1]).sum(), 100)

    def test_every_feature_has_exactly_one_group(self):
        built = core.build_features(*synthetic_inputs(1500))
        groups = [core.group_of(name) for name in built.X.columns]
        self.assertEqual(set(groups), set(core.GROUPS))


class Training(unittest.TestCase):
    def test_month_of_matches_reference_test_window(self):
        self.assertEqual(core.month_of(pd.Timestamp("2027-01-01 00:00")), "2026-12")
        self.assertEqual(core.month_of(pd.Timestamp("2027-01-01 01:00")), "2027-01")

    def test_window_and_purge(self):
        t = pd.date_range("2020-01-01", periods=6000, freq="h") + pd.Timedelta(hours=1)
        y = np.ones(6000)
        y[2500] = np.nan
        ret168 = np.ones(6000)
        ret168[2502] = np.nan
        mask = core.training_mask(t, y, ret168, "2020-07")
        chosen = np.flatnonzero(mask)
        last_allowed = pd.Timestamp("2020-07-01") - pd.Timedelta(hours=73)
        self.assertLessEqual(t[chosen[-1]], last_allowed)
        self.assertGreater(t[chosen[-1]] + pd.Timedelta(hours=2), last_allowed)
        self.assertEqual(chosen[0], 2202)  # even rows above index 2200
        self.assertTrue((chosen % 2 == 0).all())
        self.assertNotIn(2500, chosen)
        self.assertNotIn(2502, chosen)

    @unittest.skipUnless(HAS_ML, "sklearn/lightgbm not installed (research venv only)")
    def test_train_save_load_predict_and_refusals(self):
        built = core.build_features(*synthetic_inputs(6000))
        month = "2020-08"
        with tempfile.TemporaryDirectory() as tmp:
            manifest = core.train_month(built, month, Path(tmp), {"hourly.npz": "x"})
            last = pd.Timestamp(manifest["train_end"])
            self.assertLessEqual(last, pd.Timestamp("2020-08-01") - pd.Timedelta(hours=73))
            self.assertEqual(manifest["features"], list(built.X.columns))
            self.assertIn("lightgbm", manifest["versions"])
            models = core.load_models(Path(tmp), month, list(built.X.columns))
            frame = core.predict_month(models, built.X.iloc[-50:])
            self.assertEqual(frame.shape, (50, 18))

            from sklearn.linear_model import Ridge
            M = built.X.to_numpy()
            mask = core.training_mask(built.t, built.Y[8], built.A["ret168"].to_numpy(), month)
            direct = Ridge(alpha=5000.0).fit(np.nan_to_num(M)[mask], built.Y[8][mask])
            np.testing.assert_array_equal(frame["base_dom|8|ridge"].to_numpy(),
                                          direct.predict(np.nan_to_num(M[-50:])))

            with self.assertRaises(core.ModelMismatch):
                core.load_models(Path(tmp), "2020-09", list(built.X.columns))
            with self.assertRaises(core.ModelMismatch):
                core.load_models(Path(tmp), month, list(built.X.columns)[::-1])
            victim = Path(tmp) / month / "ridge_8.json"
            victim.write_text(victim.read_text() + " ")
            with self.assertRaises(core.ModelMismatch):
                core.load_models(Path(tmp), month, list(built.X.columns))

    def test_refuses_manifest_of_other_month_or_features(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "2026-12"
            folder.mkdir()
            (folder / "manifest.json").write_text(json.dumps(
                {"month": "2026-11", "features": ["a"], "files": {}, "reference": {}}))
            with self.assertRaisesRegex(core.ModelMismatch, "month"):
                core.load_models(Path(tmp), "2026-12", ["a"])
            (folder / "manifest.json").write_text(json.dumps(
                {"month": "2026-12", "features": ["a"], "files": {}, "reference": {}}))
            with self.assertRaisesRegex(core.ModelMismatch, "feature"):
                core.load_models(Path(tmp), "2026-12", ["a", "b"])
            with self.assertRaisesRegex(core.ModelMismatch, "train"):
                core.load_models(Path(tmp), "2027-01", ["a"])


def synthetic_predictions(n: int, seed: int = 4):
    t = pd.date_range("2020-01-01", periods=n, freq="h") + pd.Timedelta(hours=1)
    g = np.random.default_rng(seed)
    cols = {}
    for h in (8, 24, 72):
        base = pd.Series(g.normal(0, 1, n)).ewm(span=48).mean().to_numpy()
        cols[f"base_dom|{h}|ridge"] = base + g.normal(0, 0.05, n)
        for s in range(5):
            cols[f"base_dom|{h}|gbm{s}"] = base + g.normal(0, 0.05, n)
    pc = 40000 * np.exp(np.cumsum(g.normal(0, 0.004, n)))
    return pd.DataFrame(cols, index=t), pc, t


def reference_positions(Q, pc, t, start):
    """The literal reference code: v4avg pct/ps applied to the v3eval signal."""
    ns = {"np": np, "pd": pd, "Q": Q}
    for file, names in (("evalu.py", ("N",)), ("v3eval.py", ("sig",)), ("v4avg.py", ("pct", "ps"))):
        source = (REF / file).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                exec(ast.get_source_segment(source, node), ns)
    n = len(t)
    idx = np.arange(int(np.argmax(t >= pd.Timestamp(start))), n)
    idx = idx[t[idx].hour % 4 == 0]
    k4 = np.arange(n)
    ns.update(idx=idx, k4=k4[t[k4].hour % 4 == 0],
              av=(pd.Series(np.log(pc)).diff().rolling(720).std() * np.sqrt(8760)).to_numpy()[idx])
    pct = ns["pct"](ns["sig"]("base_dom"))
    return idx, np.array([ns["ps"](pct, e, x) for e in (.8, .85, .9, .95) for x in (.4, .5, .6)])


class Rules(unittest.TestCase):
    N, START = 7000, "2020-04-01"

    def test_equals_reference_and_only_moves_on_decision_hours(self):
        Q, pc, t = synthetic_predictions(self.N)
        state = core.run_rules(Q, pc, t, start=self.START)
        idx, ref = reference_positions(Q, pc, t, self.START)
        np.testing.assert_array_equal(state.idx, idx)
        np.testing.assert_array_equal(state.rules, ref)
        np.testing.assert_array_equal(state.exposure, ref.mean(0))
        self.assertTrue((t[state.idx].hour % 4 == 0).all())
        self.assertGreater(np.count_nonzero(np.diff(state.exposure)), 10)

    def test_continuity_across_research_live_seam(self):
        Q, pc, t = synthetic_predictions(self.N)
        seam = t[5000]
        research = Q[Q.index <= seam]
        live = Q[Q.index > seam]
        spliced = core.splice_predictions(research, live, t, seam)
        np.testing.assert_array_equal(spliced.to_numpy(), Q.to_numpy())
        full = core.run_rules(Q, pc, t, start=self.START)
        joined = core.run_rules(spliced, pc, t, start=self.START)
        np.testing.assert_array_equal(joined.exposure, full.exposure)
        # state is not restarted flat at the seam: find a seam with an open position
        k = int(np.flatnonzero(full.exposure != 0)[-1])
        restarted = core.run_rules(Q, pc, t, start=str(t[full.idx[k]]))
        self.assertNotEqual(full.exposure[k], 0.0)
        self.assertEqual(joined.exposure[k], full.exposure[k])
        self.assertEqual(restarted.idx[0], full.idx[k])

    def test_missing_live_predictions_are_refused(self):
        Q, _, t = synthetic_predictions(3000)
        with self.assertRaises(ValueError):
            core.splice_predictions(Q.iloc[:2000], Q.iloc[2001:], t, t[1999])

    def test_blocked_decision_holds_previous_state(self):
        Q, pc, t = synthetic_predictions(self.N)
        full = core.run_rules(Q, pc, t, start=self.START)
        k = int(np.flatnonzero(np.diff(full.exposure))[-1]) + 1
        blocked = np.zeros(len(t), bool)
        blocked[full.idx[k]] = True
        held = core.run_rules(Q, pc, t, start=self.START, blocked=blocked)
        self.assertEqual(held.exposure[k], full.exposure[k - 1])
        np.testing.assert_array_equal(held.exposure[:k], full.exposure[:k])


class Output(unittest.TestCase):
    def test_decision_hours(self):
        d = core.decision_times(pd.Timestamp("2026-12-24 15:00"))
        self.assertEqual(d["decision"], pd.Timestamp("2026-12-24 12:00"))
        self.assertEqual(d["execution"], pd.Timestamp("2026-12-24 12:05"))
        self.assertEqual(d["next"], pd.Timestamp("2026-12-24 16:00"))
        d = core.decision_times(pd.Timestamp("2026-12-24 00:00"))
        self.assertEqual(d["decision"], pd.Timestamp("2026-12-24 00:00"))

    def test_label_thresholds(self):
        self.assertEqual(core.label(100.0), "compra fuerte")
        self.assertEqual(core.label(90.0), "compra fuerte")
        self.assertEqual(core.label(89.99), "neutral")
        self.assertEqual(core.label(10.01), "neutral")
        self.assertEqual(core.label(10.0), "venta fuerte")
        self.assertEqual(core.label(0.0), "venta fuerte")
        self.assertEqual(core.label(None), "not_available")
        self.assertEqual(core.label(float("nan")), "not_available")

    def test_history_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            row = {"decision_ts": "2026-12-24T12:00:00Z", "target_exposure": 0.5}
            self.assertTrue(core.append_history(path, row))
            before = path.read_bytes()
            self.assertFalse(core.append_history(path, dict(row, target_exposure=0.9)))
            self.assertEqual(path.read_bytes(), before)
            self.assertTrue(core.append_history(path, dict(row, decision_ts="2026-12-24T16:00:00Z")))
            self.assertEqual(len(path.read_text().splitlines()), 2)

    def test_atomic_write_keeps_old_file_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "score.json"
            core.write_json(path, {"a": 1})
            with mock.patch("ms_core.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    core.write_json(path, {"a": 2})
            self.assertEqual(json.loads(path.read_text()), {"a": 1})
            self.assertEqual(os.listdir(tmp), ["score.json"])
            with self.assertRaises(ValueError):
                core.write_json(path, {"a": float("nan")})


class Validity(unittest.TestCase):
    def test_gate(self):
        ok = np.ones(400, bool)
        self.assertEqual(core.gate(ok, ok, ok, 399), [])
        trades = ok.copy()
        trades[399] = False
        self.assertIn("last_hour_lacks_trades", core.gate(trades, ok, ok, 399))
        klines = ok.copy()
        klines[399] = False
        self.assertIn("last_hour_lacks_klines", core.gate(ok, ok, klines, 399))
        depth = ok.copy()
        depth[399 - 15:399 + 1] = False  # 16/168 = 9.5 %
        self.assertEqual(core.gate(ok, depth, ok, 399), [])
        depth[399 - 16] = False  # 17/168 = 10.1 %
        self.assertIn("more_than_10pct_of_168h_lack_trades_or_depth",
                      core.gate(ok, depth, ok, 399))
        older = ok.copy()
        older[:399 - 168 + 1] = False
        self.assertEqual(core.gate(older, older, ok, 399), [])

    def test_missing_trades_and_depth_become_nan_features(self):
        z, dom = synthetic_inputs(3000)
        z["T"][-1] = np.nan
        z["ext"][-1] = np.nan
        dom.iloc[-1] = np.nan
        built = core.build_features(z, dom)
        last = built.X.iloc[-1]
        for name in ("d_all1", "d_all168", "agg_lo1", "imb1_1", "depth1"):
            self.assertTrue(np.isnan(last[name]), name)
        self.assertTrue(np.isfinite(last["ret1"]))


def agg_frame(seed: int = 3, n: int = 6000, hours: int = 24):
    g = np.random.default_rng(seed)
    ts = np.sort(DAY0 + g.integers(0, hours * HOUR, n))
    return pd.DataFrame(dict(
        agg_trade_id=np.arange(1000, 1000 + n), timestamp=ts,
        price=np.round(40000 + np.cumsum(g.normal(0, 3, n)), 1),
        quantity=np.round(g.exponential(1.0, n) ** 2, 3) + 0.001,
        is_buyer_maker=g.random(n) < 0.5))


class Inputs(unittest.TestCase):
    def test_trade_aggregation_matches_reference_footprint_method(self):
        a = agg_frame()
        out = inputs.aggregate_trades(a, DAY0)
        notional = a.price * a.quantity
        hour = ((a.timestamp - DAY0) // HOUR).to_numpy()
        for j, (maker, low, high) in enumerate(
                (m, lo, hi) for m in (False, True)
                for lo, hi in ((0, 1e4), (1e4, 1e5), (1e5, 1e6), (1e6, np.inf))):
            m = (a.is_buyer_maker == maker) & (notional >= low) & (notional < high)
            np.testing.assert_allclose(
                out["T"][:, j], np.bincount(hour[m], a.quantity[m], minlength=24))
        bucket = (np.floor(a.price / 10 + 1e-9) * 10).astype(int)
        h5 = pd.DataFrame(dict(b=bucket, buy=a.quantity.where(~a.is_buyer_maker, 0),
                               sell=a.quantity.where(a.is_buyer_maker, 0)))[hour == 5]
        lv = h5.groupby("b").sum()
        lo, hi = lv.index.min(), lv.index.max()
        w = (hi - lo) * .2
        np.testing.assert_allclose(out["ext"][5], [
            lv.buy[lv.index <= lo + w].sum(), lv.sell[lv.index <= lo + w].sum(),
            lv.buy[lv.index >= hi - w].sum(), lv.sell[lv.index >= hi - w].sum()])
        self.assertTrue(out["ok"].all())
        self.assertAlmostEqual(out["profile"].sum(), a.quantity.sum(), places=6)

    def test_gap_or_empty_hour_is_invalid_not_zero(self):
        a = agg_frame()
        hour = (a.timestamp - DAY0) // HOUR
        a = a[~((hour == 7) | ((hour == 9) & (a.index % 2 == 0)))]
        out = inputs.aggregate_trades(a, DAY0)
        for h in (7, 9):
            self.assertFalse(out["ok"][h])
            self.assertTrue(np.isnan(out["T"][h]).all() and np.isnan(out["ext"][h]).all())
        self.assertTrue(out["ok"][12])
        partial = inputs.aggregate_trades(agg_frame(hours=10), DAY0)
        self.assertTrue(partial["ok"][8])
        self.assertFalse(partial["ok"][9:].any())

    def test_value_area_is_the_reference_function(self):
        profile = inputs.aggregate_trades(agg_frame(), DAY0)["profile"]
        source = (REF / "data.py").read_text(encoding="utf-8")
        ns: dict = {"np": np}
        node = next(n for n in ast.parse(source).body
                    if isinstance(n, ast.FunctionDef) and n.name == "va")
        exec(ast.get_source_segment(source, node), ns)
        levels = inputs.day_levels(profile)
        self.assertEqual(list(levels), [*ns["va"](profile), profile.index.min(),
                                        profile.index.max() + 10])

    def test_week_value_area_needs_all_seven_days(self):
        profile = inputs.aggregate_trades(agg_frame(), DAY0)["profile"]
        sunday = pd.Timestamp("2027-01-03")
        profiles = {sunday - pd.Timedelta(days=k): profile for k in range(7)}
        previous = np.array([1.0, 2.0, 3.0])
        week = inputs.week_levels(sunday, profiles, previous)
        self.assertEqual(list(week), list(inputs.value_area(
            pd.concat([profile] * 7).groupby(level=0).sum())))
        profiles.pop(sunday - pd.Timedelta(days=3))
        self.assertTrue(np.isnan(inputs.week_levels(sunday, profiles, previous)).all())
        monday = sunday + pd.Timedelta(days=1)
        np.testing.assert_array_equal(inputs.week_levels(monday, {}, previous), previous)

    def test_dom_day_matches_reference_and_flags(self):
        g = np.random.default_rng(8)
        rows = []
        for hour in range(4):
            for k in range(120):
                stamp = pd.Timestamp("2027-01-01") + pd.Timedelta(hours=hour, seconds=30 * k)
                base = g.gamma(20, 50)
                for p in (-5, -4, -3, -2, -1, -0.2, 0.2, 1, 2, 3, 4, 5):
                    depth = abs(p) * 1000 + base if hour != 2 else abs(p) * 1000.0
                    if hour == 3 and k == 5 and p == 1:
                        depth = 9e9  # cumulative depth no longer monotonic
                    if hour == 0 and k == 7 and p == -5:
                        depth = 0.0  # reference drops the whole snapshot
                    rows.append((stamp.strftime("%Y-%m-%d %H:%M:%S"), p, depth, depth * 1e4))
        raw = pd.DataFrame(rows, columns=["timestamp", "percentage", "depth", "notional"])
        out, flags = inputs.dom_day(raw, int(DAY0))

        x = raw.copy()
        x["ts"] = pd.to_datetime(x.timestamp, utc=True).astype("datetime64[ms, UTC]").astype("int64")
        x["p"] = x.percentage.round(2)
        w = x[x.p.abs() >= 1].pivot_table(index="ts", columns="p", values="depth", aggfunc="last")
        w.columns = [f'{"b" if k < 0 else "a"}{int(abs(k))}' for k in w.columns]
        w = w[~((w <= 0).any(axis=1) | w.isna().any(axis=1))]
        ref = w.groupby((w.index - DAY0) // HOUR).mean()
        np.testing.assert_allclose(out.loc[0:3, ref.columns].to_numpy(), ref.to_numpy())
        self.assertEqual(out.loc[0, "n"], 119)
        self.assertTrue(out.loc[4:].isna().all().all())
        self.assertEqual(flags, {2: "frozen", 3: "inconsistent"})

    def test_positioning_rule_matches_data_py(self):
        H = DAY0 + np.arange(1, 7) * HOUR
        metrics = pd.DataFrame(dict(
            ts=[DAY0 + HOUR - 600_000, DAY0 + HOUR - 300_000, DAY0 + 2 * HOUR - 900_000],
            oi=[1.0, 99.0, 2.0], top=[1.1, 9.0, -1.0], glob=[1.2, 9.0, 1.3]))
        M, used = inputs.positioning_at(metrics, H)
        np.testing.assert_array_equal(M[0], [1.0, 1.1, 1.2])  # <= H-10 min
        self.assertEqual(M[1, 0], 2.0)
        self.assertTrue(np.isnan(M[1, 1]))  # non-positive is missing
        self.assertTrue(np.isnan(M[3:]).all())  # older than 1 h
        self.assertEqual(used[0], DAY0 + HOUR - 600_000)

    def test_funding_missing_settlement_is_nan_not_zero(self):
        rows = [(DAY0 + 3, 0.0001), (DAY0 + 16 * HOUR, -0.0002)]
        F = inputs.funding_hours(rows, DAY0, 25)
        self.assertAlmostEqual(F[0], 1.0)
        self.assertTrue(np.isnan(F[8]))
        self.assertAlmostEqual(F[16], -2.0)
        self.assertEqual(F[1], 0.0)


if __name__ == "__main__":
    unittest.main()
