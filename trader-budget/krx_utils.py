#!/usr/bin/env python3
"""KRX (KOSPI / KOSDAQ) helpers shared by the day-trading skills. Standard
library only, Python 3.8+, no network, no clock: every function is pure and
deterministic, so the same inputs give the same won on any machine.

It lives in trader-budget/ because the repo root is fixed (tests/test_repo.py);
trader-exit, trader-risk and trader-timemachine load it from ../trader-budget/
(copy the trader-* folders together, as the README says).

  tick size     get_krx_tick_size(price), snap_to_krx_tick(price, side), is_on_tick(price)
                One table for KOSPI and KOSDAQ (since 2023-01-25):
                  under   2,000 won      1      under  50,000 won    50
                  under   5,000 won      5      under 200,000 won   100
                  under  20,000 won     10      under 500,000 won   500
                                                500,000 won and up  1,000
                side "buy" (a limit buy) rounds UP to the next tick, "stop" and
                "target" round DOWN. A stop rounded down sits further from a long
                entry (more room, never less); a target rounded down is reached
                sooner and never overstates the reward.

  costs         calc_krx_round_trip_cost(buy, sell, qty, market, fee_rate)
                broker fee on the buy and on the sell, the securities transaction
                tax on the sell (KOSPI 0.05 % tax + 0.15 % rural special tax =
                0.20 %, KOSDAQ 0.20 %, KONEX 0.10 %, rates from 2026-01-01),
                each truncated to the won (Korean brokers floor, never round up).

  market phase  check_krx_market_phase(now_kst)
                PRE_MARKET  before 09:00                  no entries
                OPEN_NOISE  09:00 to 09:05                no entries (the open's noise)
                ACTIVE_ENTRY 09:05 to 14:50               entries allowed
                LATE_NO_ENTRY 14:50 to 15:15              no entries
                FORCE_FLATTEN 15:15 to 15:30              flatten every day trade
                CLOSED      15:30 on, weekends, KRX holidays
                On a late-open day (the first trading day of the year opens at
                10:00, the college-entrance exam day runs 10:00 to 16:30) every
                boundary moves with the open or the close.

Korea has no daylight saving time: KST is always UTC+9.
"""

import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

KST = datetime.timezone(datetime.timedelta(hours=9), "KST")

# (upper bound, exclusive, tick) in won; the last row has no upper bound
TICK_TABLE = (
    (2000, 1),
    (5000, 5),
    (20000, 10),
    (50000, 50),
    (200000, 100),
    (500000, 500),
    (None, 1000),
)
SNAP_SIDES = {"buy": "up", "stop": "down", "target": "down"}

# Sell-side securities transaction tax, rural special tax included, from 2026-01-01.
TAX_RATES = {"KOSPI": Decimal("0.0020"), "KOSDAQ": Decimal("0.0020"), "KONEX": Decimal("0.0010")}
DEFAULT_FEE_RATE = 0.00015      # 0.015 % a side, a common online brokerage rate; set yours in the config

OPEN = datetime.time(9, 0)
CLOSE = datetime.time(15, 30)
NOISE_MINUTES = 5               # OPEN_NOISE: open to open + 5
LATE_MINUTES_BEFORE_CLOSE = 40  # LATE_NO_ENTRY from close - 40 (14:50)
FLATTEN_MINUTES_BEFORE_CLOSE = 15  # FORCE_FLATTEN from close - 15 (15:15)

# KRX closed days (weekends aside). Source: KRX market-holiday notices, 17 days in
# 2026, including the 2026-06-03 local election and Constitution Day (07-17),
# a public holiday again from 2026. Add closures announced later, and every
# year after 2026 (KRX publishes each year's list in December), with
# "krx_holidays" in trader/config.json; normalize_holidays() reads any of:
#   ["2027-01-01", "2027-02-08"]
#   [{"date": "2027-01-01", "name": "New Year's Day"}, ...]
#   {"2027-01-01": "New Year's Day", ...}
# A year counts as covered (no "check krx.co.kr" warning) once it has a date there.
KRX_HOLIDAYS = {
    "2026-01-01": "New Year's Day",
    "2026-02-16": "Seollal",
    "2026-02-17": "Seollal",
    "2026-02-18": "Seollal",
    "2026-03-02": "Independence Movement Day (substitute)",
    "2026-05-01": "Labour Day",
    "2026-05-05": "Children's Day",
    "2026-05-25": "Buddha's Birthday (substitute)",
    "2026-06-03": "local election day",
    "2026-07-17": "Constitution Day",
    "2026-08-17": "Liberation Day (substitute)",
    "2026-09-24": "Chuseok",
    "2026-09-25": "Chuseok",
    "2026-10-05": "National Foundation Day (substitute)",
    "2026-10-09": "Hangul Day",
    "2026-12-25": "Christmas Day",
    "2026-12-31": "year-end closing",
}
CALENDAR_YEARS = (2026,)
# The college-entrance exam (suneung): the market opens and closes an hour late.
LATE_SESSIONS = {"2026-11-19": (datetime.time(10, 0), datetime.time(16, 30), "college entrance exam day")}
NEW_YEAR_OPEN = datetime.time(10, 0)   # the first trading day of a year opens at 10:00

