#!/usr/bin/env python3
"""KRX (KOSPI / KOSDAQ) Order Executor for trader-broker, on the KIS Open API
(Korea Investment & Securities). Standard library only, Python 3.8+.
ticket.py (US, Alpaca) is untouched; this is the Korean side. It shares
ticket.py's fingerprint, its log (trader/state/broker.json) and its rule:
no yes, no order.

    python3 krx_broker.py show                          # every KRX ticket, READY or not
    python3 krx_broker.py approve --index 1 --reply "yes"
    python3 krx_broker.py place --index 1 --dry-run    # the exact KIS request, nothing sent
    python3 krx_broker.py place --index 1              # sends it (paper unless both switches say live)
    python3 krx_broker.py revise --odno 0000117057 --price 70500 --reply "yes 70500"
    python3 krx_broker.py cancel --odno 0000117057 --reply "yes"
    python3 krx_broker.py balance                       # read only: holdings and cash
    python3 krx_broker.py flatten --symbol 005930 --qty 53
    python3 krx_broker.py fill --symbol 005930 --side buy --qty 53 --price 70700

Gates for place, every time, for one order:
  1. trader-risk passed THIS exact order today (fingerprint), and still does.
  2. the user's explicit yes for this one order is recorded (approve).
  3. Claude Code's own permission prompt for the place command (set it to
     "ask", never "allow"; see SKILL.md).
  plus, at send time: the order is a valid KRX order on the tick grid, and the
  KRX phase allows it (a buy only in ACTIVE_ENTRY, 09:05 to 14:50; a sell any
  time the market is open).

Paper (KIS 모의투자, openapivts) is the default. Live (실전투자) needs BOTH
"paper": false in trader/config.json AND KIS_IS_PAPER=false in .env; when the
two disagree nothing is sent. A live order also needs the user to type the
phrase the ticket shows ("LIVE 005930 53") for that one order: --confirm-live.

KIS has no bracket order for Korean stocks: place sends only the entry. The
stop-loss and the take-profit stay in the plan; trader-alerts watches them and
the exit goes through flatten, trader-risk and a new yes.

Keys come from .env (KIS_APP_KEY, KIS_APP_SECRET, KIS_ACCOUNT_NO like
12345678-01, KIS_IS_PAPER). They are never printed: the account shows as
1234****-01. Times are Seoul (KST); --now "2026-12-09 09:21" pins the clock.
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

KIS_PAPER = "https://openapivts.koreainvestment.com:29443"
KIS_LIVE = "https://openapi.koreainvestment.com:9443"
TOKEN_PATH = "/oauth2/tokenP"
ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
RVSECNCL_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
# tr_id by (mode, action). KIS renamed the cash-order ids in 2024 (TTTC0802U -> TTTC0012U ...).
TR_IDS = {
    ("paper", "buy"): "VTTC0012U", ("live", "buy"): "TTTC0012U",
    ("paper", "sell"): "VTTC0011U", ("live", "sell"): "TTTC0011U",
    ("paper", "rvsecncl"): "VTTC0013U", ("live", "rvsecncl"): "TTTC0013U",
    ("paper", "balance"): "VTTC8434R", ("live", "balance"): "TTTC8434R",
}
ORD_DVSN = {"limit": "00", "market": "01"}
REVISE, CANCEL = "01", "02"
OFF_WORDS = ("false", "0", "no", "n", "off")
KIS_HELP = ("KIS keys are missing: put KIS_APP_KEY, KIS_APP_SECRET and KIS_ACCOUNT_NO in .env "
            "(KIS_IS_PAPER=true for 모의투자). Never paste them into the chat.")

YES_WORDS = {"yes", "y", "네", "예"}
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each",
               "전부", "모두", "다", "전체", "둘다", "나머지"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later", "hold",
               "unless", "if", "아니", "아니요", "아뇨", "잠깐", "취소", "말고", "나중에", "근데", "만약", "글쎄"}
FOOTER = "One order at a time: a yes covers one ticket, never the batch. Education and tooling, not financial advice."


def _load(folder, name, alias):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("krx_broker: needs %s/%s.py next to this skill: copy every trader-* folder together"
                         % (folder, name))
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


krx = _load("trader-budget", "krx_utils", "trader_krx_utils")
tk = _load("trader-broker", "ticket", "trader_ticket")


class BrokerError(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def _w(x):
    return "{:,}".format(int(x))


def wmoney(x):
    return "%s won" % _w(x)


def _int(v):
    try:
        f = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else None


def kst_iso(now_utc):
    return krx.to_kst(now_utc).replace(microsecond=0).isoformat() + "+09:00"


def clock(text):
    try:
        now = krx.parse_now_kst(text)
    except ValueError:
        raise BrokerError("--now wants a Seoul time like \"2026-12-09 09:21\"")
    return now, krx.to_kst(now).date().isoformat()


def read_env(path):
    out = {}
    if not path or not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[7:].strip()
            out[k] = v.strip().strip("\"'")
    return out


def env_value(name, dotenv, environ):
    for src in (dotenv, environ):
        v = (src.get(name) or "").strip()
        if v:
            return v
    return None


# ---------------------------------------------------------------- mode and keys

def resolve_mode(cfg, dotenv, environ):
    """"paper" or "live". Live only when the config says "paper": false AND .env says
    KIS_IS_PAPER=false. Two switches the user sets; if they disagree, BrokerError."""
    cfg_live = (cfg or {}).get("paper", True) is False
    env_raw = (env_value("KIS_IS_PAPER", dotenv, environ) or "true").lower()
    env_live = env_raw in OFF_WORDS
    if cfg_live and env_live:
        return "live"
    if not cfg_live and not env_live:
        return "paper"
    raise BrokerError("paper or live? trader/config.json says %s but .env KIS_IS_PAPER says %s. Nothing is sent "
                      "until both say the same; paper is \"paper\": true and KIS_IS_PAPER=true"
                      % ("live (\"paper\": false)" if cfg_live else "paper",
                         "live (false)" if env_live else "paper"))


def parse_account(text):
    """'12345678-01' or '1234567801' -> ('12345678', '01')."""
    digits = re.sub(r"[\s-]", "", str(text or ""))
    if not re.match(r"^\d{10}$", digits):
        raise BrokerError("KIS_ACCOUNT_NO must be the 8-digit account and the 2-digit product code, "
                          "like 12345678-01")
    return digits[:8], digits[8:]


def mask_account(cano, prdt):
    return "%s****-%s" % (cano[:4], prdt)


def kis_settings(cfg, dotenv, environ, need_keys=True):
    mode = resolve_mode(cfg, dotenv, environ)
    s = {"mode": mode, "base": KIS_LIVE if mode == "live" else KIS_PAPER,
         "app_key": env_value("KIS_APP_KEY", dotenv, environ),
         "app_secret": env_value("KIS_APP_SECRET", dotenv, environ),
         "cano": None, "prdt": None}
    acct = env_value("KIS_ACCOUNT_NO", dotenv, environ)
    if acct:
        s["cano"], s["prdt"] = parse_account(acct)
    if need_keys and not (s["app_key"] and s["app_secret"] and s["cano"]):
        raise BrokerError(KIS_HELP)
    return s


def account_label(s):
    return mask_account(s["cano"], s["prdt"]) if s.get("cano") else "(account from .env)"


# ---------------------------------------------------------------- the order

def is_krx_order(order):
    return str(order.get("market") or "").upper() == "KRX" or krx.is_krx_code(order.get("symbol"))


def validate_order(order):
    """Problems that stop a KRX order from going to KIS (an empty list is fine)."""
    bad = []
    sym = str(order.get("symbol") or "")
    if str(order.get("market") or "KRX").upper() != "KRX":
        bad.append("market is %s, not KRX: use ticket.py for US orders" % order.get("market"))
    if not krx.is_krx_code(sym):
        bad.append("symbol %r is not a six-character KRX code like 005930" % sym)
    side = str(order.get("side") or "").lower()
    if side not in ("buy", "sell"):
        bad.append("side must be buy or sell, got %r" % order.get("side"))
    typ = str(order.get("type") or "market").lower()
    if typ not in ORD_DVSN:
        bad.append("KIS takes limit or market for Korean stocks, not %r" % typ)
    if order.get("notional") is not None:
        bad.append("a KRX order is whole shares: no notional")
    q = _int(order.get("qty"))
    if q is None or q <= 0:
        bad.append("qty must be a whole number of shares above 0, got %r" % order.get("qty"))
    tif = str(order.get("time_in_force") or "day").lower()
    if tif != "day":
        bad.append("KIS cash orders are day orders, not %r" % tif)
    if typ == "limit":
        lp = order.get("limit_price")
        if lp is None:
            bad.append("a limit order needs limit_price")
        elif not krx.is_on_tick(lp):
            bad.append("limit %s is off the KRX tick (%s won here): rerun trader-budget"
                       % (lp, _tick_or(lp)))
    elif typ == "market" and order.get("limit_price") is not None:
        bad.append("a market order carries no limit_price")
    for k, name in (("stop_loss_stop_price", "stop-loss"), ("take_profit_limit_price", "take-profit")):
        if order.get(k) is not None and not krx.is_on_tick(order[k]):
            bad.append("%s %s is off the KRX tick (%s won here)" % (name, order[k], _tick_or(order[k])))
    return bad


def _tick_or(p):
    try:
        return _w(krx.get_krx_tick_size(p))
    except ValueError:
        return "?"


def max_loss(order, cfg=None):
    """(won, stop): the loss if the stop fills at the stop, fees and tax included.
    The plan's max_loss (trader-budget's, already net) wins; else it is computed."""
    plan = order.get("plan") or {}
    stop = _int(order.get("stop_loss_stop_price")) or _int(plan.get("stop"))
    if str(order.get("side", "")).lower() != "buy" or not stop:
        return None, stop
    if _int(plan.get("max_loss")) is not None:
        return _int(plan["max_loss"]), stop
    entry = _int(order.get("limit_price")) or _int(plan.get("entry"))
    q = _int(order.get("qty"))
    if not entry or not q or not stop < entry:
        return None, stop
    cfg = cfg or {}
    r = krx.calc_krx_round_trip_cost(entry, stop, q, order.get("exchange") or cfg.get("exchange") or "KOSPI",
                                     cfg.get("fee_rate", krx.DEFAULT_FEE_RATE), tax_rates=cfg.get("tax_rates"))
    return -r["net_pnl"], stop


def plain_parts(order, cfg=None):
    side = str(order.get("side", "")).upper()
    exch = (" (%s)" % order["exchange"]) if order.get("exchange") else ""
    typ = str(order.get("type") or "market").lower()
    how = "limit %s" % wmoney(order["limit_price"]) if typ == "limit" and order.get("limit_price") else "market"
    parts = ["%s %s %s%s, %s, good for today" % (side, order.get("qty"), order.get("symbol"), exch, how)]
    legs = []
    if order.get("stop_loss_stop_price") is not None:
        legs.append("stop-loss %s" % wmoney(order["stop_loss_stop_price"]))
    if order.get("take_profit_limit_price") is not None:
        legs.append("take-profit %s" % wmoney(order["take_profit_limit_price"]))
    if legs:
        parts.append("%s: not sent to KIS (no bracket for Korean stocks); trader-alerts watches them"
                     % " and ".join(legs))
    loss, stop = max_loss(order, cfg)
    if loss is not None:
        parts.append("max loss about %s with fees and tax if the stop fills at %s (it can fill worse "
                     "in a fast market)" % (wmoney(loss), wmoney(stop)))
    return parts


def plain(order, cfg=None):
    return " / ".join(plain_parts(order, cfg))


def live_phrase(order):
    return "LIVE %s %s" % (order.get("symbol"), _int(order.get("qty")))


# ---------------------------------------------------------------- the yes

def parse_yes(reply, order, batch_symbols=(), cfg=None):
    """Is this reply an explicit yes for THIS one order? (ok, why). Strict on purpose."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    low = raw.lower()
    sym = str(order.get("symbol", "")).upper()
    known = {str(s).upper() for s in batch_symbols if s} | {sym}
    # a six-character token counts as a stock code only when it is one of the orders' codes;
    # any other six digits (a price like 123000) is checked as a number below
    codes = set(re.findall(r"(?<![\w])[0-9][0-9A-Z]{4}[0-9](?![\w])", raw.upper())) & known
    words = re.findall(r"[a-z']+|[가-힣]+", low)
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" or \"네\" counts (not ok, sure, 좋아, 응)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    others = codes - {sym}
    if others:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(others)), sym)
    rest = raw.upper()
    for c in codes:
        rest = rest.replace(c, " ")
    nums = [_int(n) for n in re.findall(r"\d[\d,]*", rest)]
    nums = [n for n in nums if n is not None]
    if nums:
        want = set()
        for k in ("qty", "limit_price", "stop_loss_stop_price", "take_profit_limit_price"):
            if _int(order.get(k)) is not None:
                want.add(_int(order[k]))
        loss, _ = max_loss(order, cfg)
        if loss is not None:
            want.add(loss)
        wrong = [n for n in nums if n not in want]
        if wrong:
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(_w(n) for n in wrong), plain(order, cfg))
    return True, "explicit yes for %s" % plain(order, cfg)


