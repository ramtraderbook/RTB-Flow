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


class HistoryFormulas(unittest.TestCase):
    def test_forecast_formula_mean_of_ridge_and_trees(self):
        import ms_history as hist

        pred = {"base_dom|8|ridge": 0.5}
        for s, value in enumerate((0.1, 0.2, 0.3, 0.4, 0.5)):
            pred[f"base_dom|8|gbm{s}"] = value
        vol = 0.02
        expected = ((0.5 + 0.3) / 2) * vol * np.sqrt(8) * 100
        self.assertAlmostEqual(hist.forecast_percent(pred, vol, 8), round(expected, 4))
        self.assertIsNone(hist.forecast_percent(pred, float("nan"), 8))
        forecasts = hist.forecasts_from_predrow(pred, vol)
        self.assertEqual(set(forecasts), {"8h", "24h", "72h"})
        self.assertAlmostEqual(forecasts["8h"], round(expected, 4))
        self.assertIsNone(forecasts["24h"])

    def test_hourly_volatility_matches_reference_rolling_720(self):
        import ms_history as hist

        g = np.random.default_rng(2)
        pc = 40000 * np.exp(np.cumsum(g.normal(0, 0.003, 900)))
        got = hist.hourly_volatility(pc)
        want = (pd.Series(np.log(pc)).diff().rolling(720, min_periods=600).std().to_numpy())
        self.assertTrue(np.isnan(got[:600]).all())
        np.testing.assert_allclose(got[600:], want[600:], rtol=0, atol=1e-15)

    def test_compact_inputs_by_hand(self):
        import ms_history as hist

        n = 40
        g = np.random.default_rng(5)
        T = g.gamma(2.0, 10.0, (n, 8))
        z = {
            "pc": np.linspace(100.0, 139.0, n),
            "T": T,
            "M": np.stack([np.full(n, 90000.0), np.full(n, 1.5), np.full(n, 1.8)], axis=1),
            "F": np.zeros(n),
            "lev": np.array([[10.0, 11.0, 100.0, 0.0, 0.0],
                             [20.0, 21.0, 110.0, 0.0, 0.0]]),
        }
        z["F"][8] = -2.5
        dom = pd.DataFrame({
            "b1": np.full(n, 300.0), "a1": np.full(n, 100.0),
            "b2": np.full(n, 400.0), "a2": np.full(n, 600.0),
        })
        i = 25
        out = hist.compact_inputs(z, dom, i, price=z["pc"][i])
        row = T[i]
        self.assertAlmostEqual(
            out["large_trade_delta_btc"],
            round((row[2] + row[3]) - (row[6] + row[7]), 6))
        self.assertAlmostEqual(out["small_trade_delta_btc"], round(row[0] - row[4], 6))
        window = T[i - 23:i + 1]
        buys, sells = window[:, :4].sum(), window[:, 4:].sum()
        self.assertAlmostEqual(
            out["delta_ratio_24h"], round((buys - sells) / (buys + sells + 1e-9), 6))
        self.assertAlmostEqual(out["dom_imbalance_1pct"], round((300 - 100) / 400, 6))
        self.assertAlmostEqual(out["dom_imbalance_2pct"], round((400 - 600) / 1000, 6))
        self.assertAlmostEqual(out["open_interest"], 90000.0)
        self.assertAlmostEqual(out["top_trader_ratio"], 1.5)
        self.assertAlmostEqual(out["global_ratio"], 1.8)
        self.assertAlmostEqual(out["funding_bps"], 0.0)
        # i=25 -> day 1, prior day row 0 VPOC 100.0
        self.assertAlmostEqual(out["prior_day_vpoc"], 100.0)
        self.assertAlmostEqual(
            out["prior_day_vpoc_distance_pct"],
            round((z["pc"][i] - 100.0) / 100.0 * 100, 4))
        z["F"][25] = -2.5
        out2 = hist.compact_inputs(z, dom, i, price=z["pc"][i])
        self.assertAlmostEqual(out2["funding_bps"], -2.5)


