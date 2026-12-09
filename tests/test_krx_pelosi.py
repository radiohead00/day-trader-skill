"""trader-pelosi for KRX (krx_flow.py): foreign and institutional net buying
(streaks, surges) from KIS investor flow, and OpenDART elestock.json /
majorstock.json reports. Offline only: the responses come from
tests/dart_fixtures.py, and every network path is refused or faked."""

import datetime
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import ROOT, load
import dart_fixtures as df

fl = load("trader-pelosi", "krx_flow")
SKILL = os.path.join(ROOT, "trader-pelosi", "SKILL.md")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fl.main(argv)
    return code, out.getvalue(), err.getvalue()


def no_network(*a, **kw):
    raise AssertionError("the offline tests must not open a connection")


class Fixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        df.write_dart(cls.d)
        df.write_investor(cls.d)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def setUp(self):
        p = mock.patch("urllib.request.urlopen", no_network)
        p.start()
        self.addCleanup(p.stop)


# ---------------------------------------------------------------- 1. flow

class Streaks(unittest.TestCase):
    def test_buying_selling_and_flat(self):
        self.assertEqual(fl.streak([-5, 1, 2, 3]), 3)
        self.assertEqual(fl.streak([4, -1, -2]), -2)
        self.assertEqual(fl.streak([1, 2, 0]), 0)
        self.assertEqual(fl.streak([1, None, 2]), 1)          # a missing session breaks the run
        self.assertEqual(fl.streak([]), 0)

    def test_surge_against_the_prior_window(self):
        s = fl.surge([100] * 20 + [300], window=20, mult=3)
        self.assertEqual(s, {"ratio": 3.0, "baseline": 100.0, "flag": "buy surge"})   # exactly 3x counts
        s = fl.surge([100] * 20 + [299], window=20, mult=3)
        self.assertIsNone(s["flag"])
        s = fl.surge([-100, 100] * 10 + [-450], window=20, mult=3)
        self.assertEqual((s["ratio"], s["flag"]), (4.5, "sell surge"))             # size, not sign, is the base
        self.assertIsNone(fl.surge([100, 100, 100, 900])["flag"])                  # under 5 prior sessions
        self.assertIsNone(fl.surge([0] * 10 + [500])["flag"])                      # nothing to compare with
        self.assertEqual(fl.surge([10] * 30 + [50], window=5)["baseline"], 10.0)   # only the last 5


