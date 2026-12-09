#!/usr/bin/env python3
"""KRX (KOSPI / KOSDAQ) Entry Timer for trader-entry: watches a setup bar by
bar on the Seoul session and says the moment to get in. Standard library only,
Python 3.8+. entry.py (US) is untouched; this is the Korean side. Long side
only. It never places an order.

    python3 krx_entry.py check 005930                         # 15-minute opening range, 5-minute bars
    python3 krx_entry.py check 005930 --now "2026-12-09 09:35" --offline DIR
    python3 krx_entry.py check 035720 --exchange KOSDAQ --setup level --level 52000
    python3 krx_entry.py check 005930 --interval 1m --min-volume-x 1.0 --write
    python3 krx_entry.py watchlist                            # every hit in trader/watchlist.json

The clock (Seoul, KST = UTC+9, no daylight saving), from trader-budget/krx_utils.py:
  08:30-09:00  opening single-price auction (동시호가): no bars, no entries
  09:00-09:05  OPEN_NOISE: right after the auction, wide and jumpy. Bars here
               build the opening range but never trigger: a bar must START at
               09:05 or later to count as an entry
  09:05-14:50  ACTIVE_ENTRY: the only window a trigger can happen in. The
               trigger bar must CLOSE before 14:50 (at 14:50 new entries stop)
  14:50-15:20  LATE_NO_ENTRY / FORCE_FLATTEN (15:15): no new entries
  15:20-15:30  closing single-price auction: those bars are dropped
  On a late-open day (the first trading day of a year opens 10:00, the
  college-entrance exam day runs 10:00-16:30) every time moves with the open
  or the close. "no_entries_before" / "no_entries_after" in trader/config.json
  can only make the window narrower, never wider.

Setups (long only):
  orb    the high and low of the first --or-minutes (default 15: the 09:00,
         09:05 and 09:10 five-minute bars). Triggers on the first COMPLETED
         bar after the range that CLOSES above the range high.
  level  the first completed bar in the entry window that closes above --level.
  --min-volume-x X  the trigger bar also needs X times the range bars' average
         volume. The 09:00 bar carries the opening auction's volume, so 1.0 is
         already strict.

Prices are whole won. The trigger's limit price is its close snapped UP to the
KRX tick (krx_utils.snap_to_krx_tick(.., "buy")), the same rule trader-budget
and trader-exit use; the stop and the target (rounded DOWN) are trader-exit's
job, not this one's.

Data: Yahoo's free chart JSON for 005930.KS / 035720.KQ (unofficial, can lag).
--offline PATH reads a saved chart JSON (.json or .json.gz), or a folder with
<CODE>.KS.json / <CODE>.KQ.json / <CODE>.json. Without --now, an offline file
is read as of its own time (meta.regularMarketTime).

trader/entry.json (with --write) is the contract trader-exit reads: market
"KRX", exchange, symbol, date, status, time (KST), bar_index, price (won, on
the tick), interval, opening_range.

Exit codes: check 0 = triggered, 1 = anything else or an error. watchlist 0
when at least one symbol triggered.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
INTERVALS = {"1m": 60, "5m": 300}
SETTLE = 60                  # seconds a closed bar may wait for Yahoo's data to catch up
CLOSING_AUCTION_MINUTES = 10  # 15:20-15:30 closing single-price auction
DEFAULTS = {"no_entries_before": "09:05", "no_entries_after": "14:50"}
NORMAL_OPEN = datetime.time(9, 0)
NORMAL_CLOSE = datetime.time(15, 30)
EPOCH = datetime.datetime(1970, 1, 1)
CAUTION_FLAGS = {"vi", "caution", "overheated", "alert", "margin100", "near_upper", "near_lower"}


def _load(folder, name, alias):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("krx_entry: needs %s/%s.py next to this skill: copy every trader-* folder together"
                         % (folder, name))
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


krx = _load("trader-budget", "krx_utils", "trader_krx_utils")
us = _load("trader-entry", "entry", "trader_entry_us")   # Yahoo fetch and chart parsing, shared

EntryError = us.EntryError


# ---------------------------------------------------------------- time

def utc_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts))


def ts_of(utc):
    return int((utc.replace(tzinfo=None) - EPOCH).total_seconds())


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def parse_now(text):
    """--now -> naive UTC. A time without an offset is Seoul time."""
    try:
        return krx.parse_now_kst(text)
    except ValueError:
        raise EntryError('--now wants a Seoul time like "2026-12-09 09:35" (or ...Z for UTC)')


def parse_hhmm(text, what):
    try:
        return us.parse_hhmm(text, what)
    except EntryError:
        raise EntryError("%s wants a Seoul time like 14:50, not %r" % (what, text))


def _shift(day, t, delta):
    return datetime.datetime.combine(day, t) + delta


def entry_window(day, session, cfg):
    """(first bar start allowed, entries stop at) as datetimes for a session.

    The phase bounds of krx_utils (09:05 and 14:50 on a normal day) are the
    widest window. The config's times move with a late open or close and can
    only narrow it."""
    o, active, late, _flat, c = krx.phase_bounds(session)
    open_delta = _shift(day, o, datetime.timedelta(0)) - datetime.datetime.combine(day, NORMAL_OPEN)
    close_delta = _shift(day, c, datetime.timedelta(0)) - datetime.datetime.combine(day, NORMAL_CLOSE)
    before = _shift(day, parse_hhmm(cfg["no_entries_before"], "no_entries_before"), open_delta)
    after = _shift(day, parse_hhmm(cfg["no_entries_after"], "no_entries_after"), close_delta)
    lo, hi = datetime.datetime.combine(day, active), datetime.datetime.combine(day, late)
    return max(before, lo), min(after, hi)


# ---------------------------------------------------------------- data

def read_config(path):
    cfg = dict(DEFAULTS)
    cfg.update({"exchange": None, "krx_holidays": []})
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except ValueError as e:
            raise EntryError("%s is not valid JSON: %s" % (path, e))
        for k in DEFAULTS:
            if doc.get(k):
                cfg[k] = doc[k]
        cfg["exchange"] = doc.get("exchange")
        cfg["krx_holidays"] = doc.get("krx_holidays") or []
    for k in DEFAULTS:
        parse_hhmm(cfg[k], k)
    try:
        krx.normalize_holidays(cfg["krx_holidays"])
    except ValueError as e:
        raise EntryError(str(e))
    return cfg


def offline_file(path, code, ysym):
    if os.path.isdir(path):
        for name in (ysym, code):
            for ext in (".json", ".json.gz"):
                p = os.path.join(path, name + ext)
                if os.path.exists(p):
                    return p
        raise EntryError("no offline file for %s in %s (want %s.json)" % (code, path, ysym))
    if not os.path.exists(path):
        raise EntryError("no offline file %s" % path)
    return path


def get_chart(code, exchange, interval, day=None, offline=None, today=None):
    """One KRX stock's bars from Yahoo (.KS / .KQ) or a saved file."""
    ysym = krx.yahoo_symbol(code, exchange)
    if offline:
        f = offline_file(offline, code, ysym)
        try:
            text = us.read_text(f)
        except (OSError, ValueError) as e:
            raise EntryError("could not read %s: %s" % (f, e))
    else:
        today = today or krx.to_kst(us.utc_now()).date()
        text = us.yahoo_get(us.chart_path(ysym, us.chart_range(day or today, today, interval), interval))
    ch = us.parse_chart(text, ysym)
    if ch["symbol"] != ysym:
        raise EntryError("the chart file holds %s, not %s" % (ch["symbol"], ysym))
    gran = ch["meta"].get("dataGranularity")
    if gran and gran != interval:
        raise EntryError("%s has %s bars, not %s: use --interval %s" % (code, gran, interval, gran))
    ch["code"], ch["exchange"] = code, exchange
    return ch


