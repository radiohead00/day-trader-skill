#!/usr/bin/env python3
"""KRX news monitor for trader-news: OpenDART disclosures (공시), Korean
headlines and today's move for KOSPI / KOSDAQ codes. Standard library only,
Python 3.8+. news.py (US) is unchanged; this file reuses its fetcher and
parsers, the OpenDART client in trader-analyst/dart.py and the Seoul clock in
trader-budget/krx_utils.py (copy every trader-* folder together).

    python3 krx_news.py                                 # watchlist + plan + portfolio KRX codes
    python3 krx_news.py --tickers 005930 035720 --days 3
    python3 krx_news.py --tickers 005930 --all --json
    python3 krx_news.py --no-headlines                  # disclosures and moves only

Sources, one request each per code:
  - OpenDART list.json (공시검색): every disclosure the company or the
    exchange filed in the last --days days (default 3), by corp_code (the
    6-digit stock code is mapped through corpCode.xml, cached 7 days). Key:
    DART_API_KEY, else OPENDART_API_KEY, from .env; the key is never printed
    (every URL shown has crtfc_key removed). No key: disclosures are skipped
    with a note and headlines still run.
    For a rights offering, a CB or a BW the structured detail API is read
    too (piicDecsn.json, cvbdIsDecsn.json, bdwtIsDecsn.json): new shares,
    dilution, conversion price and the date conversion can start.
  - Google News RSS in Korean, searched by the company name (no key):
    https://news.google.com/rss/search?q="<회사명>" when:2d&hl=ko&gl=KR&ceid=KR:ko
  - The move: Yahoo Finance's chart for 005930.KS / 035720.KQ (unofficial,
    it can lag), the last price against yesterday's close.

Every disclosure is classified by its report name (report_nm): contract
(단일판매·공급계약), rights offering (유상증자), CB / BW / EB, control change
(최대주주변경), halt (거래정지), unfaithful disclosure (불성실공시법인),
delisting / administrative issue, exchange inquiry (조회공시), earnings, and
more; see RULES. Marked "!" when a day trader must read it before a trade.

Times are Seoul (KST). OpenDART gives the filing DATE only, not the time.
State: trader/state/krx-news.json remembers what was shown (30 days).
Offline: --offline DIR reads corpCode.xml and the OpenDART files named by
dart.offline_name(), gnews-<CODE>.xml and chart-<CODE>.KS.json (or .KQ).

Filings beat headlines; headlines are leads, not facts. Not financial advice.
"""

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import sys
import urllib.parse
from decimal import Decimal, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(folder, name, alias):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("krx_news: needs %s/%s.py next to this skill: copy every trader-* folder together"
                         % (folder, name))
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dart = _load("trader-analyst", "dart", "trader_dart")
krx = _load("trader-budget", "krx_utils", "trader_krx_utils")
us = _load("trader-news", "news", "trader_news_us")     # Fetcher, parse_time, fingerprint

DartError = dart.DartError
NewsError = us.NewsError

GNEWS = "https://news.google.com/rss/search?q=%s&hl=ko&gl=KR&ceid=KR:ko"
CHART = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
KEEP_DAYS = 30
MOVE_PCT = Decimal("3")
LIMIT_NEAR_PCT = Decimal("28")      # within 2 points of the +-30 % daily limit
CORP_CLS = {"Y": "KOSPI", "K": "KOSDAQ", "N": "KONEX", "E": "other"}
FOOTER = ("Filings beat headlines; headlines are leads, not facts: open the filing or the story before "
          "acting. OpenDART gives the filing date, not the time. Not financial advice (투자 조언이 아닙니다).")

