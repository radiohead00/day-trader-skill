"""Offline tests for trader-flow-selector/krx_select.py (runs under pytest or unittest)."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.dirname(HERE)
FIX = os.path.join(HERE, "fixtures")

_spec = importlib.util.spec_from_file_location("krx_select", os.path.join(FOLDER, "krx_select.py"))
ks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ks)

ALL = ["111111", "222222", "333333", "444444", "555555", "666666", "777777", "999999"]


def make_bars(closes, foreign, inst, highs=None):
    highs = highs or [c * 1.01 for c in closes]
    return [{"date": "d%03d" % k, "close": float(c), "high": float(h),
             "foreign": float(a), "institution": float(b)}
            for k, (c, h, a, b) in enumerate(zip(closes, highs, foreign, inst))]


def strong_flow(n):
    return [100.0] * (n - 5) + [50, -30, 80, 60, 90], [50.0] * (n - 5) + [20, 10, -10, 40, 30]


def run_cli(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ks.main(argv)
    return rc, buf.getvalue()


class HardCutoffs(unittest.TestCase):
    def test_too_few_bars_is_insufficient(self):
        f, i = strong_flow(19)
        r = ks.evaluate_bars("A", make_bars([100.0] * 19, f, i))
        self.assertEqual((r["decision"], r["score"]), ("insufficient_data", 0))

    def test_days_raises_the_bar_requirement(self):
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars([100.0 + (k % 2) for k in range(25)], f, i), days=30)
        self.assertEqual(r["decision"], "insufficient_data")
        self.assertIn("need 30 bars", r["reasons"][0])

    def test_rsi_period_raises_the_bar_requirement(self):
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars([100.0 + (k % 2) for k in range(25)], f, i), rsi_period=26)
        self.assertEqual(r["decision"], "insufficient_data")

    def test_nan_zero_negative_and_missing_values(self):
        f, i = strong_flow(25)
        base = [100.0 + (k % 2) for k in range(25)]
        for bad in (float("nan"), 0.0, -5.0, None):
            bars = make_bars(base, f, i)
            bars[10]["close"] = float("nan") if bad is None else bad
            r = ks.evaluate_bars("A", bars)
            self.assertEqual((r["decision"], r["score"]), ("insufficient_data", 0), bad)
        bars = make_bars(base, f, i)
        bars[-1]["foreign"] = float("nan")
        self.assertEqual(ks.evaluate_bars("A", bars)["decision"], "insufficient_data")
        self.assertEqual(ks.evaluate_bars("A", make_bars(base, f, i), price=0)["decision"],
                         "insufficient_data")
        self.assertEqual(ks.evaluate_bars("A", make_bars(base, f, i), price="abc")["decision"],
                         "insufficient_data")

    def test_below_ma20_is_excluded(self):
        closes = [10000 - k * 10 + (40 if k % 2 else -40) for k in range(25)]
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars(closes, f, i))
        self.assertLess(r["disparity"], 100.0)
        self.assertEqual((r["decision"], r["score"], r["cutoffs"]), ("exclude", 0, ["below_ma20"]))

    def test_overextended_is_excluded(self):
        # 19 bars at 100 then a jump: disparity = 112 / ((19*100+112)/20) * 100 = 111.33
        closes = [100.0, 99.0] * 10 + [100.0, 99.0, 100.0, 99.0, 112.0]
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars(closes, f, i), max_rsi=100.0)
        self.assertGreater(r["disparity"], 110.0)
        self.assertEqual(r["cutoffs"], ["overextended"])
        self.assertEqual((r["decision"], r["score"]), ("exclude", 0))

    def test_rsi_over_max_is_excluded(self):
        closes = [10000 + (60 if k % 2 else -60) + k * 5 for k in range(22)] + [9900, 9850, 10150]
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars(closes, f, i), max_rsi=50.0)
        self.assertEqual(r["cutoffs"], ["rsi_overheated"])
        self.assertEqual((r["decision"], r["score"]), ("exclude", 0))

    def test_zero_average_loss_is_rsi_100_not_a_crash(self):
        self.assertEqual(ks.wilder_rsi([float(x) for x in range(1, 30)], 14), 100.0)
        self.assertEqual(ks.wilder_rsi([5.0] * 30, 14), 100.0)
        closes = [10000.0] * 20 + [10010.0, 10020.0, 10030.0, 10040.0, 10050.0]
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars(closes, f, i))
        self.assertEqual(r["rsi"], 100.0)
        self.assertIn("rsi_overheated", r["cutoffs"])

    def test_flow_exit_cutoff(self):
        closes = [10000 + (60 if k % 2 else -60) + k * 5 for k in range(22)] + [9900, 9850, 10150]
        f = [100.0] * 20 + [-200, -100, 50, -100, -100]
        i = [50.0] * 20 + [-50, -50, -10, -20, -30]
        r = ks.evaluate_bars("A", make_bars(closes, f, i))
        self.assertEqual(r["cutoffs"], ["flow_exit"])
        # same negative sum but 2 positive days is not a cutoff
        f2 = [100.0] * 20 + [-200, 10, 50, -100, -100]
        i2 = [50.0] * 20 + [-50, 0, -10, -20, -30]
        r2 = ks.evaluate_bars("A", make_bars(closes, f2, i2))
        self.assertNotIn("flow_exit", r2["cutoffs"])
        self.assertEqual(r2["flow"]["recent5_positive_days"], 2)


class Scores(unittest.TestCase):
    def stats(self, f20, i20, pos5, joint5):
        return {"foreign_sum": f20, "institution_sum": i20, "combined_sum": f20 + i20,
                "recent5_sum": 0, "recent5_positive_days": pos5, "recent5_joint_buy_days": joint5}

    def test_flow_tiers(self):
        self.assertEqual(ks.score_flow(self.stats(10, 10, 3, 1)), 35)
        self.assertEqual(ks.score_flow(self.stats(10, 10, 3, 0)), 25)
        self.assertEqual(ks.score_flow(self.stats(10, 10, 2, 2)), 25)
        self.assertEqual(ks.score_flow(self.stats(10, -5, 3, 1)), 18)
        self.assertEqual(ks.score_flow(self.stats(-5, 10, 4, 0)), 18)
        self.assertEqual(ks.score_flow(self.stats(10, -5, 2, 0)), 8)
        self.assertEqual(ks.score_flow(self.stats(10, 10, 1, 0)), 8)
        self.assertEqual(ks.score_flow(self.stats(-10, 5, 2, 0)), 0)
        self.assertEqual(ks.score_flow(self.stats(0, 0, 0, 0)), 0)

    def test_flow_stats_counts(self):
        f = [1.0] * 20 + [5, -1, 3, 0, 2]
        i = [1.0] * 20 + [5, -4, -1, 1, 2]
        s = ks.flow_stats(f, i, 20)
        self.assertEqual(s["foreign_sum"], 15 + 9)
        self.assertEqual(s["institution_sum"], 15 + 3)
        self.assertEqual(s["recent5_sum"], 12)
        self.assertEqual(s["recent5_positive_days"], 4)
        self.assertEqual(s["recent5_joint_buy_days"], 2)

    def test_disparity_boundaries(self):
        cases = [(100.0, 15), (103.5, 15), (103.5001, 10), (106.0, 10), (106.0001, 4),
                 (108.5, 4), (108.5001, 0), (110.0, 0)]
        for d, want in cases:
            self.assertEqual(ks.score_disparity(d), want, d)
        # float noise on the boundary stays in the lower bucket
        self.assertEqual(ks.score_disparity(10350.0 / 100.0), 15)
        self.assertEqual(ks.score_disparity(103.49999999999999), 15)

    def test_headroom_boundaries(self):
        cases = [(-3.0, 15), (0.0, 15), (0.0001, 12), (2.5, 12), (2.5001, 4), (5.9999, 4),
                 (6.0, 10), (25.0, 10)]
        for h, want in cases:
            self.assertEqual(ks.score_headroom(h), want, h)

    def test_rsi_boundaries(self):
        cases = [(50.0, 10), (62.0, 10), (40.0, 7), (49.99, 7), (62.01, 4), (70.0, 4),
                 (39.99, 0), (70.01, 0), (100.0, 0)]
        for r, want in cases:
            self.assertEqual(ks.score_rsi(r, 70.0), want, r)
        self.assertEqual(ks.score_rsi(66.0, 65.0), 0)
        self.assertEqual(ks.score_rsi(72.0, 75.0), 0)

    def test_ma20_cross_tiers(self):
        self.assertEqual(ks.score_ma20_cross(101.0, 100.0, [24], 24), 25)
        self.assertEqual(ks.score_ma20_cross(101.0, 100.0, [22], 24), 20)
        self.assertEqual(ks.score_ma20_cross(101.0, 100.0, [], 24), 15)
        self.assertEqual(ks.score_ma20_cross(100.0, 100.0, [], 24), 15)
        self.assertEqual(ks.score_ma20_cross(99.0, 100.0, [24], 24), 0)

    def test_cross_detection_today_and_two_days_ago(self):
        closes = [10000 + (60 if k % 2 else -60) + k * 5 for k in range(22)] + [9900, 9850, 10150]
        self.assertEqual(ks.ma20_crosses(closes), [24])
        closes2 = [10000 + (60 if k % 2 else -60) + k * 5 for k in range(20)] + [9900, 9850, 10150, 10160, 10170]
        self.assertEqual(ks.ma20_crosses(closes2), [22])
        f, i = strong_flow(25)
        r = ks.evaluate_bars("A", make_bars(closes2, f, i))
        self.assertEqual(r["ma20_cross_score"], 20)
        # a cross 3 days ago is outside the 3-day window
        closes3 = closes2 + [10175]
        self.assertEqual(ks.ma20_crosses(closes3), [])

    def test_no_prior_ma20_means_no_cross(self):
        closes = [100.0] * 19 + [90.0]
        self.assertEqual(ks.ma20_crosses(closes), [])

    def test_wilder_rsi_known_value(self):
        # 14 alternating +1/-1 changes then +2: avg_gain=(0.5*13+2)/14, avg_loss=0.5*13/14
        closes = [10.0, 11.0] * 7 + [10.0, 12.0]
        r = ks.wilder_rsi(closes, 14)
        g, l = (0.5 * 13 + 2) / 14, (0.5 * 13) / 14
        self.assertAlmostEqual(r, 100 - 100 / (1 + g / l), places=9)
        self.assertIsNone(ks.wilder_rsi([1.0] * 14, 14))

    def test_decision_thresholds(self):
        self.assertEqual(ks.decide(100), "pass")
        self.assertEqual(ks.decide(75), "pass")
        self.assertEqual(ks.decide(74), "watch")
        self.assertEqual(ks.decide(55), "watch")
        self.assertEqual(ks.decide(54), "exclude")
        self.assertEqual(ks.decide(0), "exclude")

    def test_low_score_without_cutoff_is_exclude(self):
        # cleared every cutoff, but flow 0 + cross 20 + disparity 15 + headroom 4 + rsi 10 = 49
        closes = [100.0, 98.0] * 10 + [100.0, 98.0, 101.0, 99.0, 102.0, 102.5]
        highs = [c * 1.01 for c in closes]
        highs[12] = 106.6
        f = [-10.0] * 21 + [5, -1, 3, 2, 1]
        i = [-10.0] * 21 + [-1, -1, -1, -1, -1]
        r = ks.evaluate_bars("A", make_bars(closes, f, i, highs))
        self.assertEqual(r["cutoffs"], [])
        self.assertEqual([r[k] for k in ("flow_score", "ma20_cross_score", "disparity_score",
                                         "headroom_score", "rsi_score")], [0, 20, 15, 4, 10])
        self.assertEqual((r["score"], r["decision"]), (49, "exclude"))


class Sorting(unittest.TestCase):
    def item(self, code, score, flow, cross, disp):
        return {"code": code, "score": score, "flow_score": flow, "ma20_cross_score": cross, "disparity": disp}

    def test_tie_breaks(self):
        items = [
            self.item("000005", 80, 25, 25, 101.0),
            self.item("000004", 80, 35, 15, 102.0),
            self.item("000003", 80, 35, 20, 103.0),
            self.item("000002", 80, 35, 20, 101.0),
            self.item("000001", 80, 35, 20, 101.0),
            self.item("000009", 90, 0, 0, 109.0),
            self.item("000000", 0, 0, 0, None),
        ]
        got = [x["code"] for x in sorted(items, key=ks.sort_key)]
        self.assertEqual(got, ["000009", "000001", "000002", "000003", "000004", "000005", "000000"])


class Offline(unittest.TestCase):
    def test_fixtures_end_to_end(self):
        res = ks.select(ALL, offline_dir=FIX)
        by = {x["code"]: x for x in res["candidates"]}
        self.assertEqual((by["111111"]["decision"], by["111111"]["score"]), ("pass", 97))
        self.assertEqual([by["111111"][k] for k in ("flow_score", "ma20_cross_score", "disparity_score",
                                                     "headroom_score", "rsi_score")], [35, 25, 15, 12, 10])
        self.assertEqual(by["111111"]["name"], "PASS SAMPLE")
        self.assertEqual((by["222222"]["decision"], by["222222"]["score"]), ("watch", 60))
        self.assertEqual(by["333333"]["cutoffs"], ["below_ma20"])
        self.assertEqual(by["444444"]["cutoffs"], ["overextended", "rsi_overheated"])
        self.assertEqual(by["555555"]["cutoffs"], ["flow_exit"])
        for c in ("666666", "777777", "999999"):
            self.assertEqual((by[c]["decision"], by[c]["score"]), ("insufficient_data", 0), c)
        for c in ("333333", "444444", "555555"):
            self.assertEqual((by[c]["decision"], by[c]["score"]), ("exclude", 0), c)
        self.assertEqual(res["selected"], ["111111"])
        self.assertEqual([x["code"] for x in res["candidates"]],
                         ["111111", "222222", "333333", "555555", "444444", "666666", "777777", "999999"])

    def test_cli_json_is_deterministic(self):
        rc1, out1 = run_cli(list(reversed(ALL)) + ["--offline", FIX, "--json"])
        rc2, out2 = run_cli(ALL + ["--offline", FIX, "--json"])
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertEqual(out1, out2)
        doc = json.loads(out1)
        self.assertEqual(doc["selected"], ["111111"])
        for x in doc["candidates"]:
            self.assertIsInstance(x["score"], int)
            self.assertTrue(0 <= x["score"] <= 100)

    def test_cli_text_output(self):
        rc, out = run_cli(["111111", "333333", "--offline", FIX])
        self.assertEqual(rc, 0)
        self.assertIn("111111: decision=pass score=97", out)
        self.assertIn("selected: 111111", out)

    def test_csv_and_json_give_the_same_result(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(FIX, "111111.json"), encoding="utf-8") as fh:
                bars = json.load(fh)["bars"]
            with open(os.path.join(tmp, "123456.csv"), "w", encoding="utf-8") as fh:
                fh.write("date,close,high,foreign,institution\n")
                for b in reversed(bars):  # out of order on purpose; dates sort it
                    fh.write("%s,%s,%s,%s,%s\n" % (b["date"], b["close"], b["high"],
                                                   b["foreign"], b["institution"]))
            with open(os.path.join(tmp, "654321.json"), "w", encoding="utf-8") as fh:
                json.dump(bars, fh)
            a = ks.evaluate_candidate("123456", offline_dir=tmp)
            b = ks.evaluate_candidate("654321", offline_dir=tmp)
            for k in ("decision", "score", "disparity", "rsi", "headroom_pct"):
                self.assertEqual(a[k], b[k], k)
            self.assertEqual(a["score"], 97)
        finally:
            shutil.rmtree(tmp)

    def test_no_offline_dir_is_insufficient_not_a_crash(self):
        r = ks.evaluate_candidate("111111")
        self.assertEqual((r["decision"], r["score"]), ("insufficient_data", 0))


class SourceRules(unittest.TestCase):
    def test_no_em_dash_and_py39_hints(self):
        for path in (os.path.join(FOLDER, "krx_select.py"), os.path.abspath(__file__)):
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn(chr(0x2014), src, path)
            if path.endswith("krx_select.py"):
                self.assertNotRegex(src, r"(?<![\w.])(list|dict|tuple)\[", path)
                self.assertNotRegex(src, r":\s*\w+\s*\|\s*None", path)


if __name__ == "__main__":
    unittest.main()
