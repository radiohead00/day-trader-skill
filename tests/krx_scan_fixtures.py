"""Synthetic KIS responses for the KRX scanner tests (krx_scan.py), in the
shape KIS sends: volume-rank (trading-value ranking) per market and
inquire-price per stock, every field a string. Built in memory, written to a
temp folder. The 6-digit codes of the made-up companies (1111x0, 2222x0) and
every number are synthetic.

    code    name          market  price    trading value     status                    expected
    005930  삼성전자       KOSPI   70,700   1,500,000,000,000  -                         hit (1st)
    000660  SK하이닉스     KOSPI   180,000    900,000,000,000  VI active (vi_cls_code 1)  hit, VI flag (2nd)
    005935  삼성전자우     KOSPI   58,000     120,000,000,000  -                         out: preferred
    069500  KODEX 200      KOSPI   35,000     300,000,000,000  -                         out: ETF
    111110  예시관리       KOSPI   5,000       40,000,000,000  관리종목 (mang Y, 51)      out: admin
    111120  예시경고       KOSPI   9,000       60,000,000,000  투자경고 (warn 02)         out: warning
    111130  예시정리       KOSPI   300         15,000,000,000  정리매매 (sltr Y)          out: liquidation
    111140  예시정지       KOSPI   12,000      20,000,000,000  거래정지 (temp_stop Y, 58) out: halt
    222210  예시바이오     KOSDAQ  25,000      80,000,000,000  투자주의 01 + 단기과열 Y   hit, two flags (3rd)
    222220  예시상한       KOSDAQ  12,740      50,000,000,000  price within 2 % of 13,000 hit, near upper (4th)
    222230  예시소형       KOSDAQ  8,000        3,000,000,000  -                         thin: value
    222240  예시동전       KOSDAQ  800         20,000,000,000  -                         thin: price
    222250  예시스팩1호    KOSDAQ  2,100       11,000,000,000  -                         out: SPAC
    222260  예시위험       KOSDAQ  7,000       30,000,000,000  투자위험 (status 52)       out: danger
    222270  예시누락       KOSDAQ  (no inquire-price file)                                failed
"""

import json
import os

STOCKS = [
    # code, name, market, price, value, extra fields, upper limit
    ("005930", "삼성전자", "KOSPI", 70700, 1500000000000, {}),
    ("000660", "SK하이닉스", "KOSPI", 180000, 900000000000, {"vi_cls_code": "1"}),
    ("005935", "삼성전자우", "KOSPI", 58000, 120000000000, {}),
    ("069500", "KODEX 200", "KOSPI", 35000, 300000000000, {}),
    ("111110", "예시관리", "KOSPI", 5000, 40000000000, {"mang_issu_cls_code": "Y", "iscd_stat_cls_code": "51"}),
    ("111120", "예시경고", "KOSPI", 9000, 60000000000, {"mrkt_warn_cls_code": "02"}),
    ("111130", "예시정리", "KOSPI", 300, 15000000000, {"sltr_yn": "Y"}),
    ("111140", "예시정지", "KOSPI", 12000, 20000000000, {"temp_stop_yn": "Y", "iscd_stat_cls_code": "58"}),
    ("222210", "예시바이오", "KOSDAQ", 25000, 80000000000, {"mrkt_warn_cls_code": "01", "short_over_yn": "Y"}),
    ("222220", "예시상한", "KOSDAQ", 12740, 50000000000, {"stck_mxpr": "13000"}),
    ("222230", "예시소형", "KOSDAQ", 8000, 3000000000, {}),
    ("222240", "예시동전", "KOSDAQ", 800, 20000000000, {}),
    ("222250", "예시스팩1호", "KOSDAQ", 2100, 11000000000, {}),
    ("222260", "예시위험", "KOSDAQ", 7000, 30000000000, {"iscd_stat_cls_code": "52"}),
    ("222270", "예시누락", "KOSDAQ", 5000, 10000000000, {"_missing": True}),
]
HITS = ["005930", "000660", "222210", "222220"]


def price_doc(code, name, market, price, value, extra):
    upper = int(price * 1.3) // 10 * 10
    lower = int(price * 0.7) // 10 * 10
    o = {"stck_shrn_iscd": code, "hts_kor_isnm": name,
         "rprs_mrkt_kor_name": "KOSDAQ" if market == "KOSDAQ" else "KOSPI200",
         "stck_prpr": str(price), "prdy_vrss": "0", "prdy_ctrt": "1.25", "acml_vol": str(value // price),
         "acml_tr_pbmn": str(value), "stck_mxpr": str(upper), "stck_llam": str(lower),
         "iscd_stat_cls_code": "55", "mrkt_warn_cls_code": "00", "mang_issu_cls_code": "N", "sltr_yn": "N",
         "temp_stop_yn": "N", "short_over_yn": "N", "invt_caful_yn": "N", "vi_cls_code": "N",
         "ovtm_vi_cls_code": "N"}
    o.update({k: v for k, v in extra.items() if not k.startswith("_")})
    return {"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리 되었습니다.", "output": o}


def rank_doc(market):
    rows = []
    for i, (code, name, m, price, value, _) in enumerate(s for s in STOCKS if s[2] == market):
        rows.append({"hts_kor_isnm": name, "mksc_shrn_iscd": code, "data_rank": str(i + 1),
                     "stck_prpr": str(price), "prdy_ctrt": "1.25", "acml_vol": str(value // price),
                     "acml_tr_pbmn": str(value)})
    return {"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리 되었습니다.", "output": rows}


def write(folder):
    for m in ("KOSPI", "KOSDAQ"):
        with open(os.path.join(folder, "volume-rank-%s.json" % m), "w", encoding="utf-8") as fh:
            json.dump(rank_doc(m), fh, ensure_ascii=False)
    for code, name, m, price, value, extra in STOCKS:
        if extra.get("_missing"):
            continue
        with open(os.path.join(folder, "inquire-price-%s.json" % code), "w", encoding="utf-8") as fh:
            json.dump(price_doc(code, name, m, price, value, extra), fh, ensure_ascii=False)
    return folder
