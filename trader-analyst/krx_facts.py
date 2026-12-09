#!/usr/bin/env python3
"""Earnings reader for KRX (KOSPI / KOSDAQ) companies, from OpenDART.
Standard library only, Python 3.8+. The OpenDART client (key, corpCode.xml,
calls) is dart.py next to this file.

    python3 krx_facts.py 005930
    python3 krx_facts.py 005930 000660 --quarters 8 --years 3
    python3 krx_facts.py 005930 --json
    python3 krx_facts.py 005930 --fs OFS          # separate (parent-only) statements

Key: DART_API_KEY (else OPENDART_API_KEY) in .env. See dart.py.

How it works, in four calls per report:
  1. corpCode.xml       the 6-digit KRX code -> DART's 8-digit corp_code (cached 7 days)
  2. list.json          periodic reports (pblntf_ty=A, final versions only) filed
                        in the last --years years. Each report name gives its
                        period: 분기보고서 (2026.03) is Q1, 반기보고서 (2026.06)
                        Q2, 분기보고서 (2026.09) Q3, 사업보고서 (2026.12) the year.
                        reprt_code: 11013 Q1, 11012 half-year, 11014 Q3, 11011 annual.
  3. fnlttSinglAcntAll.json   every account of that report. Consolidated (CFS)
                        first; a company without subsidiaries files only the
                        separate statements (OFS), so OFS is the fallback.
  4. the numbers        revenue, operating income, net income and basic EPS
                        from the income statement (IS, else the single
                        statement of comprehensive income, CIS).

The quarters:
  - Q1, Q2 and Q3 are the three-month amounts (thstrm_amount) of the quarterly
    and half-year reports.
  - Q4 is never filed on its own: it is the annual report's year
    (thstrm_amount of 11011) minus the Q3 report's nine-month cumulative
    (thstrm_add_amount of 11014), and it is marked "derived". Derived EPS is
    approximate: the share count changes during a year.
  - YoY is against the same quarter a year earlier, QoQ against the quarter
    before. A change of sign is a label, not a percentage: "turned to profit"
    (흑자전환), "turned to loss" (적자전환), "loss continued" (적자지속).
    Growth is left blank between a CFS quarter and an OFS quarter: they are
    different companies on paper.
  - Percentages round half up to 0.1, on exact integers (Decimal), so the
    same filing gives the same answer on any machine.

Assumes a December fiscal year (almost every KRX company). For another year
end the tool says so; check the quarter labels against the reports.

--offline DIR reads recorded responses instead of the network (the tests use
it): corpCode.xml plus one JSON per call, named by dart.offline_name().

Numbers only: this tool never says whether a stock is a buy.
"""

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import sys
from decimal import Decimal, ROUND_HALF_UP

REPRT = {1: "11013", 2: "11012", 3: "11014", 4: "11011"}
REPRT_NAME = {"11013": "Q1 report (1분기보고서)", "11012": "half-year report (반기보고서)",
              "11014": "Q3 report (3분기보고서)", "11011": "annual report (사업보고서)"}
REPORT_NM = re.compile(r"(사업보고서|반기보고서|분기보고서)\s*\((\d{4})\.(\d{2})\)")
METRICS = ("revenue", "operating_income", "net_income", "eps")
ACCOUNTS = {
    "revenue": {"ids": ("ifrs-full_Revenue", "ifrs_Revenue"),
                "names": re.compile(r"^(매출액|수익\(매출액\)|매출|영업수익|수익)$")},
    "operating_income": {"ids": ("dart_OperatingIncomeLoss",),
                         "names": re.compile(r"^(영업이익|영업이익\(손실\)|영업손익|영업손실)$")},
    "net_income": {"ids": ("ifrs-full_ProfitLoss", "ifrs_ProfitLoss"),
                   "names": re.compile(r"^(연결)?(당기|분기|반기)순이익(\(손실\))?$|^(당기|분기|반기)순손익$")},
    "eps": {"ids": ("ifrs-full_BasicEarningsLossPerShare", "ifrs_BasicEarningsLossPerShare"),
            "names": re.compile(r"^기본(및희석)?주당(순)?(이익|손익)")},
}
EOK = 100000000   # 1억 won


