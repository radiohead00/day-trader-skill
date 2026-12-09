"""Synthetic OpenDART and KIS responses for the Step 2 offline tests, in the
shape the live APIs send (field names, string amounts, status codes). Built
in memory and written to a temp folder, so every number is readable here.
The corp codes are real (005930 -> 00126380 in corpCode.xml); the financial
numbers, the people and the flows are made up.

Company A, 005930 (00126380): consolidated (CFS) statements, December year.
In 억 won (x 100,000,000), EPS in won, three-month amounts:

            revenue    op income   net income   EPS
    2024 Q1  700,000     60,000      55,000     800
    2024 Q2  720,000     62,000      57,000     830
    2024 Q3  740,000     64,000      58,000     850
    2024 FY 3,000,000   260,000     230,000   3,400  -> Q4 840,000 / 74,000 / 60,000 / 920
    2025 Q1  770,000     66,000      60,000     880
    2025 Q2  760,000     50,000      48,000     700
    2025 Q3  800,000    -10,000      -5,000     -70   (a single CIS statement, names only)
    2025 FY 3,200,000   180,000     160,000   2,350  -> Q4 870,000 / 74,000 / 57,000 / 840
    2026 Q1  850,000     70,000      65,000     950
    2026 Q2  880,000     72,000      66,000     960
    2026 Q3  900,000     80,000      70,000   1,020

The 2023 annual report is in the listing but OpenDART has no statement for
it (status 013 for CFS and OFS): it is skipped with a note.

Company B, 999990 (99999001, fictional): no subsidiaries, so CFS is status
013 and the separate statements (OFS) are used. 2026 Q2 100 / 10 / 8 / 50,
2026 Q3 110 / 9 / 7 / 45 (억 won, EPS won).

KIS inquire-investor for 005930: 23 sessions to 2026-12-08 plus an empty
2026-12-09 row (today, before the close). Million won, oldest first:
    foreign      +1000, -1000 alternating for 18 sessions, then 500, 600,
                 700, 800 and 6,000 (5 buying sessions in a row; the 20
                 before the last average 930, so 6,000 is 6.5x: a buy surge)
    institution  -200 for 22 sessions, then +300 (1.5x: no surge)
"""

import datetime
import json
import os
import shutil

from _load import FIX, load

dart = load("trader-analyst", "dart")

CORPCODE = os.path.join(FIX, "trader-analyst", "dart", "CORPCODE.xml")
TODAY = "2026-12-09"
A, A_CORP = "005930", "00126380"
B, B_CORP = "999990", "99999001"
EOK = 100000000

A_QUARTERS = {  # (fy, q): (revenue, op, net, eps) three-month, 억 won
    (2024, 1): (700000, 60000, 55000, 800), (2024, 2): (720000, 62000, 57000, 830),
    (2024, 3): (740000, 64000, 58000, 850),
    (2025, 1): (770000, 66000, 60000, 880), (2025, 2): (760000, 50000, 48000, 700),
    (2025, 3): (800000, -10000, -5000, -70),
    (2026, 1): (850000, 70000, 65000, 950), (2026, 2): (880000, 72000, 66000, 960),
    (2026, 3): (900000, 80000, 70000, 1020),
}
A_YEARS = {2024: (3000000, 260000, 230000, 3400), 2025: (3200000, 180000, 160000, 2350)}
B_QUARTERS = {(2026, 2): (100, 10, 8, 50), (2026, 3): (110, 9, 7, 45)}
B_CUM = {2: (190, 18, 14, 95), 3: (300, 27, 21, 140)}     # with a Q1 the listing does not reach
CODE = {1: "11013", 2: "11012", 3: "11014", 4: "11011"}
NAME = {1: "분기보고서 (%d.03)", 2: "반기보고서 (%d.06)", 3: "분기보고서 (%d.09)", 4: "사업보고서 (%d.12)"}
FILED = {1: "0515", 2: "0814", 3: "1114", 4: "0310"}   # month and day each report is filed


def _write(folder, endpoint, params, doc):
    with open(os.path.join(folder, dart.offline_name(endpoint, params)), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)


def list_params(corp_code, today=TODAY, years=2):
    y = int(today[:4])
    return {"corp_code": corp_code, "bgn_de": "%d0101" % (y - years), "end_de": today.replace("-", ""),
            "pblntf_ty": "A", "last_reprt_at": "Y", "page_count": "100", "page_no": "1"}


def _rcept(fy, q):
    filed_year = fy + 1 if q == 4 else fy
    return "%d%s" % (filed_year, FILED[q]), "%d%s0000%d%d" % (filed_year, FILED[q], q, fy % 10)


def _listing(corp_code, corp_name, stock_code, periods):
    rows = []
    for fy, q in periods:
        dt, no = _rcept(fy, q)
        rows.append({"corp_cls": "Y", "corp_name": corp_name, "corp_code": corp_code, "stock_code": stock_code,
                     "report_nm": NAME[q] % fy, "rcept_no": no, "flr_nm": corp_name, "rcept_dt": dt, "rm": ""})
    rows.sort(key=lambda r: r["rcept_dt"], reverse=True)
    return {"status": "000", "message": "정상", "page_no": 1, "page_count": 100, "total_count": len(rows),
            "total_page": 1, "list": rows}


