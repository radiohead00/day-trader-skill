"""trader-news for KRX (krx_news.py): OpenDART disclosure classification
(contracts, rights offerings, CB / BW, control changes, halts, unfaithful
disclosure), structured details with deterministic dilution, Korean headline
tags, moves against the +-30 % limit, the seen-state and the SKILL.md section.
Offline only: responses come from tests/krx_news_fixtures.py, and every
network path is refused."""

import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from unittest import mock

from _load import ROOT, load
import krx_news_fixtures as nf

kn = load("trader-news", "krx_news")
SKILL = os.path.join(ROOT, "trader-news", "SKILL.md")
BASE = ["--tickers", nf.A, nf.B, "--now", nf.NOW]


def no_network(*a, **kw):
    raise AssertionError("the offline tests must not open a connection")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = kn.main(argv)
    return code, out.getvalue(), err.getvalue()


class Offline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fix = tempfile.mkdtemp()
        nf.write_all(cls.fix)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.fix)

    def setUp(self):
        p = mock.patch("urllib.request.urlopen", no_network)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = os.path.join(self.tmp, "krx-news.json")

    def check(self, *extra):
        return run(BASE + ["--offline", self.fix, "--state", self.state,
                           "--watchlist", os.path.join(self.tmp, "none.json")] + list(extra))


# ---------------------------------------------------------------- 1. classification

class Classify(unittest.TestCase):
    CASES = [
        # report_nm, filer, category, important
        ("단일판매ㆍ공급계약체결", "", "contract", True),
        ("단일판매·공급계약체결(자율공시)", "", "contract", True),
        ("[기재정정]단일판매ㆍ공급계약해지", "", "contract_end", True),
        ("주요사항보고서(유상증자결정)", "", "rights", True),
        ("주요사항보고서(유무상증자결정)", "", "rights", True),
        ("주요사항보고서(무상증자결정)", "", "bonus", False),
        ("주요사항보고서(전환사채권발행결정)", "", "cb", True),
        ("주요사항보고서(신주인수권부사채권발행결정)", "", "bw", True),
        ("주요사항보고서(교환사채권발행결정)", "", "eb", False),
        ("전환가액의조정", "", "refix", False),
        ("전환청구권행사", "", "conversion", False),
        ("최대주주변경", "", "control", True),
        ("최대주주변경을수반하는주식양수도계약체결", "", "control", True),
        ("주권매매거래정지", "유가증권시장본부", "halt", True),
        ("주권매매거래정지해제", "유가증권시장본부", "halt_lift", True),
        ("은행거래정지ㆍ제한", "", "distress", True),          # not a trading halt
        ("회생절차개시신청", "", "distress", True),
        ("불성실공시법인지정", "코스닥시장본부", "unfaithful", True),
        ("불성실공시법인지정예고", "코스닥시장본부", "unfaithful", True),
        ("상장적격성실질심사사유발생", "", "delisting", True),
        ("관리종목지정(감사의견거절)", "", "admin", True),
        ("조회공시요구(풍문또는보도)", "코스닥시장본부", "inquiry", True),
        ("풍문또는보도에대한해명(미확정)", "", "inquiry", True),
        ("투자경고종목지정", "", "warning", True),
        ("투자주의환기종목지정", "", "caution", False),
        ("횡령ㆍ배임혐의발생", "", "embezzlement", True),
        ("소송등의제기ㆍ신청", "", "lawsuit", False),
        ("주요사항보고서(감자결정)", "", "reduction", True),
        ("연결재무제표기준영업(잠정)실적(공정공시)", "", "prelim", True),
        ("매출액또는손익구조30%(대규모법인은15%)이상변경", "", "prelim", True),
        ("분기보고서 (2026.09)", "", "periodic", False),
        ("임원ㆍ주요주주특정증권등소유상황보고서", "", "insider", False),
        ("주식등의대량보유상황보고서(일반)", "", "insider", False),
        ("주요사항보고서(자기주식취득결정)", "", "buyback", False),
        ("현금ㆍ현물배당결정", "", "dividend", False),
        ("타법인주식및출자증권취득결정", "", "deal", False),
        ("대표이사변경", "", "people", False),
        ("기업설명회(IR)개최(안내공시)", "", "ir", False),
        ("기타경영사항(자율공시)", "", "other", False),
    ]

    def test_every_rule(self):
        for name, filer, cat, important in self.CASES:
            c = kn.classify_report(name, filer)
            self.assertEqual(c["category"], cat, name)
            self.assertIs(c["important"], important, name)

    def test_dilution_tags(self):
        for name in ("주요사항보고서(유상증자결정)", "주요사항보고서(전환사채권발행결정)",
                     "주요사항보고서(신주인수권부사채권발행결정)", "전환가액의조정"):
            self.assertIn("dilution", kn.classify_report(name)["tags"], name)
        self.assertNotIn("dilution", kn.classify_report("주요사항보고서(무상증자결정)")["tags"])

    def test_prefixes_corrections_and_exchange_filings(self):
        self.assertEqual(kn.split_report_name("[기재정정][첨부추가]분기보고서 (2026.09)"),
                         ("분기보고서 (2026.09)", ["기재정정", "첨부추가"]))
        c = kn.classify_report("[기재정정]단일판매ㆍ공급계약체결")
        self.assertTrue(c["correction"])
        self.assertFalse(kn.classify_report("[첨부추가]단일판매ㆍ공급계약체결")["correction"])
        self.assertTrue(kn.classify_report("주권매매거래정지", "유가증권시장본부")["by_exchange"])
        self.assertFalse(kn.classify_report("주권매매거래정지", "삼성전자")["by_exchange"])
        self.assertTrue(kn.classify_report("불성실공시법인지정예고")["label"].startswith("advance notice"))

    def test_rm_column(self):
        self.assertEqual(kn.rm_notes("코정"), ["a correction was filed later: read the latest version"])
        self.assertEqual(kn.rm_notes("유철"), ["withdrawn"])
        self.assertEqual(kn.rm_notes(""), [])