def _dart():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("trader_dart", os.path.join(here, "dart.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dart = _dart()
DartError = dart.DartError


# ---------------------------------------------------------------- reports

def report_period(report_nm, fye_month=12):
    """'[기재정정]분기보고서 (2026.09)' -> (fiscal_year, quarter, reprt_code), or None.
    The quarter counts from the fiscal year end: with a December year end,
    03 is Q1, 06 Q2, 09 Q3 and 12 the annual report (Q4)."""
    m = REPORT_NM.search(report_nm or "")
    if not m:
        return None
    kind, year, month = m.group(1), int(m.group(2)), int(m.group(3))
    after = (month - fye_month) % 12
    quarter = {3: 1, 6: 2, 9: 3, 0: 4}.get(after)
    if quarter is None:
        return None
    if kind == "사업보고서" and quarter != 4 or kind == "반기보고서" and quarter != 2 \
            or kind == "분기보고서" and quarter not in (1, 3):
        return None
    fiscal_year = year if month <= fye_month else year + 1
    return fiscal_year, quarter, REPRT[quarter]


def fiscal_year_end(listing):
    """The month of the annual reports in a list.json listing (12 when none)."""
    months = []
    for r in listing:
        m = REPORT_NM.search(r.get("report_nm", ""))
        if m and m.group(1) == "사업보고서":
            months.append(int(m.group(3)))
    return max(set(months), key=months.count) if months else 12


def list_reports(client, corp_code, today, years):
    """Every final periodic report filed from 1 January (today.year - years) to today."""
    params = {"corp_code": corp_code, "bgn_de": "%d0101" % (today.year - years),
              "end_de": today.strftime("%Y%m%d"), "pblntf_ty": "A", "last_reprt_at": "Y",
              "page_count": "100", "page_no": "1"}
    out, page = [], 1
    while True:
        params["page_no"] = str(page)
        doc = client.json("list.json", params)
        out.extend(doc.get("list", []))
        if page >= int(doc.get("total_page") or 1):
            break
        page += 1
    return out


def pick_reports(listing):
    """{(fiscal_year, quarter): {"reprt_code", "rcept_no", "rcept_dt", "report_nm"}}.
    When a period appears twice the latest receipt wins (a correction)."""
    fye = fiscal_year_end(listing)
    out = {}
    for r in listing:
        p = report_period(r.get("report_nm"), fye)
        if not p:
            continue
        fy, q, code = p
        rec = {"fiscal_year": fy, "quarter": q, "reprt_code": code, "rcept_no": r.get("rcept_no"),
               "rcept_dt": dart.ymd(r.get("rcept_dt")), "report_nm": " ".join(r.get("report_nm", "").split())}
        old = out.get((fy, q))
        if old is None or (rec["rcept_dt"] or "", rec["rcept_no"] or "") > (old["rcept_dt"] or "", old["rcept_no"] or ""):
            out[(fy, q)] = rec
    return out, fye


# ---------------------------------------------------------------- statements

def _norm(name):
    return re.sub(r"\s+", "", name or "")


def find_account(rows, metric):
    """The row for a metric: IS before CIS, a standard account_id before a name, lowest ord first."""
    spec = ACCOUNTS[metric]
    for sj in ("IS", "CIS"):
        part = [r for r in rows if r.get("sj_div") == sj]
        part.sort(key=lambda r: int(r.get("ord") or 0) if str(r.get("ord") or "0").isdigit() else 0)
        for r in part:
            if r.get("account_id") in spec["ids"] and _norm(r.get("account_detail")) in ("", "-"):
                return r
        for r in part:
            if spec["names"].search(_norm(r.get("account_nm"))):
                return r
    return None


def extract(rows):
    """{metric: {"amount", "cumulative", "account_id", "account_nm"}} from fnlttSinglAcntAll rows."""
    out = {}
    for metric in METRICS:
        r = find_account(rows, metric)
        if r is None:
            out[metric] = None
            continue
        out[metric] = {"amount": dart.to_int(r.get("thstrm_amount")),
                       "cumulative": dart.to_int(r.get("thstrm_add_amount")),
                       "account_id": r.get("account_id"), "account_nm": r.get("account_nm")}
    return out


def fetch_statement(client, corp_code, fiscal_year, reprt_code, prefer="CFS", allow_fallback=True):
    """(fs_div, rows) for one report: prefer first, the other when it has no data. (None, []) if neither."""
    order = [prefer] + ([{"CFS": "OFS", "OFS": "CFS"}[prefer]] if allow_fallback else [])
    for fs_div in order:
        doc = client.json("fnlttSinglAcntAll.json", {"corp_code": corp_code, "bsns_year": str(fiscal_year),
                                                     "reprt_code": reprt_code, "fs_div": fs_div})
        if doc.get("list"):
            return fs_div, doc["list"]
    return None, []


# ---------------------------------------------------------------- the math

def _d(v):
    return Decimal(v)


def _round1(d):
    return float(d.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def growth(cur, prev):
    """(percent, label). Percent only when the base is above zero and the new value is not below it;
    a change of sign or a loss on both sides is a label."""
    if cur is None or prev is None:
        return None, None
    if prev > 0 and cur >= 0:
        return _round1((_d(cur) - _d(prev)) * 100 / _d(prev)), None
    if prev > 0 and cur < 0:
        return None, "turned to loss"
    if prev < 0 and cur >= 0:
        return None, "turned to profit"
    if prev < 0 and cur < 0:
        return None, "loss continued"
    return None, "base is zero"


def margin(part, whole):
    if part is None or not whole or whole <= 0:
        return None
    return _round1(_d(part) * 100 / _d(whole))


def build_quarters(statements):
    """statements: {(fy, q): {"fs_div", "values": extract(...), "report": pick record}}.
    Returns {(fy, q): {"fs_div", "derived", metric: value, ...}} three-month values."""
    out = {}
    for (fy, q), st in statements.items():
        if q == 4:
            continue
        vals = {}
        for metric in METRICS:
            v = st["values"].get(metric)
            vals[metric] = v["amount"] if v else None
        out[(fy, q)] = dict(vals, fs_div=st["fs_div"], derived=False, notes=[],
                            report=st["report"])
    for (fy, q), st in statements.items():
        if q != 4:
            continue
        q3 = statements.get((fy, 3))
        vals, notes = {}, []
        if q3 is None:
            notes.append("no Q3 report: Q4 cannot be derived")
        elif q3["fs_div"] != st["fs_div"]:
            notes.append("the annual report is %s and the Q3 report %s: Q4 not derived" % (
                st["fs_div"], q3["fs_div"]))
        for metric in METRICS:
            year = st["values"].get(metric)
            year = year["amount"] if year else None
            cum = None
            if q3 is not None and q3["fs_div"] == st["fs_div"]:
                c = q3["values"].get(metric)
                cum = c["cumulative"] if c else None
                if cum is None:      # no cumulative column: add up the three quarters
                    parts = [out.get((fy, k), {}).get(metric) for k in (1, 2, 3)]
                    same = all(out.get((fy, k), {}).get("fs_div") == st["fs_div"] for k in (1, 2, 3))
                    if same and all(p is not None for p in parts):
                        cum = sum(parts)
            vals[metric] = year - cum if year is not None and cum is not None else None
        out[(fy, 4)] = dict(vals, fs_div=st["fs_div"], derived=True, notes=notes,
                            report=st["report"],
                            annual={m: (st["values"].get(m) or {}).get("amount") for m in METRICS})
    return out


def _prev_q(fy, q):
    return (fy, q - 1) if q > 1 else (fy - 1, 4)


def analyse(quarters, count=6):
    """Rows newest first, with margins, YoY and QoQ; and the trailing four quarters."""
    keys = sorted((k for k, v in quarters.items() if any(v.get(m) is not None for m in METRICS)),
                  reverse=True)
    rows = []
    for key in keys[:count]:
        cur = quarters[key]
        yoy_q = quarters.get((key[0] - 1, key[1]))
        qoq_q = quarters.get(_prev_q(*key))
        row = {"fiscal_year": key[0], "quarter": key[1], "label": "Q%d %d" % (key[1], key[0]),
               "fs_div": cur["fs_div"], "derived": cur["derived"], "notes": list(cur["notes"]),
               "operating_margin": margin(cur.get("operating_income"), cur.get("revenue")),
               "net_margin": margin(cur.get("net_income"), cur.get("revenue")),
               "yoy": {}, "yoy_label": {}, "qoq": {}, "qoq_label": {},
               "rcept_no": cur["report"].get("rcept_no"), "rcept_dt": cur["report"].get("rcept_dt"),
               "report_nm": cur["report"].get("report_nm")}
        for metric in METRICS:
            row[metric] = cur.get(metric)
            for tag, other in (("yoy", yoy_q), ("qoq", qoq_q)):
                if other is None or other["fs_div"] != cur["fs_div"]:
                    p, label = None, None
                    if other is not None and other.get(metric) is not None and cur.get(metric) is not None:
                        label = "%s vs %s: not compared" % (cur["fs_div"], other["fs_div"])
                else:
                    p, label = growth(cur.get(metric), other.get(metric))
                row[tag][metric], row[tag + "_label"][metric] = p, label
        rows.append(row)
    ttm = {}
    if keys:
        last4 = [keys[0]]
        while len(last4) < 4:
            last4.append(_prev_q(*last4[-1]))
        if all(k in quarters for k in last4) and len({quarters[k]["fs_div"] for k in last4}) == 1:
            for metric in METRICS:
                vals = [quarters[k].get(metric) for k in last4]
                if all(v is not None for v in vals):
                    ttm[metric] = sum(vals)
            ttm["quarters"] = ["Q%d %d" % (k[1], k[0]) for k in last4]
    return {"rows": rows, "ttm": ttm}


# ---------------------------------------------------------------- one company

def run_company(client, codes, stock_code, today, years=2, quarters=6, prefer="CFS", allow_fallback=True):
    corp = dart.corp_code_for(stock_code, codes)
    listing = list_reports(client, corp["corp_code"], today, years)
    reports, fye = pick_reports(listing)
    if not reports:
        raise DartError("no periodic reports (pblntf_ty=A) for %s %s since %d-01-01" % (
            corp["stock_code"], corp["corp_name"], today.year - years))
    statements, skipped = {}, []
    for (fy, q), rep in sorted(reports.items()):
        fs_div, rows = fetch_statement(client, corp["corp_code"], fy, rep["reprt_code"], prefer, allow_fallback)
        if not rows:
            skipped.append("%s (%s): no financial statement data in OpenDART" % (rep["report_nm"], rep["rcept_dt"]))
            continue
        statements[(fy, q)] = {"fs_div": fs_div, "values": extract(rows), "report": rep}
    qs = build_quarters(statements)
    result = analyse(qs, quarters)
    notes = list(skipped)
    if fye != 12:
        notes.append("fiscal year ends in month %d, not December: check the quarter labels" % fye)
    divs = {r["fs_div"] for r in result["rows"]}
    if len(divs) > 1:
        notes.append("mixed bases: some quarters are consolidated (CFS) and some separate (OFS); growth "
                     "between them is left blank")
    if result["rows"] and result["rows"][0]["fs_div"] == "OFS" and prefer == "CFS":
        notes.append("separate statements (OFS): OpenDART has no consolidated statements for the latest "
                     "quarter")
    latest = max(reports.values(), key=lambda r: (r["rcept_dt"] or "", r["rcept_no"] or ""))
    return {"stock_code": corp["stock_code"], "corp_code": corp["corp_code"], "corp_name": corp["corp_name"],
            "fiscal_year_end_month": fye, "rows": result["rows"], "ttm": result["ttm"], "notes": notes,
            "latest_report": dict(latest, url=dart.viewer_url(latest["rcept_no"]))}


# ---------------------------------------------------------------- output

def eok(v):
    """Won -> 억 won, rounded half up, with thousands commas."""
    if v is None:
        return "-"
    return "{:,}".format(int((_d(v) / EOK).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _g(p, label):
    if p is not None:
        return "%+.1f%%" % p if p != 0 else "0.0%"
    return {"turned to profit": "turn+", "turned to loss": "turn-", "loss continued": "loss"}.get(label, "-")


def changes(result):
    rows = result["rows"]
    if not rows:
        return []
    cur = rows[0]
    out = []
    line = "%s%s (%s): revenue %s억 won" % (cur["label"], " (derived: annual minus Q3 cumulative)"
                                          if cur["derived"] else "", cur["fs_div"], eok(cur["revenue"]))
    for metric, name in (("revenue", None), ("operating_income", "operating income"),
                         ("net_income", "net income"), ("eps", "basic EPS")):
        if name:
            val = "%s won" % "{:,}".format(cur["eps"]) if metric == "eps" and cur["eps"] is not None \
                else ("%s억 won" % eok(cur[metric]))
            line += ", %s %s" % (name, val)
        p, label = cur["yoy"][metric], cur["yoy_label"][metric]
        if p is not None:
            line += " (%+.1f%% YoY)" % p
        elif label:
            line += " (%s YoY)" % label
    out.append(line + ".")
    q = []
    for metric, name in (("revenue", "revenue"), ("operating_income", "operating income"),
                         ("net_income", "net income"), ("eps", "EPS")):
        p, label = cur["qoq"][metric], cur["qoq_label"][metric]
        if p is not None:
            q.append("%s %+.1f%%" % (name, p))
        elif label:
            q.append("%s %s" % (name, label))
    if q:
        out.append("Against the quarter before: %s (many businesses are seasonal: read YoY first)." % ", ".join(q))
    if cur["operating_margin"] is not None:
        out.append("Operating margin %.1f%%, net margin %s." % (
            cur["operating_margin"], "-" if cur["net_margin"] is None else "%.1f%%" % cur["net_margin"]))
    if cur["net_income"] is not None and cur["operating_income"] is not None \
            and cur["net_income"] > cur["operating_income"]:
        out.append("Net income is above operating income: gains outside the business (investments, "
                   "equity-method income, tax items) are inside it. Read the report before calling it growth.")
    return out


def render(result):
    out = ["%s (%s), DART corp_code %s. 억 won (100,000,000 won) except EPS (won). Source: OpenDART "
           "fnlttSinglAcntAll." % (result["corp_name"], result["stock_code"], result["corp_code"]), ""]
    out.append("%-8s %-4s %10s %7s %7s %9s %7s %9s %7s %8s %7s %6s %6s" % (
        "quarter", "fs", "revenue", "yoy", "qoq", "op inc", "yoy", "net inc", "yoy", "EPS", "yoy",
        "opm", "npm"))
    for r in result["rows"]:
        out.append("%-8s %-4s %10s %7s %7s %9s %7s %9s %7s %8s %7s %6s %6s%s" % (
            r["label"], r["fs_div"], eok(r["revenue"]), _g(r["yoy"]["revenue"], r["yoy_label"]["revenue"]),
            _g(r["qoq"]["revenue"], r["qoq_label"]["revenue"]), eok(r["operating_income"]),
            _g(r["yoy"]["operating_income"], r["yoy_label"]["operating_income"]), eok(r["net_income"]),
            _g(r["yoy"]["net_income"], r["yoy_label"]["net_income"]),
            "-" if r["eps"] is None else "{:,}".format(r["eps"]), _g(r["yoy"]["eps"], r["yoy_label"]["eps"]),
            "-" if r["operating_margin"] is None else "%.1f%%" % r["operating_margin"],
            "-" if r["net_margin"] is None else "%.1f%%" % r["net_margin"],
            "  derived" if r["derived"] else ""))
    out.append("turn+ turned to profit (흑자전환), turn- turned to loss (적자전환), loss: loss continued "
               "(적자지속).")
    t = result["ttm"]
    if t.get("quarters"):
        out.append("")
        out.append("Last 4 quarters (%s): revenue %s억, operating income %s억, net income %s억, EPS %s won." % (
            " + ".join(t["quarters"]), eok(t.get("revenue")), eok(t.get("operating_income")),
            eok(t.get("net_income")), "-" if t.get("eps") is None else "{:,}".format(t["eps"])))
    out.append("")
    out.append("What changed:")
    for line in changes(result):
        out.append("  - " + line)
    rep = result["latest_report"]
    out.append("")
    out.append("Latest periodic report: %s, filed %s  %s" % (rep["report_nm"], rep["rcept_dt"], rep["url"]))
    for n in result["notes"]:
        out.append("NOTE: " + n)
    if any(r["derived"] for r in result["rows"]):
        out.append("Derived Q4 = the annual report's year minus the Q3 report's nine-month cumulative; "
                   "derived EPS is approximate.")
    out.append("Filed numbers only, not investment advice (투자 조언이 아닙니다).")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("codes", nargs="*", help="six-digit KRX stock codes, e.g. 005930 000660")
    ap.add_argument("--quarters", type=int, default=6)
    ap.add_argument("--years", type=int, default=2, help="reports filed since 1 January of this many years ago")
    ap.add_argument("--fs", choices=("CFS", "OFS"), default="CFS",
                    help="consolidated (CFS, default, OFS fallback) or separate (OFS only)")
    ap.add_argument("--today", help="YYYY-MM-DD, for reproducible runs")
    ap.add_argument("--env-file", help="a .env file (default ./.env, then the skill pack's .env)")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.codes:
        ap.print_help()
        return 2
    key = dart.dart_api_key(args.env_file)
    if not key and not args.offline:
        print("krx_facts: " + dart.KEY_HELP, file=sys.stderr)
        return 2
    today = _dt.date.fromisoformat(args.today) if args.today else _dt.date.today()
    client = dart.DartClient(key, offline=args.offline)
    try:
        codes = client.corp_codes()
    except DartError as exc:
        print("krx_facts: %s" % exc, file=sys.stderr)
        return 2
    results, failed = [], 0
    for code in args.codes:
        try:
            r = run_company(client, codes, code, today, args.years, args.quarters, args.fs,
                            allow_fallback=args.fs == "CFS")
        except (DartError, ValueError) as exc:
            print("krx_facts: %s: %s" % (code, exc), file=sys.stderr)
            failed += 1
            continue
        results.append(r)
        if not args.json:
            sys.stdout.write(render(r) + "\n")
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0 if results and not failed else (1 if results else 2)


if __name__ == "__main__":
    sys.exit(main())
