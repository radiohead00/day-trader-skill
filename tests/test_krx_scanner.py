"""trader-scanner for KRX (krx_scan.py): trading-value filter, exclusion of
관리 / 투자경고 / 투자위험 / 정리매매 / 거래정지 / SPAC / ETF / preferred, and
the VI and caution flags. Offline: the KIS responses come from
tests/krx_scan_fixtures.py, and opening a connection fails the test."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import ROOT, load
import krx_scan_fixtures as fx

ks = load("trader-scanner", "krx_scan")
NOW = "2026-12-09 10:15"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ks.main(argv)
    return code, out.getvalue(), err.getvalue()


def no_network(*a, **kw):
    raise AssertionError("the offline tests must not open a connection")


def quote(**over):
    """One inquire-price output: a clean KOSPI stock at 10,000 won, 500억 traded."""
    return fx.price_doc("123450", "예시", "KOSPI", 10000, 50000000000, over)["output"]


class Offline(unittest.TestCase):
    def setUp(self):
        self.d = fx.write(tempfile.mkdtemp())
        self.cwd = os.getcwd()
        self.work = tempfile.mkdtemp()
        os.chdir(self.work)
        p = mock.patch("urllib.request.urlopen", no_network)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)
        shutil.rmtree(self.work)

    def scan(self, **kw):
        return ks.scan(ks.Kis(offline=self.d), **kw)


# ---------------------------------------------------------------- the rules, one at a time

class Classify(unittest.TestCase):
    def check(self, out=(), flags=(), code="123450", name="예시", **over):
        self.assertEqual(ks.classify(code, name, quote(**over)), (list(out), list(flags)), over or name)

    def test_clean_stock(self):
        self.check()

    def test_exclusions_from_flags_and_status_codes(self):
        self.check(["admin"], mang_issu_cls_code="Y")
        self.check(["admin"], iscd_stat_cls_code="51")
        self.check(["warning"], mrkt_warn_cls_code="02")
        self.check(["warning"], iscd_stat_cls_code="53")
        self.check(["danger"], mrkt_warn_cls_code="03")
        self.check(["danger"], iscd_stat_cls_code="52")
        self.check(["liquidation"], sltr_yn="Y")
        self.check(["halt"], temp_stop_yn="Y")
        self.check(["halt"], iscd_stat_cls_code="58")
        self.check(["admin", "liquidation"], mang_issu_cls_code="Y", sltr_yn="Y")

    def test_spac_etf_and_preferred(self):
        self.check(["spac"], name="예시스팩5호")
        for name in ("KODEX 200", "TIGER 미국S&P500", "RISE 200", "신한 레버리지 WTI원유 선물 ETN"):
            self.check(["etf"], name=name)
        self.check([], name="ACEHANA")                  # a prefix only counts as its own word
        self.check(["preferred"], code="005935")
        self.check(["preferred"], code="005387")
        self.assertEqual(ks.classify("005935", "x", quote(), include_preferred=True), ([], []))
        self.check([], code="0088M0")                   # an alphanumeric common-share code

    def test_vi_and_caution_flags(self):
        self.check([], ["vi"], vi_cls_code="1")
        self.check([], ["vi"], vi_cls_code="2")
        self.check([], [], vi_cls_code="N")
        self.check([], ["caution"], mrkt_warn_cls_code="01")
        self.check([], ["caution"], iscd_stat_cls_code="54")
        self.check([], ["overheated"], short_over_yn="Y")
        self.check([], ["overheated"], iscd_stat_cls_code="59")
        self.check([], ["alert"], invt_caful_yn="Y")
        self.check([], ["margin100"], iscd_stat_cls_code="57")
        self.check([], ["vi", "caution", "overheated"], vi_cls_code="1", mrkt_warn_cls_code="01", short_over_yn="Y")

    def test_price_limit_proximity_is_integer_exact(self):
        # 10,000 won: 2 % under the upper limit is the boundary
        self.check([], ["near_upper"], stck_mxpr="10204")   # 10,000 x 100 >= 10,204 x 98 = 999,992
        self.check([], [], stck_mxpr="10205")               # 1,000,000 < 1,000,090
        self.check([], ["near_lower"], stck_llam="9804")    # 1,000,000 <= 9,804 x 102 = 1,000,008
        self.check([], [], stck_llam="9803")


# ---------------------------------------------------------------- the whole scan

class Scan(Offline):
    def test_hits_most_traded_first(self):
        res = self.scan()
        self.assertEqual([h["symbol"] for h in res["hits"]], fx.HITS)
        self.assertEqual((res["candidates"], res["fetched"]), (15, 14))
        self.assertEqual([f["symbol"] for f in res["failed"]], ["222270"])
        top = res["hits"][0]
        self.assertEqual((top["name"], top["exchange"], top["yahoo_symbol"], top["price"], top["trading_value"]),
                         ("삼성전자", "KOSPI", "005930.KS", 70700, 1500000000000))
        self.assertEqual(res["hits"][3]["yahoo_symbol"], "222220.KQ")

    def test_every_exclusion_is_counted_and_named(self):
        res = self.scan()
        self.assertEqual(res["excluded"], {"admin": ["111110"], "warning": ["111120"], "danger": ["222260"],
                                           "liquidation": ["111130"], "halt": ["111140"], "spac": ["222250"],
                                           "etf": ["069500"], "preferred": ["005935"]})
        self.assertEqual([(t["symbol"], t["why"]) for t in res["thin"]],
                         [("222230", "trading value under 10,000,000,000 won"),
                          ("222240", "price under 1,000 won")])

    def test_flags_stay_on_the_hits(self):
        by = {h["symbol"]: h for h in self.scan()["hits"]}
        self.assertEqual(by["005930"]["flags"], [])
        self.assertEqual(by["000660"]["flags"], ["vi"])
        self.assertEqual(by["222210"]["flags"], ["caution", "overheated"])
        self.assertEqual(by["222220"]["flags"], ["near_upper"])      # 12,740 x 100 = 13,000 x 98

    def test_exclude_caution(self):
        res = self.scan(exclude_caution=True)
        self.assertEqual([h["symbol"] for h in res["hits"]], ["005930"])
        self.assertEqual(res["dropped_caution"], ["000660", "222210", "222220"])

    def test_trading_value_threshold(self):
        res = self.scan(min_value=1000000000000)                    # 1조
        self.assertEqual([h["symbol"] for h in res["hits"]], ["005930"])
        res = self.scan(min_value=1000000000)                       # 10억: the small one passes
        self.assertIn("222230", [h["symbol"] for h in res["hits"]])
        res = self.scan(min_price=0, min_value=0)
        self.assertIn("222240", [h["symbol"] for h in res["hits"]])  # 800 won with no price floor

    def test_one_market(self):
        res = self.scan(markets=("KOSDAQ",))
        self.assertEqual([h["symbol"] for h in res["hits"]], ["222210", "222220"])

    def test_your_own_list(self):
        res = self.scan(symbols=["005930.KS", "5930", "A000660", "005935"])
        self.assertEqual(res["candidates"], 3)                       # 005930 once
        self.assertEqual([h["symbol"] for h in res["hits"]], ["005930", "000660"])
        self.assertEqual(res["hits"][0]["exchange"], "KOSPI")       # from rprs_mrkt_kor_name
        self.assertEqual(res["excluded"], {"preferred": ["005935"]})

    def test_kis_error_is_a_failure_not_a_hit(self):
        with open(os.path.join(self.d, "inquire-price-005930.json"), "w") as fh:
            json.dump({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "too many calls"}, fh)
        res = self.scan()
        self.assertEqual(res["failed"][0], {"symbol": "005930", "error": "KIS error EGW00201: too many calls"})
        self.assertNotIn("005930", [h["symbol"] for h in res["hits"]])


class Cli(Offline):
    def test_writes_the_watchlist(self):
        code, out, err = run(["--offline", self.d, "--now", NOW])
        self.assertEqual(code, 0, err)
        with open(os.path.join("trader", "watchlist.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual((doc["mode"], doc["market"], doc["as_of"], doc["phase"]),
                         ("krx_liquidity", "KRX", "2026-12-09 10:15", "ACTIVE_ENTRY"))
        self.assertEqual([h["symbol"] for h in doc["hits"]], fx.HITS)
        self.assertEqual(doc["hits"][1]["flags"], ["vi"])
        self.assertEqual(doc["min_trading_value_krw"], 10000000000)
        self.assertIn("wrote trader/watchlist.json (4 hits)", out)

    def test_output_says_counts_flags_and_the_time(self):
        _, out, _ = run(["--offline", self.d, "--now", NOW, "--no-write"])
        self.assertIn("KRX scan at 2026-12-09 10:15 KST (ACTIVE_ENTRY)", out)
        self.assertIn("Fetched 14 of 15 (1 failed); 8 excluded, 2 too thin", out)
        self.assertIn("Failed (no quote): 222270", out)
        self.assertIn("administrative issue (관리종목) 111110", out)
        self.assertIn("liquidation trading (정리매매) 111130", out)
        self.assertIn("[CAUTION: VI active (변동성완화장치): wait for the 2-minute auction to end]", out)
        self.assertIn("[CAUTION: investment caution (투자주의); short-term overheated (단기과열)]", out)
        self.assertIn("no entry until it ends", out)
        self.assertIn(ks.NOTE, out)
        self.assertIn("Not investment advice", out)
        self.assertNotIn(chr(0x2014), out)
        self.assertFalse(os.path.exists(os.path.join("trader", "watchlist.json")))

    def test_market_phase(self):
        _, out, _ = run(["--offline", self.d, "--now", "2026-12-09 08:30", "--no-write"])
        self.assertIn("(PRE_MARKET)", out)
        self.assertIn("the last session's", out)
        _, out, _ = run(["--offline", self.d, "--now", "2026-12-09 14:55", "--no-write"])
        self.assertIn("New entries are not allowed now (LATE_NO_ENTRY)", out)
        _, out, _ = run(["--offline", self.d, "--now", "2026-12-25 10:00", "--no-write"])
        self.assertIn("(CLOSED)", out)

    def test_config_thresholds_and_json(self):
        os.makedirs("trader")
        with open(os.path.join("trader", "config.json"), "w") as fh:
            json.dump({"krx_scan_min_value": 600000000000}, fh)       # 6,000억
        code, out, _ = run(["--offline", self.d, "--now", NOW, "--json", "--no-write"])
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["005930", "000660"])
        self.assertEqual(doc["excluded"]["halt"], ["111140"])

    def test_nothing_found_is_exit_1_and_no_file(self):
        code, out, _ = run(["--offline", self.d, "--now", NOW, "--min-value", "99000000000000"])
        self.assertEqual(code, 1)
        self.assertIn("0 kept", out)
        self.assertFalse(os.path.exists(os.path.join("trader", "watchlist.json")))

    def test_watchlist_input(self):
        path = os.path.join(self.work, "wl.json")
        with open(path, "w") as fh:
            json.dump({"hits": [{"symbol": "222210"}, {"symbol": "111110"}]}, fh)
        code, out, _ = run(["--offline", self.d, "--now", NOW, "--watchlist", path, "--json", "--no-write"])
        doc = json.loads(out)
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["222210"])
        self.assertEqual(doc["excluded"], {"admin": ["111110"]})

    def test_refuses_without_kis_keys(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out, err = run(["--now", NOW, "--env-file", os.path.join(self.work, "missing.env")])
        self.assertEqual(code, 1)
        self.assertIn("KIS_APP_KEY", err)

    def test_bad_code(self):
        code, _, err = run(["--offline", self.d, "--now", NOW, "--symbols", "ABCDEF"])
        self.assertEqual(code, 1)
        self.assertIn("six characters", err)


# ---------------------------------------------------------------- the skill text

class Skill(unittest.TestCase):
    def text(self, folder):
        with open(os.path.join(ROOT, folder, "SKILL.md"), encoding="utf-8") as fh:
            return fh.read()

    def test_krx_section_sits_right_before_safety(self):
        t = self.text("trader-scanner")
        k, s = t.index("## KRX (KOSPI / KOSDAQ)"), t.index("## Safety")
        self.assertLess(k, s)
        self.assertNotIn("\n## ", t[k + 3:s])                       # nothing between the two

    def test_safety_section_is_unchanged(self):
        t, risk = self.text("trader-scanner"), self.text("trader-risk")
        self.assertEqual(t[t.index("## Safety"):], risk[risk.index("## Safety"):])
        low = " ".join(t.lower().split())
        self.assertIn("not financial advice", low)
        self.assertIn("explicit yes", low)

    def test_krx_section_keeps_the_scanner_rules(self):
        t = " ".join(self.text("trader-scanner").split())
        krx = t[t.index("## KRX (KOSPI / KOSDAQ)"):t.index("## Safety")]
        for line in ("a hit is a stock that passed a filter, not a buy", "the user picks, Claude never does",
                     "관리종목", "투자경고", "정리매매", "VI", "Reading quotes places nothing"):
            self.assertIn(line, krx, line)

    def test_us_scanner_is_still_there(self):
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "trader-scanner", "scan.py")))
        self.assertIn('scan.py" orb', self.text("trader-scanner"))


if __name__ == "__main__":
    unittest.main()
