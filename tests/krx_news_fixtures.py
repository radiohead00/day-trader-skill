"""Synthetic OpenDART, Google News and Yahoo responses for the trader-news
KRX tests (krx_news.py), in the shape the live services send. Written to a
temp folder; nothing here touches the network. The corp codes come from the
real corpCode.xml fixture (005930 -> 00126380, 999990 -> 99999001); every
filing, number and headline below is made up.

The check runs at 2026-12-09 10:15 KST (01:15 UTC), --days 3 (filed
2026-12-06 or later), --hours 48 (published 2026-12-07 01:15 UTC or later).

005930 삼성전자 (KOSPI, corp_cls Y), list.json, newest first:
    20261209000101  단일판매ㆍ공급계약체결                         !  contract
    20261208000202  연결재무제표기준영업(잠정)실적(공정공시)       !  prelim
    20261207000303  임원ㆍ주요주주특정증권등소유상황보고서            insider
    20261201000404  [기재정정]분기보고서 (2026.09)                    outside --days: dropped

999990 예시바이오 (KOSDAQ, corp_cls K):
    20261209000501  주권매매거래정지 (코스닥시장본부)               !  halt
    20261209000502  조회공시요구(풍문또는보도) (코스닥시장본부)     !  inquiry
    20261208000601  주요사항보고서(유상증자결정)                    !  rights
    20261208000602  주요사항보고서(전환사채권발행결정), rm 코정      !  cb (corrected later)
    20261207000701  주요사항보고서(신주인수권부사채권발행결정)      !  bw
    20261207000702  최대주주변경                                    !  control
    20261206000801  불성실공시법인지정예고 (코스닥시장본부)         !  unfaithful
    20261206000802  [기재정정]단일판매ㆍ공급계약해지                !  contract_end

Details (999990):
    rights  5,000,000 new common shares on 20,000,000 before -> 25.00 %;
            제3자배정증자; 15,000,000,000 operating + 5,000,000,000 debt
            repayment = 20,000,000,000 won
    CB      face 10,000,000,000 won, conversion 2,500 won, 4,000,000 shares
            (16.67 %), conversion from 2027-12-08
    BW      face 3,000,000,000 won, exercise 3,000 won, 1,000,000 shares
            (4.76 %), exercise from 2027-12-07

Moves: 005930.KS 71,500 against 69,000 -> +3.62 % (MOVING);
       999990.KQ 2,925 against 2,250 -> +30.00 % (MOVING, NEAR UPPER LIMIT).

Headlines (pubDate in GMT):
    005930  Tue, 08 Dec 2026 23:40  삼성전자, 2조원 규모 공급계약 체결 - 연합뉴스        deal
            Tue, 08 Dec 2026 22:10  삼성전자 목표주가 상향... 실적 개선 기대 - 한국경제  analyst, earnings
            Tue, 08 Dec 2026 22:10  (same title, another link: one story)
            Fri, 04 Dec 2026 01:00  older than 48 hours: dropped
    999990  Wed, 09 Dec 2026 00:30  예시바이오, 300억 CB발행... 거래정지 - 머니투데이   capital, dilution, halt (!)
            Mon, 07 Dec 2026 05:00  반도체 업황 회복, 삼성전자·예시바이오 수혜 - 이데일리  touches both
"""

import json
import os
import shutil

from _load import FIX, load

dart = load("trader-analyst", "dart")

CORPCODE = os.path.join(FIX, "trader-analyst", "dart", "CORPCODE.xml")
NOW = "2026-12-09 10:15"
A, A_CORP, A_NAME = "005930", "00126380", "삼성전자"
B, B_CORP, B_NAME = "999990", "99999001", "예시바이오"
LIST_PARAMS = {"bgn_de": "20261206", "end_de": "20261209", "page_count": "100", "page_no": "1"}

A_ROWS = [
    ("20261209000101", "단일판매ㆍ공급계약체결", A_NAME, "유"),
    ("20261208000202", "연결재무제표기준영업(잠정)실적(공정공시)", A_NAME, "유"),
    ("20261207000303", "임원ㆍ주요주주특정증권등소유상황보고서", "김예시", ""),
    ("20261201000404", "[기재정정]분기보고서 (2026.09)", A_NAME, "유"),
]
B_ROWS = [
    ("20261209000501", "주권매매거래정지", "코스닥시장본부", "코"),
    ("20261209000502", "조회공시요구(풍문또는보도)", "코스닥시장본부", "코"),
    ("20261208000601", "주요사항보고서(유상증자결정)", B_NAME, "코"),
    ("20261208000602", "주요사항보고서(전환사채권발행결정)", B_NAME, "코정"),
    ("20261207000701", "주요사항보고서(신주인수권부사채권발행결정)", B_NAME, "코"),
    ("20261207000702", "최대주주변경", B_NAME, "코"),
    ("20261206000801", "불성실공시법인지정예고", "코스닥시장본부", "코"),
    ("20261206000802", "[기재정정]단일판매ㆍ공급계약해지", B_NAME, "코"),
]