class Keywords(unittest.TestCase):
    def test_korean_and_ascii_next_to_hangul(self):
        self.assertEqual(kn.keyword_tags("예시바이오, 300억 CB발행... 거래정지"), ["capital", "dilution", "halt"])
        self.assertIn("halt", kn.keyword_tags("VI 발동 후 급등"))
        self.assertNotIn("halt", kn.keyword_tags("VIEW 리포트"))            # VI inside a word is not a VI
        self.assertEqual(kn.keyword_tags("삼성전자 목표주가 상향... 실적 개선 기대"), ["earnings", "analyst"])
        self.assertEqual(kn.keyword_tags("한국은행 기준금리 동결"), ["macro"])
        self.assertEqual(kn.keyword_tags("반도체 업황 회복"), [])


# ---------------------------------------------------------------- 2. numbers

class Numbers(unittest.TestCase):
    def test_pct_is_decimal_half_up(self):
        self.assertEqual(kn.pct(5000000, 20000000), Decimal("25.00"))
        self.assertEqual(kn.pct(1, 3), Decimal("33.33"))
        self.assertEqual(kn.pct(1, 8, "0.1"), Decimal("12.5"))
        self.assertEqual(kn.pct(1, 16, "0.01"), Decimal("6.25"))
        self.assertIsNone(kn.pct(1, 0))
        self.assertIsNone(kn.pct(None, 10))

    def test_change_pct(self):
        self.assertEqual(kn.change_pct(71500, 69000), Decimal("3.62"))
        self.assertEqual(kn.change_pct(2925, 2250), Decimal("30.00"))
        self.assertEqual(kn.change_pct(68310, 69000), Decimal("-1.00"))
        self.assertIsNone(kn.change_pct(100, 0))

    def test_move_flags(self):
        f = lambda p: kn.move_flags({"pct": Decimal(p)})
        self.assertEqual(f("2.99"), [])
        self.assertEqual(f("3.00"), ["MOVING"])
        self.assertEqual(f("-3.50"), ["MOVING"])
        self.assertEqual(f("28.00"), ["MOVING", "NEAR UPPER LIMIT"])
        self.assertEqual(f("-29.90"), ["MOVING", "NEAR LOWER LIMIT"])
        self.assertEqual(kn.move_flags({"pct": Decimal("2")}, Decimal("1.5")), ["MOVING"])

    def test_parse_move_whole_won(self):
        doc = {"chart": {"result": [{"meta": {"regularMarketPrice": 71500.0, "chartPreviousClose": 69000.0,
                                              "regularMarketTime": 1796778900}}]}}
        m = kn.parse_move(json.dumps(doc).encode(), "005930")
        self.assertEqual((m["price"], m["prev_close"], m["pct"]), (71500, 69000, Decimal("3.62")))
        self.assertEqual(kn.krx.to_kst(m["time"]).strftime("%H:%M"), "10:15")
        with self.assertRaises(kn.NewsError):
            kn.parse_move(b'{"chart": {"result": []}}', "005930")