def _synthetic_history_ctx(n: int = 3000, seed: int = 1):
    import ms_history as hist

    Q, pc, t = synthetic_predictions(n, seed=seed)
    z, dom = synthetic_inputs(n, seed=seed)
    z["pc"] = pc
    z["hi"] = pc * 1.001
    z["lo"] = pc * 0.999
    built = core.build_features(z, dom)
    t = built.t
    Q = Q.reindex(t)
    state = core.run_rules(Q, z["pc"], t, start="2020-01-01")
    features = list(built.X.columns)
    ridge = {h: (np.zeros(len(features)), 0.0) for h in core.HORIZONS}
    months = {core.month_of(ts) for ts in t}
    models = {m: {"month": m, "features": features, "ridge": ridge, "manifest": {"train_end": "x"}}
              for m in months}
    q = {
        "trades_ok": np.ones(n, bool),
        "depth_ok": np.ones(n, bool),
        "klines_ok": np.ones(n, bool),
    }
    ctx = type("Ctx", (), {})()
    ctx.t, ctx.z, ctx.dom, ctx.q, ctx.built, ctx.Q = t, z, dom, q, built, Q
    ctx.state, ctx.models, ctx.vol = state, models, hist.hourly_volatility(z["pc"])
    ctx.month_status = {m: "ok" for m in months}
    ctx.generated_at = "2026-12-25T15:12:00Z"
    ctx.end = n
    return ctx