RIGHTS = {"rcept_no": "20261208000601", "corp_cls": "K", "corp_code": B_CORP, "corp_name": B_NAME,
          "nstk_ostk_cnt": "5,000,000", "nstk_estk_cnt": "-", "fv_ps": "500",
          "bfic_tisstk_ostk": "20,000,000", "bfic_tisstk_estk": "-", "fdpp_fclt": "-", "fdpp_bsninh": "-",
          "fdpp_op": "15,000,000,000", "fdpp_dtrp": "5,000,000,000", "fdpp_ocsa": "-", "fdpp_etc": "-",
          "ic_mthn": "제3자배정증자", "ssl_at": "아니오", "ssl_bgd": "-", "ssl_edd": "-"}
CB = {"rcept_no": "20261208000602", "corp_cls": "K", "corp_code": B_CORP, "corp_name": B_NAME,
      "bd_tm": "1", "bd_knd": "무기명식 이권부 무보증 사모 전환사채", "bd_fta": "10,000,000,000",
      "cv_prc": "2,500", "cvisstk_knd": "기명식 보통주", "cvisstk_cnt": "4,000,000", "cvisstk_tisstk_vs": "16.67",
      "cvrqpd_bgd": "2027년 12월 08일", "cvrqpd_edd": "2029년 11월 08일", "bd_mtd": "2029년 12월 08일"}
BW = {"rcept_no": "20261207000701", "corp_cls": "K", "corp_code": B_CORP, "corp_name": B_NAME,
      "bd_tm": "2", "bd_fta": "3,000,000,000", "ex_prc": "3,000", "nstk_isstk_cnt": "1,000,000",
      "nstk_isstk_tisstk_vs": "4.76", "expd_bgd": "2027-12-07", "expd_edd": "2029-11-07", "bd_mtd": "2029-12-07"}

A_NEWS = [
    ("삼성전자, 2조원 규모 공급계약 체결 - 연합뉴스", "연합뉴스", "https://news.example/a1", "Tue, 08 Dec 2026 23:40:00 GMT"),
    ("삼성전자 목표주가 상향... 실적 개선 기대 - 한국경제", "한국경제", "https://news.example/a2",
     "Tue, 08 Dec 2026 22:10:00 GMT"),
    ("삼성전자 목표주가 상향... 실적 개선 기대 - 한국경제", "한국경제", "https://news.example/a2-amp",
     "Tue, 08 Dec 2026 22:10:00 GMT"),
    ("삼성전자 주간 리뷰 - 오래된뉴스", "오래된뉴스", "https://news.example/a-old", "Fri, 04 Dec 2026 01:00:00 GMT"),
]
B_NEWS = [
    ("예시바이오, 300억 CB발행... 거래정지 - 머니투데이", "머니투데이", "https://news.example/b1",
     "Wed, 09 Dec 2026 00:30:00 GMT"),
    ("반도체 업황 회복, 삼성전자·예시바이오 수혜 - 이데일리", "이데일리", "https://news.example/b2",
     "Mon, 07 Dec 2026 05:00:00 GMT"),
]


def _write_json(folder, name, doc):
    with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)


def _listing(corp_code, corp_name, stock_code, cls, rows):
    out = [{"corp_cls": cls, "corp_name": corp_name, "corp_code": corp_code, "stock_code": stock_code,
            "report_nm": nm, "rcept_no": no, "flr_nm": flr, "rcept_dt": no[:8], "rm": rm}
           for no, nm, flr, rm in rows]
    return {"status": "000", "message": "정상", "page_no": 1, "page_count": 100, "total_count": len(out),
            "total_page": 1, "list": out}


def _ok(rows):
    return {"status": "000", "message": "정상", "list": rows}


def _rss(rows):
    items = []
    for title, source, link, when in rows:
        items.append("<item><title>%s</title><link>%s</link><guid isPermaLink=\"false\">%s</guid>"
                     "<pubDate>%s</pubDate><description>&lt;a href=\"%s\"&gt;%s&lt;/a&gt;</description>"
                     "<source url=\"https://news.example\">%s</source></item>"
                     % (title, link, link, when, link, title, source))
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Google News</title>'
            + "".join(items) + "</channel></rss>")


def _chart(price, prev, ts):
    return {"chart": {"result": [{"meta": {"regularMarketPrice": price, "chartPreviousClose": prev,
                                           "regularMarketTime": ts}}], "error": None}}


def write_all(folder):
    shutil.copy(CORPCODE, os.path.join(folder, "corpCode.xml"))
    for corp, name, code, cls, rows in ((A_CORP, A_NAME, A, "Y", A_ROWS), (B_CORP, B_NAME, B, "K", B_ROWS)):
        _write_json(folder, dart.offline_name("list.json", dict(LIST_PARAMS, corp_code=corp)),
                    _listing(corp, name, code, cls, rows))
    for endpoint, day, row in (("piicDecsn.json", "20261208", RIGHTS), ("cvbdIsDecsn.json", "20261208", CB),
                               ("bdwtIsDecsn.json", "20261207", BW)):
        params = {"corp_code": B_CORP, "bgn_de": day, "end_de": day}
        _write_json(folder, dart.offline_name(endpoint, params), _ok([row]))
    for code, rows in ((A, A_NEWS), (B, B_NEWS)):
        with open(os.path.join(folder, "gnews-%s.xml" % code), "w", encoding="utf-8") as fh:
            fh.write(_rss(rows))
    ts = 1796778900     # 2026-12-09 01:15 UTC = 10:15 KST
    _write_json(folder, "chart-005930.KS.json", _chart(71500, 69000, ts))
    _write_json(folder, "chart-999990.KQ.json", _chart(2925, 2250, ts))
    return folder