# ---------------------------------------------------------------- 3. OpenDART

class Disclosures(Offline):
    def items(self, code, corp):
        client = kn.dart.DartClient(None, offline=self.fix)
        doc = client.json("list.json", dict(nf.LIST_PARAMS, corp_code=corp))
        return client, kn.disclosure_items(doc, code)

    def test_listing_to_items(self):
        _, items = self.items(nf.B, nf.B_CORP)
        self.assertEqual(len(items), 8)
        halt = next(i for i in items if i["rcept_no"] == "20261209000501")
        self.assertEqual((halt["category"], halt["date"], halt["market"]), ("halt", "2026-12-09", "KOSDAQ"))
        self.assertEqual(halt["notes"], ["filed by the exchange (코스닥시장본부)"])
        self.assertEqual(halt["link"], "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261209000501")
        cb = next(i for i in items if i["category"] == "cb")
        self.assertIn("a correction was filed later: read the latest version", cb["notes"])
        fix = next(i for i in items if i["category"] == "contract_end")
        self.assertTrue(fix["correction"])
        self.assertEqual(fix["title"], "단일판매ㆍ공급계약해지")

    def test_details_and_their_summaries(self):
        client, items = self.items(nf.B, nf.B_CORP)
        errors = []
        kn.add_details(client, nf.B_CORP, items, errors)
        self.assertEqual(errors, [])
        by = {i["category"]: i for i in items}
        r = by["rights"]["detail"]
        self.assertEqual((r["new_shares"], r["shares_before"], r["dilution_pct"]),
                         (5000000, 20000000, Decimal("25.00")))
        self.assertEqual(r["funds_total"], 20000000000)
        self.assertEqual(kn.summarize_detail(by["rights"]),
                         "5,000,000 new shares; 25.00 % of the 20,000,000 shares before; 제3자배정증자; "
                         "raising 20,000,000,000 won (operating, debt repayment)")
        self.assertEqual(kn.summarize_detail(by["cb"]),
                         "face 10,000,000,000 won; conversion price 2,500 won; 4,000,000 shares "
                         "(16.67 % of shares outstanding); can turn into shares from 2027-12-08")
        self.assertEqual(by["cb"]["detail"]["maturity"], "2029-12-08")      # '2029년 12월 08일'
        self.assertEqual(kn.summarize_detail(by["bw"]),
                         "face 3,000,000,000 won; exercise price 3,000 won; 1,000,000 shares "
                         "(4.76 % of shares outstanding); can turn into shares from 2027-12-07")
        self.assertIsNone(by["control"]["detail"])
        self.assertEqual(kn.summarize_detail(by["control"]), "")
        # one call per detail API, never per filing
        self.assertEqual(sum("Decsn" in u for u in client.calls), 3)

    def test_details_without_a_matching_row_stay_empty(self):
        client, items = self.items(nf.A, nf.A_CORP)
        kn.add_details(client, nf.A_CORP, items, [])
        self.assertFalse(any("Decsn" in u for u in client.calls))     # no rights / CB / BW: no call


# ---------------------------------------------------------------- 4. headlines

class Headlines(Offline):
    def test_parse_and_tag(self):
        with open(os.path.join(self.fix, "gnews-999990.xml"), "rb") as fh:
            items = kn.parse_gnews(fh.read(), nf.B)
        self.assertEqual(items[0]["title"], "예시바이오, 300억 CB발행... 거래정지")    # source suffix removed
        self.assertEqual(items[0]["source"], "머니투데이")
        watch = {nf.A: {"name": nf.A_NAME}, nf.B: {"name": nf.B_NAME}}
        kn.tag_headlines(items, watch)
        self.assertTrue(items[0]["important"])                              # halt
        self.assertEqual(items[1]["touches"], [nf.A, nf.B])

    def test_query_url_is_quoted_korean(self):
        self.assertEqual(kn.gnews_query("삼성전자", "005930", 2), '"삼성전자" when:2d')
        url = kn.gnews_url("삼성전자", "005930", 2)
        self.assertTrue(url.startswith("https://news.google.com/rss/search?q=%22%EC%82%BC"))
        self.assertTrue(url.endswith("&hl=ko&gl=KR&ceid=KR:ko"))
        self.assertEqual(kn.gnews_query(None, "005930", 0), '"005930" when:1d')


# ---------------------------------------------------------------- 5. the check, end to end