PHASES = ("PRE_MARKET", "OPEN_NOISE", "ACTIVE_ENTRY", "LATE_NO_ENTRY", "FORCE_FLATTEN", "CLOSED")


# ---------------------------------------------------------------- numbers

def _dec(x, what="price"):
    if isinstance(x, bool):
        raise ValueError("%s must be a number, got %r" % (what, x))
    if isinstance(x, Decimal):
        d = x
    elif isinstance(x, float):
        d = Decimal(repr(x))
    elif isinstance(x, int):
        d = Decimal(x)
    else:
        try:
            d = Decimal(str(x).strip().replace(",", ""))
        except Exception:
            raise ValueError("%s must be a number, got %r" % (what, x))
    if not d.is_finite():
        raise ValueError("%s must be a finite number, got %r" % (what, x))
    return d


def _won(d):
    """Truncate to the won (toward zero for the positive amounts used here)."""
    return int(d.to_integral_value(rounding=ROUND_FLOOR))


# ---------------------------------------------------------------- tick size

def get_krx_tick_size(price):
    """The KRX tick (won) for a price. Raises ValueError for a price at or under 0."""
    p = _dec(price)
    if p <= 0:
        raise ValueError("price must be above 0 won, got %r" % (price,))
    for bound, tick in TICK_TABLE:
        if bound is None or p < bound:
            return tick
    return TICK_TABLE[-1][1]


def snap_to_krx_tick(price, side):
    """A price on the KRX tick grid, as an int: up for "buy", down for "stop" and "target".

    The tick is the one for the price itself. Every band edge (2,000, 5,000 ...)
    is a multiple of the next band's tick, so a snap that crosses an edge still
    lands on a valid price: 1,999.5 buy -> 2,000, 49,951 buy -> 50,000."""
    s = str(side or "").strip().lower()
    if s not in SNAP_SIDES:
        raise ValueError("side must be buy, stop or target, got %r" % (side,))
    p = _dec(price)
    tick = Decimal(get_krx_tick_size(p))
    rounding = ROUND_CEILING if SNAP_SIDES[s] == "up" else ROUND_FLOOR
    snapped = int((p / tick).to_integral_value(rounding=rounding) * tick)
    if snapped <= 0:
        raise ValueError("%r snaps to %d won for %s" % (price, snapped, s))
    return snapped


def is_on_tick(price):
    """True when price is a whole won on its KRX tick."""
    p = _dec(price)
    if p <= 0 or p != p.to_integral_value():
        return False
    return int(p) % get_krx_tick_size(p) == 0


# ---------------------------------------------------------------- costs

def tax_rate_for(market, tax_rates=None):
    m = str(market or "").strip().upper()
    table = dict(TAX_RATES)
    for k, v in (tax_rates or {}).items():
        table[str(k).upper()] = _dec(v, "tax rate for %s" % k)
    if m not in table:
        raise ValueError("market must be one of %s, got %r" % (", ".join(sorted(table)), market))
    return table[m]


