#!/usr/bin/env python3
"""KRX insider and big-money tracker for trader-pelosi. Standard library only,
Python 3.8+. Two public sources, read fast, never early:

    python3 krx_flow.py flow 005930                  # foreign and institutional net buying, daily
    python3 krx_flow.py flow 005930 000660 --json
    python3 krx_flow.py insiders 005930              # executive / major holder and 5 % reports
    python3 krx_flow.py insiders 005930 --new        # only reports not shown before

flow: investor net buying by day (투자자별 매매동향), from KIS Open API
  GET /uapi/domestic-stock/v1/quotations/inquire-investor (tr_id FHKST01010900):
  the last 30 sessions of net buying by foreigners (외국인), institutions
  (기관계) and individuals, in shares and in million won. Keys from .env:
  KIS_APP_KEY, KIS_APP_SECRET, and KIS_IS_PAPER (default true: the virtual
  trading server; reading quotes places nothing either way). KIS allows one
  new access token a minute, so put every code in one run.
  Today's numbers are final only after the close; an empty row is dropped.

  For foreigners and for institutions it works out:
    streak   days in a row of net buying (or net selling) up to the latest session
    surge    the latest session's net amount against the average size
             (absolute net amount) of the --window sessions before it; at
             --surge times or more (default 3) it is flagged, buying or selling
    5d, 20d  the net amount over the last 5 and 20 sessions
  "both buying": foreigners and institutions were both net buyers that day.

insiders: OpenDART (key DART_API_KEY, else OPENDART_API_KEY, from .env)
  elestock.json    임원·주요주주 특정증권등 소유상황보고서: an executive or a 10 %
                   holder reports a change in their holding (due within 5
                   business days of the change).
  majorstock.json  주식등의 대량보유상황보고서: a 5 % holder reports (within 5
                   business days; the short form for passive investors by the
                   10th of the next month).
  Each row: who, buy (holding up) or sell (holding down), the change in
  shares, the holding after it, and the report date (rcept_dt). OpenDART does
  not give the trade date: the change happened on or before the report date.
  A rise is not always a market purchase (grants, conversions, gifts and
  inheritance count too): the filing says which.

--offline DIR reads recorded responses (the tests use it): for flow,
inquire-investor-<CODE>.json; for insiders, corpCode.xml and the OpenDART files
named by dart.offline_name().

Public disclosures with a delay, not inside information, not investment advice.
"""

import argparse
import datetime as _dt
import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_HALF_UP

KIS_PAPER = "https://openapivts.koreainvestment.com:29443"
KIS_LIVE = "https://openapi.koreainvestment.com:9443"
INVESTOR_PATH = "/uapi/domestic-stock/v1/quotations/inquire-investor"
INVESTOR_TR = "FHKST01010900"
KIS_HELP = ("KIS Open API keys are missing: put KIS_APP_KEY and KIS_APP_SECRET in the .env file "
            "(KIS_IS_PAPER=true for the virtual trading server). Never paste them into the chat.")
WHO = {"foreign": ("frgn_ntby_qty", "frgn_ntby_tr_pbmn"), "institution": ("orgn_ntby_qty", "orgn_ntby_tr_pbmn"),
       "individual": ("prsn_ntby_qty", "prsn_ntby_tr_pbmn")}
WHO_NAME = {"foreign": "foreigners (외국인)", "institution": "institutions (기관계)",
            "individual": "individuals (개인)"}
FOOTER = ("Public data with a delay (공시 지연): investor flow is final after the close, and insider and 5 % "
          "reports arrive up to 5 business days after the change (a short-form 5 % report up to the 10th of "
          "the next month). Not inside information. Not investment advice (투자 조언이 아닙니다).")
FIRST_RUN_DAYS = 30