# (key, pattern on the report name without spaces or middle dots, English label, tags, important)
# Order matters: the first match wins.
RULES = [
    ("distress", r"회생|파산|부도|은행거래정지|해산사유", "rehabilitation, default or bankruptcy (회생·부도)",
     ["risk"], True),
    ("halt_lift", r"거래정지해제|정지해제|거래재개", "trading resumes (거래재개)", ["halt"], True),
    ("halt", r"거래정지|매매정지", "trading halt (거래정지)", ["halt"], True),
    ("unfaithful", r"불성실공시", "unfaithful disclosure (불성실공시법인)", ["risk", "regulatory"], True),
    ("delisting", r"상장폐지|상장적격성|정리매매", "delisting review (상장폐지·실질심사)", ["risk"], True),
    ("admin", r"관리종목", "administrative issue (관리종목)", ["risk"], True),
    ("inquiry", r"조회공시|풍문|해명", "exchange inquiry on a rumour or report (조회공시)",
     ["regulatory"], True),
    ("warning", r"투자경고|투자위험", "investment warning or danger (투자경고·위험)", ["risk"], True),
    ("caution", r"투자주의|단기과열|환기종목", "investment caution or overheating (투자주의·단기과열)",
     ["risk"], False),
    ("embezzlement", r"횡령|배임", "embezzlement or breach of trust (횡령·배임)", ["legal", "risk"], True),
    ("lawsuit", r"소송|가처분|판결", "lawsuit (소송)", ["legal"], False),
    ("control", r"최대주주변경|경영권", "change of the largest shareholder (최대주주변경)", ["people"], True),
    ("rights", r"유상증자|유무상증자", "rights offering (유상증자)", ["capital", "dilution"], True),
    ("bonus", r"무상증자", "bonus issue (무상증자)", ["capital"], False),
    ("reduction", r"감자", "capital reduction (감자)", ["capital"], True),
    ("cb", r"전환사채권?발행", "convertible bond issue (CB, 전환사채)", ["capital", "dilution"], True),
    ("bw", r"신주인수권부사채권?발행", "bond with warrants issue (BW, 신주인수권부사채)",
     ["capital", "dilution"], True),
    ("eb", r"교환사채권?발행", "exchangeable bond issue (EB, 교환사채)", ["capital"], False),
    ("refix", r"(전환|행사|교환)가액(의)?조정", "conversion or exercise price reset (리픽싱)",
     ["capital", "dilution"], False),
    ("conversion", r"(전환|교환)청구권행사|신주인수권행사|추가상장", "bonds or warrants turned into shares",
     ["capital", "dilution"], False),
    ("contract_end", r"공급계약해지|계약해지", "supply contract cancelled (공급계약해지)", ["deal"], True),
    ("contract", r"단일판매.*공급계약|공급계약체결", "single sales or supply contract (단일판매·공급계약)",
     ["deal"], True),
    ("deal", r"합병|분할|영업양수|영업양도|주식양수|주식양도|타법인주식|자산양수|자산양도|공개매수",
     "merger, split or acquisition (합병·분할·양수도)", ["deal"], False),
    ("prelim", r"잠정실적|영업실적|손익구조", "earnings or preliminary results (잠정실적)", ["earnings"], True),
    ("periodic", r"사업보고서|반기보고서|분기보고서", "periodic report (정기보고서)", ["earnings"], False),
    ("buyback", r"자기주식", "treasury shares (자기주식)", ["capital"], False),
    ("dividend", r"배당", "dividend (배당)", ["capital"], False),
    ("insider", r"소유상황보고서|대량보유상황보고서", "insider or 5 % holder report (see /trader-pelosi)",
     ["people"], False),
    ("people", r"대표이사|임원|사외이사", "officer or director change (임원 변경)", ["people"], False),
    ("ir", r"기업설명회|IR개최", "investor relations event (IR)", [], False),
]
PREFIX = re.compile(r"^\s*\[([^\]]+)\]\s*")
RM_NOTES = {"정": "a correction was filed later: read the latest version",
            "철": "withdrawn", "공": "Fair Trade Commission filing", "연": "consolidated"}

DETAIL_API = {"rights": "piicDecsn.json", "cb": "cvbdIsDecsn.json", "bw": "bdwtIsDecsn.json"}
FUND_PURPOSE = [("fdpp_fclt", "facilities"), ("fdpp_bsninh", "business acquisition"), ("fdpp_op", "operating"),
                ("fdpp_dtrp", "debt repayment"), ("fdpp_ocsa", "other companies' securities"),
                ("fdpp_etc", "other")]

def _A(word):
    """An ASCII word with ASCII-only boundaries: \\b fails when Hangul follows (CB발행)."""
    return r"(?<![A-Za-z])%s(?![A-Za-z])" % word