class Check(Offline):
    def test_first_check_shows_everything_new(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, err)
        self.assertIn("KRX news check 2026-12-09 10:15 KST", out)
        self.assertIn("005930 삼성전자  71,500 won +3.62% vs yesterday's close 69,000 at 10:15 KST  MOVING", out)
        self.assertIn("+30.00% vs yesterday's close 2,250 at 10:15 KST  MOVING NEAR UPPER LIMIT", out)
        self.assertIn("! 2026-12-09  005930 삼성전자", out)
        self.assertIn("25.00 % of the 20,000,000 shares before", out)
        self.assertNotIn("20261201000404", out)                        # filed before --days
        self.assertNotIn("오래된뉴스", out)                              # older than --hours
        self.assertEqual(out.count("삼성전자 목표주가 상향"), 1)             # one story, two links
        self.assertIn("2026-12-09 09:30 KST", out)
        self.assertIn("Not financial advice", out)
        # disclosures newest first by receipt number, before the headlines
        nos = [l.rsplit("rcpNo=", 1)[1] for l in out.splitlines() if "rcpNo=" in l]
        self.assertEqual(nos, sorted(nos, reverse=True))
        self.assertLess(out.index("Disclosures (OpenDART)"), out.index("Headlines, newest first"))

    def test_summary_per_code(self):
        _, out, _ = self.check()
        a = next(l for l in out.splitlines() if l.startswith("005930 삼성전자: "))
        self.assertTrue(a.startswith("005930 삼성전자: 3 new disclosures, 3 new headlines; read first: "))
        self.assertTrue(a.endswith("; +3.62%"))
        b = next(l for l in out.splitlines() if l.startswith("999990 예시바이오: "))
        self.assertIn("8 new disclosures, 2 new headlines", b)
        self.assertIn("trading halt (거래정지)", b)

    def test_second_check_is_quiet_and_all_brings_it_back(self):
        self.assertEqual(self.check()[0], 0)
        code, out, _ = self.check()
        self.assertEqual(code, 1)
        self.assertEqual(out.count("  none new"), 2)
        code, out, _ = self.check("--all", "--dry-run")
        self.assertEqual(code, 1)                                       # shown again, but not new
        self.assertIn("주권매매거래정지", out)

    def test_dry_run_keeps_no_state(self):
        self.check("--dry-run")
        self.assertFalse(os.path.exists(self.state))
        self.assertEqual(self.check()[0], 0)

    def test_json(self):
        code, out, _ = self.check("--json", "--dry-run")
        doc = json.loads(out)
        self.assertEqual(doc["checked_kst"], "2026-12-09T10:15:00")
        self.assertEqual(len(doc["disclosures"]), 11)
        rights = next(d for d in doc["disclosures"] if d["category"] == "rights")
        self.assertEqual(rights["detail"]["dilution_pct"], "25.00")
        self.assertEqual(doc["watch"][nf.B]["exchange"], "KOSDAQ")      # from corp_cls K
        self.assertEqual(doc["moves"][1]["flags"], ["MOVING", "NEAR UPPER LIMIT"])
        self.assertEqual(doc["moves"][0]["pct"], "3.62")

    def test_no_dart_and_no_details(self):
        code, out, _ = self.check("--no-dart", "--dry-run")
        self.assertIn("Disclosures (OpenDART), newest first\n  none new", out)
        self.assertIn("예시바이오, 300억 CB발행", out)
        _, out, _ = self.check("--no-details", "--dry-run")
        self.assertNotIn("25.00 %", out)

    def test_not_krx_codes_are_left_to_news_py(self):
        code, _, err = run(["--tickers", "TSLA", "--offline", self.fix, "--state", self.state,
                            "--watchlist", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 2)
        self.assertIn("Not KRX: TSLA (use news.py)", err)
        code, out, _ = run(["--tickers", nf.A, "TSLA", "--now", nf.NOW, "--offline", self.fix, "--state",
                            self.state, "--dry-run", "--no-headlines", "--no-moves",
                            "--watchlist", os.path.join(self.tmp, "none.json")])
        self.assertIn("note: not KRX codes, skipped (use news.py): TSLA", out)

    def test_bad_now(self):
        self.assertEqual(self.check("--now", "yesterday")[0], 2)


class WatchFiles(Offline):
    def test_scanner_hits_plan_and_portfolio(self):
        wl, pl, pf = (os.path.join(self.tmp, n) for n in ("wl.json", "plan.json", "pf.json"))
        with open(wl, "w") as fh:
            json.dump({"mode": "krx_liquidity", "hits": [
                {"symbol": "999990", "name": "예시바이오", "exchange": "KOSDAQ", "yahoo_symbol": "999990.KQ"},
                {"symbol": "TSLA", "name": "Tesla"}]}, fh, ensure_ascii=False)
        with open(pl, "w") as fh:
            json.dump({"symbol": "005930.KS"}, fh)
        with open(pf, "w") as fh:
            json.dump({"positions": [{"ticker": "A000660", "name": "SK하이닉스"}]}, fh, ensure_ascii=False)
        skipped = []
        w = kn.watch_from_files(wl, pl, pf, skipped)
        self.assertEqual(sorted(w), ["000660", "005930", "999990"])
        self.assertEqual(w["999990"], {"name": "예시바이오", "exchange": "KOSDAQ"})
        self.assertEqual(w["005930"]["exchange"], "KOSPI")                 # from the .KS suffix
        self.assertEqual(skipped, ["TSLA"])


# ---------------------------------------------------------------- 6. the key

class Key(Offline):
    SECRET = "abcdef0123456789abcdef0123456789abcdef01"

    def test_mask_key(self):
        msg = "could not reach https://opendart.fss.or.kr/api/list.json?crtfc_key=%s&corp_code=1" % self.SECRET
        out = kn.mask_key(msg, self.SECRET)
        self.assertNotIn(self.SECRET, out)
        self.assertIn("crtfc_key=***", out)
        self.assertEqual(kn.mask_key("plain", None), "plain")

    def test_no_key_skips_disclosures_with_the_help_text(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out, _ = run(["--tickers", nf.A, "--now", nf.NOW, "--state", self.state, "--no-headlines",
                                "--no-moves", "--env-file", os.path.join(self.tmp, "missing.env"),
                                "--watchlist", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 1)
        self.assertIn("OpenDART disclosures skipped: OpenDART needs an API key", out)

    def test_opendart_api_key_fallback_and_never_printed(self):
        env = os.path.join(self.tmp, ".env")
        with open(env, "w") as fh:
            fh.write("OPENDART_API_KEY=%s\n" % self.SECRET)       # the fallback name

        def refused(req, *a, **kw):
            raise urllib.error.URLError("offline test")

        cwd = os.getcwd()
        os.chdir(self.tmp)                    # the corpCode cache path is relative: keep it in the temp folder
        self.addCleanup(os.chdir, cwd)
        with mock.patch("urllib.request.urlopen", refused), mock.patch.dict(os.environ, {}, clear=True):
            code, out, _ = run(["--tickers", nf.A, "--now", nf.NOW, "--state", self.state, "--no-headlines",
                                "--no-moves", "--env-file", env, "--json"])
        doc = json.loads(out)
        self.assertNotIn(self.SECRET, out)
        self.assertTrue(any("could not reach https://opendart.fss.or.kr/api/corpCode.xml" in n
                            for n in doc["notes"]), doc["notes"])


# ---------------------------------------------------------------- 7. SKILL.md

class Skill(unittest.TestCase):
    def setUp(self):
        with open(SKILL, encoding="utf-8") as fh:
            self.text = fh.read()

    def test_krx_section_sits_right_before_safety(self):
        heads = [l for l in self.text.splitlines() if l.startswith("## ")]
        self.assertIn("## Safety", heads)
        i = heads.index("## Safety")
        self.assertTrue(heads[i - 1].startswith("## KRX"), heads)
        krx = self.text.split(heads[i - 1], 1)[1].split("## Safety", 1)[0]
        for must in ("krx_news.py", "DART_API_KEY", "OPENDART_API_KEY", "단일판매", "유상증자", "전환사채",
                     "최대주주변경", "거래정지", "불성실공시", "KST", "corp_code"):
            self.assertIn(must, krx, must)

    def test_safety_text_is_unchanged(self):
        safety = self.text.split("## Safety", 1)[1]
        flat = " ".join(safety.split())
        self.assertEqual(flat, "Education and tooling, not financial advice. This skill only reads and reports. "
                               "Nothing places an order except `/trader-broker`, after `/trader-risk` passes and "
                               "the user types an explicit yes for that order.")

    def test_no_em_dash(self):
        self.assertNotIn("\u2014", self.text)
        with open(os.path.join(ROOT, "trader-news", "krx_news.py"), encoding="utf-8") as fh:
            self.assertNotIn("\u2014", fh.read())


if __name__ == "__main__":
    unittest.main()
