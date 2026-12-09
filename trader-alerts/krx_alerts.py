#!/usr/bin/env python3
"""KRX (KOSPI / KOSDAQ) price and risk alerts for trader-alerts, with Telegram
and Discord delivery. Standard library only, Python 3.8+. alerts.py (US, NYSE)
is untouched; this is the Korean side.

    python3 krx_alerts.py clock                          # the KRX phase now (Seoul time)
    python3 krx_alerts.py add --from-plan                # stop, target, near-stop, flat-by from trader/plan.json
    python3 krx_alerts.py add --from-plan --qty 53       # plus a loss-limit alert for 53 shares
    python3 krx_alerts.py add --symbol 005930 --stop 70100
    python3 krx_alerts.py add --symbol 005930 --target 71900
    python3 krx_alerts.py add --symbol 005930 --near-stop 70100 --ticks 3
    python3 krx_alerts.py add --symbol 035720 --exchange KOSDAQ --limit-near 2
    python3 krx_alerts.py add --phase FORCE_FLATTEN
    python3 krx_alerts.py check                          # rings what hit, once; exit 1 if nothing rang
    python3 krx_alerts.py check --no-send                # format only, nothing leaves the machine
    python3 krx_alerts.py check --now "2026-12-09 10:12" --offline tests/fixtures/trader-alerts
    python3 krx_alerts.py channels                       # which of Telegram / Discord .env sets (masked)
    python3 krx_alerts.py notify-test                    # one test message to each channel
    python3 krx_alerts.py list
    python3 krx_alerts.py reset 005930-plan-stop

Why this exists: KIS has no bracket order for Korean stocks. krx_broker.py
place sends the entry only, so the stop-loss and the take-profit sit in the
plan, not at the broker. These alerts are the only thing watching them. An
alert is information, never an order: nothing here sells. The exit is
krx_broker.py flatten, then trader-risk, then the user's yes.

Rule types (prices are whole won on the KRX tick grid, trader-budget/krx_utils.py):
  stop / below     the price is at or below "price"           (rings once, until reset or "rearm")
  target / above   the price is at or above "price"           (same)
  near_stop        the price is above "stop" by "ticks" ticks or fewer (once per day)
  loss_limit       the net loss of "qty" shares bought at "entry", sold at the price,
                   fees and tax included, reached "warn_pct" % of "max_loss_krw" (once per day)
  limit_near       the price is within "pct" % of the day's upper or lower price
                   limit (+-30 % from the previous close)   (once per day per side)
  pct_move         moved "pct" % or more from the previous close (once per day)
  phase            the KRX phase reached "phase" (LATE_NO_ENTRY, FORCE_FLATTEN ...) today
  time             the Seoul clock passed "at" on a trading day; "before_close": true
                   moves it with a late close (exam day: 15:15 -> 16:15)

A rule with "date" is watched on that Seoul date only (plan rules carry the plan's day).

Delivery (.env only, never the chat): TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID, and/or
DISCORD_WEBHOOK_URL. ALERTS_CHANNELS=telegram,discord picks which (default: every
one that is set). A failed send is kept in the state's outbox and retried on the
next check, three tries at most. Tokens and webhook URLs are never printed.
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


def _load(folder, name, alias):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("krx_alerts: needs %s/%s.py next to this skill: copy every trader-* folder together"
                         % (folder, name))
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


krx = _load("trader-budget", "krx_utils", "trader_krx_utils")
al = _load("trader-alerts", "alerts", "trader_alerts_us")

TYPES = {"stop", "below", "target", "above", "near_stop", "loss_limit", "limit_near", "pct_move", "phase", "time"}
NO_QUOTE = {"phase", "time"}
LEVEL_TYPES = {"stop": "below", "below": "below", "target": "above", "above": "above"}
# how an off-tick level snaps: a floor (stop / below) rounds down, a ceiling (target / above) rounds down too,
# so a target is reached sooner and never overstates the reward (krx_utils SNAP_SIDES)
SNAP_FOR = {"stop": "stop", "below": "stop", "near_stop": "stop", "target": "target", "above": "target"}
PHASE_INDEX = {"OPEN_NOISE": 0, "ACTIVE_ENTRY": 1, "LATE_NO_ENTRY": 2, "FORCE_FLATTEN": 3, "CLOSED": 4}
PRICE_LIMIT_PCT = 30            # KRX daily price limit, +-30 % of the base (previous close)
DEFAULT_NEAR_TICKS = 3
DEFAULT_FLAT_BY = "15:15"
DEFAULT_STALE_MINUTES = 20      # Yahoo's KRX quotes run about 20 minutes late; older than this is flagged
MAX_ATTEMPTS = 3                # tries per channel before an outbox message is dropped
TELEGRAM_LIMIT = 4096
DISCORD_LIMIT = 2000
DISCORD_HOSTS = ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com")
YAHOO_HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
FOOTER = ("An alert is information, not an order: nothing was sold. KIS has no bracket order for Korean "
          "stocks, so no stop sits at the broker. To exit: krx_broker.py flatten, then trader-risk, then your yes.")


class AlertError(Exception):
    pass


class NotifyError(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def w(x):
    """70100 -> "70,100 won"."""
    return "{:,} won".format(int(x))


def _hhmm(text):
    m = HHMM.match(str(text or "").strip())
    if not m:
        return None
    return datetime.time(int(m.group(1)), int(m.group(2)))


def _whole_won(x, what):
    """A positive whole-won int, or AlertError."""
    if isinstance(x, bool):
        raise AlertError("%s must be a price in won, got %r" % (what, x))
    try:
        f = float(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        raise AlertError("%s must be a price in won, got %r" % (what, x))
    if f <= 0 or f != int(f):
        raise AlertError("%s must be a whole number of won above 0, got %r" % (what, x))
    return int(f)


def snap_level(price, typ):
    """(snapped int, changed?) on the KRX tick grid for an alert level of this type."""
    p = float(str(price).replace(",", ""))
    if p <= 0:
        raise AlertError("a price must be above 0 won, got %r" % (price,))
    snapped = krx.snap_to_krx_tick(p, SNAP_FOR.get(typ, "stop"))
    return snapped, snapped != p


def ticks_between(lo, hi, limit):
    """Ticks from lo up to hi on the KRX grid (the tick changes with the band),
    counted only up to limit + 1: enough to say "within limit ticks" or not."""
    lo, hi = int(lo), int(hi)
    n, p = 0, lo
    while p < hi and n <= limit:
        p += krx.get_krx_tick_size(p)
        n += 1
    return n


def price_limits(base):
    """(lower, upper) daily price limits in won from the base price (the previous
    close). KRX rule: the width is base x 30 %, cut down to the base price's tick;
    the upper limit is then cut down to its own tick and the lower limit rounded
    up to its own. The broker's 상한가 / 하한가 is the authority on the day."""
    b = _whole_won(base, "base price")
    tick_b = krx.get_krx_tick_size(b)
    width = (b * PRICE_LIMIT_PCT // 100) // tick_b * tick_b
    upper = krx.snap_to_krx_tick(b + width, "stop")
    lower = krx.snap_to_krx_tick(max(b - width, 1), "buy")
    return lower, upper


def parse_now(text):
    try:
        return krx.parse_now_kst(text)
    except ValueError:
        raise AlertError("--now wants a Seoul time like \"2026-12-09 10:12\"")


def kst(now_utc):
    return krx.to_kst(now_utc)


def stamp_of(now_utc):
    return now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_of(stamp):
    try:
        return datetime.datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def rang_today(stamp, today):
    """Did a rule that rang at this UTC stamp ring on this Seoul date?"""
    if not stamp:
        return False
    utc = _utc_of(stamp)
    if utc is None:
        return str(stamp)[:10] == today
    return kst(utc).date().isoformat() == today


# ---------------------------------------------------------------- the market

def market_status(now_utc, extra_holidays=()):
    """The KRX phase plus the session's clock times, for evaluate()."""
    local = kst(now_utc)
    st = krx.check_krx_market_phase(local, extra_holidays)
    sess = krx.krx_session(local.date(), extra_holidays)
    st["date"] = local.date().isoformat()
    st["now_kst"] = local.strftime("%Y-%m-%d %H:%M")
    st["open"] = st["phase"] not in ("PRE_MARKET", "CLOSED")
    st["calendar_known"] = krx.calendar_covers(local.year, extra_holidays)
    if sess:
        bounds = krx.phase_bounds(sess)
        st["bounds"] = {"OPEN_NOISE": bounds[0], "ACTIVE_ENTRY": bounds[1], "LATE_NO_ENTRY": bounds[2],
                        "FORCE_FLATTEN": bounds[3], "CLOSED": bounds[4]}
        st["close_shift_minutes"] = int((datetime.datetime.combine(local.date(), sess[1])
                                         - datetime.datetime.combine(local.date(), krx.CLOSE)).total_seconds() // 60)
    else:
        st["bounds"] = None
        st["close_shift_minutes"] = 0
    return st


def ring_time(rule, status):
    """A time rule's clock time today: moved with the close when "before_close" (exam day +60 min)."""
    at = _hhmm(rule.get("at"))
    shift = status.get("close_shift_minutes") or 0
    if rule.get("before_close") and shift:
        at = (datetime.datetime.combine(datetime.date(2000, 1, 1), at) + datetime.timedelta(minutes=shift)).time()
    return at


# ---------------------------------------------------------------- rules

def validate(rule):
    rid = rule.get("id")
    t = rule.get("type")
    if t not in TYPES:
        raise AlertError("rule %s: unknown type %r" % (rid, t))
    if t not in NO_QUOTE:
        if not krx.is_krx_code(rule.get("symbol")):
            raise AlertError("rule %s needs a six-character KRX code like 005930, got %r" % (rid, rule.get("symbol")))
        ex = str(rule.get("exchange") or "KOSPI").upper()
        if ex not in ("KOSPI", "KOSDAQ"):
            raise AlertError("rule %s: exchange must be KOSPI or KOSDAQ, got %r" % (rid, ex))
    for key in {"stop": ("price",), "below": ("price",), "target": ("price",), "above": ("price",),
                "near_stop": ("stop",), "loss_limit": ("entry",)}.get(t, ()):
        v = rule.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise AlertError("rule %s needs a numeric %s in won" % (rid, key))
        if not krx.is_on_tick(v):
            raise AlertError("rule %s: %s %s is not on the KRX tick grid (tick %d won here); re-add it with "
                             "krx_alerts.py add, which snaps it" % (rid, key, v, krx.get_krx_tick_size(v)))
    if t == "near_stop":
        n = rule.get("ticks", DEFAULT_NEAR_TICKS)
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise AlertError("rule %s: ticks must be a whole number of 1 or more" % rid)
    if t == "loss_limit":
        q, cap = rule.get("qty"), rule.get("max_loss_krw")
        if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
            raise AlertError("rule %s needs qty, a whole number of shares" % rid)
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
            raise AlertError("rule %s needs max_loss_krw above 0" % rid)
        wp = rule.get("warn_pct", 100)
        if isinstance(wp, bool) or not isinstance(wp, (int, float)) or not 0 < wp <= 100:
            raise AlertError("rule %s: warn_pct must be above 0 and at most 100" % rid)
    if t in ("pct_move", "limit_near"):
        p = rule.get("pct")
        if isinstance(p, bool) or not isinstance(p, (int, float)) or p <= 0:
            raise AlertError("rule %s needs a numeric pct above 0" % rid)
    if t == "phase" and rule.get("phase") not in PHASE_INDEX:
        raise AlertError("rule %s: phase must be one of %s" % (rid, ", ".join(sorted(PHASE_INDEX))))
    if t == "time" and _hhmm(rule.get("at")) is None:
        raise AlertError("rule %s needs \"at\" as a Seoul time like \"15:15\"" % rid)
    if rule.get("date") and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(rule["date"])):
        raise AlertError("rule %s: date must be YYYY-MM-DD" % rid)


def rule_id(r):
    return r.get("id") or "%s-%s" % (r.get("symbol") or "krx", r["type"])


def active(rule, today):
    return not rule.get("date") or str(rule["date"]) == today


def rules_from_plan(plan, cfg=None, qty=None):
    """trader/plan.json (a KRX plan from trader-exit) -> stop, target, near-stop and
    flat-by alerts for the plan's day, plus a loss-limit alert when qty is given.
    Returns (rules, notes); notes say what was snapped to the tick."""
    cfg = cfg or {}
    if not isinstance(plan, dict) or not plan.get("symbol"):
        raise AlertError("the plan has no symbol (run trader-exit first)")
    if str(plan.get("market", "KRX")).upper() != "KRX":
        raise AlertError("this plan is for %s, not KRX: use alerts.py add --from-plan" % plan.get("market"))
    sym = str(plan["symbol"]).strip().upper()
    if not krx.is_krx_code(sym):
        raise AlertError("the plan's symbol %r is not a KRX code like 005930" % plan["symbol"])
    ex = str(plan.get("exchange") or cfg.get("exchange") or "KOSPI").upper()
    notes, levels = [], {}
    for key in ("stop", "target"):
        v = plan.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise AlertError("the plan has no %s (run trader-exit)" % key)
        snapped, changed = snap_level(v, key)
        if changed:
            notes.append("plan %s %s is off the tick: snapped to %s" % (key, v, w(snapped)))
        levels[key] = snapped
    if levels["stop"] >= levels["target"]:
        raise AlertError("the plan's stop %s is not below its target %s" % (w(levels["stop"]), w(levels["target"])))
    base = {"symbol": sym, "exchange": ex}
    low = sym.lower()
    out = []
    for key in ("stop", "target"):
        label = plan.get("%s_label" % key)
        r = dict(base, id="%s-plan-%s" % (low, key), type=key, price=levels[key],
                 note="plan %s%s" % (key, (": " + label) if label else ""))
        out.append(r)
    ticks = cfg.get("near_stop_ticks", DEFAULT_NEAR_TICKS)
    out.append(dict(base, id="%s-near-stop" % low, type="near_stop", stop=levels["stop"], ticks=ticks))
    flat = plan.get("flat_by") or cfg.get("flat_by") or DEFAULT_FLAT_BY
    if _hhmm(flat) is None:
        raise AlertError("the plan's flat_by %r is not a Seoul time like 15:15" % flat)
    out.append(dict(base, id="%s-flat-by" % low, type="time", at=flat, label="flat by close", before_close=True))
    if qty is not None:
        cap = cfg.get("max_loss_per_trade_krw")
        if not cap:
            raise AlertError("--qty needs max_loss_per_trade_krw in trader/config.json")
        entry = plan.get("entry")
        if isinstance(entry, bool) or not isinstance(entry, (int, float)) or entry <= 0:
            raise AlertError("the plan has no entry for the loss-limit alert")
        e_snap = krx.snap_to_krx_tick(entry, "buy")
        out.append(dict(base, id="%s-loss-limit" % low, type="loss_limit", entry=e_snap, qty=int(qty),
                        max_loss_krw=int(cap), warn_pct=cfg.get("loss_warn_pct", 80)))
    if plan.get("date"):
        for r in out:
            r["date"] = str(plan["date"])
    for r in out:
        validate(r)
    return out, notes


# ---------------------------------------------------------------- evaluate (pure)

def _cost_args(rule, cfg):
    return {"market": str(rule.get("exchange") or "KOSPI").upper(),
            "fee_rate": cfg.get("fee_rate", krx.DEFAULT_FEE_RATE), "tax_rates": cfg.get("tax_rates")}


def quote_age_minutes(q, now_utc):
    t = _utc_of((q or {}).get("time") or "")
    if t is None:
        return None
    return int((now_utc - t).total_seconds() // 60)


def evaluate(rules, quotes, status, state, now_utc, cfg=None):
    """Pure function. Returns (rings, warnings, new_state).

    rings: [{"id", "symbol", "kind", "message"}], kind is the rule type. warnings
    are stale or missing quotes for symbols that today's price rules watch."""
    cfg = cfg or {}
    state = json.loads(json.dumps(state or {}))
    rung = state.setdefault("rung", {})
    today = status["date"]
    local = kst(now_utc)
    stamp = stamp_of(now_utc)
    stale_after = cfg.get("quote_stale_minutes", DEFAULT_STALE_MINUTES)
    rings, warnings, seen = [], [], set()

    def ring(rid, r, sym, msg):
        rings.append({"id": rid, "symbol": sym, "kind": r["type"], "message": msg})
        rung[rid] = stamp

    for r in rules:
        validate(r)
        rid = rule_id(r)
        if not active(r, today):
            continue
        t = r["type"]
        if t == "phase":
            b = status.get("bounds")
            if b and local.time() >= b[r["phase"]] and not rang_today(rung.get(rid), today):
                ring(rid, r, "", phase_message(r["phase"], status))
            continue
        if t == "time":
            at = ring_time(r, status)
            if status.get("trading_day") and local.time() >= at and not rang_today(rung.get(rid), today):
                ring(rid, r, str(r.get("symbol") or ""), time_message(r, at, local, status))
            continue
        sym = r["symbol"].upper()
        q = quotes.get(sym)
        if not q:
            if sym not in seen:
                warnings.append("%s: no quote this check, its alerts were not checked." % sym)
                seen.add(sym)
            continue
        if sym not in seen:
            seen.add(sym)
            age = quote_age_minutes(q, now_utc)
            if age is not None and stale_after and age > stale_after:
                warnings.append("%s quote is %d min old (%s): a level may have passed since." % (sym, age, q["time"]))
        p = int(q["price"])
        verb = "is" if status.get("open") else "last"
        if t in LEVEL_TYPES:
            above = LEVEL_TYPES[t] == "above"
            hit = p >= r["price"] if above else p <= r["price"]
            if hit and rid not in rung:
                ring(rid, r, sym, level_message(r, sym, p, verb))
            elif not hit and rid in rung and r.get("rearm"):
                del rung[rid]
        elif t == "near_stop":
            stop, n = int(r["stop"]), int(r.get("ticks", DEFAULT_NEAR_TICKS))
            if p > stop:
                gap = ticks_between(stop, p, n)
                if gap <= n and not rang_today(rung.get(rid), today):
                    ring(rid, r, sym, "%s %s %s: %d tick(s) above the stop %s (%s away). Nothing has been sold; "
                                      "decide now whether to exit." % (sym, verb, w(p), gap, w(stop), w(p - stop)))
        elif t == "loss_limit":
            res = krx.calc_krx_round_trip_cost(r["entry"], p, r["qty"], **_cost_args(r, cfg))
            loss = -res["net_pnl"]
            cap = int(r["max_loss_krw"])
            warn_at = cap * float(r.get("warn_pct", 100)) / 100.0
            if loss >= warn_at and not rang_today(rung.get(rid), today):
                ring(rid, r, sym, loss_message(r, sym, p, verb, res, cap))
        elif t == "limit_near":
            base = q.get("prev_close")
            if not base:
                continue
            lower, upper = price_limits(int(round(float(base))))
            pct = float(r["pct"])
            for side, lim, dist in (("upper", upper, upper - p), ("lower", lower, p - lower)):
                side_id = "%s:%s" % (rid, side)
                if 0 <= dist <= lim * pct / 100.0 and not rang_today(rung.get(side_id), today):
                    rings.append({"id": side_id, "symbol": sym, "kind": t, "message":
                                  "%s %s %s: within %s%% of the %s price limit %s (%s, prev close %s). Volatility "
                                  "interruptions (VI) and one-sided books are likely; a stop may not fill near "
                                  "its price." % (sym, verb, w(p), _pct(pct), side,
                                                  w(lim), "상한가" if side == "upper" else "하한가",
                                                  w(int(round(float(base)))))})
                    rung[side_id] = stamp
        elif t == "pct_move":
            ref = r.get("ref") or q.get("prev_close") or q.get("open")
            if not ref:
                continue
            move = 100.0 * (p / float(ref) - 1)
            want = r.get("direction")
            hit = abs(move) >= r["pct"] and (not want or (want == "up") == (move > 0))
            if hit and not rang_today(rung.get(rid), today):
                ring(rid, r, sym, "%s moved %+.2f%% to %s (from %s)." % (sym, move, w(p), w(int(round(float(ref))))))
    state["last_check"] = stamp
    return rings, warnings, state


def _pct(x):
    return ("%g" % float(x))


def level_message(r, sym, p, verb):
    t = r["type"]
    above = LEVEL_TYPES[t] == "above"
    word = "at or above" if above else "at or below"
    label = {"stop": "stop", "target": "target"}.get(t, "alert level")
    msg = "%s %s %s: %s your %s %s%s." % (sym, verb, w(p), word, label, w(r["price"]),
                                         (" (" + r["note"] + ")") if r.get("note") else "")
    if t == "stop":
        msg += (" The stop is NOT at the broker (KIS has no bracket for Korean stocks): the position is still "
                "open. Exit with krx_broker.py flatten --symbol %s, then trader-risk and your yes." % sym)
    elif t == "target":
        msg += (" The target is NOT at the broker: nothing was sold. To take it, krx_broker.py flatten --symbol %s, "
                "then trader-risk and your yes." % sym)
    return msg


def loss_message(r, sym, p, verb, res, cap):
    pct_used = 100.0 * (-res["net_pnl"]) / cap
    return ("%s %s %s: %d shares from %s are down %s net (fees %s, tax %s), %.0f%% of your %s max loss per trade. "
            "Nothing has been sold." % (sym, verb, w(p), res["qty"], w(r["entry"]), w(-res["net_pnl"]),
                                        w(res["buy_fee"] + res["sell_fee"]), w(res["sell_tax"]), pct_used, w(cap)))


def phase_message(phase, status):
    b = status["bounds"]
    hm = b[phase].strftime("%H:%M")
    words = {"OPEN_NOISE": "the KRX opened at %s (no entries for the first %d minutes)" % (hm, krx.NOISE_MINUTES),
             "ACTIVE_ENTRY": "entries are allowed from %s" % hm,
             "LATE_NO_ENTRY": "no new entries from %s" % hm,
             "FORCE_FLATTEN": "flatten every day trade from %s, before the %s close" % (
                 hm, b["CLOSED"].strftime("%H:%M")),
             "CLOSED": "the KRX closed at %s" % hm}[phase]
    msg = "KRX %s: %s (now %s KST)." % (phase, words, status["now_kst"][11:])
    if phase == "FORCE_FLATTEN":
        msg += " Anything still open: krx_broker.py flatten, then trader-risk and your yes."
    return msg


def time_message(r, at, local, status):
    label = r.get("label") or "time alert"
    msg = "%s%s: it is %s KST (set for %s)" % (label[:1].upper(), label[1:], local.strftime("%H:%M"),
                                               at.strftime("%H:%M"))
    b = status.get("bounds")
    if b and status.get("open"):
        msg += ", the market closes at %s." % b["CLOSED"].strftime("%H:%M")
    else:
        msg += ", the market has closed."
    sym = str(r.get("symbol") or "").upper()
    if sym:
        msg += (" If %s is still open, close it: krx_broker.py flatten --symbol %s builds the sell ticket, then "
                "trader-risk and your yes." % (sym, sym))
    return msg


# ---------------------------------------------------------------- formatting

def format_alert_text(rings, warnings, status):
    """The one message sent to every channel for a check: a header, one line a
    ring, the warnings, and the footer. Plain text: no Markdown, no mentions."""
    head = "[trader-alerts KRX] %s KST, %s" % (status["now_kst"], status["phase"])
    lines = [head]
    for r in rings:
        lines.append("ALERT " + r["message"])
    for x in warnings:
        lines.append("warning: " + x)
    lines.append("Quotes are free and delayed, never live. " + FOOTER)
    return "\n".join(lines)


def split_text(text, limit):
    """Chunks of at most limit characters, cut at line ends when it can be."""
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        cand = line if not cur else cur + "\n" + line
        if len(cand) > limit:
            out.append(cur)
            cur = line
        else:
            cur = cand
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------- delivery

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
    for src in (dotenv or {}, environ or {}):
        v = (src.get(name) or "").strip()
        if v:
            return v
    return None


def urllib_post(url, payload, timeout=10):
    """The one place that touches the network: POST JSON, return (status, body).
    Errors never carry the URL (it holds the bot token or the webhook secret)."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8",
                                          "User-Agent": "day-trader-skill/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        return exc.code, body
    except urllib.error.URLError as exc:
        raise NotifyError("could not reach the service: %s" % (exc.reason,))
    except OSError as exc:
        raise NotifyError("network error: %s" % exc.__class__.__name__)


class TelegramNotifier(object):
    name = "telegram"
    limit = TELEGRAM_LIMIT

    def __init__(self, token, chat_id, transport=None):
        if not re.match(r"^\d+:[A-Za-z0-9_-]{20,}$", token or ""):
            raise NotifyError("TELEGRAM_BOT_TOKEN does not look like a bot token (digits:letters, from @BotFather)")
        if not re.match(r"^(-?\d+|@[A-Za-z][A-Za-z0-9_]{4,})$", chat_id or ""):
            raise NotifyError("TELEGRAM_CHAT_ID must be a numeric chat id or an @channel name")
        self._token = token
        self.chat_id = chat_id
        self.transport = transport or urllib_post

    def url(self):
        return "https://api.telegram.org/bot%s/sendMessage" % self._token

    def payload(self, chunk):
        # no parse_mode: plain text, so a ticker or a note can never be read as markup
        return {"chat_id": self.chat_id, "text": chunk, "disable_web_page_preview": True}

    def label(self):
        c = str(self.chat_id)
        return "telegram (chat %s)" % (c[:4] + "*" * max(len(c) - 4, 0) if not c.startswith("@") else c)

    def check_reply(self, status, body):
        try:
            doc = json.loads(body or "{}")
        except ValueError:
            doc = {}
        if status == 200 and doc.get("ok"):
            return
        desc = doc.get("description") or "HTTP %s" % status
        raise NotifyError("Telegram refused the message: %s" % desc)

    def send(self, text):
        for chunk in split_text(text, self.limit):
            status, body = self.transport(self.url(), self.payload(chunk))
            self.check_reply(status, body)


class DiscordNotifier(object):
    name = "discord"
    limit = DISCORD_LIMIT

    def __init__(self, webhook_url, transport=None):
        u = urllib.parse.urlparse(webhook_url or "")
        if u.scheme != "https" or u.hostname not in DISCORD_HOSTS or not u.path.startswith("/api/webhooks/"):
            raise NotifyError("DISCORD_WEBHOOK_URL must be a https://discord.com/api/webhooks/... URL")
        self._url = webhook_url
        self.transport = transport or urllib_post

    def url(self):
        return self._url

    def payload(self, chunk):
        # allowed_mentions empty: an alert never pings @everyone, a role or a user
        return {"content": chunk, "username": "trader-alerts", "allowed_mentions": {"parse": []}}

    def label(self):
        return "discord (webhook ****%s)" % self._url.rstrip("/")[-4:]

    def check_reply(self, status, body):
        if status in (200, 204):
            return
        try:
            doc = json.loads(body or "{}")
        except ValueError:
            doc = {}
        msg = doc.get("message") or "HTTP %s" % status
        if status == 429 and doc.get("retry_after") is not None:
            msg += " (retry after %ss)" % doc["retry_after"]
        raise NotifyError("Discord refused the message: %s" % msg)

    def send(self, text):
        for chunk in split_text(text, self.limit):
            status, body = self.transport(self.url(), self.payload(chunk))
            self.check_reply(status, body)


def build_notifiers(dotenv, environ, transport=None):
    """([notifiers], [problems]) from .env (then the environment). ALERTS_CHANNELS
    narrows the list; a channel named there but not set up is a problem."""
    found, problems, broken = {}, [], set()
    tok, chat = env_value("TELEGRAM_BOT_TOKEN", dotenv, environ), env_value("TELEGRAM_CHAT_ID", dotenv, environ)
    hook = env_value("DISCORD_WEBHOOK_URL", dotenv, environ)
    if tok or chat:
        if not (tok and chat):
            problems.append("Telegram needs both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
            broken.add("telegram")
        else:
            try:
                found["telegram"] = TelegramNotifier(tok, chat, transport)
            except NotifyError as e:
                problems.append(str(e))
                broken.add("telegram")
    if hook:
        try:
            found["discord"] = DiscordNotifier(hook, transport)
        except NotifyError as e:
            problems.append(str(e))
            broken.add("discord")
    want = env_value("ALERTS_CHANNELS", dotenv, environ)
    if want:
        names = [x.strip().lower() for x in want.split(",") if x.strip()]
        for n in names:
            if n not in ("telegram", "discord"):
                problems.append("ALERTS_CHANNELS: unknown channel %r (telegram, discord)" % n)
            elif n not in found and n not in broken:
                problems.append("ALERTS_CHANNELS names %s but .env does not set it up" % n)
        return [found[n] for n in ("telegram", "discord") if n in found and n in names], problems
    return [found[n] for n in ("telegram", "discord") if n in found], problems


def deliver(text, notifiers):
    """Send text to each notifier. Never raises: [{"channel", "ok", "error"}]."""
    out = []
    for n in notifiers:
        try:
            n.send(text)
            out.append({"channel": n.name, "ok": True, "error": None})
        except NotifyError as e:
            out.append({"channel": n.name, "ok": False, "error": str(e)})
        except Exception as e:   # a transport bug must not lose the alert
            out.append({"channel": n.name, "ok": False, "error": "send failed: %s" % e.__class__.__name__})
    return out


def flush_outbox(state, notifiers, now_utc):
    """Retry earlier failed sends. Returns (results, dropped). Mutates state["outbox"]."""
    by_name = {n.name: n for n in notifiers}
    keep, results, dropped = [], [], []
    for item in state.get("outbox", []):
        pending = []
        for ch in item.get("channels", []):
            n = by_name.get(ch)
            if n is None:
                pending.append(ch)
                continue
            res = deliver(item["text"], [n])[0]
            res["retry"] = True
            results.append(res)
            if not res["ok"]:
                pending.append(ch)
        item["attempts"] = int(item.get("attempts", 1)) + 1
        if pending and item["attempts"] < MAX_ATTEMPTS:
            item["channels"] = pending
            keep.append(item)
        elif pending:
            dropped.append({"channels": pending, "first": item.get("first")})
    state["outbox"] = keep
    return results, dropped


def queue_failures(state, text, results, now_utc):
    failed = [r["channel"] for r in results if not r["ok"]]
    if failed:
        state.setdefault("outbox", []).append({"text": text, "channels": failed, "attempts": 1,
                                               "first": stamp_of(now_utc)})


# ---------------------------------------------------------------- quotes

def yahoo_url(ysym, host=YAHOO_HOSTS[0]):
    # keep the dot: Yahoo's KRX symbols are 005930.KS / 035720.KQ (alerts.yahoo_url turns "." into "-")
    return "https://%s/v8/finance/chart/%s?range=1d&interval=1d" % (host, urllib.parse.quote(ysym))


def _krx_quote(q, code):
    q = dict(q)
    q["symbol"] = code
    q["price"] = int(round(float(q["price"])))
    if q.get("prev_close"):
        q["prev_close"] = int(round(float(q["prev_close"])))
    return q


def quotes_from_prices(doc, codes):
    """trader/prices.json ({"as_of", "prices", "detail"}) -> quotes for these codes."""
    out = {}
    prices = (doc or {}).get("prices") or {}
    detail = (doc or {}).get("detail") or {}
    for c in codes:
        if c in prices and prices[c]:
            d = detail.get(c) or {}
            out[c] = _krx_quote({"price": prices[c], "prev_close": d.get("prev_close"),
                                 "time": d.get("time") or doc.get("as_of") or "", "source": "prices.json"}, c)
    return out


def get_quotes(pairs, offline=None):
    """[(code, exchange)] -> ({code: quote}, [errors]). Yahoo .KS / .KQ, one at a time."""
    quotes, errors = {}, []
    for i, (code, ex) in enumerate(pairs):
        ysym = krx.yahoo_symbol(code, ex)
        try:
            if offline:
                text = al._offline_text(offline, "yahoo", ysym)
            else:
                if i:
                    al._sleep(al.PAUSE)
                text = None
                for host in YAHOO_HOSTS:
                    code_, body = al._get(yahoo_url(ysym, host))
                    if code_ == 200 or (code_ == 404 and body.strip().startswith("{")):
                        text = body
                        break
                    if code_ != 429 and code_ < 500:
                        break
                if text is None:
                    raise al.AlertError("Yahoo answered HTTP %d for %s" % (code_, ysym))
            quotes[code] = _krx_quote(al.parse_yahoo(text, ysym), code)
        except al.AlertError as e:
            errors.append(str(e))
    return quotes, errors


# ---------------------------------------------------------------- files

def _read(path, default):
    try:
        return al._read(path, default)
    except al.AlertError as e:
        raise AlertError(str(e))


def _write(path, doc):
    al._write(path, doc)


def _cfg(a):
    cfg = _read(a.config, {}) if a.config else {}
    return cfg if isinstance(cfg, dict) else {}


def _holidays(cfg):
    try:
        return krx.normalize_holidays(cfg.get("krx_holidays"))
    except ValueError as e:
        raise AlertError(str(e))


# ---------------------------------------------------------------- commands

def cmd_clock(a, environ, transport):
    cfg = _cfg(a)
    st = market_status(parse_now(a.now), _holidays(cfg))
    if a.json:
        doc = dict(st)
        doc["bounds"] = {k: v.strftime("%H:%M") for k, v in (st["bounds"] or {}).items()} or None
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        print("Seoul %s KST: KRX %s, %s." % (st["now_kst"], st["phase"], st["reason"]))
        if st.get("session"):
            print("Today's session: %s." % st["session"])
        if not st["calendar_known"]:
            print("The holiday list does not cover %s: check krx.co.kr and add krx_holidays to the config."
                  % st["date"][:4])
    return 0 if st["open"] else 1


def _summary(r):
    t = r["type"]
    sym = r.get("symbol") or "market"
    if t in LEVEL_TYPES:
        what = "%s %s" % (t, w(r["price"]))
    elif t == "near_stop":
        what = "within %d tick(s) of the stop %s" % (r.get("ticks", DEFAULT_NEAR_TICKS), w(r["stop"]))
    elif t == "loss_limit":
        what = "net loss of %d shares from %s reaches %s%% of %s" % (r["qty"], w(r["entry"]),
                                                                    _pct(r.get("warn_pct", 100)), w(r["max_loss_krw"]))
    elif t in ("pct_move", "limit_near"):
        what = "%s %s%%" % (t, _pct(r["pct"]))
    elif t == "phase":
        what = "phase %s" % r["phase"]
    else:
        what = "time %s%s" % (r["at"], " (moves with a late close)" if r.get("before_close") else "")
    return "%s: %s %s, %s" % (r.get("id"), sym, what, ("on " + r["date"]) if r.get("date") else "every day")


def cmd_add(a, environ, transport):
    doc = _read(a.rules, {"rules": []})
    doc.setdefault("rules", [])
    cfg = _cfg(a)
    notes = []
    if a.from_plan:
        plan = _read(a.plan, None)
        if plan is None:
            raise AlertError("no plan at %s (run trader-exit first)" % a.plan)
        new, notes = rules_from_plan(plan, cfg, a.qty)
    elif a.phase:
        new = [{"id": a.id or "krx-%s" % a.phase.lower().replace("_", "-"), "type": "phase", "phase": a.phase}]
    elif a.at:
        if _hhmm(a.at) is None:
            raise AlertError("--at wants a Seoul time like 15:15")
        r = {"id": a.id or "time-%s" % a.at.replace(":", ""), "type": "time", "at": a.at,
             "label": a.label or "time alert"}
        if a.symbol:
            r["symbol"] = a.symbol.upper()
        if a.before_close:
            r["before_close"] = True
        new = [r]
    else:
        if not a.symbol:
            raise AlertError("--symbol is required (or --from-plan, --at, --phase)")
        sym = a.symbol.strip().upper()
        base = {"symbol": sym, "exchange": a.exchange.upper()}
        r = None
        for typ in ("stop", "target", "above", "below"):
            v = getattr(a, typ)
            if v is not None:
                p, changed = snap_level(v, typ)
                if changed:
                    notes.append("%s %s is off the tick: snapped to %s" % (typ, v, w(p)))
                r = dict(base, type=typ, price=p)
                break
        if r is None and a.near_stop is not None:
            p, changed = snap_level(a.near_stop, "near_stop")
            if changed:
                notes.append("stop %s is off the tick: snapped to %s" % (a.near_stop, w(p)))
            r = dict(base, type="near_stop", stop=p, ticks=a.ticks)
        if r is None and a.limit_near is not None:
            r = dict(base, type="limit_near", pct=a.limit_near)
        if r is None and a.pct is not None:
            r = dict(base, type="pct_move", pct=a.pct)
            if a.direction:
                r["direction"] = a.direction
        if r is None:
            raise AlertError("give one of --stop, --target, --above, --below, --near-stop, --limit-near, --pct")
        r["id"] = a.id or "%s-%s-%s" % (sym.lower(), r["type"].replace("_", "-"),
                                        r.get("price") or r.get("stop") or _pct(r.get("pct")))
        if a.date:
            r["date"] = a.date
        if a.rearm:
            r["rearm"] = True
        new = [r]
    for r in new:
        validate(r)
    ids = {r["id"] for r in new}
    doc["rules"] = [r for r in doc["rules"] if r.get("id") not in ids] + new
    state = _read(a.state, {})
    if state.get("rung"):
        for k in list(state["rung"]):
            if k.split(":")[0] in ids:
                del state["rung"][k]
        _write(a.state, state)
    _write(a.rules, doc)
    for n in notes:
        print("note: " + n)
    for r in new:
        print("Added " + _summary(r))
    print("Run krx_alerts.py check every few minutes while the trade is open (a scheduled task or /loop). "
          "KIS has no bracket order for Korean stocks: these alerts are the only thing watching the stop.")
    return 0


def cmd_check(a, environ, transport):
    doc = _read(a.rules, None)
    if not doc or not doc.get("rules"):
        raise AlertError("no rules in %s: add some with krx_alerts.py add --from-plan" % a.rules)
    rules = doc["rules"]
    cfg = _cfg(a)
    now = parse_now(a.now)
    status = market_status(now, _holidays(cfg))
    for r in rules:
        validate(r)
    watched = [r for r in rules if active(r, status["date"])]
    pairs = []
    for r in watched:
        if r["type"] not in NO_QUOTE:
            p = (r["symbol"].upper(), str(r.get("exchange") or "KOSPI").upper())
            if p[0] not in [x[0] for x in pairs]:
                pairs.append(p)
    errors = []
    if a.prices:
        quotes = quotes_from_prices(_read(a.prices, {}), [p[0] for p in pairs])
    elif pairs:
        quotes, errors = get_quotes(pairs, a.offline)
    else:
        quotes = {}
    state = _read(a.state, {})
    rings, warnings, state = evaluate(rules, quotes, status, state, now, cfg)
    if not status["calendar_known"]:
        warnings.append("the holiday list does not cover %s: check krx.co.kr" % status["date"][:4])
    text = format_alert_text(rings, warnings, status) if rings else None

    deliveries, dropped, problems, channels = [], [], [], []
    if not a.no_send:
        notifiers, problems = build_notifiers(read_env(a.env), environ, transport)
        channels = [n.label() for n in notifiers]
        if notifiers:
            r1, dropped = flush_outbox(state, notifiers, now)
            deliveries.extend(r1)
            if text:
                res = deliver(text, notifiers)
                deliveries.extend(res)
                queue_failures(state, text, res, now)
    if not a.no_write:
        _write(a.state, state)
        if quotes and not a.prices:
            al.write_prices(a.prices_out, quotes, now, "yahoo")

    if a.json:
        print(json.dumps({"market": {k: status[k] for k in ("now_kst", "phase", "reason", "open", "session")},
                          "rings": rings, "warnings": warnings, "errors": errors,
                          "quotes": {s: q["price"] for s, q in quotes.items()}, "channels": channels,
                          "deliveries": deliveries, "dropped": dropped, "problems": problems,
                          "text": text}, indent=2, ensure_ascii=False))
    else:
        print("KRX %s (%s KST, %s)." % (status["phase"], status["now_kst"], status["reason"]))
        if rings:
            print(text)
        else:
            print("Nothing hit. %d rule(s) watched today%s." % (
                len(watched), (", " + ", ".join("%s %s" % (s, w(quotes[s]["price"])) for s, _ in pairs
                                                if s in quotes)) if quotes else ""))
            for x in warnings:
                print("warning: " + x)
        for e in errors:
            print("error: " + e)
        for p in problems:
            print("notify: " + p)
        if a.no_send:
            print("notify: --no-send, nothing was sent.")
        elif rings and not channels:
            print("notify: no Telegram or Discord set in .env: the alerts are shown here only.")
        for d in deliveries:
            print("notify: %s %s%s" % (d["channel"], "sent" if d["ok"] else "FAILED: " + d["error"],
                                       " (retry)" if d.get("retry") else ""))
        if any(not d["ok"] for d in deliveries):
            print("notify: a failed send is kept and retried at the next check (%d tries at most)." % MAX_ATTEMPTS)
        for d in dropped:
            print("notify: gave up on an alert from %s to %s after %d tries."
                  % (d["first"], ", ".join(d["channels"]), MAX_ATTEMPTS))
    return 0 if rings else 1


def cmd_channels(a, environ, transport):
    notifiers, problems = build_notifiers(read_env(a.env), environ, transport)
    for n in notifiers:
        print("ready: " + n.label())
    for p in problems:
        print("problem: " + p)
    if not notifiers and not problems:
        print("No channel set. In .env: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, and/or DISCORD_WEBHOOK_URL. "
              "Never paste them into the chat.")
    return 0 if notifiers and not problems else 1


def cmd_notify_test(a, environ, transport):
    notifiers, problems = build_notifiers(read_env(a.env), environ, transport)
    for p in problems:
        print("problem: " + p)
    if not notifiers:
        print("Nothing to send to.")
        return 1
    st = market_status(parse_now(a.now), _holidays(_cfg(a)))
    text = "[trader-alerts KRX] %s KST: test message. Alerts for your KRX rules will arrive here." % st["now_kst"]
    res = deliver(text, notifiers)
    for d in res:
        print("%s: %s" % (d["channel"], "sent" if d["ok"] else "FAILED: " + d["error"]))
    return 0 if all(d["ok"] for d in res) else 1


def cmd_list(a, environ, transport):
    doc = _read(a.rules, {"rules": []})
    state = _read(a.state, {})
    rung = state.get("rung", {})
    if not doc.get("rules"):
        print("No KRX rules. krx_alerts.py add --from-plan")
        return 0
    for r in doc["rules"]:
        rid = r.get("id")
        rang = [rung[k] for k in rung if k == rid or k.startswith("%s:" % rid)]
        print("%s%s" % (_summary(r), ("  [rang %s]" % ", ".join(rang)) if rang else ""))
    return 0


def cmd_reset(a, environ, transport):
    state = _read(a.state, {})
    rung = state.get("rung", {})
    gone = [k for k in list(rung) if k == a.rule_id or k.startswith("%s:" % a.rule_id)]
    for k in gone:
        del rung[k]
    _write(a.state, state)
    print("Reset %s." % a.rule_id if gone else "%s had not rung." % a.rule_id)
    return 0


def main(argv=None, environ=None, transport=None):
    environ = os.environ if environ is None else environ
    ap = argparse.ArgumentParser(description="KRX price and risk alerts with Telegram / Discord delivery.")
    ap.add_argument("--rules", default="trader/krx_alerts.json")
    ap.add_argument("--state", default="trader/state/krx_alerts.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--env", default=".env")
    ap.add_argument("--now", help="pin the clock, Seoul time: \"2026-12-09 10:12\"")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("clock")
    p = sub.add_parser("add")
    p.add_argument("--from-plan", action="store_true")
    p.add_argument("--qty", type=int, help="with --from-plan: shares held, for a loss-limit alert")
    p.add_argument("--symbol")
    p.add_argument("--exchange", default="KOSPI", choices=["KOSPI", "KOSDAQ", "kospi", "kosdaq"])
    p.add_argument("--stop", type=float)
    p.add_argument("--target", type=float)
    p.add_argument("--above", type=float)
    p.add_argument("--below", type=float)
    p.add_argument("--near-stop", type=float)
    p.add_argument("--ticks", type=int, default=DEFAULT_NEAR_TICKS)
    p.add_argument("--limit-near", type=float, help="percent from the day's price limit")
    p.add_argument("--pct", type=float)
    p.add_argument("--direction", choices=["up", "down"])
    p.add_argument("--phase", choices=sorted(PHASE_INDEX))
    p.add_argument("--at")
    p.add_argument("--label")
    p.add_argument("--before-close", action="store_true")
    p.add_argument("--date")
    p.add_argument("--rearm", action="store_true")
    p.add_argument("--id")
    c = sub.add_parser("check")
    c.add_argument("--offline", help="folder of saved yahoo-<code>.KS.json quotes")
    c.add_argument("--prices", help="read quotes from a prices.json instead of Yahoo")
    c.add_argument("--prices-out", default="trader/prices.json")
    c.add_argument("--no-send", action="store_true", help="format only; nothing goes to Telegram or Discord")
    c.add_argument("--no-write", action="store_true")
    sub.add_parser("channels")
    sub.add_parser("notify-test")
    sub.add_parser("list")
    r = sub.add_parser("reset")
    r.add_argument("rule_id")
    a = ap.parse_args(argv)
    cmds = {"clock": cmd_clock, "add": cmd_add, "check": cmd_check, "channels": cmd_channels,
            "notify-test": cmd_notify_test, "list": cmd_list, "reset": cmd_reset}
    if a.cmd not in cmds:
        ap.print_help()
        return 2
    try:
        return cmds[a.cmd](a, environ, transport)
    except AlertError as e:
        print("krx_alerts: " + str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
