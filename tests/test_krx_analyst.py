"""trader-analyst for KRX (krx_facts.py): OpenDART list.json -> periodic
reports -> fnlttSinglAcntAll.json, consolidated first and separate as the
fallback, YoY / QoQ and the derived fourth quarter. Offline: the responses
come from tests/dart_fixtures.py, every number checked by hand there."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import load
import dart_fixtures as df

kf = load("trader-analyst", "krx_facts")
EOK = df.EOK


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = kf.main(argv)
    return code, out.getvalue(), err.getvalue()


class WithFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = df.write_dart(tempfile.mkdtemp())
        cls.client = kf.dart.DartClient(offline=cls.d)
        cls.codes = cls.client.corp_codes()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def company(self, code, **kw):
        import datetime
        return kf.run_company(self.client, self.codes, code, datetime.date(2026, 12, 9), **kw)


class ReportNames(unittest.TestCase):
    def test_periods_and_reprt_codes(self):
        cases = {"분기보고서 (2026.03)": (2026, 1, "11013"), "반기보고서 (2026.06)": (2026, 2, "11012"),
                 "분기보고서 (2026.09)": (2026, 3, "11014"), "사업보고서 (2025.12)": (2025, 4, "11011"),
                 "[기재정정]사업보고서 (2025.12)": (2025, 4, "11011"),
                 "[첨부추가]반기보고서 (2026.06)": (2026, 2, "11012")}
        for name, want in cases.items():
            self.assertEqual(kf.report_period(name), want, name)
        for bad in ("주요사항보고서(자기주식취득결정)", "분기보고서 (2026.06)", "사업보고서 (2026.09)", ""):
            self.assertIsNone(kf.report_period(bad), bad)

    def test_march_year_end(self):
        self.assertEqual(kf.report_period("분기보고서 (2026.06)", fye_month=3), (2027, 1, "11013"))
        self.assertEqual(kf.report_period("사업보고서 (2026.03)", fye_month=3), (2026, 4, "11011"))

    def test_a_correction_wins(self):
        listing = [{"report_nm": "반기보고서 (2026.06)", "rcept_no": "20260814000001", "rcept_dt": "20260814"},
                   {"report_nm": "[기재정정]반기보고서 (2026.06)", "rcept_no": "20260901000002",
                    "rcept_dt": "20260901"},
                   {"report_nm": "사업보고서 (2025.12)", "rcept_no": "20260310000003", "rcept_dt": "20260310"}]
        picked, fye = kf.pick_reports(listing)
        self.assertEqual(fye, 12)
        self.assertEqual(picked[(2026, 2)]["rcept_no"], "20260901000002")
        self.assertEqual(picked[(2025, 4)]["reprt_code"], "11011")


class Growth(unittest.TestCase):
    def test_percent_rounds_half_up(self):
        self.assertEqual(kf.growth(1020, 960), (6.3, None))       # 6.25 exactly: half up, not to even
        self.assertEqual(kf.growth(900, 800), (12.5, None))
        self.assertEqual(kf.growth(74, 74), (0.0, None))
        self.assertEqual(kf.growth(840, 920), (-8.7, None))      # -8.695...

    def test_sign_changes_are_labels(self):
        self.assertEqual(kf.growth(80, -10), (None, "turned to profit"))
        self.assertEqual(kf.growth(-10, 64), (None, "turned to loss"))
        self.assertEqual(kf.growth(-5, -10), (None, "loss continued"))
        self.assertEqual(kf.growth(5, 0), (None, "base is zero"))
        self.assertEqual(kf.growth(None, 5), (None, None))

    def test_margins(self):
        self.assertEqual(kf.margin(80000, 900000), 8.9)
        self.assertEqual(kf.margin(-10000, 800000), -1.3)
        self.assertIsNone(kf.margin(5, 0))
        self.assertIsNone(kf.margin(None, 5))


class Accounts(unittest.TestCase):
    def test_income_statement_only(self):
        rows = df._is_rows(3, (900000, 80000, 70000, 1020), (2630000, 222000, 201000, 2930), "CFS")
        v = kf.extract(rows)
        self.assertEqual(v["revenue"]["amount"], 900000 * EOK)
        self.assertEqual(v["revenue"]["cumulative"], 2630000 * EOK)
        self.assertEqual(v["net_income"]["account_id"], "ifrs-full_ProfitLoss")    # not CF, SCE or owners
        self.assertEqual(v["net_income"]["amount"], 70000 * EOK)
        self.assertEqual(v["eps"]["amount"], 1020)
        self.assertEqual(v["eps"]["account_nm"], "기본주당이익")                       # basic, not diluted

    def test_single_statement_by_name(self):
        rows = df._is_rows(3, (800000, -10000, -5000, -70), (2330000, 106000, 103000, 1510), "CFS", single=True)
        v = kf.extract(rows)
        self.assertEqual((v["operating_income"]["account_nm"], v["operating_income"]["amount"]),
                         ("영업이익(손실)", -10000 * EOK))
        self.assertEqual(v["net_income"]["account_nm"], "분기순이익(손실)")
        self.assertEqual(v["eps"]["amount"], -70)

    def test_missing_account(self):
        self.assertIsNone(kf.extract([{"sj_div": "IS", "account_id": "x", "account_nm": "기타"}])["revenue"])


class CompanyA(WithFixtures):
    def setUp(self):
        self.r = self.company("005930", quarters=8)
        self.by = {(x["fiscal_year"], x["quarter"]): x for x in self.r["rows"]}

    def test_corp_code_and_rows(self):
        self.assertEqual((self.r["corp_code"], self.r["corp_name"]), ("00126380", "삼성전자"))
        self.assertEqual([x["label"] for x in self.r["rows"]],
                         ["Q3 2026", "Q2 2026", "Q1 2026", "Q4 2025", "Q3 2025", "Q2 2025", "Q1 2025", "Q4 2024"])
        self.assertTrue(all(x["fs_div"] == "CFS" for x in self.r["rows"]))

    def test_latest_quarter(self):
        q = self.by[(2026, 3)]
        self.assertEqual((q["revenue"], q["operating_income"], q["net_income"], q["eps"]),
                         (900000 * EOK, 80000 * EOK, 70000 * EOK, 1020))
        self.assertEqual(q["yoy"]["revenue"], 12.5)                       # vs 800,000
        for m in ("operating_income", "net_income", "eps"):               # vs a loss quarter
            self.assertEqual((q["yoy"][m], q["yoy_label"][m]), (None, "turned to profit"), m)
        self.assertEqual(q["qoq"], {"revenue": 2.3, "operating_income": 11.1, "net_income": 6.1, "eps": 6.3})
        self.assertEqual((q["operating_margin"], q["net_margin"]), (8.9, 7.8))
        self.assertEqual(q["rcept_dt"], "2026-11-14")

    def test_q4_is_the_year_minus_q3_cumulative(self):
        q4 = self.by[(2025, 4)]
        self.assertTrue(q4["derived"])
        # 3,200,000 - 2,330,000; 180,000 - 106,000; 160,000 - 103,000; 2,350 - 1,510
        self.assertEqual((q4["revenue"], q4["operating_income"], q4["net_income"], q4["eps"]),
                         (870000 * EOK, 74000 * EOK, 57000 * EOK, 840))
        self.assertEqual(q4["yoy"]["revenue"], 3.6)                       # vs 2024 Q4 840,000 (derived too)
        self.assertEqual(q4["yoy"]["operating_income"], 0.0)
        self.assertEqual(q4["yoy"]["eps"], -8.7)
        self.assertEqual(q4["qoq"]["revenue"], 8.8)                       # vs 2025 Q3 800,000
        self.assertEqual(self.by[(2024, 4)]["revenue"], 840000 * EOK)
        self.assertEqual(self.by[(2026, 1)]["qoq"]["revenue"], -2.3)      # 850,000 vs derived 870,000

    def test_turned_to_loss(self):
        q = self.by[(2025, 3)]                                           # the single-statement (CIS) report
        self.assertEqual(q["operating_income"], -10000 * EOK)
        self.assertEqual(q["yoy_label"]["operating_income"], "turned to loss")
        self.assertEqual(q["operating_margin"], -1.3)

    def test_amounts_with_commas(self):
        self.assertEqual(self.by[(2026, 2)]["revenue"], 880000 * EOK)

    def test_trailing_four_quarters(self):
        t = self.r["ttm"]
        self.assertEqual(t["quarters"], ["Q3 2026", "Q2 2026", "Q1 2026", "Q4 2025"])
        self.assertEqual((t["revenue"], t["operating_income"], t["net_income"], t["eps"]),
                         (3500000 * EOK, 296000 * EOK, 258000 * EOK, 3770))

    def test_report_without_data_is_skipped_with_a_note(self):
        self.assertIn("사업보고서 (2023.12) (2024-03-10): no financial statement data in OpenDART", self.r["notes"])
        self.assertEqual(self.r["latest_report"]["url"],
                         "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261114000036")

    def test_render(self):
        out = kf.render(self.company("005930"))
        self.assertIn("삼성전자 (005930), DART corp_code 00126380", out)
        self.assertRegex(out, r"Q3 2026  CFS     900,000  \+12\.5%   \+2\.3%    80,000   turn\+")
        self.assertRegex(out, r"Q4 2025 .* derived")
        self.assertIn("Last 4 quarters (Q3 2026 + Q2 2026 + Q1 2026 + Q4 2025): revenue 3,500,000억", out)
        self.assertIn("operating income 80,000억 won (turned to profit YoY)", out)
        self.assertIn("EPS +6.3%", out)
        self.assertIn("not investment advice", out)
        self.assertNotIn(chr(0x2014), out)


class SeparateFallback(WithFixtures):
    def test_ofs_when_there_is_no_cfs(self):
        r = self.company("999990")
        self.assertEqual([(x["label"], x["fs_div"]) for x in r["rows"]], [("Q3 2026", "OFS"), ("Q2 2026", "OFS")])
        q = r["rows"][0]
        self.assertEqual(q["qoq"], {"revenue": 10.0, "operating_income": -10.0, "net_income": -12.5, "eps": -10.0})
        self.assertEqual(q["yoy"]["revenue"], None)                       # no year-ago report in the window
        self.assertTrue(any("separate statements (OFS)" in n for n in r["notes"]))

    def test_no_fallback_when_asked_for_ofs_only(self):
        calls_before = len(self.client.calls)
        r = self.company("999990", prefer="OFS", allow_fallback=False)
        self.assertEqual(r["rows"][0]["fs_div"], "OFS")
        self.assertFalse(any("fs_div=CFS" in c for c in self.client.calls[calls_before:]))

    def test_mixed_bases_are_not_compared(self):
        rep = {"rcept_no": "1", "rcept_dt": "2026-01-01", "report_nm": "x"}
        st = {(2026, 1): {"fs_div": "OFS", "values": kf.extract(df._is_rows(1, (100, 10, 8, 5), None, "OFS")),
                          "report": rep},
              (2026, 2): {"fs_div": "CFS", "values": kf.extract(df._is_rows(2, (120, 12, 9, 6), (220, 22, 17, 11),
                                                                            "CFS")), "report": rep}}
        rows = kf.analyse(kf.build_quarters(st))["rows"]
        self.assertIsNone(rows[0]["qoq"]["revenue"])
        self.assertEqual(rows[0]["qoq_label"]["revenue"], "CFS vs OFS: not compared")

    def test_q4_needs_the_q3_report(self):
        rep = {"rcept_no": "1", "rcept_dt": "2026-03-10", "report_nm": "사업보고서 (2025.12)"}
        st = {(2025, 4): {"fs_div": "CFS", "values": kf.extract(df._is_rows(4, (400, 40, 30, 20), None, "CFS")),
                          "report": rep}}
        q = kf.build_quarters(st)[(2025, 4)]
        self.assertIsNone(q["revenue"])
        self.assertIn("no Q3 report: Q4 cannot be derived", q["notes"])

    def test_q4_from_three_quarters_when_no_cumulative_column(self):
        rep = {"rcept_no": "1", "rcept_dt": "x", "report_nm": "x"}
        st = {}
        for q, vals in ((1, (100, 10, 8, 5)), (2, (110, 11, 9, 6)), (3, (120, 12, 10, 7))):
            rows = df._is_rows(q, vals, None, "CFS")
            for r in rows:
                r["thstrm_add_amount"] = ""
            st[(2025, q)] = {"fs_div": "CFS", "values": kf.extract(rows), "report": rep}
        st[(2025, 4)] = {"fs_div": "CFS", "values": kf.extract(df._is_rows(4, (450, 45, 37, 25), None, "CFS")),
                         "report": rep}
        q4 = kf.build_quarters(st)[(2025, 4)]
        self.assertEqual((q4["revenue"], q4["eps"]), (120 * EOK, 7))   # 450 - 330; 25 - 18


class Cli(WithFixtures):
    def test_json(self):
        code, out, err = run(["005930", "999990", "--offline", self.d, "--today", df.TODAY, "--json",
                              "--quarters", "4"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual([x["stock_code"] for x in data], ["005930", "999990"])
        self.assertEqual(len(data[0]["rows"]), 4)
        self.assertEqual(data[0]["rows"][0]["eps"], 1020)

    def test_unknown_code_and_partial_failure(self):
        code, out, err = run(["005930", "123456", "--offline", self.d, "--today", df.TODAY])
        self.assertEqual(code, 1)
        self.assertIn("123456: no listed company", err)
        self.assertIn("삼성전자 (005930)", out)
        code, _, err = run(["12", "--offline", self.d, "--today", df.TODAY])
        self.assertEqual(code, 2)

    def test_refuses_without_a_key(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            code, out, err = run(["005930", "--env-file", os.path.join(tmp, ".env")])
        self.assertEqual(code, 2)
        self.assertIn("DART_API_KEY", err)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
