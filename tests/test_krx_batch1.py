"""Batch 1 of the KRX port: trader-exit, trader-budget, trader-risk and
trader-timemachine with "market": "KRX". Offline: the bars come from
tests/krx_fixtures.py (seeded, synthetic 005930.KS), every won checked by hand.

The trade: 005930 (KOSPI) on Wednesday 2026-12-09. Opening range 70,500 to
69,700, first close above it 70,700 at 09:20 (bar 3). Stop at the midpoint
70,100 (600 won a share), 2R target 71,900. A 5,000,000 won budget with the
KRX example config sizes it to 53 shares (the 75 % position cap binds), max
loss 40,349 won with fees and tax, 1.36R after costs."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT
import krx_fixtures as kf

exitp = load("trader-exit", "exit")
size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
tm = load("trader-timemachine", "timemachine")
krx = load("trader-budget", "krx_utils")

KRX_CFG_PATH = os.path.join(ROOT, "trader-budget", "config.krx.example.json")
NOW = "2026-12-09 09:21"
TODAY = "2026-12-09"
PLAN = {"created_by": "trader-exit", "market": "KRX", "exchange": "KOSPI", "currency": "KRW", "symbol": "005930",
        "side": "buy", "date": TODAY, "setup": "orb", "entry": 70700, "entry_time": "09:20", "entry_bar": 3,
        "interval": "5m", "opening_range": {"high": 70500, "low": 69700, "minutes": 15},
        "stop": 70100, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
        "target": 71900, "target_r": 2.0, "target_label": "2R (two times the risk)",
        "risk_per_share": 600, "reward_risk": 2.0, "flat_by": "15:15"}


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def krx_cfg(**over):
    with open(KRX_CFG_PATH) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def at(text):
    return krx.parse_now_kst(text)


def ck(stop, target="2R", entry=70700, oh=70500, ol=69700, atr=None, n=None):
    sr, sp = exitp.parse_stop(stop)
    tr, tp = exitp.parse_target(target)
    return exitp.compute_krx(entry, sr, sp, tr, tp, oh, ol, atr, n)


class InTempDir(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.mkdir("trader")
        self.chart = kf.write_chart(self.d)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def write(self, path, doc):
        with open(path, "w") as fh:
            json.dump(doc, fh)

    def read(self, path):
        with open(path) as fh:
            return json.load(fh)


# ---------------------------------------------------------------- trader-exit

class ExitMath(unittest.TestCase):
    def test_or_mid_on_the_tick(self):
        p = ck("or-mid")
        self.assertEqual((p["entry"], p["stop"], p["risk"], p["target"]), (70700, 70100, 600, 71900))
        self.assertEqual(ck("or-mid", "1R")["target"], 71300)
        self.assertEqual(p["entry_note"], "")

    def test_stops_round_down_and_entries_round_up(self):
        p = ck("pct:1")                         # 70,700 x 0.99 = 69,993 -> 69,900
        self.assertEqual((p["stop"], p["risk"], p["target"]), (69900, 800, 72300))
        self.assertIn("rounded down to the 100 won tick", p["stop_detail"])
        p = ck("price:69950", "1.5R")           # 69,950 -> 69,900; 70,700 + 1,200 = 71,900
        self.assertEqual((p["stop"], p["target"]), (69900, 71900))
        p = ck("pct:1", entry=70650)            # off the tick: the entry rounds up first
        self.assertEqual(p["entry"], 70700)
        self.assertIn("rounded up to 70,700 won", p["entry_note"])

    def test_band_edges(self):
        p = ck("pct:1", entry=50050)            # 50,050 -> 50,100; x 0.99 = 49,599 -> 49,550 (a 50 won tick)
        self.assertEqual((p["entry"], p["stop"], p["risk"]), (50100, 49550, 550))
        self.assertEqual(p["target"], 51200)    # 50,100 + 1,100
        p = ck("price:1995", entry=2003)        # 2,003 -> 2,005 (5 won tick)
        self.assertEqual((p["entry"], p["stop"]), (2005, 1995))

    def test_targets_round_down_and_refusals(self):
        self.assertEqual(ck("or-mid", "price:72050")["target"], 72000)
        with self.assertRaises(exitp.PlanError) as cm:
            ck("price:70600", "0.5R")           # 70,750 floors to 70,700, the entry
        self.assertIn("at or below the entry", str(cm.exception))
        with self.assertRaises(exitp.PlanError):
            ck("price:70700")
        with self.assertRaises(exitp.PlanError):
            ck("or-mid", entry=70000)            # the midpoint is above this entry


class ExitCli(InTempDir):
    def plan(self, *args):
        return run(exitp, ["plan", "--now", NOW] + list(args))

    def test_market_from_the_config(self):
        self.write(os.path.join("trader", "config.json"), krx_cfg())
        code, text, err = self.plan("--symbol", "005930", "--entry", "70700", "--or-high", "70500", "--or-low", "69700",
                                    "--time", "09:20", "--entry-bar", "3", "--date", TODAY, "--write")
        self.assertEqual(code, 0, err)
        p = self.read(os.path.join("trader", "plan.json"))
        for k, v in PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertIn("Stop          70,100 won  opening-range midpoint", text)
        self.assertIn("Reward:risk   2.0 before costs", text)
        self.assertIn("Flat by       15:15 KST", text)
        self.assertIn("trader-budget shows it after them", text)
        code, text, _ = run(exitp, ["show", "--now", "2026-12-09 10:00"])
        self.assertEqual(code, 0)
        self.assertIn("71,900 won", text)
        self.assertNotIn("not today", text)
        code, text, _ = run(exitp, ["show", "--now", "2026-12-10 10:00"])
        self.assertIn("not today", text)

    def test_flags_exchange_and_atr(self):
        base = ["--market", "krx", "--symbol", "005930", "--entry", "70700", "--time", "09:20", "--entry-bar", "3",
                "--date", TODAY, "--setup", "level"]
        code, text, err = self.plan(*(base + ["--exchange", "kosdaq", "--stop", "pct:1", "--json"]))
        self.assertEqual((code, json.loads(text)["exchange"]), (0, "KOSDAQ"), err)
        code, _, err = self.plan(*(base + ["--exchange", "kosdaq", "--stop", "atr:1.5", "--offline", self.chart]))
        self.assertIn("holds 005930.KS, not 005930.KQ", err)       # a KOSDAQ plan reads .KQ bars
        code, text, err = self.plan(*(base + ["--stop", "atr:1.5", "--offline", self.chart, "--json"]))
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual(p["exchange"], "KOSPI")
        # the 4 bars to the entry: true ranges 800, 500, 500, 600 -> ATR 600; 70,700 - 900 = 69,800
        self.assertEqual((p["atr"], p["atr_bars"], p["stop"], p["target"]), (600.0, 4, 69800, 72500))

    def test_sessions_and_refusals(self):
        args = ["--market", "KRX", "--symbol", "005930", "--entry", "70700", "--setup", "level", "--stop", "pct:1"]
        code, text, _ = run(exitp, ["plan", "--now", "2026-11-19 10:31", "--date", "2026-11-19", "--time", "10:30"]
                            + args)
        self.assertEqual(code, 0)
        self.assertIn("Flat by       16:15 KST", text)          # the exam day closes at 16:30
        code, _, err = self.plan(*(args + ["--date", "2026-12-31"]))
        self.assertIn("KRX is closed on 2026-12-31", err)
        code, _, err = self.plan(*(args + ["--date", TODAY, "--time", "15:20"]))
        self.assertIn("no time left to hold it", err)
        code, _, err = self.plan(*(args + ["--date", TODAY, "--flat-by", "15:30"]))
        self.assertIn("after the 15:30 KRX close", err)
        self.write(os.path.join("trader", "config.json"), krx_cfg(krx_holidays=["2026-12-10"]))
        code, _, err = self.plan(*(args + ["--date", "2026-12-10"]))
        self.assertIn("KRX is closed on 2026-12-10", err)
        self.write(os.path.join("trader", "config.json"), krx_cfg(krx_holidays=["tomorrow"]))
        code, _, err = self.plan(*(args + ["--date", TODAY]))
        self.assertIn("krx_holidays", err)
        os.remove(os.path.join("trader", "config.json"))
        code, _, err = self.plan("--market", "KRX", "--symbol", "TSLA", "--entry", "364", "--setup", "level",
                                 "--stop", "pct:1")
        self.assertIn("not a KRX code", err)
        code, _, err = self.plan("--exchange", "KOSPI", "--symbol", "TSLA", "--entry", "364", "--setup", "level",
                                 "--stop", "pct:1")
        self.assertIn("--exchange is for KRX plans", err)
        self.assertNotIn("Traceback", err)


# ---------------------------------------------------------------- trader-budget

class Budget(unittest.TestCase):
    def test_the_example_config(self):
        c = krx_cfg()
        self.assertEqual((c["market"], c["paper"], c["require_stop"]), ("KRX", True, True))
        self.assertEqual((c["no_entries_before"], c["no_entries_after"], c["flat_by"]), ("09:05", "14:50", "15:15"))
        for k in ("max_loss_per_trade_krw", "max_daily_loss_krw", "max_order_krw", "min_order_krw", "fee_rate"):
            self.assertIn(k, c)
        for k in ("allow_short", "allow_margin", "allow_options"):
            self.assertIs(c[k], False)

    def test_53_shares_bound_by_the_position_cap(self):
        s = size.size_trade_krx(PLAN, krx_cfg(), today=TODAY)
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 65), ("position cap", 53), ("max order", 56), ("cash", 63)])
        self.assertEqual((s["qty"], s["bound_by"], s["cost"]), (53, "position cap", 3747100))
        # buy fee floor(562.065) = 562. At the stop: 3,715,300 sold, fee 557, tax 7,430 -> 8,549 + 31,800
        self.assertEqual((s["buy_fee"], s["cash_needed"]), (562, 3747662))
        self.assertEqual((s["gross_loss"], s["costs_at_stop"], s["max_loss"]), (31800, 8549, 40349))
        # at the target: 3,810,700 sold, fee 571, tax 7,621 -> 8,754; 63,600 - 8,754 = 54,846 = 1.3593R
        self.assertEqual((s["costs_at_target"], s["net_pnl_at_target"]), (8754, 54846))
        self.assertEqual((s["reward_risk"], s["net_reward_risk"]), (2.0, 1.3593))
        self.assertIsNone(s["refusal"])

    def test_the_max_loss_counts_fees_and_tax(self):
        s = size.size_trade_krx(PLAN, krx_cfg(budget=10000000, max_position_pct=100, max_order_krw=10000000),
                                today=TODAY)
        # gross 50,000 / 600 = 83 shares; with costs 65 lose 49,485, 66 would lose 50,245
        self.assertEqual((s["qty"], s["bound_by"], s["max_loss"]), (65, "max loss", 49485))

    def test_the_order(self):
        o = size.bracket_order_krx(size.size_trade_krx(PLAN, krx_cfg(), today=TODAY))
        why = o.pop("why")
        plan = o.pop("plan")
        self.assertEqual(o, {"market": "KRX", "exchange": "KOSPI", "symbol": "005930", "side": "buy", "qty": "53",
                             "type": "limit", "limit_price": "70700", "time_in_force": "day",
                             "order_class": "bracket", "take_profit_limit_price": "71900",
                             "stop_loss_stop_price": "70100"})
        self.assertEqual((plan["max_loss"], plan["net_reward_risk"], plan["currency"]), (40349, 1.3593, "KRW"))
        self.assertIn("40,349 won with fees and tax", why)

    def test_refusals(self):
        s = size.size_trade_krx(dict(PLAN, target=71300), krx_cfg(), today=TODAY)
        self.assertIn("reward:risk after costs is 0.57 (1.00 before", s["refusal"])
        self.assertIsNone(size.bracket_order_krx(s))
        s = size.size_trade_krx(dict(PLAN, stop=10000), krx_cfg(), today=TODAY)     # 60,700 won a share
        self.assertEqual(s["qty"], 0)
        self.assertIn("one share loses", s["refusal"])
        for bad, why in ((dict(PLAN, symbol="TSLA"), "not a KRX code"), (dict(PLAN, date="2026-12-08"), "in Seoul"),
                         (dict(PLAN, stop=70800), "not below the entry"), (dict(PLAN, side="sell"), "long (buy)")):
            with self.assertRaises(size.SizeError) as cm:
                size.size_trade_krx(bad, krx_cfg(), today=TODAY)
            self.assertIn(why, str(cm.exception))
        with self.assertRaises(size.SizeError):
            size.is_krx({"market": "US"}, PLAN)
        with self.assertRaises(size.SizeError):
            size.is_krx(krx_cfg(), dict(PLAN, market="US"))

    def test_ticks_and_a_higher_price(self):
        s = size.size_trade_krx(dict(PLAN, stop=70150, target=71950), krx_cfg(), today=TODAY)
        self.assertEqual((s["stop"], s["target"]), (70100, 71900))
        self.assertIn("rounded down", s["notes"][0])
        s = size.size_trade_krx(PLAN, krx_cfg(), price=70850, today=TODAY)   # rounds up to 70,900
        self.assertEqual((s["entry"], s["entry_from"], s["risk_per_share"]), (70900, "price", 800))
        s = size.size_trade_krx(PLAN, krx_cfg(), limit=70650, today=TODAY)
        self.assertEqual((s["entry"], s["entry_from"]), (70700, "limit"))


class BudgetCli(InTempDir):
    def test_writes_the_order(self):
        self.write(os.path.join("trader", "config.json"), krx_cfg())
        self.write(os.path.join("trader", "plan.json"), PLAN)
        code, text, err = run(size, ["--now", NOW, "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("Size: 53 shares of 005930 = 3,747,100 won at 70,700, plus a 562 won buy fee", text)
        self.assertIn("1.36 after", text)
        self.assertIn("KIS has no bracket order", text)
        doc = self.read(os.path.join("trader", "orders.json"))
        self.assertEqual((doc["market"], doc["paper"], doc["orders"][0]["qty"]), ("KRX", True, "53"))
        code, _, err = run(size, ["--now", "2026-12-10 09:21"])
        self.assertEqual(code, 1)
        self.assertIn("today is 2026-12-10 in Seoul", err)
        code, _, err = run(size, ["--weights", "005930=100"])
        self.assertIn("weights mode is US only", err)


# ---------------------------------------------------------------- trader-risk

def order(**over):
    o = size.bracket_order_krx(size.size_trade_krx(PLAN, krx_cfg(), today=TODAY))
    o.update(over)
    return o


class Risk(unittest.TestCase):
    def chk(self, orders, when=NOW, cfg=None, **kw):
        return check.check(orders, cfg or krx_cfg(), now=at(when), **kw)

    def test_the_order_passes_in_the_active_window(self):
        r = self.chk([order()])
        self.assertEqual((r["pass"], r["block"], r["market"], r["now_seoul"]), (1, 0, "KRX", NOW))
        res = r["results"][0]
        self.assertEqual((res["max_loss"], res["reward_risk"], res["value_krw"]), (40349.0, 1.36, 3747100))
        self.assertEqual(r["cash_after"], 5000000 - 3747662)              # the buy fee leaves cash too
        self.assertEqual(res["fingerprint"], ticket.fingerprint(order()))

    def test_the_phase_blocks_entries(self):
        for when, phase in (("2026-12-09 08:50", "PRE_MARKET"), ("2026-12-09 09:03", "OPEN_NOISE"),
                            ("2026-12-09 14:55", "LATE_NO_ENTRY"), ("2026-12-09 15:20", "FORCE_FLATTEN"),
                            ("2026-12-09 15:40", "CLOSED")):
            r = self.chk([order()], when)
            self.assertEqual(r["block"], 1, when)
            self.assertIn("window: %s" % phase, " ".join(r["results"][0]["reasons"]), when)
        r = self.chk([order()], "2026-12-31 10:00", today=TODAY)
        self.assertIn("KRX is closed today", " ".join(r["results"][0]["reasons"]))
        r = self.chk([order()], NOW, cfg=krx_cfg(no_entries_before="09:30"))
        self.assertIn("no new entries before 09:30 KST", " ".join(r["results"][0]["reasons"]))
        r = self.chk([order()], "2026-11-19 15:30", today=TODAY)       # exam day: 10:00 to 16:30
        self.assertEqual(r["pass"], 1, r["results"][0]["reasons"])
        self.assertTrue(any("window moves to 10:05 to 15:50" in w for w in r["warnings"]))
        r = self.chk([order()], "2026-11-19 10:03", today=TODAY)
        self.assertIn("OPEN_NOISE", " ".join(r["results"][0]["reasons"]))

    def test_ticks_codes_and_formats(self):
        r = self.chk([order(limit_price="70750"), order(symbol="TSLA"), order(stop_loss_stop_price="70120")])
        reasons = [" ".join(x["reasons"]) for x in r["results"]]
        self.assertIn("tick: limit_price 70750 is not on the KRX tick grid (100 won steps", reasons[0])
        self.assertIn("is not a KRX code", reasons[1])
        self.assertIn("tick: stop_loss_stop_price", reasons[2])
        o = order()
        del o["qty"]
        o.update(notional="1000000", type="market")
        self.assertIn("not a notional", " ".join(self.chk([o])["results"][0]["reasons"]))
        self.assertIn("limit or market", " ".join(self.chk([order(type="stop", stop_price="70100")])
                                                  ["results"][0]["reasons"]))

    def test_markets_do_not_mix(self):
        us_cfg = {"budget": 5000, "no_entries_before": None, "no_entries_after": None}
        r = check.check([order()], us_cfg, now=check.parse_now("2026-10-19 10:15"))
        self.assertIn("market: this order is for KRX but your config is for US",
                      " ".join(r["results"][0]["reasons"]))
        r = self.chk([dict(order(), market="US")])
        self.assertIn("market: this order is for US", " ".join(r["results"][0]["reasons"]))
        self.assertNotEqual(check.fingerprint(order()), check.fingerprint(dict(order(), exchange="KOSDAQ")))

    def test_loss_and_reward_risk_are_net_of_costs(self):
        r = self.chk([order(qty="66")], cfg=krx_cfg(max_position_pct=100, max_order_krw=10000000, budget=10000000))
        self.assertIn("plus 10,645 won fees and tax = 50,245 won at the stop, over your 50,000 won max loss",
                      " ".join(r["results"][0]["reasons"]))
        r = self.chk([order(take_profit_limit_price="71300")])
        self.assertIn("reward:risk: 0.57 after fees and tax (1.00 before)", " ".join(r["results"][0]["reasons"]))

    def test_krx_holidays_in_the_config(self):
        r = self.chk([order()], "2027-01-05 10:00", today=TODAY)
        self.assertTrue(any("no KRX holidays for 2027 yet" in w for w in r["warnings"]))
        cfg = krx_cfg(krx_holidays=[{"date": "2027-01-05", "name": "test closure"}])
        r = self.chk([order()], "2027-01-05 10:00", cfg=cfg, today=TODAY)
        self.assertIn("KRX is closed today (KRX holiday: test closure (krx_holidays)",
                      " ".join(r["results"][0]["reasons"]))
        self.assertFalse(any("no KRX holidays for 2027" in w for w in r["warnings"]))
        with self.assertRaises(check.RiskError):
            self.chk([order()], cfg=krx_cfg(krx_holidays=["2027-02-30"]))

    def test_daily_loss_and_trades_add_up(self):
        state = {"orders": [{"symbol": "000660", "side": "buy", "status": "placed", "date": TODAY, "kind": "entry",
                             "max_loss": 120000}]}
        r = self.chk([order()], state=state)
        self.assertIn("daily loss: 120,000 won already at risk today plus 40,349 won",
                      " ".join(r["results"][0]["reasons"]))


class RiskCli(InTempDir):
    def test_check_reads_seoul_time(self):
        self.write(os.path.join("trader", "config.json"), krx_cfg())
        self.write(os.path.join("trader", "orders.json"), {"orders": [order()]})
        code, text, err = run(check, ["--now", NOW])
        self.assertEqual(code, 0, err)
        self.assertIn("1 passed, 0 blocked at 2026-12-09 09:21 KST", text)
        self.assertIn("1,252,338 won (paper account)", text)
        rec = self.read(os.path.join("trader", "state", "risk.json"))
        self.assertEqual(rec["results"][0]["fingerprint"], ticket.fingerprint(order()))
        code, text, _ = run(check, ["--now", "2026-12-09 09:01", "--no-write"])
        self.assertEqual(code, 1)


# ---------------------------------------------------------------- trader-timemachine

class TimeMachine(unittest.TestCase):
    def doc(self, plan=None, **kw):
        p = tm.normalize_plan(dict(PLAN, **(plan or {})))
        return tm.time_machine(json.dumps(kf.build_chart()), p, at(NOW), **kw)

    def test_the_replays(self):
        d = self.doc()
        m, h = d["mc"], d["history"]
        self.assertEqual(d["data"]["symbol"], "005930.KS")
        self.assertEqual(d["data"]["last_bar"], "2026-12-09 09:15 KST")
        self.assertEqual(d["data"]["short_sessions_left_out"], [{"date": "2026-11-19", "bars": 64}])
        self.assertEqual(d["data"]["dropped"]["outside_hours"], 64)    # 15:20 auction + 15:30 print, the exam day
        self.assertEqual((m["pool_sessions"], m["until"], m["bars_left"]), (25, "15:15", 71))
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]), (0.3139, 0.6843, 0.0018, 0.3152))
        self.assertEqual((m["median_close"], m["avg_R"]), (70628.59, -0.056))
        self.assertEqual((h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]), (19, 5, 14, 0, -0.211))
        self.assertEqual(h["rule"]["stop_rule"], "or_mid")
        for t in h["trades"]:
            self.assertTrue(krx.is_on_tick(t["stop"]) and krx.is_on_tick(t["target"]), t)
            self.assertEqual(t["target"], krx.snap_to_krx_tick(t["entry"] + 2 * (t["entry"] - t["stop"]), "target"))
        self.assertEqual(self.doc()["mc"], m)                           # same seed, same numbers
        text = "\n".join(tm.report(d))
        self.assertIn("entry 70,700 at 09:20 (bar 3), stop 70,100, target 71,900", text)
        self.assertIn("still open at 15:15", text)
        self.assertIn("R is before costs", text)
        chart = "\n".join(tm.render_chart(d))
        self.assertIn("71900 |", chart)

    def test_refusals(self):
        with self.assertRaises(tm.TMError) as cm:
            self.doc(until="15:25")
        self.assertIn("no later than 15:20", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:
            self.doc({"date": "2026-11-19"})
        self.assertIn("late session", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:
            self.doc(holidays=["2026-12-09"])
        self.assertIn("KRX is closed on 2026-12-09", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:
            self.doc({"exchange": "KOSDAQ"})
        self.assertIn("005930.KQ", str(cm.exception))
        for bad in ({"symbol": "TSLA"}, {"side": "sell", "stop": 71000, "target": 70000}):
            with self.assertRaises(tm.TMError):
                tm.normalize_plan(dict(PLAN, **bad))


class TimeMachineCli(InTempDir):
    def test_run_from_the_plan_and_from_flags(self):
        self.write(os.path.join("trader", "plan.json"), PLAN)
        code, text, err = run(tm, ["run", "--offline", self.chart, "--now", NOW, "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("target first   31.4 %", text)
        self.assertEqual(self.read(os.path.join("trader", "timemachine.json"))["plan"]["market"], "KRX")
        code, text, err = run(tm, ["run", "--plan", "nothing.json", "--market", "KRX", "--symbol", "005930",
                                   "--entry", "70700", "--stop", "70100", "--target", "71900",
                                   "--entry-time", "09:20", "--offline", self.chart, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(text)["plan"]["date"], TODAY)       # today in Seoul


class EndToEnd(InTempDir):
    def test_exit_budget_risk(self):
        self.write(os.path.join("trader", "config.json"), krx_cfg())
        self.assertEqual(run(exitp, ["plan", "--now", NOW, "--symbol", "005930", "--entry", "70700", "--or-high",
                                     "70500", "--or-low", "69700", "--time", "09:20", "--entry-bar", "3",
                                     "--write"])[0], 0)
        self.assertEqual(run(tm, ["run", "--offline", self.chart, "--now", NOW])[0], 0)
        self.assertEqual(run(size, ["--now", NOW, "--write"])[0], 0)
        code, text, err = run(check, ["--now", NOW])
        self.assertEqual(code, 0, err + text)
        self.assertIn("max loss 40,349 won (limit 50,000 won), reward:risk 1.36", text)


if __name__ == "__main__":
    unittest.main()