KEYWORDS = [
    ("earnings", r"실적|영업이익|순이익|매출|어닝|컨센서스|흑자|적자|가이던스"),
    ("analyst", r"목표주가|목표가|투자의견|리포트|매수의견|하향\s*조정|상향\s*조정|커버리지"),
    ("legal", r"소송|압수수색|검찰|기소|수사|횡령|배임|제재|과징금"),
    ("deal", r"수주|공급계약|인수|합병|M&A|매각|계약\s*체결|양수"),
    ("capital", r"유상증자|무상증자|전환사채|%s|%s|신주인수권|자사주|자기주식|배당|감자|블록딜" % (_A("CB"), _A("BW"))),
    ("dilution", r"유상증자|전환사채|%s|%s|신주인수권|오버행|보호예수" % (_A("CB"), _A("BW"))),
    ("people", r"대표이사|%s|사임|선임|최대주주|경영권" % _A("CEO")),
    ("risk", r"상장폐지|관리종목|불성실공시|감사의견|부도|회생|파산|리콜|해킹|유출"),
    ("halt", r"거래정지|매매정지|거래\s*재개|변동성\s*완화|%s|서킷\s*브레이커|사이드카" % _A("VI")),
    ("regulatory", r"금감원|금융감독원|금융위|식약처|허가|승인|임상|%s|조회공시|공정위" % _A("FDA")),
    ("macro", r"기준금리|한국은행|한은|환율|%s|%s|물가|관세|연준" % (_A("FOMC"), _A("CPI"))),
]


class KrxNewsError(Exception):
    pass


def mask_key(text, key):
    """Belt and braces: the OpenDART key never reaches the output, even inside an error."""
    text = str(text)
    if key and len(key) >= 8:
        text = text.replace(key, "***")
    return re.sub(r"(crtfc_key=)[^&\s]+", r"\1***", text)


def _pct_arg(text):
    v = _dec(text)
    if v is None or v <= 0:
        raise argparse.ArgumentTypeError("a positive percent, such as 3")
    return v


# ---------------------------------------------------------------- numbers