def calc_krx_round_trip_cost(buy_price, sell_price, qty, market="KOSPI", fee_rate=DEFAULT_FEE_RATE,
                             stop_price=None, tax_rates=None):
    """One long round trip in won: buy qty at buy_price, sell at sell_price.

    Each fee is floor(amount x fee_rate) per side; the tax is floor(sell amount
    x the market's rate). net_pnl = sell - buy - every cost.

    stop_price (optional) gives the risk: the net loss if the same qty is sold at
    the stop, costs included. net_r_multiple = net_pnl / that loss, so a 1R
    target before costs is less than 1R after them. Without a stop it is None.
    tax_rates overrides the table, e.g. {"KOSPI": 0.0015}."""
    if isinstance(qty, bool) or int(qty) != qty or int(qty) <= 0:
        raise ValueError("qty must be a whole number of shares above 0, got %r" % (qty,))
    qty = int(qty)
    buy, sell = _dec(buy_price, "buy_price"), _dec(sell_price, "sell_price")
    if buy <= 0 or sell <= 0:
        raise ValueError("prices must be above 0 won")
    fee = _dec(fee_rate, "fee_rate")
    if fee < 0 or fee >= 1:
        raise ValueError("fee_rate must be a fraction like 0.00015, got %r" % (fee_rate,))
    tax = tax_rate_for(market, tax_rates)

    def leg(sell_px):
        buy_amount = _won(buy * qty)
        sell_amount = _won(sell_px * qty)
        buy_fee = _won(buy_amount * fee)
        sell_fee = _won(sell_amount * fee)
        sell_tax = _won(sell_amount * tax)
        total = buy_fee + sell_fee + sell_tax
        return {"buy_amount": buy_amount, "sell_amount": sell_amount, "buy_fee": buy_fee, "sell_fee": sell_fee,
                "sell_tax": sell_tax, "total_cost": total, "gross_pnl": sell_amount - buy_amount,
                "net_pnl": sell_amount - buy_amount - total}

    out = leg(sell)
    out.update({"market": str(market).upper(), "qty": qty, "fee_rate": float(fee), "tax_rate": float(tax),
                "risk_krw": None, "gross_r_multiple": None, "net_r_multiple": None})
    if stop_price is not None:
        stop = _dec(stop_price, "stop_price")
        if not 0 < stop < buy:
            raise ValueError("a long's stop must be above 0 and below the buy price")
        at_stop = leg(stop)
        risk = -at_stop["net_pnl"]
        gross_risk = -at_stop["gross_pnl"]
        out["risk_krw"] = risk
        out["stop_cost"] = at_stop["total_cost"]
        out["gross_r_multiple"] = round(out["gross_pnl"] / float(gross_risk), 4)
        out["net_r_multiple"] = round(out["net_pnl"] / float(risk), 4)
    return out


def max_qty_for_loss(entry, stop, max_loss, market="KOSPI", fee_rate=DEFAULT_FEE_RATE, tax_rates=None):
    """The most whole shares whose net loss at the stop (costs included) stays
    within max_loss won. 0 when even one share is over."""
    e, s, cap = _dec(entry, "entry"), _dec(stop, "stop"), _dec(max_loss, "max_loss")
    if not 0 < s < e:
        raise ValueError("a long's stop must be above 0 and below the entry")
    if cap <= 0:
        return 0
    q = _won(cap / (e - s))           # the gross bound; costs only make the loss bigger
    while q > 0:
        r = calc_krx_round_trip_cost(e, s, q, market, fee_rate, tax_rates=tax_rates)
        if -r["net_pnl"] <= cap:
            return q
        q -= 1
    return 0


def buy_cash_needed(price, qty, fee_rate=DEFAULT_FEE_RATE):
    """Won the buy takes from cash: amount plus the buy fee."""
    amount = _won(_dec(price) * int(qty))
    return amount + _won(amount * _dec(fee_rate, "fee_rate"))


# ---------------------------------------------------------------- time (KST = UTC+9, no DST)

def to_kst(utc_naive):
    """Naive UTC -> naive KST wall clock."""
    return utc_naive.replace(tzinfo=None) + datetime.timedelta(hours=9)


def kst_to_utc(local_naive):
    return local_naive.replace(tzinfo=None) - datetime.timedelta(hours=9)


def parse_now_kst(text, now_utc=None):
    """--now text -> naive UTC. A time without an offset is Seoul time (KST).
    None or "" -> now_utc (or the real clock)."""
    if not text:
        if now_utc is not None:
            return now_utc
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = str(text).strip()
    if t.upper().endswith(" KST"):
        t = t[:-4].strip()
    t = t.replace("Z", "+00:00")
    dt = datetime.datetime.fromisoformat(t)     # ValueError for the caller to word
    if dt.tzinfo is None:
        return kst_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def _as_kst(now_kst):
    if now_kst.tzinfo is not None:
        return now_kst.astimezone(KST).replace(tzinfo=None)
    return now_kst


def normalize_holidays(extra):
    """"krx_holidays" from the config -> {"YYYY-MM-DD": name}. Accepts a list of
    dates, a list of {"date", "name"} objects or a {date: name} object.
    Raises ValueError, naming the bad entry, for anything else."""
    if not extra:
        return {}
    if isinstance(extra, dict):
        rows = [(k, v) for k, v in extra.items()]
    elif isinstance(extra, (list, tuple, set)):
        rows = []
        for x in extra:
            if isinstance(x, dict):
                rows.append((x.get("date"), x.get("name")))
            else:
                rows.append((x, None))
    else:
        raise ValueError("krx_holidays must be a list of dates like \"2027-01-01\", got %r" % (extra,))
    out = {}
    for day, name in rows:
        try:
            iso = datetime.date.fromisoformat(str(day).strip()).isoformat()
        except (TypeError, ValueError):
            raise ValueError("krx_holidays: %r is not a date like \"2027-01-01\"" % (day,))
        out[iso] = str(name).strip() if name else "your krx_holidays list"
    return out