# ---------------------------------------------------------------- KIS requests (no secrets inside)

def order_request(order, s):
    """The order-cash request for one KRX order: path, tr_id and body."""
    bad = validate_order(order)
    if bad:
        raise BrokerError("; ".join(bad))
    side = str(order["side"]).lower()
    typ = str(order.get("type") or "market").lower()
    body = {"CANO": s.get("cano") or "", "ACNT_PRDT_CD": s.get("prdt") or "",
            "PDNO": str(order["symbol"]).upper(), "ORD_DVSN": ORD_DVSN[typ],
            "ORD_QTY": str(_int(order["qty"])),
            "ORD_UNPR": str(_int(order["limit_price"])) if typ == "limit" else "0",
            "EXCG_ID_DVSN_CD": "KRX"}
    return {"method": "POST", "path": ORDER_PATH, "tr_id": TR_IDS[(s["mode"], side)], "body": body}


def rvsecncl_request(s, placed, kind, qty=None, price=None, all_qty=False):
    """order-rvsecncl for a placed order (placed = the broker.json record)."""
    typ = str(placed.get("type") or "limit").lower()
    body = {"CANO": s.get("cano") or "", "ACNT_PRDT_CD": s.get("prdt") or "",
            "KRX_FWDG_ORD_ORGNO": str(placed.get("kis_orgno") or ""), "ORGN_ODNO": str(placed["broker_order_id"]),
            "ORD_DVSN": ORD_DVSN.get(typ, "00"), "RVSE_CNCL_DVSN_CD": kind,
            "ORD_QTY": "0" if all_qty else str(int(qty)),
            "ORD_UNPR": str(int(price)) if (kind == REVISE and price is not None) else "0",
            "QTY_ALL_ORD_YN": "Y" if all_qty else "N", "EXCG_ID_DVSN_CD": "KRX"}
    return {"method": "POST", "path": RVSECNCL_PATH, "tr_id": TR_IDS[(s["mode"], "rvsecncl")], "body": body}