def pct(a, b, places="0.01"):
    """a / b * 100 as a Decimal, half-up to places. None when b is 0 or missing."""
    if a is None or b in (None, 0):
        return None
    return (Decimal(a) * 100 / Decimal(b)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def change_pct(price, prev):
    if price is None or not prev:
        return None
    return ((Decimal(str(price)) / Decimal(str(prev)) - 1) * 100).quantize(Decimal("0.01"),
                                                                          rounding=ROUND_HALF_UP)


def _dec(text):
    s = str(text if text is not None else "").replace(",", "").replace("%", "").strip()
    if not re.match(r"^-?\d+(\.\d+)?$", s):
        return None
    return Decimal(s)


# ---------------------------------------------------------------- classification

def _norm(name):
    return re.sub(r"[\sㆍ·・‧∙,()]", "", name or "")


def split_report_name(report_nm):
    """'[기재정정]단일판매ㆍ공급계약체결' -> ('단일판매ㆍ공급계약체결', ['기재정정'])."""
    rest, prefixes = (report_nm or "").strip(), []
    while True:
        m = PREFIX.match(rest)
        if not m:
            return rest, prefixes
        prefixes.append(m.group(1).strip())
        rest = rest[m.end():]


def classify_report(report_nm, flr_nm=""):
    """Rule match for a DART report name: {"category", "label", "tags", "important",
    "correction", "prefixes", "by_exchange"}."""
    body, prefixes = split_report_name(report_nm)
    hay = _norm(body)
    out = {"category": "other", "label": "other disclosure", "tags": [], "important": False}
    for key, rx, label, tags, important in RULES:
        if re.search(rx, hay):
            out = {"category": key, "label": label, "tags": list(tags), "important": important}
            break
    out["prefixes"] = prefixes
    out["correction"] = any("정정" in p for p in prefixes)
    out["by_exchange"] = bool(re.search(r"시장본부|거래소", flr_nm or ""))
    if "예고" in hay and out["category"] in ("unfaithful", "delisting", "admin"):
        out["label"] = "advance notice (예고) of " + out["label"]
    return out


def rm_notes(rm):
    """OpenDART's rm column: 유 KOSPI, 코 KOSDAQ, 넥 KONEX, 채 bonds, 정 corrected later, 철 withdrawn..."""
    return [RM_NOTES[c] for c in (rm or "") if c in RM_NOTES]


def keyword_tags(text):
    return [label for label, rx in KEYWORDS if re.search(rx, text or "", re.I)]


# ---------------------------------------------------------------- OpenDART

def list_params(corp_code, today, days):
    start = today - _dt.timedelta(days=days)
    return {"corp_code": corp_code, "bgn_de": start.strftime("%Y%m%d"), "end_de": today.strftime("%Y%m%d"),
            "page_count": "100", "page_no": "1"}


def disclosure_items(doc, code, name=None):
    """list.json -> items, one per disclosure."""
    out = []
    for r in doc.get("list", []):
        rno = str(r.get("rcept_no", "")).strip()
        if not rno:
            continue
        c = classify_report(r.get("report_nm"), r.get("flr_nm"))
        body, _ = split_report_name(r.get("report_nm"))
        notes = rm_notes(r.get("rm"))
        if c["correction"]:
            notes.insert(0, "a correction (%s): compare it with the original" % ", ".join(c["prefixes"]))
        if c["by_exchange"]:
            notes.insert(0, "filed by the exchange (%s)" % r.get("flr_nm"))
        out.append({"id": "dart:" + rno, "kind": "disclosure", "source": "OpenDART", "ticker": code,
                    "name": name or r.get("corp_name") or "", "rcept_no": rno,
                    "date": dart.ymd(r.get("rcept_dt")) or dart.ymd(rno[:8]),
                    "report_nm": (r.get("report_nm") or "").strip(), "title": body,
                    "category": c["category"], "label": c["label"], "tags": c["tags"],
                    "important": c["important"], "correction": c["correction"],
                    "filer": r.get("flr_nm") or "", "market": CORP_CLS.get(r.get("corp_cls") or "", ""),
                    "notes": notes, "detail": None, "link": dart.viewer_url(rno), "touches": [code]})
    return out


def rights_detail(row):
    new = sum(v for v in (dart.to_int(row.get("nstk_ostk_cnt")), dart.to_int(row.get("nstk_estk_cnt"))) if v)
    before = sum(v for v in (dart.to_int(row.get("bfic_tisstk_ostk")), dart.to_int(row.get("bfic_tisstk_estk")))
                 if v)
    funds = [(label, dart.to_int(row.get(k))) for k, label in FUND_PURPOSE]
    funds = [(label, v) for label, v in funds if v]
    d = {"new_shares": new or None, "shares_before": before or None, "dilution_pct": pct(new, before),
         "method": (row.get("ic_mthn") or "").strip() or None,
         "funds_total": sum(v for _, v in funds) or None, "funds": funds}
    return d


def cb_detail(row):
    return {"face_amount": dart.to_int(row.get("bd_fta")), "conversion_price": dart.to_int(row.get("cv_prc")),
            "shares": dart.to_int(row.get("cvisstk_cnt")), "share_pct": _dec(row.get("cvisstk_tisstk_vs")),
            "convert_from": dart.ymd(row.get("cvrqpd_bgd")), "convert_to": dart.ymd(row.get("cvrqpd_edd")),
            "maturity": dart.ymd(row.get("bd_mtd"))}


def bw_detail(row):
    return {"face_amount": dart.to_int(row.get("bd_fta")), "exercise_price": dart.to_int(row.get("ex_prc")),
            "shares": dart.to_int(row.get("nstk_isstk_cnt")), "share_pct": _dec(row.get("nstk_isstk_tisstk_vs")),
            "convert_from": dart.ymd(row.get("expd_bgd")), "convert_to": dart.ymd(row.get("expd_edd")),
            "maturity": dart.ymd(row.get("bd_mtd"))}


DETAIL_PARSER = {"rights": rights_detail, "cb": cb_detail, "bw": bw_detail}


def add_details(client, corp_code, items, errors):
    """One structured-API call per kind (rights, CB, BW) that appears, matched by rcept_no."""
    for kind, endpoint in sorted(DETAIL_API.items()):
        mine = [i for i in items if i["category"] == kind and i["date"]]
        if not mine:
            continue
        dates = sorted(i["date"].replace("-", "") for i in mine)
        params = {"corp_code": corp_code, "bgn_de": dates[0], "end_de": dates[-1]}
        try:
            rows = client.json(endpoint, params).get("list", [])
        except DartError as exc:
            errors.append("detail %s for %s: %s" % (endpoint, mine[0]["ticker"], exc))
            continue
        by_no = {str(r.get("rcept_no", "")).strip(): r for r in rows}
        for it in mine:
            row = by_no.get(it["rcept_no"])
            if row is not None:
                it["detail"] = DETAIL_PARSER[kind](row)


def summarize_detail(it):
    """One line, in words and whole numbers, for a rights / CB / BW detail."""
    d = it.get("detail")
    if not d:
        return ""
    if it["category"] == "rights":
        bits = []
        if d["new_shares"]:
            bits.append("{:,} new shares".format(d["new_shares"]))
        if d["dilution_pct"] is not None:
            bits.append("%s %% of the %s shares before" % (d["dilution_pct"], "{:,}".format(d["shares_before"])))
        if d["method"]:
            bits.append(d["method"])
        if d["funds_total"]:
            bits.append("raising %s (%s)" % (krx.won(d["funds_total"]), ", ".join(l for l, _ in d["funds"])))
        return "; ".join(bits)
    bits = []
    if d.get("face_amount"):
        bits.append("face %s" % krx.won(d["face_amount"]))
    price = d.get("conversion_price") or d.get("exercise_price")
    if price:
        bits.append("%s price %s" % ("conversion" if it["category"] == "cb" else "exercise", krx.won(price)))
    if d.get("shares"):
        s = "{:,} shares".format(d["shares"])
        if d.get("share_pct") is not None:
            s += " (%s %% of shares outstanding)" % d["share_pct"]
        bits.append(s)
    if d.get("convert_from"):
        bits.append("can turn into shares from %s" % d["convert_from"])
    return "; ".join(bits)


# ---------------------------------------------------------------- headlines

def gnews_query(name, code, days):
    return '"%s" when:%dd' % (name or code, max(1, int(days)))


def gnews_url(name, code, days):
    return GNEWS % urllib.parse.quote(gnews_query(name, code, days))


def _strip_html(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def parse_gnews(data, code):
    """Google News RSS -> headline items (the ' - 매체' suffix becomes the source)."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("news RSS for %s is not valid XML: %s" % (code, exc))
    out = []
    for it in root.iter("item"):
        title = us._text(it, "title")
        source = us._text(it, "source")
        if source and title.endswith(" - " + source):
            title = title[:-len(" - " + source)].rstrip()
        link = us._text(it, "link")
        guid = us._text(it, "guid") or link
        out.append({"id": "news:" + guid, "kind": "headline", "source": source or "Google News",
                    "ticker": code, "title": title, "summary": _strip_html(us._text(it, "description")),
                    "link": link, "time": us.parse_time(us._text(it, "pubDate")), "important": False})
    return out


def tag_headlines(items, watch):
    """Tags from Korean keywords, and which watched codes each headline names."""
    pats = {}
    for code, info in watch.items():
        alts = [re.escape(code)]
        if info.get("name") and len(info["name"]) >= 2:
            alts.append(re.escape(info["name"]))
        pats[code] = re.compile("|".join(alts))
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        touches = {it["ticker"]}
        for code, rx in pats.items():
            if rx.search(it["title"]):
                touches.add(code)
        it["touches"] = sorted(touches)
        it["tags"] = keyword_tags(hay)
        it["important"] = bool(set(it["tags"]) & {"halt", "risk"})
    return items


def dedupe(items):
    """One item per story (same id, same link, or the same title the same day)."""
    for it in items:
        it.setdefault("touches", [it["ticker"]])
    return us.dedupe(items)


# ---------------------------------------------------------------- moves

def parse_move(data, code):
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        meta = doc["chart"]["result"][0]["meta"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise NewsError("chart for %s is not usable" % code)
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not price or not prev:
        raise NewsError("chart for %s has no price" % code)
    when = meta.get("regularMarketTime")
    p = change_pct(price, prev)
    return {"ticker": code, "price": int(Decimal(str(price)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
            "prev_close": int(Decimal(str(prev)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), "pct": p,
            "time": _dt.datetime.fromtimestamp(when, _dt.timezone.utc).replace(tzinfo=None) if when else None}


def collect_moves(fetcher, watch, errors):
    out = []
    for code in sorted(watch):
        info = watch[code]
        try:
            ysym = krx.yahoo_symbol(code, info.get("exchange") or "KOSPI")
        except ValueError:
            errors.append("price for %s: no Yahoo chart for %s" % (code, info.get("exchange")))
            continue
        try:
            m = parse_move(fetcher.get(CHART % ("query2", ysym), "chart-%s.json" % ysym), code)
        except NewsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                errors.append("price for %s: %s" % (code, exc))
            continue
        m["yahoo_symbol"] = ysym
        out.append(m)
    return out


def move_flags(m, move_pct=MOVE_PCT):
    flags = []
    if m["pct"] is not None and abs(m["pct"]) >= move_pct:
        flags.append("MOVING")
    if m["pct"] is not None and abs(m["pct"]) >= LIMIT_NEAR_PCT:
        flags.append("NEAR %s LIMIT" % ("UPPER" if m["pct"] > 0 else "LOWER"))
    return flags


# ---------------------------------------------------------------- watch list

def _load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def _code(sym):
    try:
        c = dart.normalize_stock_code(sym)
    except ValueError:
        return None
    return c if krx.is_krx_code(c) else None


def watch_from_files(watchlist="trader/watchlist.json", plan="trader/plan.json",
                     portfolio="trader/portfolio.json", skipped=None):
    """{code: {"name", "exchange"}} for every KRX code in the scanner's hits, the plan and the portfolio.
    Codes that are not KRX (TSLA) go to skipped: they belong to news.py."""
    skipped = [] if skipped is None else skipped
    out = {}

    def add(sym, name=None, exchange=None):
        if not sym:
            return
        code = _code(sym)
        if not code:
            skipped.append(str(sym))
            return
        rec = out.setdefault(code, {"name": None, "exchange": None})
        rec["name"] = rec["name"] or name
        rec["exchange"] = rec["exchange"] or (str(exchange).upper() if exchange else None)
        ys = str(sym).upper()
        if not rec["exchange"] and ys.endswith((".KS", ".KQ")):
            rec["exchange"] = "KOSPI" if ys.endswith(".KS") else "KOSDAQ"

    for h in (_load_json(watchlist) or {}).get("hits", []):
        add(h.get("symbol") or h.get("ticker"), h.get("name"), h.get("exchange"))
    pl = _load_json(plan) or {}
    add(pl.get("symbol"), pl.get("name"), pl.get("exchange"))
    for p in (_load_json(portfolio) or {}).get("positions", []):
        add(p.get("symbol") or p.get("ticker"), p.get("name"), p.get("exchange"))
    return out


# ---------------------------------------------------------------- the check

def collect(fetcher, client, watch, today, days=3, hours=48, headlines=True, details=True, errors=None):
    """Disclosures (when client is set) and headlines for every watched code."""
    errors = [] if errors is None else errors
    items = []
    if client is not None:
        try:
            codes = client.corp_codes()
        except DartError as exc:
            errors.append("OpenDART corp codes: %s" % exc)
            codes = None
        for code in sorted(watch) if codes else ():
            try:
                rec = dart.corp_code_for(code, codes)
            except DartError as exc:
                errors.append(str(exc))
                continue
            watch[code]["name"] = watch[code].get("name") or rec["corp_name"]
            try:
                doc = client.json("list.json", list_params(rec["corp_code"], today, days))
            except DartError as exc:
                errors.append("OpenDART list for %s: %s" % (code, exc))
                continue
            if int(doc.get("total_page") or 1) > 1:
                errors.append("OpenDART list for %s has more than 100 filings in %d days: only the newest "
                              "page is shown" % (code, days))
            mine = disclosure_items(doc, code, watch[code]["name"])
            for it in mine:
                if it["market"] in ("KOSPI", "KOSDAQ") and not watch[code].get("exchange"):
                    watch[code]["exchange"] = it["market"]
            if details:
                add_details(client, rec["corp_code"], mine, errors)
            items += mine
    if headlines:
        news = []
        for code in sorted(watch):
            name = watch[code].get("name")
            try:
                news += parse_gnews(fetcher.get(gnews_url(name, code, -(-hours // 24)),
                                                "gnews-%s.xml" % code), code)
            except NewsError as exc:
                errors.append("headlines for %s: %s" % (code, exc))
        items += dedupe(tag_headlines(news, watch))
    return items


def select(items, state, now_utc, today, days=3, hours=48, show_all=False):
    """Disclosures filed in the last `days` days and headlines from the last `hours`; only unseen
    ones unless show_all. Disclosures newest first by receipt number, headlines by time."""
    seen = state.setdefault("seen", {})
    first_day = (today - _dt.timedelta(days=days)).isoformat()
    cutoff = now_utc - _dt.timedelta(hours=hours)
    ahead = now_utc + _dt.timedelta(minutes=10)
    disc, heads = [], []
    for it in items:
        if it["kind"] == "disclosure":
            if not it["date"] or it["date"] < first_day or it["date"] > today.isoformat():
                continue
        else:
            t = it["time"].replace(tzinfo=None) if it["time"] else None
            if t is not None and (t < cutoff or t > ahead):
                continue
        it["new"] = us.fingerprint(it) not in seen
        if it["new"] or show_all:
            (disc if it["kind"] == "disclosure" else heads).append(it)
    disc.sort(key=lambda i: i["rcept_no"], reverse=True)
    heads.sort(key=lambda i: i["time"].replace(tzinfo=None) if i["time"] else now_utc, reverse=True)
    return disc, heads


def remember(items, state, now_utc):
    seen = state.setdefault("seen", {})
    stamp = now_utc.isoformat()
    for it in items:
        seen.setdefault(us.fingerprint(it), stamp)
    cutoff = (now_utc - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def brief(watch, disc, heads, moves, move_pct=MOVE_PCT):
    """Per code: counts, tag counts, the "!" filings and the move. Deterministic, for the summary."""
    out = []
    mv = {m["ticker"]: m for m in moves}
    for code in sorted(watch):
        d = [i for i in disc if code in i["touches"]]
        h = [i for i in heads if code in i["touches"]]
        tags = {}
        for i in d + h:
            for t in i["tags"]:
                tags[t] = tags.get(t, 0) + 1
        m = mv.get(code)
        out.append({"ticker": code, "name": watch[code].get("name") or "", "disclosures": len(d),
                    "important": [i["label"] for i in d if i["important"]], "headlines": len(h),
                    "tags": sorted(tags.items(), key=lambda kv: (-kv[1], kv[0])),
                    "pct": m["pct"] if m else None, "flags": move_flags(m, move_pct) if m else []})
    return out


# ---------------------------------------------------------------- output

def _kst(utc):
    return krx.to_kst(utc.replace(tzinfo=None) if utc.tzinfo is None else
                      utc.astimezone(_dt.timezone.utc).replace(tzinfo=None))


def render(watch, disc, heads, moves, errors, now_utc, move_pct=MOVE_PCT):
    out = ["KRX news check %s KST" % _kst(now_utc).strftime("%Y-%m-%d %H:%M"), ""]
    for m in moves:
        name = watch.get(m["ticker"], {}).get("name") or ""
        when = (" at %s KST" % _kst(m["time"]).strftime("%H:%M")) if m.get("time") else ""
        out.append("%s %s  %s %+.2f%% vs yesterday's close %s%s  %s" % (
            m["ticker"], name, krx.won(m["price"]), m["pct"], "{:,}".format(m["prev_close"]), when,
            " ".join(move_flags(m, move_pct))))
    if moves:
        out.append("")
    out.append("Disclosures (OpenDART), newest first")
    if not disc:
        out.append("  none new")
    for it in disc:
        mark = "!" if it["important"] else " "
        out.append("%s %s  %s %-10s %s" % (mark, it["date"], it["ticker"], it["name"], it["label"]))
        out.append("      %s" % it["report_nm"])
        extra = summarize_detail(it)
        if extra:
            out.append("      " + extra)
        for n in it["notes"]:
            out.append("      note: " + n)
        out.append("      " + "  ".join((["tags: " + ", ".join(it["tags"])] if it["tags"] else []) + [it["link"]]))
    out.append("")
    out.append("Headlines, newest first")
    if not heads:
        out.append("  none new")
    for it in heads:
        mark = "!" if it["important"] else " "
        when = (_kst(it["time"]).strftime("%Y-%m-%d %H:%M KST") if it["time"] else "time unknown")
        out.append("%s %s  %-13s %-10s %s" % (mark, when, ",".join(it["touches"]), it["source"], it["title"]))
        out.append("      " + "  ".join((["tags: " + ", ".join(it["tags"])] if it["tags"] else []) + [it["link"]]))
    out.append("")
    out.append("Summary")
    for b in brief(watch, disc, heads, moves, move_pct):
        line = "%s %s: %d new disclosure%s, %d new headline%s" % (
            b["ticker"], b["name"], b["disclosures"], "" if b["disclosures"] == 1 else "s",
            b["headlines"], "" if b["headlines"] == 1 else "s")
        if b["important"]:
            line += "; read first: " + ", ".join(b["important"])
        if b["tags"]:
            line += "; " + ", ".join("%s %d" % kv for kv in b["tags"])
        if b["pct"] is not None:
            line += "; %+.2f%%" % b["pct"]
            if b["flags"] and not b["disclosures"] and not b["headlines"]:
                line += " with no news: say so"
        out.append(line)
    for e in errors:
        out.append("note: %s" % e)
    out.append(FOOTER)
    return "\n".join(out) + "\n"


def _jsonable(x):
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, (_dt.datetime, _dt.date)):
        return x.isoformat()
    raise TypeError(type(x))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="six-digit KRX codes; default: watchlist + plan + portfolio")
    ap.add_argument("--exchange", choices=("KOSPI", "KOSDAQ"), help="for --tickers the scanner has not seen")
    ap.add_argument("--watchlist", default="trader/watchlist.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--state", default="trader/state/krx-news.json")
    ap.add_argument("--days", type=int, default=3, help="disclosures filed in the last N days")
    ap.add_argument("--hours", type=float, default=48, help="headlines from the last N hours")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--no-dart", action="store_true", help="skip OpenDART")
    ap.add_argument("--no-details", action="store_true", help="skip the rights / CB / BW detail calls")
    ap.add_argument("--no-headlines", action="store_true")
    ap.add_argument("--no-moves", action="store_true")
    ap.add_argument("--move-pct", type=_pct_arg, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--env-file", help=".env with DART_API_KEY (default ./.env, then the skill pack's)")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="Seoul time (2026-12-09 10:15) or ISO with an offset, for reproducible runs")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    skipped = []
    known = watch_from_files(args.watchlist, args.plan, args.portfolio)
    if args.tickers:
        watch = {}
        for t in args.tickers:
            code = _code(t)
            if not code:
                skipped.append(t)
                continue
            watch[code] = dict(known.get(code) or {"name": None, "exchange": None})
            if args.exchange and not watch[code].get("exchange"):
                watch[code]["exchange"] = args.exchange
    else:
        watch = watch_from_files(args.watchlist, args.plan, args.portfolio, skipped)
    if not watch:
        print("krx_news: no KRX codes. Pass --tickers 005930, or run /trader-scanner first (krx_scan.py "
              "writes trader/watchlist.json).%s" % (" Not KRX: %s (use news.py)." % ", ".join(skipped)
                                                    if skipped else ""), file=sys.stderr)
        return 2
    try:
        now_utc = krx.parse_now_kst(args.now)
    except ValueError:
        print("krx_news: --now must look like 2026-12-09 10:15 (Seoul time)", file=sys.stderr)
        return 2
    today = krx.to_kst(now_utc).date()
    errors = []
    if skipped:
        errors.append("not KRX codes, skipped (use news.py): %s" % ", ".join(skipped))
    client, key = None, None
    if not args.no_dart:
        key = dart.dart_api_key(args.env_file)
        if key or args.offline:
            client = dart.DartClient(key, offline=args.offline)
        else:
            errors.append("OpenDART disclosures skipped: " + dart.KEY_HELP)
    fetcher = us.Fetcher(offline=args.offline)
    state = _load_json(args.state) or {}
    items = collect(fetcher, client, watch, today, days=args.days, hours=args.hours,
                    headlines=not args.no_headlines, details=not args.no_details, errors=errors)
    disc, heads = select(items, state, now_utc, today, days=args.days, hours=args.hours, show_all=args.all)
    moves = [] if args.no_moves else collect_moves(fetcher, watch, errors)
    errors = [mask_key(e, key) for e in errors]
    if args.json:
        doc = {"checked_kst": _kst(now_utc).isoformat(), "watch": watch,
               "moves": [dict(m, flags=move_flags(m, args.move_pct)) for m in moves],
               "disclosures": disc, "headlines": heads, "brief": brief(watch, disc, heads, moves, args.move_pct),
               "notes": errors}
        print(json.dumps(doc, indent=2, ensure_ascii=False, default=_jsonable))
    else:
        sys.stdout.write(render(watch, disc, heads, moves, errors, now_utc, args.move_pct))
    if not args.dry_run:
        remember(items, state, now_utc)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in disc + heads) else 1


if __name__ == "__main__":
    sys.exit(main())