def krx_trading_day(d, extra_holidays=()):
    """(is_trading_day, reason) for a date: weekends, KRX_HOLIDAYS and your krx_holidays."""
    if d.weekday() >= 5:
        return False, "weekend"
    iso = d.isoformat()
    if iso in KRX_HOLIDAYS:
        return False, "KRX holiday: " + KRX_HOLIDAYS[iso]
    extra = normalize_holidays(extra_holidays)
    if iso in extra:
        return False, "KRX holiday: %s (krx_holidays)" % extra[iso]
    return True, ""


def calendar_covers(year, extra_holidays=()):
    """True when the built-in list or your krx_holidays has dates for that year."""
    return year in CALENDAR_YEARS or any(k.startswith("%04d-" % year) for k in normalize_holidays(extra_holidays))


def krx_session(d, extra_holidays=()):
    """(open, close, note) for a KRX trading day, or None when the market is shut."""
    ok, _ = krx_trading_day(d, extra_holidays)
    if not ok:
        return None
    iso = d.isoformat()
    if iso in LATE_SESSIONS:
        o, c, why = LATE_SESSIONS[iso]
        return o, c, why
    first = datetime.date(d.year, 1, 1)
    while first < d and not krx_trading_day(first, extra_holidays)[0]:
        first += datetime.timedelta(days=1)
    if first == d:
        return NEW_YEAR_OPEN, CLOSE, "first trading day of the year"
    return OPEN, CLOSE, ""


def _plus(t, minutes):
    dt = datetime.datetime.combine(datetime.date(2000, 1, 1), t) + datetime.timedelta(minutes=minutes)
    return dt.time()


def phase_bounds(session):
    """The five clock times that split a session: open, active, late, flatten, close."""
    o, c = session[0], session[1]
    return (o, _plus(o, NOISE_MINUTES), _plus(c, -LATE_MINUTES_BEFORE_CLOSE),
            _plus(c, -FLATTEN_MINUTES_BEFORE_CLOSE), c)


def check_krx_market_phase(now_kst, extra_holidays=()):
    """The KRX day-trading phase at now_kst (naive = Seoul wall clock; aware = converted).

    Returns {"phase", "new_entries_allowed", "flatten", "trading_day", "reason",
    "kst", "session"}; session is "HH:MM-HH:MM" or None on a closed day."""
    local = _as_kst(now_kst)
    d, t = local.date(), local.time()
    s = krx_session(d, extra_holidays)
    out = {"kst": local.strftime("%Y-%m-%d %H:%M:%S"), "trading_day": s is not None,
           "new_entries_allowed": False, "flatten": False}
    if s is None:
        out.update(phase="CLOSED", reason=krx_trading_day(d, extra_holidays)[1], session=None)
        return out
    o, active, late, flat, c = phase_bounds(s)
    out["session"] = "%s-%s" % (o.strftime("%H:%M"), c.strftime("%H:%M"))
    if t < o:
        phase, why = "PRE_MARKET", "before the %s open" % o.strftime("%H:%M")
    elif t < active:
        phase, why = "OPEN_NOISE", "the first %d minutes after the open: no new entries" % NOISE_MINUTES
    elif t < late:
        phase, why = "ACTIVE_ENTRY", "entries allowed until %s" % late.strftime("%H:%M")
    elif t < flat:
        phase, why = "LATE_NO_ENTRY", "after %s: no new entries" % late.strftime("%H:%M")
    elif t < c:
        phase, why = "FORCE_FLATTEN", "after %s: flatten every day trade before the %s close" % (
            flat.strftime("%H:%M"), c.strftime("%H:%M"))
    else:
        phase, why = "CLOSED", "after the %s close" % c.strftime("%H:%M")
    if s[2]:
        why += " (%s: %s to %s)" % (s[2], o.strftime("%H:%M"), c.strftime("%H:%M"))
    out.update(phase=phase, reason=why, new_entries_allowed=phase == "ACTIVE_ENTRY",
               flatten=phase == "FORCE_FLATTEN")
    return out


# ---------------------------------------------------------------- symbols and money

def is_krx_code(sym):
    """A KRX short code: six characters, digits (005930) or the newer
    alphanumeric codes (0126Z0)."""
    s = str(sym or "").strip().upper()
    return len(s) == 6 and s[0].isdigit() and s[-1].isdigit() and s.isalnum() and s.isascii()


def won(x):
    """1234567 -> "1,234,567 won"."""
    return "{:,} won".format(int(round(float(x))))


def yahoo_symbol(code, exchange="KOSPI"):
    """005930 + KOSPI -> 005930.KS, KOSDAQ -> .KQ (Yahoo's suffixes)."""
    suffix = {"KOSPI": ".KS", "KOSDAQ": ".KQ"}.get(str(exchange).upper())
    if not suffix:
        raise ValueError("exchange must be KOSPI or KOSDAQ for Yahoo, got %r" % (exchange,))
    return str(code).strip().upper() + suffix
