#!/usr/bin/env python3
"""KRX (KOSPI / KOSDAQ) day-trading candidate scan for trader-scanner.
Standard library only, Python 3.8+. scan.py (US) is untouched; this is the
Korean side.

    python3 krx_scan.py                                 # KIS trading-value ranking, KOSPI + KOSDAQ
    python3 krx_scan.py --market KOSDAQ --min-value 5000000000
    python3 krx_scan.py --symbols 005930,000660,035720  # or --watchlist FILE
    python3 krx_scan.py --offline DIR --now "2026-12-09 10:15" --json

What it does, in order:
  1. Candidates: KIS Open API volume-rank (tr_id FHPST01710000) sorted by
     trading value (거래금액순), up to 30 a market, for KOSPI and KOSDAQ; or
     the codes you pass with --symbols / --watchlist.
  2. For each one, KIS inquire-price (tr_id FHKST01010100): price, change,
     volume, cumulative trading value (원), the daily price limits, and the
     exchange's status flags.
  3. Out, whatever the chart looks like (each reason is counted):
       관리종목 administrative issue   mang_issu_cls_code Y or status 51
       투자경고 investment warning     mrkt_warn_cls_code 02 or status 53
       투자위험 investment danger      mrkt_warn_cls_code 03 or status 52
       정리매매 liquidation trading    sltr_yn Y
       거래정지 trading halt           temp_stop_yn Y or status 58
       스팩 SPAC, ETF / ETN, and preferred shares (a code not ending in 0;
       --include-preferred keeps them)
  4. Out when thin: price under --min-price (1,000 won) or cumulative trading
     value under --min-value (10,000,000,000 won = 100억). The value is the
     session's so far: early in the morning it is small, so say the time.
  5. Kept but flagged (caution, never hidden):
       VI active (변동성완화장치)      vi_cls_code other than N: a 2-minute
                                       single-price auction is running; no
                                       entry until it ends
       투자주의 investment caution     mrkt_warn_cls_code 01 or status 54
       단기과열 short-term overheated   short_over_yn Y or status 59
       투자유의 investor alert         invt_caful_yn Y
       증거금 100% margin              status 57
       near the upper / lower limit    within 2 % of the day's +-30 % limit
     --exclude-caution drops every flagged stock instead.
  6. Hits, most traded first, go to trader/watchlist.json (mode
     "krx_liquidity"): symbol (six digits), name, exchange, yahoo_symbol
     (.KS / .KQ), price, change_pct, trading_value, volume, flags.

The market phase (trader-budget/krx_utils.py) is printed with the scan: before
09:00 and after the close the numbers are the last session's; from 14:50 no
new entries, from 15:15 flatten. --now pins the clock (Seoul time).

Keys: KIS_APP_KEY and KIS_APP_SECRET from .env; KIS_IS_PAPER (default true)
picks the virtual trading server. Reading quotes places nothing. The ranking
API may not be served on the virtual server: then scan --symbols.

--offline DIR reads recorded responses (the tests use it):
volume-rank-KOSPI.json, volume-rank-KOSDAQ.json and inquire-price-<CODE>.json.

A scan is a list of charts that match a rule, not a list of stocks to buy.
Exit code 0 when the scan found something, 1 when it did not or could not run.
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
KIS_PAPER = "https://openapivts.koreainvestment.com:29443"
KIS_LIVE = "https://openapi.koreainvestment.com:9443"
RANK_PATH, RANK_TR = "/uapi/domestic-stock/v1/quotations/volume-rank", "FHPST01710000"
PRICE_PATH, PRICE_TR = "/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100"
MARKET_ISCD = {"KOSPI": "0001", "KOSDAQ": "1001"}
YAHOO_SUFFIX = {"KOSPI": ".KS", "KOSDAQ": ".KQ"}
MIN_PRICE = 1000
MIN_VALUE = 10000000000      # 100억 won, cumulative for the session so far
LIMIT_NEAR_PCT = 2           # within 2 % of the day's price limit
PAUSE = 0.06                 # KIS allows about 20 calls a second on a live key; stay well under
SLEEP = time.sleep           # tests swap this out
NOTE = "A scan is a list of charts that match a rule, not a list of stocks to buy."
KIS_HELP = ("KIS Open API keys are missing: put KIS_APP_KEY and KIS_APP_SECRET in the .env file "
            "(KIS_IS_PAPER=true for the virtual trading server). Never paste them into the chat.")
ETF_PREFIXES = ("KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "SOL", "ARIRANG", "HANARO", "KOSEF", "PLUS",
                "TIMEFOLIO", "KoAct", "WOORI", "BNK", "FOCUS", "TREX", "마이티", "에셋플러스", "히어로즈")
ETN_RX = re.compile(r"\bETN\b|ETN\(|레버리지 ETN|인버스 ETN")

EXCLUDE = {
    "admin": "administrative issue (관리종목)",
    "warning": "investment warning (투자경고)",
    "danger": "investment danger (투자위험)",
    "liquidation": "liquidation trading (정리매매)",
    "halt": "trading halt (거래정지)",
    "spac": "SPAC (스팩)",
    "etf": "ETF / ETN",
    "preferred": "preferred share (우선주)",
}
CAUTION = {
    "vi": "VI active (변동성완화장치): wait for the 2-minute auction to end",
    "caution": "investment caution (투자주의)",
    "overheated": "short-term overheated (단기과열)",
    "alert": "investor alert (투자유의)",
    "margin100": "100 % margin (증거금 100%)",
    "near_upper": "near the upper price limit (상한가 근접)",
    "near_lower": "near the lower price limit (하한가 근접)",
}


def _load(folder, name):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("krx_scan: needs %s/%s.py next to this skill: copy every trader-* folder together"
                         % (folder, name))
    spec = importlib.util.spec_from_file_location("trader_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


krx = _load("trader-budget", "krx_utils")
dart = _load("trader-analyst", "dart")


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- KIS

def kis_settings(env_file=None, environ=None):
    paper = (dart.env_value(("KIS_IS_PAPER",), env_file, environ) or "true").strip().lower()
    is_paper = paper not in ("false", "0", "no", "n", "off")
    return {"app_key": dart.env_value(("KIS_APP_KEY",), env_file, environ),
            "app_secret": dart.env_value(("KIS_APP_SECRET",), env_file, environ),
            "paper": is_paper, "base": KIS_PAPER if is_paper else KIS_LIVE}


class Kis(object):
    def __init__(self, settings=None, offline=None, opener=None, timeout=30, pause=PAUSE):
        self.s, self.offline, self.timeout, self.pause = settings or {}, offline, timeout, pause
        self.opener = opener or urllib.request.urlopen
        self.token, self._last = None, 0.0

    def _call(self, req):
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ScanError("KIS HTTP %s for %s" % (exc.code, req.full_url.split("?")[0]))
        except urllib.error.URLError as exc:
            raise ScanError("could not reach KIS: %s" % exc.reason)
        except ValueError:
            raise ScanError("KIS did not return JSON")

    def _token(self):
        if self.token:
            return self.token
        if not self.s.get("app_key") or not self.s.get("app_secret"):
            raise ScanError(KIS_HELP)
        body = json.dumps({"grant_type": "client_credentials", "appkey": self.s["app_key"],
                           "appsecret": self.s["app_secret"]}).encode("utf-8")
        doc = self._call(urllib.request.Request(self.s["base"] + "/oauth2/tokenP", data=body, method="POST",
                                                headers={"content-type": "application/json"}))
        if not doc.get("access_token"):
            raise ScanError("KIS gave no access token (%s). KIS allows one new token a minute." % (
                doc.get("error_description") or doc.get("msg1") or "no message"))
        self.token = doc["access_token"]
        return self.token

    def get(self, path, tr_id, params, offline_name):
        if self.offline:
            f = os.path.join(self.offline, offline_name)
            if not os.path.isfile(f):
                raise ScanError("offline: no file %s" % f)
            with open(f, encoding="utf-8") as fh:
                doc = json.load(fh)
        else:
            token = self._token()
            gap = time.time() - self._last
            if gap < self.pause:
                SLEEP(self.pause - gap)
            self._last = time.time()
            q = "&".join("%s=%s" % (k, v) for k, v in params)
            doc = self._call(urllib.request.Request(self.s["base"] + path + "?" + q, headers={
                "content-type": "application/json; charset=utf-8", "authorization": "Bearer " + token,
                "appkey": self.s["app_key"], "appsecret": self.s["app_secret"], "tr_id": tr_id,
                "custtype": "P"}))
        if str(doc.get("rt_cd", "0")) != "0":
            raise ScanError("KIS error %s: %s" % (doc.get("msg_cd", ""), doc.get("msg1", "")))
        return doc

    def rank(self, market):
        params = [("FID_COND_MRKT_DIV_CODE", "J"), ("FID_COND_SCR_DIV_CODE", "20171"),
                  ("FID_INPUT_ISCD", MARKET_ISCD[market]), ("FID_DIV_CLS_CODE", "0"),
                  ("FID_BLNG_CLS_CODE", "3"), ("FID_TRGT_CLS_CODE", "111111111"),
                  ("FID_TRGT_EXLS_CLS_CODE", "0000000000"), ("FID_INPUT_PRICE_1", ""),
                  ("FID_INPUT_PRICE_2", ""), ("FID_VOL_CNT", ""), ("FID_INPUT_DATE_1", "")]
        return self.get(RANK_PATH, RANK_TR, params, "volume-rank-%s.json" % market)

    def price(self, code):
        params = [("FID_COND_MRKT_DIV_CODE", "J"), ("FID_INPUT_ISCD", code)]
        return self.get(PRICE_PATH, PRICE_TR, params, "inquire-price-%s.json" % code)


# ---------------------------------------------------------------- candidates

def rank_candidates(doc, market):
    """[(code, name, market)] from a volume-rank response, in its order."""
    out = []
    for r in doc.get("output") or []:
        code = (r.get("mksc_shrn_iscd") or "").strip()
        if code:
            out.append((code, (r.get("hts_kor_isnm") or "").strip(), market))
    return out


def watchlist_codes(path):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    items = doc.get("hits", doc.get("symbols", [])) if isinstance(doc, dict) else doc
    out = []
    for h in items:
        out.append(h.get("symbol") if isinstance(h, dict) else h)
    return out


# ---------------------------------------------------------------- classify

def _yes(v):
    return str(v or "").strip().upper() == "Y"


def _num(v):
    return dart.to_int(v)


def _pct(v):
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def market_of(o, hint=None):
    if hint in ("KOSPI", "KOSDAQ"):
        return hint
    name = (o.get("rprs_mrkt_kor_name") or "").upper()
    return "KOSDAQ" if "KOSDAQ" in name or "코스닥" in name else "KOSPI"


def is_preferred(code):
    return bool(re.match(r"^\d{6}$", code)) and code[-1] != "0"


def is_fund(name):
    n = (name or "").strip()
    return any(n.startswith(p + " ") or n == p for p in ETF_PREFIXES) or bool(ETN_RX.search(n))


def classify(code, name, o, include_preferred=False):
    """(excluded reasons, caution flags) as lists of keys of EXCLUDE and CAUTION, in a fixed order."""
    stat = str(o.get("iscd_stat_cls_code") or "").strip()
    warn = str(o.get("mrkt_warn_cls_code") or "").strip()
    out, flags = [], []
    if _yes(o.get("mang_issu_cls_code")) or stat == "51":
        out.append("admin")
    if warn == "02" or stat == "53":
        out.append("warning")
    if warn == "03" or stat == "52":
        out.append("danger")
    if _yes(o.get("sltr_yn")):
        out.append("liquidation")
    if _yes(o.get("temp_stop_yn")) or stat == "58":
        out.append("halt")
    if "스팩" in (name or "") or re.search(r"\bSPAC\b", name or "", re.I):
        out.append("spac")
    if is_fund(name):
        out.append("etf")
    if is_preferred(code) and not include_preferred:
        out.append("preferred")

    vi = str(o.get("vi_cls_code") or "").strip().upper()
    if vi not in ("", "N", "0"):
        flags.append("vi")
    if warn == "01" or stat == "54":
        flags.append("caution")
    if _yes(o.get("short_over_yn")) or stat == "59":
        flags.append("overheated")
    if _yes(o.get("invt_caful_yn")):
        flags.append("alert")
    if stat == "57":
        flags.append("margin100")
    price, upper, lower = _num(o.get("stck_prpr")), _num(o.get("stck_mxpr")), _num(o.get("stck_llam"))
    if price and upper and price * 100 >= upper * (100 - LIMIT_NEAR_PCT):
        flags.append("near_upper")
    if price and lower and price * 100 <= lower * (100 + LIMIT_NEAR_PCT):
        flags.append("near_lower")
    return out, flags


def stock_row(code, name, market_hint, doc):
    o = doc.get("output") or {}
    market = market_of(o, market_hint)
    return {"symbol": code, "name": name or (o.get("hts_kor_isnm") or "").strip() or None,
            "exchange": market, "yahoo_symbol": code + YAHOO_SUFFIX[market],
            "price": _num(o.get("stck_prpr")), "change_pct": _pct(o.get("prdy_ctrt")),
            "volume": _num(o.get("acml_vol")), "trading_value": _num(o.get("acml_tr_pbmn")),
            "upper_limit": _num(o.get("stck_mxpr")), "lower_limit": _num(o.get("stck_llam")),
            "vi_code": (o.get("vi_cls_code") or "").strip() or None}


# ---------------------------------------------------------------- the scan

def scan(kis, markets=("KOSPI", "KOSDAQ"), symbols=None, min_price=MIN_PRICE, min_value=MIN_VALUE,
         include_preferred=False, exclude_caution=False):
    """Every count and every hit, as a dict. Hits most traded first."""
    cands, seen = [], set()
    if symbols:
        for s in symbols:
            code = dart.normalize_stock_code(s)
            if code not in seen:
                seen.add(code)
                cands.append((code, None, None))
        source = "your list (%d codes)" % len(cands)
    else:
        for m in markets:
            for c in rank_candidates(kis.rank(m), m):
                if c[0] not in seen:
                    seen.add(c[0])
                    cands.append(c)
        source = "KIS trading-value ranking, top 30 a market (%s)" % ", ".join(markets)
    hits, excluded, thin, failed, cautioned = [], {}, [], [], []
    for code, name, market in cands:
        try:
            doc = kis.price(code)
        except ScanError as exc:
            failed.append({"symbol": code, "error": str(exc)})
            continue
        row = stock_row(code, name, market, doc)
        out, flags = classify(code, row["name"], doc.get("output") or {}, include_preferred)
        if out:
            for k in out:
                excluded.setdefault(k, []).append(code)
            continue
        if row["price"] is None or row["price"] < min_price:
            thin.append({"symbol": code, "why": "price under %s won" % "{:,}".format(min_price)})
            continue
        if row["trading_value"] is None or row["trading_value"] < min_value:
            thin.append({"symbol": code, "why": "trading value under %s won" % "{:,}".format(min_value)})
            continue
        row["flags"] = flags
        row["flag_text"] = [CAUTION[f] for f in flags]
        if flags and exclude_caution:
            cautioned.append(code)
            continue
        hits.append(row)
    hits.sort(key=lambda r: (-(r["trading_value"] or 0), r["symbol"]))
    return {"source": source, "candidates": len(cands), "fetched": len(cands) - len(failed),
            "failed": failed, "excluded": excluded, "thin": thin, "dropped_caution": cautioned, "hits": hits,
            "min_price": min_price, "min_value": min_value}


def eok(v):
    return "-" if v is None else "{:,}억".format(v // 100000000)


def render(res, phase, show=20):
    out = ["KRX scan at %s KST (%s): %s." % (phase["kst"], phase["phase"], res["source"])]
    if phase["phase"] in ("PRE_MARKET", "CLOSED"):
        out.append("The market is not trading (%s): prices and trading value are the last session's." %
                   (phase.get("reason") or phase["phase"]))
    elif not phase["new_entries_allowed"]:
        out.append("New entries are not allowed now (%s)." % phase["phase"])
    ex = res["excluded"]
    n_ex = sum(len(v) for v in ex.values())
    out.append("Fetched %d of %d (%d failed); %d excluded, %d too thin (under %s won or %s trading value); "
               "%d kept." % (res["fetched"], res["candidates"], len(res["failed"]), n_ex, len(res["thin"]),
                             "{:,}".format(res["min_price"]), eok(res["min_value"]), len(res["hits"])))
    if ex:
        out.append("Excluded: " + "; ".join("%s %s" % (EXCLUDE[k], ", ".join(ex[k])) for k in EXCLUDE if k in ex))
    if res["failed"]:
        out.append("Failed (no quote): %s" % ", ".join(f["symbol"] for f in res["failed"]))
    if res["dropped_caution"]:
        out.append("Dropped with a caution flag (--exclude-caution): %s" % ", ".join(res["dropped_caution"]))
    for h in res["hits"][:show]:
        line = "  %s %-14s %-6s %10s won %+6.2f%%  value %s" % (
            h["symbol"], (h["name"] or "")[:14], h["exchange"], "{:,}".format(h["price"]),
            h["change_pct"] or 0.0, eok(h["trading_value"]))
        if h["flags"]:
            line += "  [CAUTION: %s]" % "; ".join(h["flag_text"])
        out.append(line)
    if len(res["hits"]) > show:
        out.append("  ... %d more in the watchlist" % (len(res["hits"]) - show))
    if any("vi" in h["flags"] for h in res["hits"]):
        out.append("A VI is a 2-minute single-price auction after a sharp move: no entry until it ends, and "
                   "re-run the scan after it.")
    out.append(NOTE)
    out.append("Not investment advice (투자 조언이 아닙니다).")
    return "\n".join(out) + "\n"


def watchlist_doc(res, phase):
    return {"mode": "krx_liquidity", "market": "KRX", "as_of": phase["kst"], "phase": phase["phase"],
            "universe": res["source"], "scanned": res["candidates"], "failed": len(res["failed"]),
            "excluded": {k: v for k, v in res["excluded"].items()}, "min_price_krw": res["min_price"],
            "min_trading_value_krw": res["min_value"],
            "hits": [{k: h[k] for k in ("symbol", "name", "exchange", "yahoo_symbol", "price", "change_pct",
                                        "trading_value", "volume", "flags")} for h in res["hits"]],
            "note": NOTE}


def _phase(now_text, holidays=()):
    utc = krx.parse_now_kst(now_text)
    kst = utc + datetime.timedelta(hours=9)
    p = krx.check_krx_market_phase(kst, holidays)
    p["kst"] = kst.strftime("%Y-%m-%d %H:%M")
    return p


def read_config(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--market", choices=("ALL", "KOSPI", "KOSDAQ"), default="ALL")
    ap.add_argument("--symbols", help="comma-separated six-digit codes instead of the ranking")
    ap.add_argument("--watchlist", help="a JSON file with hits[].symbol (or a list of codes)")
    ap.add_argument("--min-price", type=int, default=None, help="won (default 1,000)")
    ap.add_argument("--min-value", type=int, default=None, help="cumulative trading value, won (default 100억)")
    ap.add_argument("--include-preferred", action="store_true")
    ap.add_argument("--exclude-caution", action="store_true", help="drop VI / caution / overheated stocks too")
    ap.add_argument("--now", help='"2026-12-09 10:15" Seoul time, to pin the clock')
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--env-file")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--out", default="trader/watchlist.json")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--show", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = read_config(a.config)
        holidays = krx.normalize_holidays(cfg.get("krx_holidays"))
        phase = _phase(a.now, holidays)
        symbols = None
        if a.symbols:
            symbols = [s for s in re.split(r"[,\s]+", a.symbols) if s]
        elif a.watchlist:
            symbols = watchlist_codes(a.watchlist)
        markets = ("KOSPI", "KOSDAQ") if a.market == "ALL" else (a.market,)
        kis = Kis(None if a.offline else kis_settings(a.env_file), offline=a.offline)
        res = scan(kis, markets, symbols,
                   min_price=a.min_price if a.min_price is not None else int(cfg.get("krx_scan_min_price", MIN_PRICE)),
                   min_value=a.min_value if a.min_value is not None else int(cfg.get("krx_scan_min_value", MIN_VALUE)),
                   include_preferred=a.include_preferred, exclude_caution=a.exclude_caution)
    except (ScanError, ValueError, OSError) as exc:
        print("krx_scan: %s" % exc, file=sys.stderr)
        return 1
    if res["candidates"] and res["fetched"] == 0:
        print("krx_scan: every quote failed (%s)" % res["failed"][0]["error"], file=sys.stderr)
        return 1
    doc = watchlist_doc(res, phase)
    if a.json:
        print(json.dumps(dict(doc, thin=res["thin"], failed_detail=res["failed"]), indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(res, phase, a.show))
    if res["hits"] and not a.no_write:
        folder = os.path.dirname(a.out)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        if not a.json:
            print("wrote %s (%d hits)" % (a.out, len(res["hits"])))
    return 0 if res["hits"] else 1


if __name__ == "__main__":
    sys.exit(main())