def _won(eok, commas=False):
    v = eok * EOK
    return "{:,}".format(v) if commas else str(v)


def _is_rows(q, three, cum, fs_div, single=False, commas=False):
    """Income statement rows. q: 1-4. three/cum: (rev, op, net, eps) or None."""
    word = {1: "분기", 2: "반기", 3: "분기", 4: "당기"}[q]
    sj, sj_nm = ("CIS", "포괄손익계산서") if single else ("IS", "손익계산서")
    std = not single
    accts = [
        ("ifrs-full_Revenue" if std else "-표준계정코드 미사용-", "수익(매출액)" if std else "매출액", 0, True),
        ("ifrs-full_CostOfSales", "매출원가", None, True),
        ("dart_OperatingIncomeLoss" if std else "-표준계정코드 미사용-", "영업이익" if std else "영업이익(손실)", 1, True),
        ("ifrs-full_ProfitLoss" if std else "-표준계정코드 미사용-",
         "%s순이익" % word if std else "%s순이익(손실)" % word, 2, True),
        ("ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 %s순이익" % word, 2, True),
        ("ifrs-full_BasicEarningsLossPerShare" if std else "-표준계정코드 미사용-",
         "기본주당이익" if std else "기본주당이익(손실)", 3, False),
        ("ifrs-full_DilutedEarningsLossPerShare", "희석주당이익", 3, False),
    ]
    rows = []
    for i, (aid, name, idx, money) in enumerate(accts):
        def amount(t):
            if t is None:
                return ""
            v = t[idx] if idx is not None else t[0] // 2
            return _won(v, commas) if money else str(v)
        rows.append({"rcept_no": "x", "reprt_code": CODE[q], "bsns_year": "x", "corp_code": "x",
                     "sj_div": sj, "sj_nm": sj_nm, "account_id": aid, "account_nm": name, "account_detail": "-",
                     "thstrm_nm": "x", "thstrm_amount": amount(three),
                     "thstrm_add_amount": amount(cum) if q in (2, 3) else (amount(three) if q == 1 else ""),
                     "frmtrm_amount": "", "ord": str(i + 1), "currency": "KRW"})
    # the same accounts elsewhere must not be picked: cash flow and equity rows
    rows.append({"sj_div": "CF", "account_id": "ifrs-full_ProfitLoss", "account_nm": "%s순이익" % word,
                 "account_detail": "-", "thstrm_amount": "1", "ord": "0"})
    rows.append({"sj_div": "SCE", "account_id": "ifrs-full_ProfitLoss", "account_nm": "%s순이익" % word,
                 "account_detail": "이익잉여금 [member]", "thstrm_amount": "2", "ord": "0"})
    rows.append({"sj_div": "BS", "account_id": "ifrs-full_Revenue", "account_nm": "매출액", "account_detail": "-",
                 "thstrm_amount": "3", "ord": "0"})
    return rows


NO_DATA = {"status": "013", "message": "조회된 데이타가 없습니다."}


def _fn_params(corp, fy, q, fs_div):
    return {"corp_code": corp, "bsns_year": str(fy), "reprt_code": CODE[q], "fs_div": fs_div}


def _cum(table, fy, q):
    parts = [table[(fy, k)] for k in range(1, q + 1)]
    return tuple(sum(p[i] for p in parts) for i in range(4))


def write_dart(folder):
    """Every OpenDART response the tests read, plus corpCode.xml. Returns folder."""
    shutil.copy(CORPCODE, os.path.join(folder, "corpCode.xml"))
    # company A
    periods = [(2023, 4)] + sorted(A_QUARTERS) + [(2024, 4), (2025, 4)]
    _write(folder, "list.json", list_params(A_CORP), _listing(A_CORP, "삼성전자", A, periods))
    for fs in ("CFS", "OFS"):
        _write(folder, "fnlttSinglAcntAll.json", _fn_params(A_CORP, 2023, 4, fs), NO_DATA)
    for (fy, q), three in A_QUARTERS.items():
        rows = _is_rows(q, three, _cum(A_QUARTERS, fy, q), "CFS", single=(fy, q) == (2025, 3),
                        commas=(fy, q) == (2026, 2))
        _write(folder, "fnlttSinglAcntAll.json", _fn_params(A_CORP, fy, q, "CFS"),
               {"status": "000", "message": "정상", "list": rows})
    for fy, year in A_YEARS.items():
        _write(folder, "fnlttSinglAcntAll.json", _fn_params(A_CORP, fy, 4, "CFS"),
               {"status": "000", "message": "정상", "list": _is_rows(4, year, None, "CFS")})
    # company B: separate statements only
    _write(folder, "list.json", list_params(B_CORP), _listing(B_CORP, "예시바이오", B, sorted(B_QUARTERS)))
    for (fy, q), three in B_QUARTERS.items():
        _write(folder, "fnlttSinglAcntAll.json", _fn_params(B_CORP, fy, q, "CFS"), NO_DATA)
        _write(folder, "fnlttSinglAcntAll.json", _fn_params(B_CORP, fy, q, "OFS"),
               {"status": "000", "message": "정상", "list": _is_rows(q, three, B_CUM[q], "OFS")})
    write_insiders(folder)
    return folder