def balance_request(s):
    params = {"CANO": s.get("cano") or "", "ACNT_PRDT_CD": s.get("prdt") or "", "AFHR_FLPR_YN": "N",
              "OFL_YN": "", "INQR_DVSN": "02", "UNPR_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
              "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00", "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""}
    return {"method": "GET", "path": BALANCE_PATH, "tr_id": TR_IDS[(s["mode"], "balance")], "body": params}


def shown(req, s):
    """The request as the ticket shows it: the account masked."""
    body = dict(req["body"])
    if body.get("CANO"):
        body["CANO"] = s["cano"][:4] + "****"
    else:
        body["CANO"] = "(from .env)"
    body["ACNT_PRDT_CD"] = body.get("ACNT_PRDT_CD") or "(from .env)"
    return "%s %s  tr_id %s (%s)\n%s" % (req["method"], req["path"], req["tr_id"],
                                         "모의투자 paper" if s["mode"] == "paper" else "실전투자 LIVE",
                                         json.dumps(body, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- the client

def urllib_transport(method, url, headers, body, timeout=15):
    """The one place that touches the network. Errors never carry the query (it has the account)."""
    data = None
    if method == "GET":
        url = url + "?" + urllib.parse.urlencode(body or {})
    else:
        data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            raise BrokerError("KIS HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise BrokerError("could not reach KIS: %s" % exc.reason)
    except ValueError:
        raise BrokerError("KIS did not return JSON")


class KisClient(object):
    """KIS calls through transport(method, url, headers, body) -> dict. Tests pass a fake."""

    def __init__(self, settings, transport=None):
        self.s = settings
        self.transport = transport or urllib_transport
        self.token = None

    def _token(self):
        if self.token:
            return self.token
        doc = self.transport("POST", self.s["base"] + TOKEN_PATH, {"content-type": "application/json"},
                             {"grant_type": "client_credentials", "appkey": self.s["app_key"],
                              "appsecret": self.s["app_secret"]})
        if not (doc or {}).get("access_token"):
            raise BrokerError("KIS gave no access token (%s). KIS allows one new token a minute."
                              % ((doc or {}).get("error_description") or (doc or {}).get("msg1") or "no message"))
        self.token = doc["access_token"]
        return self.token

    def send(self, req):
        headers = {"content-type": "application/json; charset=utf-8", "authorization": "Bearer " + self._token(),
                   "appkey": self.s["app_key"], "appsecret": self.s["app_secret"], "tr_id": req["tr_id"],
                   "custtype": "P"}
        return self.transport(req["method"], self.s["base"] + req["path"], headers, req["body"])


def order_reply(doc):
    """{"ok", "odno", "orgno", "time", "msg"} from an order-cash / order-rvsecncl reply."""
    doc = doc or {}
    out = doc.get("output") or {}
    ok = str(doc.get("rt_cd")) == "0" and bool(out.get("ODNO"))
    return {"ok": ok, "odno": out.get("ODNO"), "orgno": out.get("KRX_FWDG_ORD_ORGNO"), "time": out.get("ORD_TMD"),
            "msg": ("%s %s" % (doc.get("msg_cd", ""), doc.get("msg1", ""))).strip()}


def parse_balance(doc):
    """Holdings and cash from inquire-balance, in whole won."""
    doc = doc or {}
    if str(doc.get("rt_cd")) != "0":
        raise BrokerError("KIS balance error %s: %s" % (doc.get("msg_cd", ""), doc.get("msg1", "")))
    pos = []
    for r in doc.get("output1") or []:
        q = _int(r.get("hldg_qty")) or 0
        if q <= 0:
            continue
        avg = r.get("pchs_avg_pric")
        try:
            avg = float(avg)
        except (TypeError, ValueError):
            avg = None
        pos.append({"symbol": str(r.get("pdno")), "name": r.get("prdt_name"), "qty": q,
                    "sellable": _int(r.get("ord_psbl_qty")) or 0, "avg_price": avg,
                    "price": _int(r.get("prpr")), "pnl": _int(r.get("evlu_pfls_amt"))})
    tot = (doc.get("output2") or [{}])
    tot = tot[0] if isinstance(tot, list) and tot else (tot if isinstance(tot, dict) else {})
    return {"positions": pos, "cash": _int(tot.get("dnca_tot_amt")), "d2_cash": _int(tot.get("prvs_rcdl_excc_amt")),
            "total": _int(tot.get("tot_evlu_amt"))}


# ---------------------------------------------------------------- gates

def phase_block(order, now_utc, cfg):
    """Why the KRX clock refuses this order now, or None."""
    ph = krx.check_krx_market_phase(krx.to_kst(now_utc), (cfg or {}).get("krx_holidays") or ())
    side = str(order.get("side", "")).lower()
    if side == "buy" and not ph["new_entries_allowed"]:
        return "a buy goes out only in ACTIVE_ENTRY; it is %s now (%s, %s KST)" % (ph["phase"], ph["reason"], ph["kst"])
    if side == "sell" and ph["phase"] == "CLOSED":
        return "KRX is closed (%s, %s KST)" % (ph["reason"], ph["kst"])
    return None


def status_of(order, risk, state, today):
    return tk.status_of(order, risk, state, today)


# ---------------------------------------------------------------- files

def _env(a, environ):
    return read_env(a.env), (os.environ if environ is None else environ)


def _orders(a):
    doc = tk.read_json(a.orders, "orders file (run trader-budget, or krx_broker.py flatten, first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise BrokerError("no orders in %s" % a.orders)
    return orders


def _pick(orders, index):
    if index is None:
        raise BrokerError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise BrokerError("there is no order %d (there are %d)" % (index, len(orders)))
    order = orders[index - 1]
    if not is_krx_order(order):
        raise BrokerError("order %d is not a KRX order: use ticket.py for it" % index)
    return order


def _cfg(a):
    return tk.read_json(a.config, "config", required=False) or {}


def _append(path, rec):
    state = tk.load_state(path)
    state.setdefault("orders", []).append(rec)
    tk.write_json(path, state)


def _placed(state, odno):
    """The latest placed record for a KIS order number, with what was revised since."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("broker_order_id") == odno and rec.get("status") == "placed":
            found = dict(rec)
    if not found:
        return None
    for rec in state.get("orders", []):
        if rec.get("revises") == odno and rec.get("status") == "revised":
            for k in ("limit_price", "qty"):
                if rec.get(k) is not None:
                    found[k] = rec[k]
        if rec.get("revises") == odno and rec.get("status") == "canceled":
            found["canceled"] = True
    return found


# ---------------------------------------------------------------- commands

def render(order, idx, total, cfg, risk, state, today, s):
    ready, label, rv = status_of(order, risk, state, today)
    live = s["mode"] == "live"
    acct = "LIVE ACCOUNT, REAL MONEY (KIS 실전투자)" if live else "PAPER account (KIS 모의투자)"
    lines = ["ORDER %d of %d, %s, %s" % (idx, total, acct, account_label(s))]
    lines += ["  " + p for p in plain_parts(order, cfg)]
    if order.get("why"):
        lines.append("  why: " + order["why"])
    bad = validate_order(order)
    if bad:
        ready = False
        label = "NOT VALID for KIS: " + "; ".join(bad)
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    if not bad:
        lines.append("  krx_broker.py place sends exactly (account masked):")
        lines += ["    " + l for l in shown(order_request(order, s), s).splitlines()]
    if ready:
        lines.append("  Reply \"yes\" (or \"네\") to place this one order, or \"no\" to skip it.")
        if live:
            lines.append("  LIVE: after the yes, the user must also type exactly: %s" % live_phrase(order))
        lines.append("  Claude Code then asks again before running place: allow once sends it, deny stops it.")
    return "\n".join(lines), ready


def cmd_show(a, environ, transport):
    orders, cfg = _orders(a), _cfg(a)
    d, e = _env(a, environ)
    s = kis_settings(cfg, d, e, need_keys=False)
    risk, state = tk.read_json(a.risk, "risk check", required=False), tk.load_state(a.state)
    _, today = clock(a.now)
    picks = [(a.index, _pick(orders, a.index))] if a.index else \
        [(i, o) for i, o in enumerate(orders, 1) if is_krx_order(o)]
    if not picks:
        raise BrokerError("no KRX orders in %s" % a.orders)
    if a.json:
        out = []
        for i, o in picks:
            ready, label, _ = status_of(o, risk, state, today)
            bad = validate_order(o)
            loss, stop = max_loss(o, cfg)
            out.append({"index": i, "ready": ready and not bad, "status": label, "problems": bad,
                        "plain": plain(o, cfg), "fingerprint": tk.fingerprint(o), "mode": s["mode"],
                        "broker": "kis", "max_loss_krw": loss, "stop": stop,
                        "live_phrase": live_phrase(o) if s["mode"] == "live" else None,
                        "request": None if bad else order_request(o, dict(s, cano=None, prdt=None))})
        print(json.dumps(out[0] if a.index else out, indent=2, ensure_ascii=False))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today, s)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\n" + FOOTER)
    return 0 if any_ready else 1


def cmd_approve(a, environ, transport):
    orders, cfg = _orders(a), _cfg(a)
    order = _pick(orders, a.index)
    risk, state = tk.read_json(a.risk, "risk check", required=False), tk.load_state(a.state)
    now, today = clock(a.now)
    d, e = _env(a, environ)
    s = kis_settings(cfg, d, e, need_keys=False)
    ready, label, rv = status_of(order, risk, state, today)
    if not ready:
        raise BrokerError("order %d is not ready: %s" % (a.index, label))
    bad = validate_order(order)
    if bad:
        raise BrokerError("order %d cannot go to KIS: %s" % (a.index, "; ".join(bad)))
    ok, why = parse_yes(a.reply, order, [o.get("symbol", "") for o in orders], cfg)
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d." % (why, a.index))
        return 1
    loss, stop = max_loss(order, cfg)
    _append(a.state, {
        "at": kst_iso(now), "date": today, "index": a.index, "fingerprint": tk.fingerprint(order),
        "market": "KRX", "symbol": str(order["symbol"]).upper(), "side": order.get("side"), "qty": order.get("qty"),
        "kind": tk.kind_of(order, rv), "max_loss": loss, "stop": stop, "plain": plain(order, cfg),
        "status": "approved", "reply": a.reply, "paper": s["mode"] == "paper", "mode": s["mode"], "broker": "kis"})
    print("Recorded your yes for order %d: %s." % (a.index, plain(order, cfg)))
    if s["mode"] == "live":
        print("LIVE account. Before place, the user must type exactly: %s" % live_phrase(order))
    print("Next: krx_broker.py place --index %d (Claude Code asks you to allow it once)." % a.index)
    return 0


def cmd_decline(a, environ, transport):
    orders, cfg = _orders(a), _cfg(a)
    order = _pick(orders, a.index)
    now, today = clock(a.now)
    _append(a.state, {"at": kst_iso(now), "date": today, "index": a.index, "fingerprint": tk.fingerprint(order),
                      "market": "KRX", "symbol": str(order["symbol"]).upper(), "side": order.get("side"),
                      "plain": plain(order, cfg), "status": "declined", "reply": a.reply or "no"})
    print("Recorded: you said no to order %d (%s). Nothing was sent." % (a.index, plain(order, cfg)))
    return 0


def _live_gate(s, phrase, want):
    if s["mode"] != "live":
        return
    if (phrase or "").strip() != want:
        raise BrokerError("LIVE account: nothing sent. Ask the user to type exactly \"%s\" and pass it as "
                          "--confirm-live. Never type it for them." % want)


def cmd_place(a, environ, transport):
    orders, cfg = _orders(a), _cfg(a)
    order = _pick(orders, a.index)
    bad = validate_order(order)
    if bad:
        raise BrokerError("order %d cannot go to KIS: %s" % (a.index, "; ".join(bad)))
    risk, state = tk.read_json(a.risk, "risk check", required=False), tk.load_state(a.state)
    now, today = clock(a.now)
    fp = tk.fingerprint(order)
    rv, why = tk.risk_verdict(risk, fp, today)
    if rv is None or rv.get("verdict") != "PASS":
        raise BrokerError("order %d has no trader-risk PASS today: %s" % (
            a.index, why or "; ".join(rv.get("reasons", []))))
    rec = tk.latest(state, fp, today)
    if not rec or rec.get("status") != "approved":
        raise BrokerError("order %d has no yes recorded for it today%s: approve first, one order at a time"
                          % (a.index, (" (it is %s)" % rec.get("status")) if rec else ""))
    block = phase_block(order, now, cfg)
    if block:
        raise BrokerError("order %d not sent: %s" % (a.index, block))
    d, e = _env(a, environ)
    s = kis_settings(cfg, d, e, need_keys=not a.dry_run)
    if rec.get("mode", "paper") != s["mode"]:
        raise BrokerError("the yes was for a %s order and the account is now %s: show it again and ask again"
                          % (rec.get("mode", "paper"), s["mode"]))
    _live_gate(s, a.confirm_live, live_phrase(order))
    req = order_request(order, s)
    if a.dry_run:
        print("DRY RUN, nothing sent. place would send:")
        print(shown(req, s))
        return 0
    base = {"date": today, "index": a.index, "fingerprint": fp, "market": "KRX", "symbol": rec["symbol"],
            "side": rec["side"], "qty": rec.get("qty"), "type": str(order.get("type") or "market").lower(),
            "limit_price": order.get("limit_price"), "plain": rec["plain"], "kind": rec.get("kind"),
            "max_loss": rec.get("max_loss"), "stop": rec.get("stop"), "paper": s["mode"] == "paper",
            "mode": s["mode"], "broker": "kis"}
    try:
        reply = order_reply(KisClient(s, transport).send(req))
    except BrokerError as exc:
        _append(a.state, dict(base, at=kst_iso(now), status="unknown", note=str(exc)))
        print("UNKNOWN: %s. The order may or may not be at KIS. Run krx_broker.py balance and check open "
              "orders in the KIS app before anything else. Never resend on a guess." % exc)
        return 1
    if not reply["ok"]:
        _append(a.state, dict(base, at=kst_iso(now), status="failed", note=reply["msg"]))
        print("KIS refused order %d: %s. Recorded as failed. Not retried: a new try needs a new check and a new yes."
              % (a.index, reply["msg"] or "no message"))
        return 1
    _append(a.state, dict(base, at=kst_iso(now), status="placed", broker_order_id=reply["odno"],
                          kis_orgno=reply["orgno"], kis_time=reply["time"]))
    print("Placed order %d on the %s account: %s. KIS order no %s." % (
        a.index, "PAPER" if s["mode"] == "paper" else "LIVE", rec["plain"], reply["odno"]))
    if order.get("stop_loss_stop_price") or order.get("take_profit_limit_price"):
        print("The stop-loss and take-profit are NOT at KIS. Set them in trader-alerts now (alerts.py add --from-plan).")
    print("When it fills: krx_broker.py fill --symbol %s --side %s --qty Q --price P" % (rec["symbol"], rec["side"]))
    return 0


def _rvc_common(a, environ):
    cfg = _cfg(a)
    state = tk.load_state(a.state)
    placed = _placed(state, a.odno)
    if not placed:
        raise BrokerError("no placed KRX order with KIS order no %s in %s" % (a.odno, a.state))
    if placed.get("canceled"):
        raise BrokerError("KIS order no %s is already canceled" % a.odno)
    d, e = _env(a, environ)
    s = kis_settings(cfg, d, e, need_keys=not a.dry_run)
    if placed.get("mode", "paper") != s["mode"]:
        raise BrokerError("order %s was placed on the %s account; the account is now %s"
                          % (a.odno, placed.get("mode", "paper"), s["mode"]))
    return cfg, placed, s


def _send_rvc(a, s, req, now, today, rec, verb, transport):
    if a.dry_run:
        print("DRY RUN, nothing sent. %s would send:" % verb)
        print(shown(req, s))
        return 0
    try:
        reply = order_reply(KisClient(s, transport).send(req))
    except BrokerError as exc:
        _append(a.state, dict(rec, at=kst_iso(now), date=today, status="unknown", note=str(exc)))
        print("UNKNOWN: %s. Check the order in the KIS app before anything else." % exc)
        return 1
    if not reply["ok"]:
        _append(a.state, dict(rec, at=kst_iso(now), date=today, status="failed", note=reply["msg"]))
        print("KIS refused the %s: %s. Nothing changed; not retried." % (verb, reply["msg"] or "no message"))
        return 1
    rec.update(at=kst_iso(now), date=today, broker_order_id=reply["odno"])
    _append(a.state, rec)
    print("%s sent for KIS order no %s: %s. New KIS order no %s." % (verb.capitalize(), a.odno, rec["plain"],
                                                                      reply["odno"]))
    return 0


def cmd_revise(a, environ, transport):
    cfg, placed, s = _rvc_common(a, environ)
    now, today = clock(a.now)
    side = str(placed.get("side")).lower()
    old_price, old_qty = _int(placed.get("limit_price")), _int(placed.get("qty"))
    if a.price is None:
        raise BrokerError("revise needs --price (a new limit price in won)")
    price = krx.snap_to_krx_tick(a.price, "buy" if side == "buy" else "target")
    qty = _int(a.qty) if a.qty is not None else old_qty
    if qty is None or qty <= 0 or (old_qty and qty > old_qty):
        raise BrokerError("revise can keep or cut the qty (%s), never raise it: a bigger order goes back through "
                          "trader-budget and trader-risk" % old_qty)
    if side == "buy" and old_price and price > old_price:
        raise BrokerError("a higher buy price (%s over %s) changes the risk at the stop: build a new order and run "
                          "trader-risk" % (wmoney(price), wmoney(old_price)))
    if side == "buy" and placed.get("stop") and price <= _int(placed["stop"]):
        raise BrokerError("a buy at %s is at or under the stop %s" % (wmoney(price), wmoney(placed["stop"])))
    view = {"symbol": placed["symbol"], "side": side, "qty": str(qty), "type": "limit", "limit_price": str(price)}
    text = "REVISE KIS order %s: %s %s %s, limit %s (was %s x %s)" % (
        a.odno, side.upper(), qty, placed["symbol"], wmoney(price), old_qty, wmoney(old_price or 0))
    if price != _int(a.price):
        print("Note: %s is off the KRX tick; it rounds to %s." % (a.price, wmoney(price)))
    ok, why = parse_yes(a.reply, view)
    if not ok:
        print("Not sent: %s. Show the user this and ask again: %s" % (why, text))
        return 1
    _live_gate(s, a.confirm_live, "LIVE REVISE %s" % a.odno)
    req = rvsecncl_request(s, placed, REVISE, qty=qty, price=price, all_qty=(qty == old_qty))
    rec = {"market": "KRX", "symbol": placed["symbol"], "side": side, "status": "revised", "revises": a.odno,
           "qty": str(qty), "limit_price": str(price), "plain": text, "reply": a.reply, "mode": s["mode"],
           "paper": s["mode"] == "paper", "broker": "kis", "kis_orgno": placed.get("kis_orgno")}
    return _send_rvc(a, s, req, now, today, rec, "revise", transport)


def cmd_cancel(a, environ, transport):
    cfg, placed, s = _rvc_common(a, environ)
    now, today = clock(a.now)
    old_qty = _int(placed.get("qty"))
    qty = _int(a.qty) if a.qty is not None else old_qty
    if qty is None or qty <= 0 or (old_qty and qty > old_qty):
        raise BrokerError("cancel takes 1 to %s shares" % old_qty)
    text = "CANCEL KIS order %s: %s %s of %s %s" % (a.odno, "all" if qty == old_qty else qty, old_qty,
                                                    str(placed.get("side")).upper(), placed["symbol"])
    ok, why = parse_yes(a.reply, {"symbol": placed["symbol"], "qty": str(qty)})
    if not ok:
        print("Not sent: %s. Show the user this and ask again: %s" % (why, text))
        return 1
    _live_gate(s, a.confirm_live, "LIVE CANCEL %s" % a.odno)
    req = rvsecncl_request(s, placed, CANCEL, qty=qty, all_qty=(qty == old_qty))
    rec = {"market": "KRX", "symbol": placed["symbol"], "side": placed.get("side"),
           "status": "canceled" if qty == old_qty else "revised", "revises": a.odno,
           "qty": str(old_qty - qty) if qty != old_qty else None, "plain": text, "reply": a.reply,
           "mode": s["mode"], "paper": s["mode"] == "paper", "broker": "kis"}
    rec = {k: v for k, v in rec.items() if v is not None}
    return _send_rvc(a, s, req, now, today, rec, "cancel", transport)


def _balance(a, environ, transport):
    cfg = _cfg(a)
    if getattr(a, "offline", None):
        with open(a.offline, encoding="utf-8") as fh:
            return parse_balance(json.load(fh)), None
    d, e = _env(a, environ)
    s = kis_settings(cfg, d, e)
    return parse_balance(KisClient(s, transport).send(balance_request(s))), s


def cmd_balance(a, environ, transport):
    bal, s = _balance(a, environ, transport)
    if a.json:
        print(json.dumps(bal, indent=2, ensure_ascii=False))
        return 0
    head = "offline file" if s is None else "%s account %s" % (
        "PAPER" if s["mode"] == "paper" else "LIVE", account_label(s))
    print("KIS balance, %s (read only)" % head)
    for p in bal["positions"]:
        print("  %s %s: %d shares (%d sellable), avg %s, now %s, P/L %s" % (
            p["symbol"], p["name"] or "", p["qty"], p["sellable"],
            wmoney(round(p["avg_price"])) if p["avg_price"] else "?", wmoney(p["price"]) if p["price"] else "?",
            wmoney(p["pnl"]) if p["pnl"] is not None else "?"))
    if not bal["positions"]:
        print("  no shares held")
    if bal["cash"] is not None:
        print("  cash (예수금) %s, D+2 %s" % (wmoney(bal["cash"]), wmoney(bal["d2_cash"] or 0)))
    return 0


def cmd_flatten(a, environ, transport):
    cfg = _cfg(a)
    sym = str(a.symbol).strip().upper()
    if not krx.is_krx_code(sym):
        raise BrokerError("--symbol wants a KRX code like 005930")
    now, today = clock(a.now)
    if a.qty is not None:
        qty, source = _int(a.qty), "--qty"
        if not qty or qty <= 0:
            raise BrokerError("--qty wants the whole shares you hold, like --qty 53")
    else:
        bal, _ = _balance(a, environ, transport)
        held = [p for p in bal["positions"] if p["symbol"] == sym]
        qty = held[0]["sellable"] if held else 0
        source = "the KIS balance (sellable qty)"
        if not qty:
            raise BrokerError("nothing to flatten: no sellable %s shares in the balance" % sym)
    plan = tk.read_json(a.plan, "plan", required=False) or {}
    exchange = (plan.get("exchange") if str(plan.get("symbol", "")).upper() == sym else None) \
        or cfg.get("exchange") or "KOSPI"
    flat_by = (plan.get("flat_by") if str(plan.get("symbol", "")).upper() == sym else None) \
        or cfg.get("flat_by") or "15:15"
    order = {"market": "KRX", "exchange": str(exchange).upper(), "symbol": sym, "side": "sell", "qty": str(qty),
             "type": "market", "time_in_force": "day",
             "why": "flat by %s KST: closes the %s day trade before the close (qty from %s)" % (flat_by, sym, source)}
    doc = {"created_by": "trader-broker", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "proposed",
           "market": "KRX", "paper": cfg.get("paper", True) is not False,
           "note": "Flatten ticket. Nothing is placed until trader-risk passes it and you say yes in the chat.",
           "source": "krx_broker.py flatten %s on %s" % (sym, today), "orders": [order]}
    tk.write_json(a.orders, doc)
    print("Flatten %s: %s (flat by %s KST). Wrote it to %s." % (sym, plain(order), flat_by, a.orders))
    print("Next: trader-risk check.py, then krx_broker.py show and the user's yes for this one order.")
    return 0


def cmd_fill(a, environ, transport):
    cfg = _cfg(a)
    now, today = clock(a.now)
    qty, price = _int(a.qty), _int(a.price)
    if not qty or qty <= 0 or not price or price <= 0:
        raise BrokerError("a KRX fill is whole shares at a whole-won price")
    try:
        pf = tk.apply_fill(a.portfolio, cfg, a.symbol, a.side, qty, price, today)
    except tk.TicketError as exc:
        raise BrokerError(str(exc))
    _append(a.state, {"at": kst_iso(now), "date": today, "status": "filled", "market": "KRX",
                      "symbol": a.symbol.upper(), "side": a.side, "qty": str(qty), "price": price,
                      "plain": "%s %d %s at %s" % (a.side.upper(), qty, a.symbol.upper(), wmoney(price))})
    print("Recorded %s %d %s at %s on %s. Cash now %s." % (a.side, qty, a.symbol.upper(), wmoney(price), today,
                                                           wmoney(pf["cash"])))
    return 0


def main(argv=None, environ=None, transport=None):
    ap = argparse.ArgumentParser(description="KRX orders on KIS (trader-broker). Paper by default; no yes, no order.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p, orders=True):
        if orders:
            p.add_argument("--orders", default="trader/orders.json")
            p.add_argument("--risk", default="trader/state/risk.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--state", default="trader/state/broker.json")
        p.add_argument("--env", default=".env")
        p.add_argument("--now", help="pretend it is this Seoul time, e.g. \"2026-12-09 09:21\"")

    p = sub.add_parser("show")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("place")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--confirm-live", help="LIVE only: the phrase the user typed, word for word")
    p.add_argument("--dry-run", action="store_true")
    for name in ("revise", "cancel"):
        p = sub.add_parser(name)
        common(p, orders=False)
        p.add_argument("--odno", required=True, help="the KIS order number from place")
        p.add_argument("--qty")
        if name == "revise":
            p.add_argument("--price")
        p.add_argument("--reply", required=True)
        p.add_argument("--confirm-live")
        p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("balance")
    common(p, orders=False)
    p.add_argument("--offline", help="a saved inquire-balance JSON")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("flatten")
    common(p, orders=False)
    p.add_argument("--symbol", required=True)
    p.add_argument("--qty")
    p.add_argument("--offline", help="a saved inquire-balance JSON for the qty")
    p.add_argument("--orders", default="trader/orders.json")
    p.add_argument("--plan", default="trader/plan.json")
    p = sub.add_parser("fill")
    common(p, orders=False)
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", required=True)
    p.add_argument("--price", required=True)
    p.add_argument("--portfolio", default="trader/portfolio.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    cmds = {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "place": cmd_place,
            "revise": cmd_revise, "cancel": cmd_cancel, "balance": cmd_balance, "flatten": cmd_flatten,
            "fill": cmd_fill}
    try:
        return cmds[a.cmd](a, environ, transport)
    except (BrokerError, tk.TicketError, ValueError) as exc:
        print("krx_broker.py: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