def _dart():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(os.path.dirname(here), "trader-analyst", "dart.py")
    if not os.path.exists(path):
        raise SystemExit("krx_flow: needs trader-analyst/dart.py next to this skill: copy every trader-* "
                         "folder together")
    spec = importlib.util.spec_from_file_location("trader_dart", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dart = _dart()
DartError = dart.DartError


class FlowError(Exception):
    pass


# ---------------------------------------------------------------- KIS

def kis_settings(env_file=None, environ=None):
    key = dart.env_value(("KIS_APP_KEY",), env_file, environ)
    secret = dart.env_value(("KIS_APP_SECRET",), env_file, environ)
    paper = (dart.env_value(("KIS_IS_PAPER",), env_file, environ) or "true").strip().lower()
    is_paper = paper not in ("false", "0", "no", "n", "off")
    return {"app_key": key, "app_secret": secret, "paper": is_paper,
            "base": KIS_PAPER if is_paper else KIS_LIVE}


class KisClient(object):
    def __init__(self, settings=None, offline=None, opener=None, timeout=30):
        self.s, self.offline, self.timeout = settings or {}, offline, timeout
        self.opener = opener or urllib.request.urlopen
        self.token = None

    def _call(self, req):
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise FlowError("KIS HTTP %s for %s" % (exc.code, req.full_url.split("?")[0]))
        except urllib.error.URLError as exc:
            raise FlowError("could not reach KIS: %s" % exc.reason)
        except ValueError:
            raise FlowError("KIS did not return JSON")

    def _token(self):
        if self.token:
            return self.token
        if not self.s.get("app_key") or not self.s.get("app_secret"):
            raise FlowError(KIS_HELP)
        body = json.dumps({"grant_type": "client_credentials", "appkey": self.s["app_key"],
                           "appsecret": self.s["app_secret"]}).encode("utf-8")
        req = urllib.request.Request(self.s["base"] + "/oauth2/tokenP", data=body, method="POST",
                                     headers={"content-type": "application/json"})
        doc = self._call(req)
        if not doc.get("access_token"):
            raise FlowError("KIS gave no access token (%s). KIS allows one new token a minute." % (
                doc.get("error_description") or doc.get("msg1") or "no message"))
        self.token = doc["access_token"]
        return self.token

    def investor(self, code):
        """The raw inquire-investor response for a six-digit code."""
        if self.offline:
            path = os.path.join(self.offline, "inquire-investor-%s.json" % code)
            if not os.path.isfile(path):
                raise FlowError("offline: no file %s" % path)
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        token = self._token()
        q = "FID_COND_MRKT_DIV_CODE=J&FID_INPUT_ISCD=%s" % code
        req = urllib.request.Request(self.s["base"] + INVESTOR_PATH + "?" + q, headers={
            "content-type": "application/json; charset=utf-8", "authorization": "Bearer " + token,
            "appkey": self.s["app_key"], "appsecret": self.s["app_secret"], "tr_id": INVESTOR_TR,
            "custtype": "P"})
        return self._call(req)


# ---------------------------------------------------------------- flow math

def _int(v):
    return dart.to_int(v)


def flow_rows(doc):
    """Sessions oldest first: {"date", "close", "foreign": (qty, amount), ...}. Amounts in million won.
    Rows whose foreign and institutional fields are empty (today before the close) are dropped."""
    if str(doc.get("rt_cd", "0")) != "0":
        raise FlowError("KIS error %s: %s" % (doc.get("msg_cd", ""), doc.get("msg1", "")))
    out = []
    for r in doc.get("output") or []:
        date = dart.ymd(r.get("stck_bsop_date"))
        if not date:
            continue
        row = {"date": date, "close": _int(r.get("stck_clpr"))}
        for who, (qf, af) in WHO.items():
            row[who] = (_int(r.get(qf)), _int(r.get(af)))
        if row["foreign"] == (None, None) and row["institution"] == (None, None):
            continue
        out.append(row)
    out.sort(key=lambda x: x["date"])
    return out


def _round1(d):
    return float(Decimal(d).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def streak(values):
    """(+n) n sessions of net buying in a row up to the last value, (-n) of net selling, 0 if flat."""
    if not values or values[-1] in (None, 0):
        return 0
    sign = 1 if values[-1] > 0 else -1
    n = 0
    for v in reversed(values):
        if v is None or v == 0 or (v > 0) != (sign > 0):
            break
        n += 1
    return sign * n


def surge(amounts, window=20, mult=3, min_sessions=5):
    """{"ratio", "baseline", "flag"} for the last amount against the mean absolute amount of the
    `window` sessions before it. flag: "buy surge", "sell surge" or None."""
    if not amounts or amounts[-1] is None:
        return {"ratio": None, "baseline": None, "flag": None}
    prior = [abs(a) for a in amounts[:-1][-window:] if a is not None]
    if len(prior) < min_sessions or sum(prior) == 0:
        return {"ratio": None, "baseline": None, "flag": None}
    base = Decimal(sum(prior)) / len(prior)
    last = amounts[-1]
    ratio = Decimal(abs(last)) / base
    flag = None
    if last != 0 and ratio >= Decimal(str(mult)):
        flag = "buy surge" if last > 0 else "sell surge"
    return {"ratio": _round1(ratio), "baseline": _round1(base), "flag": flag}


def analyse_flow(rows, window=20, mult=3):
    if not rows:
        raise FlowError("no investor flow sessions in the response")
    out = {"date": rows[-1]["date"], "close": rows[-1]["close"], "sessions": len(rows),
           "window": min(window, len(rows) - 1), "surge_mult": mult}
    for who in ("foreign", "institution", "individual"):
        qty = [r[who][0] for r in rows]
        amt = [r[who][1] for r in rows]
        sums = {}
        for n in (5, 20):
            part = [a for a in amt[-n:] if a is not None]
            sums["net_%dd" % n] = sum(part) if len(amt) >= n and len(part) == n else None
        out[who] = dict({"net_qty": qty[-1], "net_amount": amt[-1], "streak": streak(qty)},
                        surge=surge(amt, window, mult), **sums)
    f, i = out["foreign"]["net_qty"], out["institution"]["net_qty"]
    out["both_buying"] = bool(f and i and f > 0 and i > 0)
    out["both_selling"] = bool(f and i and f < 0 and i < 0)
    return out


def _streak_text(n):
    if n > 0:
        return "net bought %d session%s in a row" % (n, "" if n == 1 else "s")
    if n < 0:
        return "net sold %d session%s in a row" % (-n, "" if n == -1 else "s")
    return "flat"


def _mw(v):
    return "-" if v is None else "{:+,} million won".format(v)


def render_flow(code, a):
    out = ["%s investor flow, latest session %s (close %s won, %d sessions read):" % (
        code, a["date"], "-" if a["close"] is None else "{:,}".format(a["close"]), a["sessions"])]
    for who in ("foreign", "institution"):
        x = a[who]
        s = x["surge"]
        line = "  - %s: %s, %s shares, %s; 5 sessions %s, 20 sessions %s" % (
            WHO_NAME[who], _mw(x["net_amount"]), "-" if x["net_qty"] is None else "{:+,}".format(x["net_qty"]),
            _streak_text(x["streak"]), _mw(x["net_5d"]), _mw(x["net_20d"]))
        if s["flag"]:
            line += "  <- %s: %.1fx the average size of the %d sessions before (%s million won)" % (
                s["flag"].upper(), s["ratio"], a["window"], "{:,.1f}".format(s["baseline"]))
        out.append(line)
    if a["both_buying"]:
        out.append("  Foreigners and institutions were both net buyers (쌍끌이 순매수).")
    elif a["both_selling"]:
        out.append("  Foreigners and institutions were both net sellers.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- insiders

def _direction(change):
    if change is None:
        return "unknown"
    return "buy" if change > 0 else "sell" if change < 0 else "no change"


def _rate(v):
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def elestock_rows(doc, corp=None):
    out = []
    for r in doc.get("list", []):
        change = _int(r.get("sp_stock_lmp_irds_cnt"))
        role = [x for x in (r.get("isu_exctv_ofcps"), r.get("isu_main_shrholdr")) if x and x.strip() not in ("-", "")]
        out.append({"source": "elestock", "kind": "executive / major holder (임원·주요주주)",
                    "rcept_no": r.get("rcept_no"), "report_date": dart.ymd(r.get("rcept_dt")),
                    "corp_name": r.get("corp_name"), "reporter": (r.get("repror") or "").strip(),
                    "role": ", ".join(x.strip() for x in role), "registered": (r.get("isu_exctv_rgist_at") or "").strip(),
                    "direction": _direction(change), "change_qty": change,
                    "holding_qty": _int(r.get("sp_stock_lmp_cnt")),
                    "holding_pct": _rate(r.get("sp_stock_lmp_rate")),
                    "change_pct": _rate(r.get("sp_stock_lmp_irds_rate")),
                    "reason": None, "url": dart.viewer_url(r.get("rcept_no"))})
    return out


def majorstock_rows(doc, corp=None):
    out = []
    for r in doc.get("list", []):
        change = _int(r.get("stkqy_irds"))
        out.append({"source": "majorstock", "kind": "5 %% holder (대량보유, %s)" % (r.get("report_tp") or "").strip(),
                    "rcept_no": r.get("rcept_no"), "report_date": dart.ymd(r.get("rcept_dt")),
                    "corp_name": r.get("corp_name"), "reporter": (r.get("repror") or "").strip(),
                    "role": "", "registered": "", "direction": _direction(change), "change_qty": change,
                    "holding_qty": _int(r.get("stkqy")), "holding_pct": _rate(r.get("stkrt")),
                    "change_pct": _rate(r.get("stkrt_irds")),
                    "reason": (r.get("report_resn") or "").strip() or None,
                    "url": dart.viewer_url(r.get("rcept_no"))})
    return out


def insider_rows(client, corp_code, since=None, sources=("elestock", "majorstock")):
    """Both reports for one company, newest first, filed on or after `since` (YYYY-MM-DD)."""
    rows = []
    if "elestock" in sources:
        rows += elestock_rows(client.json("elestock.json", {"corp_code": corp_code}))
    if "majorstock" in sources:
        rows += majorstock_rows(client.json("majorstock.json", {"corp_code": corp_code}))
    if since:
        rows = [r for r in rows if (r["report_date"] or "") >= since]
    rows.sort(key=lambda r: (r["report_date"] or "", r["rcept_no"] or ""), reverse=True)
    return rows


def describe_insider(r):
    who = r["reporter"] + (" (%s)" % r["role"] if r["role"] else "")
    if r["change_qty"] is None:
        change = "change not given"
    else:
        change = "{:+,} shares".format(r["change_qty"])
    after = "" if r["holding_qty"] is None else ", holding %s shares" % "{:,}".format(r["holding_qty"])
    if r["holding_pct"] is not None:
        after += " (%.2f%%)" % r["holding_pct"]
    s = "%s, %s: %s, %s%s, reported %s" % (r["kind"], who, r["direction"].upper(), change, after,
                                          r["report_date"])
    if r["reason"]:
        s += ", reason: %s" % r["reason"]
    return s


def render_insiders(code, corp_name, rows, watch=()):
    out = ["%s %s: executive, major holder and 5 %% reports (OpenDART), newest first:" % (code, corp_name)]
    for r in rows:
        out.append("  - %s%s" % (describe_insider(r), "  <- on your list" if code in watch else ""))
        out.append("      %s" % r["url"])
    if not rows:
        out.append("  none in this period")
    out.append("A rise is not always a market purchase (grants, conversions, gifts and inheritance count): "
               "open the filing for the reason. The report date is not the trade date.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- state

def load_state(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"seen": [], "last_check": None}


def save_state(path, state):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.write("\n")


def new_since(rows, state, today, first_days=FIRST_RUN_DAYS):
    """Reports not shown before; on the first run only those filed in the last first_days days."""
    if state.get("last_check") is None:
        cutoff = (today - _dt.timedelta(days=first_days)).isoformat()
        return [r for r in rows if (r["report_date"] or "") >= cutoff]
    seen = set(state.get("seen", []))
    return [r for r in rows if r["rcept_no"] not in seen]


def watchlist(path, extra=()):
    out = {dart.normalize_stock_code(t) for t in extra or ()}
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            for p in json.load(fh).get("positions", []):
                t = p.get("symbol") or p.get("ticker")
                try:
                    out.add(dart.normalize_stock_code(t))
                except ValueError:
                    continue
    return out


# ---------------------------------------------------------------- CLI

def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("codes", nargs="+", help="six-digit KRX stock codes, e.g. 005930")
        p.add_argument("--env-file", help="a .env file (default ./.env, then the skill pack's .env)")
        p.add_argument("--offline", metavar="DIR")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("flow", help="foreign and institutional net buying by day (KIS)")
    common(p)
    p.add_argument("--window", type=int, default=20, help="sessions in the surge baseline (default 20)")
    p.add_argument("--surge", type=float, default=3.0, help="flag at this many times the baseline (default 3)")

    p = sub.add_parser("insiders", help="executive / major holder and 5 %% reports (OpenDART)")
    common(p)
    p.add_argument("--since", help="reports filed on or after YYYY-MM-DD (default: 90 days ago)")
    p.add_argument("--only", choices=("elestock", "majorstock"), help="one report type")
    p.add_argument("--new", action="store_true", help="only reports not shown before (state file)")
    p.add_argument("--state", default="trader/state/krx-insiders.json")
    p.add_argument("--dry-run", action="store_true", help="do not update the state file")
    p.add_argument("--today", help="YYYY-MM-DD, for reproducible runs")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    return ap


def main(argv=None):
    ap = _parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return _run(args)
    except (FlowError, DartError, ValueError, OSError) as exc:
        print("krx_flow: %s" % exc, file=sys.stderr)
        return 2


def _run(args):
    codes = [dart.normalize_stock_code(c) for c in args.codes]
    if args.cmd == "flow":
        client = KisClient(None if args.offline else kis_settings(args.env_file), offline=args.offline)
        results = {}
        for code in codes:
            results[code] = analyse_flow(flow_rows(client.investor(code)), args.window, args.surge)
        if args.json:
            print(json.dumps(results, indent=2, ensure_ascii=False))
        else:
            for code in codes:
                sys.stdout.write(render_flow(code, results[code]))
            print(FOOTER)
        return 0

    today = _dt.date.fromisoformat(args.today) if args.today else _dt.date.today()
    since = args.since or (None if args.new else (today - _dt.timedelta(days=90)).isoformat())
    key = dart.dart_api_key(args.env_file)
    if not key and not args.offline:
        raise DartError(dart.KEY_HELP)
    client = dart.DartClient(key, offline=args.offline)
    corp_codes = client.corp_codes()
    sources = (args.only,) if args.only else ("elestock", "majorstock")
    state = load_state(args.state) if args.new else None
    watch = watchlist(args.portfolio)
    results, every = [], []
    for code in codes:
        corp = dart.corp_code_for(code, corp_codes)
        rows = insider_rows(client, corp["corp_code"], since, sources)
        every += rows
        if args.new:
            rows = new_since(rows, state, today)
        results.append({"stock_code": code, "corp_code": corp["corp_code"], "corp_name": corp["corp_name"],
                        "rows": rows})
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for r in results:
            sys.stdout.write(render_insiders(r["stock_code"], r["corp_name"], r["rows"], watch))
        print(FOOTER)
    if args.new and not args.dry_run:
        seen = set(state.get("seen", []))
        seen.update(r["rcept_no"] for r in every if r["rcept_no"])
        state["seen"] = sorted(seen)
        state["last_check"] = _dt.datetime.now().replace(microsecond=0).isoformat()
        save_state(args.state, state)
    if args.new:
        return 0 if any(r["rows"] for r in results) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