class HistoryRecordTests(unittest.TestCase):
    def test_record_schema_and_values_by_hand(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        i = 2500
        rec = hist.history_record(ctx, i, source="live")
        required = {
            "approved_for_trading", "hour_ts", "source", "generated_at", "score_status",
            "reason", "score_percentile", "label", "price_close", "price_high", "price_low",
            "forecasts", "contributions_ridge", "decision_ts", "execution_ts",
            "decision_score_percentile",
            "decision_status", "target_exposure", "previous_exposure", "rules",
            "decision_model_month", "model_month", "inputs",
        }
        self.assertEqual(set(rec), required)
        self.assertIs(rec["approved_for_trading"], False)
        self.assertEqual(rec["source"], "live")
        self.assertEqual(rec["hour_ts"], "2020-04-14T05:00:00Z")
        self.assertEqual(rec["score_status"], "ok")
        self.assertEqual(rec["reason"], [])
        raw_pct = core.percentile_at(ctx.state.signal, ctx.t, i)
        self.assertIsNotNone(raw_pct)
        self.assertAlmostEqual(rec["score_percentile"], round(raw_pct, 4))
        self.assertEqual(rec["label"], core.label(raw_pct))
        self.assertAlmostEqual(rec["price_close"], round(float(ctx.z["pc"][i]), 4))
        self.assertAlmostEqual(rec["price_high"], round(float(ctx.z["hi"][i]), 4))
        self.assertAlmostEqual(rec["price_low"], round(float(ctx.z["lo"][i]), 4))
        vol = ctx.vol[i]
        pred = ctx.Q.iloc[i]
        for h in (8, 24, 72):
            ridge = float(pred[f"base_dom|{h}|ridge"])
            trees = float(np.mean([pred[f"base_dom|{h}|gbm{s}"] for s in range(5)]))
            expected = round((ridge + trees) / 2 * vol * np.sqrt(h) * 100, 4)
            self.assertAlmostEqual(rec["forecasts"][f"{h}h"], expected)
        month = core.month_of(ctx.t[i])
        expected_contrib = core.contributions(
            ctx.models[month], ctx.built.X.to_numpy()[i], ctx.Q, i)
        self.assertEqual(rec["contributions_ridge"], expected_contrib)
        pos = int(np.searchsorted(ctx.state.idx, i, side="right") - 1)
        self.assertGreaterEqual(pos, 0)
        d = int(ctx.state.idx[pos])
        self.assertEqual(rec["decision_ts"], hist.iso(ctx.t[d]))
        self.assertEqual(rec["execution_ts"],
                         hist.iso(core.decision_times(ctx.t[d])["execution"]))
        self.assertEqual(rec["decision_model_month"], core.month_of(ctx.t[d]))
        self.assertEqual(rec["model_month"], month)
        self.assertAlmostEqual(rec["target_exposure"], round(float(ctx.state.exposure[pos]), 6))
        self.assertAlmostEqual(rec["previous_exposure"],
                               round(float(ctx.state.exposure[pos - 1]), 6))
        self.assertEqual(rec["decision_score_percentile"],
                         round(float(ctx.state.pct[pos]) * 100, 4))
        self.assertEqual(rec["decision_status"], "applied")
        rules = ctx.state.rules[:, pos]
        self.assertEqual(rec["rules"], {
            "long": int((rules > 0).sum()), "short": int((rules < 0).sum()),
            "flat": int((rules == 0).sum())})
        inputs = rec["inputs"]
        row = ctx.z["T"][i]
        self.assertAlmostEqual(inputs["large_trade_delta_btc"],
                               round(float((row[2] + row[3]) - (row[6] + row[7])), 6))
        self.assertAlmostEqual(inputs["small_trade_delta_btc"], round(float(row[0] - row[4]), 6))
        self.assertIsNotNone(inputs["prior_day_vpoc"])
        self.assertIsNotNone(inputs["prior_day_vpoc_distance_pct"])

    def test_unavailable_hour_is_recorded_with_reason_and_nulls(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        i = 2500
        ctx.q = {k: v.copy() for k, v in ctx.q.items()}
        ctx.q["trades_ok"][i] = False
        ctx.q["depth_ok"][i] = False
        ctx.q["klines_ok"][i] = False
        ctx.z["T"][i] = np.nan
        ctx.z["ext"][i] = np.nan
        ctx.dom.iloc[i] = np.nan
        ctx.z["pc"][i] = np.nan
        ctx.z["hi"][i] = np.nan
        ctx.z["lo"][i] = np.nan
        rec = hist.history_record(ctx, i, source="recalculated")
        self.assertEqual(rec["score_status"], "not_available")
        self.assertIn("last_hour_lacks_trades", rec["reason"])
        self.assertIn("last_hour_lacks_klines", rec["reason"])
        self.assertIn("last_hour_lacks_depth", rec["reason"])
        self.assertIsNone(rec["score_percentile"])
        self.assertIsNone(rec["label"])
        self.assertIsNone(rec["contributions_ridge"])
        self.assertEqual(rec["forecasts"], {"8h": None, "24h": None, "72h": None})
        self.assertIsNone(rec["price_close"])
        self.assertIsNone(rec["price_high"])
        self.assertIsNone(rec["price_low"])
        self.assertIsNone(rec["inputs"]["large_trade_delta_btc"])
        self.assertIsNone(rec["inputs"]["dom_imbalance_1pct"])
        self.assertEqual(rec["source"], "recalculated")

    def test_missing_month_model_marks_unavailable(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        i = 2500
        month = core.month_of(ctx.t[i])
        ctx.month_status[month] = "missing"
        ctx.models.pop(month)
        rec = hist.history_record(ctx, i, source="recalculated")
        self.assertEqual(rec["score_status"], "not_available")
        self.assertEqual(rec["reason"], ["model_not_available_for_month"])
        self.assertIsNone(rec["score_percentile"])
        self.assertIsNone(rec["forecasts"]["8h"])
        self.assertIsNone(rec["contributions_ridge"])
        # Price/inputs are real observed values and remain; nothing is invented for the model.
        self.assertIsNotNone(rec["price_close"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(hist.month_model_status(Path(tmp), "2026-12", ["a"]), "missing")

    def test_history_merge_atomic_dedupe_retention_and_live_protection(self):
        import ms_history as hist

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_history.jsonl"
            r1 = {"hour_ts": "2026-12-25T12:00:00Z", "source": "recalculated",
                  "score_status": "ok", "score_percentile": 10.0}
            hist.merge_history(path, [r1])
            hist.merge_history(path, [dict(r1, score_percentile=20.0)])
            lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["score_percentile"], 20.0)
            self.assertIs(lines[0]["approved_for_trading"], False)

            live = {"hour_ts": "2026-12-25T13:00:00Z", "source": "live",
                    "score_status": "ok", "score_percentile": 55.0}
            hist.merge_history(path, [live])
            before = path.read_bytes()
            hist.merge_history(path, [dict(live, source="recalculated", score_percentile=99.0)])
            self.assertEqual(path.read_bytes(), before)
            hist.merge_history(path, [dict(live, source="live", score_percentile=56.0)])
            lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
            live_row = [x for x in lines if x["hour_ts"] == live["hour_ts"]][0]
            self.assertEqual(live_row["source"], "live")
            self.assertEqual(live_row["score_percentile"], 56.0)

            old = {"hour_ts": "2026-10-01T00:00:00Z", "source": "recalculated",
                   "score_status": "ok", "score_percentile": 1.0}
            hist.merge_history(path, [old])
            lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
            self.assertNotIn("2026-10-01T00:00:00Z", [x["hour_ts"] for x in lines])

            before = path.read_bytes()
            with mock.patch("ms_core.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    hist.merge_history(path, [{"hour_ts": "2026-12-25T14:00:00Z",
                                               "source": "recalculated",
                                               "score_status": "ok"}])
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["model_history.jsonl"])

    def test_backfill_bounds_targets_missing_and_causality(self):
        import ms_history as hist

        self.assertEqual(hist.DEFAULT_BACKFILL_HOURS, 168)
        self.assertEqual(hist.MAX_BACKFILL_HOURS, 168)
        self.assertEqual(hist.validate_backfill_hours(1), 1)
        self.assertEqual(hist.validate_backfill_hours(168), 168)
        for bad in (0, -1, 169, 1000):
            with self.assertRaises(ValueError):
                hist.validate_backfill_hours(bad)
        self.assertEqual(hist.target_hour_indices(100, 24), list(range(76, 100)))
        self.assertEqual(hist.target_hour_indices(10, 168), list(range(0, 10)))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_history.jsonl"
            live_hour = hist.hour_ts_ms(99)
            hist.merge_history(path, [{"hour_ts": hist.iso(pd.Timestamp(live_hour, unit="ms")),
                                       "source": "live", "score_status": "ok",
                                       "score_percentile": 80.0}])
            missing = hist.missing_target_indices(path, 100, 10)
            self.assertEqual(missing, list(range(90, 99)))

        # Causal equality: the record of an hour computed from the full arrays equals
        # the same hour computed from arrays truncated at that hour.
        ctx = _synthetic_history_ctx()
        i = 2500
        full = hist.history_record(ctx, i, source="recalculated")
        zc = {}
        for key, value in ctx.z.items():
            if key in ("lev", "wk"):
                days = -(-(i + 1) // 24)
                zc[key] = value[:days].copy()
            else:
                zc[key] = value[:i + 1].copy()
        dom_c = ctx.dom.iloc[:i + 1].copy()
        qc = {k: v[:i + 1].copy() for k, v in ctx.q.items()}
        Qc = ctx.Q.iloc[:i + 1]
        t = ctx.t[:i + 1]
        built_c = core.build_features(zc, dom_c)
        state_c = core.run_rules(Qc, zc["pc"], built_c.t, start="2020-01-01")
        trunc = type("Ctx", (), {})()
        trunc.t, trunc.z, trunc.dom, trunc.q, trunc.built, trunc.Q = (
            built_c.t, zc, dom_c, qc, built_c, Qc)
        trunc.state, trunc.models, trunc.vol = (
            state_c, ctx.models, hist.hourly_volatility(zc["pc"]))
        trunc.month_status = ctx.month_status
        trunc.generated_at = ctx.generated_at
        trunc.end = i + 1
        short = hist.history_record(trunc, i, source="recalculated")
        self.assertEqual(short, full)

    def test_backfill_fills_missing_only_and_never_overwrites_live(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        end = len(ctx.t)
        now_ms = int((pd.Timestamp("2020-01-01", tz="UTC").value // 10**6)
                     + end * HOUR + 12 * 60_000)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            live_ts = hist.iso(ctx.t[end - 1])
            hist.merge_history(state / "model_history.jsonl", [
                {"hour_ts": live_ts, "source": "live", "score_status": "ok",
                 "score_percentile": 99.0}])
            src = type("Sources", (), {})()
            src.state = state
            src.research = state
            src.data_root = state
            with mock.patch.object(hist, "build_backfill_context", return_value=ctx):
                summary = hist.backfill(src, now_ms, hours=24)
            self.assertEqual(summary["filled"], 23)
            records = {r["hour_ts"]: r for r in hist.read_history(
                state / "model_history.jsonl")}
            self.assertEqual(records[live_ts]["score_percentile"], 99.0)
            self.assertEqual(records[live_ts]["source"], "live")
            self.assertEqual(len(records), 24)
            self.assertTrue(all(r["source"] == "recalculated"
                                for k, r in records.items() if k != live_ts))
            self.assertTrue((state / "model_positions.jsonl").is_file())

    def test_execution_price_from_local_klines_and_position_records(self):
        import ms_history as hist

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            day_dir = tmp / "data_root" / "data" / "btcusdt" / "klines_1m"
            day_dir.mkdir(parents=True)
            exec_ms = int(pd.Timestamp("2026-12-25T12:05:00Z").timestamp() * 1000)
            frame = pd.DataFrame({
                "open_time": [exec_ms - 60_000, exec_ms],
                "open": [120.0, 123.45],
                "high": [121.0, 124.0], "low": [119.0, 122.0], "close": [120.5, 123.5],
            })
            frame.to_parquet(day_dir / "2026-12-25.parquet", index=False)
            src = type("Sources", (), {})()
            src.research = tmp / "research"
            src.data_root = tmp / "data_root"
            price = hist.execution_price_from_klines(src, exec_ms)
            self.assertAlmostEqual(price, 123.45)
            self.assertIsNone(hist.execution_price_from_klines(src, exec_ms + 60_000))

            # Position record overrides history decisions and never marks trading approved.
            ctx = _synthetic_history_ctx()
            i = 2500
            d = int(ctx.state.idx[int(np.searchsorted(ctx.state.idx, i, side="right") - 1)])
            decision_ts = hist.iso(ctx.t[d])
            history_map = {decision_ts: {
                "decision_ts": decision_ts,
                "execution_ts": hist.iso(core.decision_times(ctx.t[d])["execution"]),
                "decision_score_percentile": 70.0,
                "decision_status": "applied",
                "target_exposure": 0.123456,
                "previous_exposure": 0.02,
                "rules": {"long": 2, "short": 0, "flat": 10},
                "model_month": core.month_of(ctx.t[d]),
            }}
            recs = hist.positions_for_window(src, ctx, history_map, len(ctx.t), window_hours=168)
            match = [r for r in recs if r["decision_ts"] == decision_ts][0]
            self.assertIs(match["approved_for_trading"], False)
            self.assertIs(match["virtual"], True)
            self.assertEqual(match["decision_ts"], decision_ts)
            self.assertEqual(match["execution_ts"], history_map[decision_ts]["execution_ts"])
            self.assertAlmostEqual(match["exposure_before"], 0.02)
            self.assertAlmostEqual(match["exposure_after"], 0.123456)
            self.assertAlmostEqual(match["decision_score_percentile"], 70.0)
            self.assertEqual(match["rules"], {"long": 2, "short": 0, "flat": 10})
            self.assertIn("execution_price", match)
            self.assertIsNotNone(match["execution_price"])
            self.assertIn("funding_bps", match)


class ExecutionPriceSources(unittest.TestCase):
    def test_trade_tape_first_trade_at_or_after_minute5_equals_kline_open(self):
        import ms_history as hist

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            exec_ms = int(pd.Timestamp("2026-12-25T12:05:00Z").timestamp() * 1000)
            tape_dir = tmp / "data_root" / "data" / "btcusdt" / "aggTrades_tape" / "2026-12-25"
            tape_dir.mkdir(parents=True)
            trades = pd.DataFrame({
                "agg_trade_id": [1, 2, 3, 4],
                "timestamp": [exec_ms - 1000, exec_ms + 200, exec_ms + 5000, exec_ms + 9000],
                "price": [120.0, 123.45, 123.6, 123.7],
                "quantity": [1.0, 1.0, 1.0, 1.0],
                "is_buyer_maker": [True, False, True, False],
            })
            trades.to_parquet(tape_dir / "seg-1-4.parquet", index=False)
            day_dir = tmp / "data_root" / "data" / "btcusdt" / "klines_1m"
            day_dir.mkdir(parents=True)
            kline = pd.DataFrame({
                "open_time": [exec_ms - 60_000, exec_ms, exec_ms + 60_000],
                "open": [120.0, 123.45, 123.6],
                "high": [121.0, 124.0, 124.0], "low": [119.0, 122.0, 123.0],
                "close": [120.5, 123.5, 123.8],
            })
            kline.to_parquet(day_dir / "2026-12-25.parquet", index=False)
            src = type("Sources", (), {})()
            src.research = tmp / "research"
            src.data_root = tmp / "data_root"
            tape_price = hist.execution_price_from_local_trades(src, exec_ms)
            kline_price = hist.execution_price_from_klines(src, exec_ms)
            self.assertAlmostEqual(tape_price, 123.45)
            self.assertAlmostEqual(tape_price, kline_price)
            # local aggTrades fallback (no tape directory for that day)
            agg_dir = tmp / "data_root" / "data" / "btcusdt" / "aggTrades"
            agg_dir.mkdir(parents=True)
            trades.assign(timestamp=trades.timestamp + 24 * HOUR).to_parquet(
                agg_dir / "2026-12-26.parquet", index=False)
            exec2 = exec_ms + 24 * HOUR
            self.assertAlmostEqual(hist.execution_price_from_local_trades(src, exec2), 123.45)
            self.assertIsNone(hist.execution_price_from_local_trades(src, exec2 + 60_000_000))

    def test_positions_fill_pending_current_hour_from_tape(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        end = len(ctx.t)
        d = int(ctx.state.idx[-1])
        dec_ts = ctx.t[d]
        exec_ts = core.decision_times(dec_ts)["execution"]
        exec_ms = int(pd.Timestamp(exec_ts).value // 1_000_000)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            day = exec_ts.strftime("%Y-%m-%d")
            tape_dir = tmp / "data_root" / "data" / "btcusdt" / "aggTrades_tape" / day
            tape_dir.mkdir(parents=True)
            pd.DataFrame({
                "agg_trade_id": [1, 2],
                "timestamp": [exec_ms - 1000, exec_ms + 300],
                "price": [42000.0, 43210.5],
                "quantity": [1.0, 1.0],
                "is_buyer_maker": [True, False],
            }).to_parquet(tape_dir / "seg-1-2.parquet", index=False)
            src = type("Sources", (), {})()
            src.state = tmp
            src.research = tmp / "research"
            src.data_root = tmp / "data_root"
            # make o5 unavailable for this row to force the tape source
            ctx.z["o5"] = ctx.z["o5"].copy()
            ctx.z["o5"][d + 1:] = np.nan
            recs = hist.positions_for_window(src, ctx, {}, end, window_hours=168)
            match = [r for r in recs if r["decision_ts"] == hist.iso(dec_ts)][0]
            self.assertAlmostEqual(match["execution_price"], 43210.5)


class PositionsFundingSource(unittest.TestCase):
    def test_positions_mark_missing_funding_settlement_unknown(self):
        import ms_history as hist

        ctx = _synthetic_history_ctx()
        end = len(ctx.t)
        d = int(ctx.state.idx[-2])
        d_next = int(ctx.state.idx[-1])
        ctx.z = {k: v.copy() for k, v in ctx.z.items()}
        ctx.z["F"][d + 2:d_next + 2] = np.nan
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = type("Sources", (), {})()
            src.state = tmp
            src.research = tmp / "research"
            src.data_root = tmp / "data_root"
            recs = hist.positions_for_window(src, ctx, {}, end, window_hours=168)
            match = [r for r in recs if r["decision_ts"] == hist.iso(ctx.t[d])][0]
            self.assertIsNone(match["funding_bps"])