def wonint(x):
    """A Yahoo price as whole won (KRX prices have no fraction)."""
    return int(round(float(x)))


# ---------------------------------------------------------------- the rule

def evaluate(chart, now_utc, setup="orb", or_minutes=15, interval="5m", level=None, min_volume_x=None, cfg=None):
    """Pure function: the KRX setup's status at now_utc from one session's bars."""
    cfg = cfg or read_config(None)
    if interval not in INTERVALS:
        raise EntryError("--interval is 5m or 1m")
    step = INTERVALS[interval]
    if or_minutes <= 0 or (or_minutes * 60) % step:
        raise EntryError("--or-minutes must be a whole number of %s bars" % interval)
    if setup not in ("orb", "level"):
        raise EntryError("--setup is orb or level")
    if setup == "level" and (level is None or float(level) <= 0):
        raise EntryError("--setup level needs --level PRICE in won (for example a 20-day high)")
    holidays = cfg.get("krx_holidays") or ()
    n_or = or_minutes * 60 // step
    local = krx.to_kst(now_utc)
    day = local.date()
    phase = krx.check_krx_market_phase(local, holidays)
    res = {"market": "KRX", "symbol": chart["code"], "exchange": chart["exchange"], "yahoo_symbol": chart["symbol"],
           "setup": setup, "side": "buy", "date": day.isoformat(), "interval": interval, "or_minutes": or_minutes,
           "now": local.strftime("%Y-%m-%d %H:%M:%S"), "status": "waiting", "phase": "", "reason": "",
           "market_phase": phase["phase"], "market_phase_reason": phase["reason"],
           "new_entries_allowed_now": phase["new_entries_allowed"], "opening_range": None, "level": None,
           "trigger": None, "actionable": False, "last": None, "forming": None, "min_volume_x": min_volume_x,
           "noise_skipped": [], "late_skipped": [], "auction_bars_dropped": 0,
           "prev_close": chart.get("prev_close"), "calendar_known": krx.calendar_covers(day.year, holidays),
           "_bars": []}
    dt = chart.get("data_time")
    res["data_time"] = krx.to_kst(utc_of(dt)).strftime("%Y-%m-%d %H:%M:%S") if dt else None
    sess = krx.krx_session(day, holidays)
    if sess is None:
        res.update(status="no-data", phase="closed",
                   reason="KRX is closed today (%s)" % krx.krx_trading_day(day, holidays)[1])
        return res
    o, active, late, flat, c = krx.phase_bounds(sess)
    open_dt, close_dt = datetime.datetime.combine(day, o), datetime.datetime.combine(day, c)
    noise_end = datetime.datetime.combine(day, active)
    auction_dt = close_dt - datetime.timedelta(minutes=CLOSING_AUCTION_MINUTES)
    first_ok, cutoff = entry_window(day, sess, cfg)
    or_end = open_dt + datetime.timedelta(minutes=or_minutes)
    res.update(opens=hm(o), closes=hm(c), session_note=sess[2] or None, noise_until=hm(active),
               no_entries_before=hm(first_ok), no_entries_after=hm(cutoff), closing_auction=hm(auction_dt),
               flatten_at=hm(flat))

    by_slot = {}
    for b in chart["bars"]:
        if b["t"] % step:
            continue                          # Yahoo's live tick is not a bar
        st = krx.to_kst(utc_of(b["t"]))
        if st.date() != day or not (open_dt <= st < close_dt):
            continue
        if st >= auction_dt:
            res["auction_bars_dropped"] += 1   # the closing single-price auction is not continuous trading
            continue
        slot = int((st - open_dt).total_seconds()) // step
        by_slot[slot] = dict(b, st=st, end=st + datetime.timedelta(seconds=step), slot=slot)
    bars, pending = [], None
    now_ts = ts_of(now_utc)
    top = max(by_slot) if by_slot else -1
    for slot in sorted(by_slot):
        b = by_slot[slot]
        end_ts = b["t"] + step
        if end_ts <= now_ts:
            if dt is None or dt >= end_ts or slot < top or now_ts >= end_ts + SETTLE:
                bars.append(b)
            else:
                pending = b
                res["forming"] = {"bar_start": hm(b["st"]), "closes": hm(b["end"]), "price": wonint(b["c"])}
                res["lag_note"] = ("Yahoo's last trade is %s, before the %s bar's close: it counts once Yahoo "
                                   "catches up (a minute at most)" % (
                                       krx.to_kst(utc_of(dt)).strftime("%H:%M:%S"), hm(b["st"])))
        elif b["st"] <= local:
            res["forming"] = {"bar_start": hm(b["st"]), "closes": hm(b["end"]), "price": wonint(b["c"])}
    res["_bars"] = bars
    res["bars_closed"] = len(bars)

    if local < open_dt:
        res.update(phase="pre-open", reason="KRX opens at %s (the 08:30 auction sets the open); entries from %s"
                   % (hm(o), hm(first_ok)))
        return res

    or_bars = [b for b in bars if b["slot"] < n_or]
    avg_vol = (sum(b["v"] for b in or_bars) / float(len(or_bars))) if or_bars else None
    if or_bars:
        res["opening_range"] = {"high": wonint(max(b["h"] for b in or_bars)),
                                "low": wonint(min(b["l"] for b in or_bars)),
                                "minutes": or_minutes, "bars": len(or_bars), "of": n_or,
                                "complete": local >= or_end, "avg_volume": int(round(avg_vol))}
    if setup == "orb":
        if local < or_end:
            res.update(phase="open-noise" if local < noise_end else "forming",
                       reason="%d of %d range bars closed; the range is set at %s%s" % (
                           len(or_bars), n_or, hm(or_end),
                           "; %s-%s is the open's noise, no entries" % (hm(o), hm(active)) if local < noise_end else ""))
            return res
        if not or_bars:
            res.update(status="no-data", phase="open", reason="Yahoo sent no bars for the opening range")
            return res
        lvl = max(b["h"] for b in or_bars)
    else:
        lvl = float(level)
    res["level"] = wonint(lvl) if float(lvl) == int(lvl) else float(lvl)

    first_slot = n_or if setup == "orb" else 0
    trig, thin = None, []
    for b in bars:
        if b["slot"] < first_slot:
            continue
        above = b["c"] > lvl
        if b["st"] < first_ok:
            if above:
                res["noise_skipped"].append(hm(b["st"]))
            continue
        if b["end"] >= cutoff:
            if above:
                res["late_skipped"].append(hm(b["st"]))
            continue
        if above:
            vx = (b["v"] / avg_vol) if avg_vol else None
            if min_volume_x and (vx is None or vx < min_volume_x):
                thin.append(b)
                continue
            trig = b
            break
    last = bars[-1] if bars else None
    if last:
        res["last"] = {"bar_start": hm(last["st"]), "close": wonint(last["c"]),
                       "vs_level_pct": us.r2(100.0 * (last["c"] / lvl - 1))}

    if trig:
        vx = (trig["v"] / avg_vol) if avg_vol else None
        limit = krx.snap_to_krx_tick(trig["c"], "buy")
        res.update(status="triggered", phase="open" if local < close_dt else "after-close",
                   reason="the %s bar closed above %s" % (hm(trig["st"]),
                                                          "the range high" if setup == "orb" else "the level"))
        res["trigger"] = {"time": hm(trig["end"]), "bar_start": hm(trig["st"]), "bar_index": trig["slot"],
                          "close": wonint(trig["c"]) if float(trig["c"]) == int(trig["c"]) else float(trig["c"]),
                          "price": limit, "tick": krx.get_krx_tick_size(limit),
                          "on_tick": krx.is_on_tick(trig["c"]), "volume": trig["v"], "volume_x": us.r2(vx),
                          "pct_over": us.r2(100.0 * (trig["c"] / lvl - 1))}
        res["minutes_since"] = int((local - trig["end"]).total_seconds() // 60)
        res["actionable"] = bool(phase["new_entries_allowed"] and local < cutoff
                                 and res["minutes_since"] <= step // 60)
        if dt and utc_of(dt) < krx.kst_to_utc(trig["end"]):
            res["data_note"] = ("Yahoo's last trade is %s, before this bar closed: its close can still move a tick"
                                % krx.to_kst(utc_of(dt)).strftime("%H:%M:%S"))
        return res
    if not bars:
        res.update(status="no-data", phase="open", reason="Yahoo sent no bars for %s yet" % day.isoformat())
        return res
    what = ("close above the range high %s" % krx.won(lvl) if setup == "orb"
            else "close above %s" % krx.won(lvl))
    if local >= cutoff and not (pending and pending["end"] < cutoff):
        res.update(status="expired", phase="after-close" if local >= close_dt else "after-cutoff",
                   reason="no %s by %s, the last time for a new entry%s" % (
                       what, hm(cutoff), " (%s)" % sess[2] if sess[2] else ""))
        return res
    if local < noise_end:
        res["phase"] = "open-noise"
    else:
        res["phase"] = "open"
    if last["c"] > lvl and last in thin:
        res["reason"] = "the %s bar closed above at %s but on %.2fx the range's volume, under your %.2fx" % (
            hm(last["st"]), krx.won(last["c"]), last["v"] / avg_vol if avg_vol else 0, min_volume_x)
    elif last["c"] > lvl and last["st"] < first_ok:
        res["reason"] = ("the %s bar closed above at %s, but it is in the %s-%s open noise: it does not count; "
                         "entries from bars starting %s" % (hm(last["st"]), krx.won(last["c"]), hm(o), hm(active),
                                                           hm(first_ok)))
    else:
        gap = lvl - last["c"]
        res["reason"] = "last close %s (%s bar), %s %s %s (%+.2f%%)" % (
            krx.won(last["c"]), hm(last["st"]), krx.won(abs(gap)), "under" if gap >= 0 else "over",
            "the range high %s" % krx.won(lvl) if setup == "orb" else "the level %s" % krx.won(lvl),
            100.0 * (last["c"] / lvl - 1))
    return res


def public(res):
    return {k: v for k, v in res.items() if not k.startswith("_")}


def entry_doc(res, now_utc):
    """trader/entry.json in the shape trader-exit's KRX plan reads."""
    t = res.get("trigger") or {}
    orr = res.get("opening_range")
    return {"created_by": "trader-entry", "market": "KRX", "exchange": res["exchange"], "currency": "KRW",
            "symbol": res["symbol"], "yahoo_symbol": res["yahoo_symbol"], "setup": res["setup"], "side": "buy",
            "date": res["date"], "status": res["status"], "time": t.get("time"), "bar_start": t.get("bar_start"),
            "bar_index": t.get("bar_index"), "price": t.get("price"), "close": t.get("close"),
            "level": res.get("level"), "interval": res["interval"], "timezone": "Asia/Seoul",
            "opening_range": {"high": orr["high"], "low": orr["low"], "minutes": orr["minutes"]} if orr else None,
            "actionable": res.get("actionable", False), "market_phase": res.get("market_phase"),
            "flags": res.get("flags") or [], "source": "yahoo", "checked_at": us.iso(now_utc),
            "reason": res.get("reason")}


# ---------------------------------------------------------------- words

LABEL = {"triggered": "TRIGGERED", "waiting": "WAITING", "expired": "EXPIRED", "no-data": "NO DATA"}
PHASE_LABEL = {"pre-open": "NOT OPEN YET", "forming": "RANGE FORMING", "open-noise": "OPEN NOISE",
               "closed": "MARKET CLOSED"}


def describe(res):
    when = datetime.datetime.strptime(res["now"], "%Y-%m-%d %H:%M:%S")
    bars = "5-minute" if res["interval"] == "5m" else "1-minute"
    setup = ("opening-range breakout (%d-minute range)" % res["or_minutes"] if res["setup"] == "orb"
             else "close above %s" % krx.won(res["level"]) if res["level"] is not None else "close above a level")
    out = ["%s (%s)  %s %s KST  %s on %s bars (Yahoo %s, free, can lag)" % (
        res["symbol"], res["exchange"], when.strftime("%a %Y-%m-%d"), when.strftime("%H:%M"), setup, bars,
        res["yahoo_symbol"])]
    out.append("Market phase: %s (%s)." % (res["market_phase"], res["market_phase_reason"]))
    if res.get("opens"):
        out.append("Entry window: bars starting %s or later that close before %s. %s-%s is the open's noise "
                   "(no entries); %s-%s is the closing auction." % (
                       res["no_entries_before"], res["no_entries_after"], res["opens"], res["noise_until"],
                       res["closing_auction"], res["closes"]))
    orr = res.get("opening_range")
    if orr:
        start = datetime.datetime.strptime(res["opens"], "%H:%M")
        end = start + datetime.timedelta(minutes=orr["minutes"])
        out.append("Opening range %s-%s: high %s, low %s (%d of %d bars%s)." % (
            hm(start), hm(end), krx.won(orr["high"]), krx.won(orr["low"]), orr["bars"], orr["of"],
            "" if orr["complete"] else ", still forming"))
    for f in res.get("flags") or []:
        if f in CAUTION_FLAGS:
            out.append("CAUTION from the scanner: %s." % f + (" A VI auction may be running: no entry until it ends."
                                                              if f == "vi" else ""))
    if res.get("noise_skipped"):
        out.append("Ignored (open noise): the %s bar%s closed above the level before %s." % (
            ", ".join(res["noise_skipped"]), "s" if len(res["noise_skipped"]) > 1 else "", res["no_entries_before"]))
    t = res.get("trigger")
    if t:
        out.append("TRIGGERED %s KST at %s: the %s bar (bar %d) closed above %s %s (%+.2f%%%s)." % (
            t["time"], krx.won(t["price"]), t["bar_start"], t["bar_index"],
            "the range high" if res["setup"] == "orb" else "the level", krx.won(res["level"]), t["pct_over"],
            (", %.2fx the range's volume" % t["volume_x"]) if res.get("min_volume_x") and t.get("volume_x") else ""))
        if not t["on_tick"]:
            out.append("Yahoo's close %s is off the KRX tick: the limit price rounds UP to %s (%d won tick)." % (
                t["close"], krx.won(t["price"]), t["tick"]))
        if res.get("data_note"):
            out.append(res["data_note"] + ".")
        if res["actionable"]:
            out.append("This is the moment to get in, if you take the trade. Nothing was placed.")
        elif not res["new_entries_allowed_now"]:
            out.append("New entries are closed now (%s): do NOT enter on this signal; it is a record of "
                       "the day. Nothing was placed." % res["market_phase"])
        else:
            out.append("That was %d minutes ago; the last close is %s. A late entry is a different trade. "
                       "Nothing was placed." % (res["minutes_since"], krx.won(res["last"]["close"])))
        if res["new_entries_allowed_now"]:
            out.append("Next: set the stop and target BEFORE you buy: /trader-exit "
                       "(exit.py plan --from trader/entry.json; stop and target round DOWN to the tick).")
    else:
        out.append("%s  %s." % (PHASE_LABEL.get(res["phase"]) or LABEL.get(res["status"], res["status"].upper()),
                                res["reason"]))
        if res.get("late_skipped"):
            out.append("Too late to count: the %s bar closed above at or after %s." % (
                ", ".join(res["late_skipped"]), res["no_entries_after"]))
        f = res.get("forming")
        if res.get("lag_note") and res["status"] == "waiting":
            out.append(res["lag_note"] + ".")
        elif f and res["status"] == "waiting" and res["phase"] in ("open", "forming", "open-noise"):
            out.append("The %s bar is still forming (%s so far, closes %s); it does not count until it closes." % (
                f["bar_start"], krx.won(f["price"]), f["closes"]))
        if res["status"] == "expired":
            out.append("No entry on this setup today. Nothing was placed.")
    if not res.get("calendar_known"):
        out.append("The KRX holiday list does not cover %s: check krx.co.kr (krx_holidays in the config)."
                   % res["date"][:4])
    return out


# ---------------------------------------------------------------- commands

def _exchange(a, cfg, hint=None):
    ex = str(a.exchange or hint or cfg.get("exchange") or "KOSPI").upper()
    if ex not in ("KOSPI", "KOSDAQ"):
        raise EntryError("--exchange is KOSPI or KOSDAQ, not %r" % ex)
    return ex


def check_one(a, cfg, code, exchange, flags=()):
    code = str(code).strip().upper()
    if not krx.is_krx_code(code):
        raise EntryError("%s is not a KRX code: use the six-character short code, like 005930" % code)
    now = parse_now(a.now) if a.now else None
    day = krx.to_kst(now).date() if now else None
    chart = get_chart(code, exchange, a.interval, day, a.offline)
    if now is None:
        now = utc_of(chart["data_time"]) if (a.offline and chart.get("data_time")) else parse_now(None)
    res = evaluate(chart, now, a.setup, a.or_minutes, a.interval, a.level, a.min_volume_x, cfg)
    res["flags"] = list(flags or [])
    return res, now


def cmd_check(a):
    cfg = read_config(a.config)
    res, now = check_one(a, cfg, a.symbol, _exchange(a, cfg))
    if a.write:
        us.write_json(a.write, entry_doc(res, now))
    if a.json:
        print(json.dumps(public(res), indent=2, ensure_ascii=False))
    else:
        print("\n".join(describe(res)))
        if a.write:
            print("Wrote %s." % a.write)
    return 0 if res["status"] == "triggered" else 1


def cmd_watchlist(a):
    cfg = read_config(a.config)
    try:
        with open(a.watchlist, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise EntryError("could not read %s (run /trader-scanner krx_scan.py first): %s" % (a.watchlist, e))
    hits = doc.get("hits") or []
    rows, any_trig = [], False
    for h in hits:
        code = str(h.get("symbol") or "").strip().upper()
        try:
            res, _ = check_one(a, cfg, code, _exchange(a, cfg, h.get("exchange")), h.get("flags") or [])
        except EntryError as e:
            rows.append({"symbol": code, "status": "error", "reason": str(e)})
            continue
        any_trig = any_trig or res["status"] == "triggered"
        rows.append(public(res))
    if a.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        print("KRX watchlist: %d symbol%s from %s" % (len(hits), "" if len(hits) == 1 else "s", a.watchlist))
        for r in rows:
            t = r.get("trigger")
            caution = [f for f in (r.get("flags") or []) if f in CAUTION_FLAGS]
            print("  %-7s %-10s %s%s" % (
                r["symbol"], LABEL.get(r["status"], r["status"].upper()),
                ("%s KST at %s%s" % (t["time"], krx.won(t["price"]), "" if r.get("actionable") else " (not actionable now)")
                 if t else r.get("reason", "")),
                ("  CAUTION: " + ", ".join(caution)) if caution else ""))
        print("A signal is information, not an order. Nothing was placed.")
    return 0 if any_trig else 1


def main(argv=None):
    p = argparse.ArgumentParser(description="KRX Entry Timer (long only, never places an order)")
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--setup", choices=["orb", "level"], default="orb")
        sp.add_argument("--or-minutes", type=int, default=15, help="opening range length (default 15)")
        sp.add_argument("--interval", choices=["5m", "1m"], default="5m")
        sp.add_argument("--level", type=float, help="the price in won to close above (--setup level)")
        sp.add_argument("--min-volume-x", type=float, help="trigger bar volume vs the range bars' average")
        sp.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only")
        sp.add_argument("--exchange", type=str.upper, help="KOSPI or KOSDAQ (default: config, else KOSPI)")
        sp.add_argument("--now", help='pretend it is this Seoul time, e.g. "2026-12-09 09:35"')
        sp.add_argument("--offline", metavar="PATH", help="saved Yahoo chart JSON or a folder of them")
        sp.add_argument("--config", default="trader/config.json")
        sp.add_argument("--json", action="store_true")

    c = sub.add_parser("check", help="the setup's status now")
    c.add_argument("symbol")
    common(c)
    c.add_argument("--write", nargs="?", const="trader/entry.json", metavar="PATH",
                   help="also write trader/entry.json for trader-exit")
    w = sub.add_parser("watchlist", help="check every hit in trader/watchlist.json")
    common(w)
    w.add_argument("--watchlist", default="trader/watchlist.json")
    a = p.parse_args(argv)
    if not a.cmd:
        p.print_help()
        return 1
    if a.side in ("sell", "short"):
        print("krx_entry: long side only. A short entry is not planned here.", file=sys.stderr)
        return 1
    try:
        return cmd_check(a) if a.cmd == "check" else cmd_watchlist(a)
    except EntryError as e:
        print("krx_entry: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