class Flow(Fixtures):
    def setUp(self):
        super(Flow, self).setUp()
        with open(os.path.join(self.d, "inquire-investor-005930.json"), encoding="utf-8") as fh:
            self.rows = fl.flow_rows(json.load(fh))
        self.a = fl.analyse_flow(self.rows)

    def test_rows_oldest_first_and_today_dropped(self):
        self.assertEqual(len(self.rows), 23)                    # the empty 2026-12-09 row is gone
        self.assertEqual((self.rows[0]["date"], self.rows[-1]["date"]), ("2026-11-06", "2026-12-08"))
        self.assertEqual(self.rows[-1]["foreign"], (84000, 6000))
        self.assertEqual(self.a["date"], "2026-12-08")

    def test_foreign_buy_streak_and_surge(self):
        f = self.a["foreign"]
        self.assertEqual(f["streak"], 5)                        # 500, 600, 700, 800, 6,000
        # the 20 sessions before: 16 x 1,000 + 500 + 600 + 700 + 800 = 18,600 -> 930 a session
        self.assertEqual(f["surge"], {"ratio": 6.5, "baseline": 930.0, "flag": "buy surge"})
        self.assertEqual((f["net_5d"], f["net_20d"]), (8600, 7600))

    def test_institution_turns_without_a_surge(self):
        i = self.a["institution"]
        self.assertEqual(i["streak"], 1)                        # 22 selling sessions, then +300
        self.assertEqual(i["surge"], {"ratio": 1.5, "baseline": 200.0, "flag": None})
        self.assertEqual((i["net_5d"], i["net_20d"]), (-500, -3500))
        self.assertTrue(self.a["both_buying"])
        self.assertFalse(self.a["both_selling"])

    def test_render(self):
        out = fl.render_flow("005930", self.a)
        self.assertIn("foreigners (외국인): +6,000 million won, +84,000 shares, net bought 5 sessions in a row", out)
        self.assertIn("BUY SURGE: 6.5x the average size of the 20 sessions before (930.0 million won)", out)
        self.assertIn("institutions (기관계): +300 million won, +4,200 shares, net bought 1 session in a row", out)
        self.assertEqual(out.count("SURGE"), 1)
        self.assertIn("both net buyers (쌍끌이 순매수)", out)
        self.assertNotIn(chr(0x2014), out)

    def test_cli_offline(self):
        code, out, err = run(["flow", "5930", "--offline", self.d])
        self.assertEqual(code, 0, err)
        self.assertIn("005930 investor flow, latest session 2026-12-08", out)
        code, out, _ = run(["flow", "005930", "--offline", self.d, "--json", "--surge", "7"])
        self.assertIsNone(json.loads(out)["005930"]["foreign"]["surge"]["flag"])   # 6.5x is under 7x

    def test_kis_error_and_no_sessions(self):
        with self.assertRaises(fl.FlowError) as cm:
            fl.flow_rows({"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "expired token"})
        self.assertIn("EGW00123", str(cm.exception))
        with self.assertRaises(fl.FlowError):
            fl.analyse_flow([])

    def test_refuses_without_kis_keys_and_never_connects(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            code, out, err = run(["flow", "005930", "--env-file", os.path.join(tmp, ".env")])
        self.assertEqual(code, 2)
        self.assertIn("KIS_APP_KEY", err)

    def test_paper_server_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.path.join(tmp, ".env")
            with open(env, "w") as fh:
                fh.write("KIS_APP_KEY=k\nKIS_APP_SECRET=s\n")
            self.assertEqual(fl.kis_settings(env, environ={})["base"], fl.KIS_PAPER)
            with open(env, "a") as fh:
                fh.write("KIS_IS_PAPER=false\n")
            s = fl.kis_settings(env, environ={})
            self.assertEqual((s["paper"], s["base"]), (False, fl.KIS_LIVE))


# ---------------------------------------------------------------- 2. insiders

class Insiders(Fixtures):
    def client(self):
        return fl.dart.DartClient(offline=self.d)

    def test_elestock_rows(self):
        with open(os.path.join(self.d, "elestock_corp_code-00126380.json"), encoding="utf-8") as fh:
            rows = fl.elestock_rows(json.load(fh))
        buy, sell = rows[0], rows[1]
        self.assertEqual((buy["direction"], buy["change_qty"], buy["holding_qty"], buy["report_date"]),
                         ("buy", 2000, 12000, "2026-12-04"))
        self.assertEqual((buy["reporter"], buy["role"], buy["registered"]), ("김예시", "사내이사", "등기임원"))
        self.assertEqual((sell["direction"], sell["change_qty"], sell["report_date"]), ("sell", -1500, "2026-11-20"))
        self.assertEqual(buy["url"], "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261204000123")

    def test_majorstock_rows(self):
        with open(os.path.join(self.d, "majorstock_corp_code-00126380.json"), encoding="utf-8") as fh:
            rows = fl.majorstock_rows(json.load(fh))
        sell, buy = rows
        self.assertEqual((sell["direction"], sell["change_qty"], sell["holding_qty"], sell["holding_pct"],
                          sell["change_pct"], sell["report_date"]),
                         ("sell", -6000000, 350000000, 5.86, -0.1, "2026-12-01"))
        self.assertEqual(sell["kind"], "5 % holder (대량보유, 약식)")
        self.assertEqual((buy["direction"], buy["change_qty"], buy["report_date"], buy["reason"]),
                         ("buy", 1000000, "2026-10-15", "단순추가취득"))

    def test_direction_edge_cases(self):
        rows = fl.elestock_rows({"list": [{"rcept_no": "1", "rcept_dt": "20261201", "sp_stock_lmp_irds_cnt": "0"},
                                          {"rcept_no": "2", "rcept_dt": "20261201", "sp_stock_lmp_irds_cnt": "-"}]})
        self.assertEqual([r["direction"] for r in rows], ["no change", "unknown"])

    def test_both_reports_newest_first_since_a_date(self):
        rows = fl.insider_rows(self.client(), "00126380", since="2026-09-10")
        self.assertEqual([(r["source"], r["report_date"], r["direction"]) for r in rows],
                         [("elestock", "2026-12-04", "buy"), ("majorstock", "2026-12-01", "sell"),
                          ("elestock", "2026-11-20", "sell"), ("majorstock", "2026-10-15", "buy")])
        self.assertEqual(len(fl.insider_rows(self.client(), "00126380")), 5)      # 2026-08-01 too
        only = fl.insider_rows(self.client(), "00126380", sources=("majorstock",))
        self.assertEqual({r["source"] for r in only}, {"majorstock"})

    def test_no_data_is_an_empty_list(self):
        self.assertEqual(fl.insider_rows(self.client(), "99999001"), [])

    def test_cli_default_90_days(self):
        code, out, err = run(["insiders", "005930", "--offline", self.d, "--today", "2026-12-09",
                              "--portfolio", "/nonexistent"])
        self.assertEqual(code, 0, err)
        self.assertIn("김예시 (사내이사): BUY, +2,000 shares, holding 12,000 shares (0.00%), reported 2026-12-04", out)
        self.assertIn("예시자산운용: SELL, -6,000,000 shares, holding 350,000,000 shares (5.86%), reported 2026-12-01",
                      out)
        self.assertNotIn("이예시", out)                                   # filed 2026-08-01, over 90 days
        self.assertIn("The report date is not the trade date", out)
        self.assertNotIn(chr(0x2014), out)

    def test_cli_flags_your_holdings(self):
        with tempfile.TemporaryDirectory() as tmp:
            pf = os.path.join(tmp, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"positions": [{"symbol": "005930.KS"}, {"ticker": "AAPL"}]}, fh)
            _, out, _ = run(["insiders", "005930", "--offline", self.d, "--today", "2026-12-09", "--portfolio", pf])
        self.assertIn("<- on your list", out)

    def test_new_alerts_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "state", "krx-insiders.json")
            base = ["insiders", "005930", "--new", "--offline", self.d, "--today", "2026-12-09",
                    "--state", state, "--portfolio", "/nonexistent", "--json"]
            code, out, _ = run(base)
            self.assertEqual(code, 0)
            first = [r["rcept_no"] for r in json.loads(out)[0]["rows"]]
            self.assertEqual(first, ["20261204000123", "20261201000321", "20261120000456"])   # last 30 days
            with open(state) as fh:
                self.assertEqual(len(json.load(fh)["seen"]), 5)
            code, out, _ = run(base)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)[0]["rows"], [])

    def test_new_dry_run_keeps_no_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "s.json")
            run(["insiders", "005930", "--new", "--dry-run", "--offline", self.d, "--today", "2026-12-09",
                 "--state", state, "--portfolio", "/nonexistent"])
            self.assertFalse(os.path.exists(state))

    def test_refuses_without_a_dart_key(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            code, _, err = run(["insiders", "005930", "--env-file", os.path.join(tmp, ".env")])
        self.assertEqual(code, 2)
        self.assertIn("DART_API_KEY", err)


# ---------------------------------------------------------------- 3. safety wording

class Safety(Fixtures):
    def skill(self):
        with open(SKILL, encoding="utf-8") as fh:
            return fh.read()

    def flat(self, text):
        return " ".join(text.split())

    def test_every_output_says_delay_and_not_advice(self):
        outs = [run(["flow", "005930", "--offline", self.d])[1],
                run(["insiders", "005930", "--offline", self.d, "--today", "2026-12-09",
                     "--portfolio", "/nonexistent"])[1],
                run(["insiders", "999990", "--offline", self.d, "--today", "2026-12-09",
                     "--portfolio", "/nonexistent"])[1]]
        for out in outs:
            self.assertIn("공시 지연", out)
            self.assertIn("Not investment advice (투자 조언이 아닙니다)", out)
            self.assertIn("Not inside information", out)
            self.assertIn("5 business days", out)
        self.assertIn("none in this period", outs[2])

    def test_the_skill_keeps_its_safety_section(self):
        text = self.flat(self.skill())
        safety = text[text.index("## Safety"):]
        for line in ("Education and tooling, not financial advice.",
                     "Nothing places an order except `/trader-broker`, and only after `/trader-risk` passes AND "
                     "the user types an explicit yes for that order in the chat",
                     "Never \"Always allow\" an order tool.",
                     "Paper trading by default",
                     "Congressional trades are PUBLIC disclosures filed up to 45 days after the trade",
                     "공시 지연", "투자 조언이 아닙니다"):
            self.assertIn(line, safety, line)
        self.assertTrue(text.index("## KRX (KOSPI / KOSDAQ)") < text.index("## Safety"))

    def test_the_krx_section_keeps_the_confirmation_gate(self):
        text = self.flat(self.skill())
        krx = text[text.index("## KRX (KOSPI / KOSDAQ)"):text.index("## Safety")]
        self.assertIn("`/trader-broker` places it only after the user types yes for that exact order", krx)
        self.assertIn("Say the delay, every time.", krx)
        self.assertIn("say \"reported on\", never \"bought on\"", krx)
        self.assertIn("A rise is not a purchase.", krx)

    def test_the_tool_places_nothing(self):
        with open(os.path.join(ROOT, "trader-pelosi", "krx_flow.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotRegex(src, r"order-cash|order_cash|TTTC|VTTC")       # no KIS order endpoints or tr_ids
        self.assertEqual(re.findall(r"tr_id\"?: \"?(\w+)", src), ["INVESTOR_TR"])

    def test_us_pelosi_rules_are_still_there(self):
        text = self.flat(self.skill())
        for line in ("It is fast. It is not early.", "Never places an order, and never copies options trades.",
                     "Never says or implies a member has inside information"):
            self.assertIn(line, text, line)


if __name__ == "__main__":
    unittest.main()