# ---------------------------------------------------------------- insiders

ELESTOCK = [
    {"rcept_no": "20261204000123", "rcept_dt": "20261204", "corp_code": A_CORP, "corp_name": "삼성전자",
     "repror": "김예시", "isu_exctv_rgist_at": "등기임원", "isu_exctv_ofcps": "사내이사", "isu_main_shrholdr": "-",
     "sp_stock_lmp_cnt": "12,000", "sp_stock_lmp_irds_cnt": "2,000", "sp_stock_lmp_rate": "0.00",
     "sp_stock_lmp_irds_rate": "0.00"},
    {"rcept_no": "20261120000456", "rcept_dt": "20261120", "corp_code": A_CORP, "corp_name": "삼성전자",
     "repror": "박예시", "isu_exctv_rgist_at": "비등기임원", "isu_exctv_ofcps": "부사장", "isu_main_shrholdr": "-",
     "sp_stock_lmp_cnt": "3,500", "sp_stock_lmp_irds_cnt": "-1,500", "sp_stock_lmp_rate": "0.00",
     "sp_stock_lmp_irds_rate": "0.00"},
    {"rcept_no": "20260801000789", "rcept_dt": "20260801", "corp_code": A_CORP, "corp_name": "삼성전자",
     "repror": "이예시", "isu_exctv_rgist_at": "비등기임원", "isu_exctv_ofcps": "상무", "isu_main_shrholdr": "-",
     "sp_stock_lmp_cnt": "600", "sp_stock_lmp_irds_cnt": "100", "sp_stock_lmp_rate": "0.00",
     "sp_stock_lmp_irds_rate": "0.00"},
]
MAJORSTOCK = [
    {"rcept_no": "20261201000321", "rcept_dt": "20261201", "corp_code": A_CORP, "corp_name": "삼성전자",
     "report_tp": "약식", "repror": "예시자산운용", "stkqy": "350,000,000", "stkqy_irds": "-6,000,000",
     "stkrt": "5.86", "stkrt_irds": "-0.10", "ctr_stkqy": "0", "ctr_stkrt": "0.00",
     "report_resn": "보유주식등의 수 변동"},
    {"rcept_no": "20261015000654", "rcept_dt": "20261015", "corp_code": A_CORP, "corp_name": "삼성전자",
     "report_tp": "일반", "repror": "예시연금", "stkqy": "436,000,000", "stkqy_irds": "1,000,000",
     "stkrt": "7.31", "stkrt_irds": "0.02", "ctr_stkqy": "0", "ctr_stkrt": "0.00",
     "report_resn": "단순추가취득"},
]


def write_insiders(folder):
    _write(folder, "elestock.json", {"corp_code": A_CORP}, {"status": "000", "message": "정상", "list": ELESTOCK})
    _write(folder, "majorstock.json", {"corp_code": A_CORP}, {"status": "000", "message": "정상",
                                                             "list": MAJORSTOCK})
    _write(folder, "elestock.json", {"corp_code": B_CORP}, NO_DATA)
    _write(folder, "majorstock.json", {"corp_code": B_CORP}, NO_DATA)


# ---------------------------------------------------------------- KIS investor flow

FOREIGN = [1000 if i % 2 == 0 else -1000 for i in range(18)] + [500, 600, 700, 800, 6000]
INSTITUTION = [-200] * 22 + [300]


def sessions(last=datetime.date(2026, 12, 8), n=23):
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return sorted(out)


def investor_doc():
    rows = []
    for d, f, i in zip(sessions(), FOREIGN, INSTITUTION):
        rows.append({"stck_bsop_date": d.strftime("%Y%m%d"), "stck_clpr": "70000", "prdy_vrss": "0",
                     "prdy_vrss_sign": "3", "prsn_ntby_qty": str(-(f + i) * 14), "frgn_ntby_qty": str(f * 14),
                     "orgn_ntby_qty": str(i * 14), "prsn_ntby_tr_pbmn": str(-(f + i)),
                     "frgn_ntby_tr_pbmn": str(f), "orgn_ntby_tr_pbmn": str(i)})
    rows.append({"stck_bsop_date": "20261209", "stck_clpr": "70500", "prdy_vrss": "500", "prdy_vrss_sign": "2",
                 "prsn_ntby_qty": "", "frgn_ntby_qty": "", "orgn_ntby_qty": "", "prsn_ntby_tr_pbmn": "",
                 "frgn_ntby_tr_pbmn": "", "orgn_ntby_tr_pbmn": ""})
    rows.reverse()       # KIS sends the newest first
    return {"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리 되었습니다.", "output": rows}


def write_investor(folder, code=A):
    with open(os.path.join(folder, "inquire-investor-%s.json" % code), "w", encoding="utf-8") as fh:
        json.dump(investor_doc(), fh, ensure_ascii=False)
    return folder
