"""Synthetic, seeded KRX fixtures for the offline tests: a Yahoo v8 chart of
005930.KS in 5-minute bars, Seoul sessions (09:00 KST = 00:00 UTC), every
price on the 100 won tick. Built in memory, so nothing large is checked in.

The plan day is Wednesday 2026-12-09. Its first four bars are fixed by hand:

    09:00  o 70,000  h 70,500  l 69,700  c 70,200   opening range (15 min):
    09:05  o 70,200  h 70,400  l 69,900  c 70,100     high 70,500, low 69,700,
    09:10  o 70,100  h 70,300  l 69,800  c 70,300     midpoint 70,100
    09:15  o 70,300  h 70,800  l 70,200  c 70,700   first close above 70,500:
                                                     entry 70,700 at 09:20 (bar 3)

The sessions before it are random walks (seed 7) on the KRX calendar, each
with the 15:20 closing-auction bar and a 15:30 print that the tools must drop.
The 2026-11-19 exam day runs 10:00 to 16:30, so it is a short session."""

import calendar
import datetime
import json
import os
import random

from _load import load

krx = load("trader-budget", "krx_utils")

SYMBOL = "005930"
YSYM = "005930.KS"
PLAN_DAY = datetime.date(2026, 12, 9)
TICK = 100
PLAN_BARS = [(70000, 70500, 69700, 70200), (70200, 70400, 69900, 70100),
             (70100, 70300, 69800, 70300), (70300, 70800, 70200, 70700)]
ENTRY, OR_HIGH, OR_LOW, STOP_MID = 70700, 70500, 69700, 70100


def _ts(day, minutes_after_midnight_kst):
    utc = datetime.datetime.combine(day, datetime.time(0, 0)) + datetime.timedelta(
        minutes=minutes_after_midnight_kst - 9 * 60)
    return calendar.timegm(utc.timetuple())


def trading_days_before(day, n):
    out, d = [], day - datetime.timedelta(days=1)
    while len(out) < n:
        if krx.krx_trading_day(d)[0]:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return sorted(out)


def _walk(rng, p, n):
    bars = []
    for _ in range(n):
        o = p
        c = max(60000, min(90000, o + TICK * rng.randint(-3, 3)))
        h = max(o, c) + TICK * rng.randint(0, 2)
        lo = min(o, c) - TICK * rng.randint(0, 2)
        bars.append((o, h, lo, c))
        p = c
    return bars


def build_chart(sessions=26, plan_bars=16, seed=7):
    """The chart dict. plan_bars: how many 5-min bars of the plan day exist (from 09:00)."""
    rng = random.Random(seed)
    rows = []                       # (ts, o, h, l, c, v)
    p = 70000
    for d in trading_days_before(PLAN_DAY, sessions):
        s = krx.krx_session(d)
        start = s[0].hour * 60 + s[0].minute
        n = (s[1].hour * 60 + s[1].minute - 10 - start) // 5        # continuous trading, to close - 10
        for i, (o, h, lo, c) in enumerate(_walk(rng, p, n)):
            rows.append((_ts(d, start + 5 * i), o, h, lo, c, 1000 + i))
            p = c
        end = s[1].hour * 60 + s[1].minute
        rows.append((_ts(d, end - 10), p, p, p, p, 50000))          # the closing auction
        rows.append((_ts(d, end), p, p, p, p, 0))                   # a print at the close
    plan = list(PLAN_BARS) + _walk(rng, PLAN_BARS[-1][3], max(0, plan_bars - len(PLAN_BARS)))
    for i, (o, h, lo, c) in enumerate(plan[:plan_bars]):
        rows.append((_ts(PLAN_DAY, 9 * 60 + 5 * i), o, h, lo, c, 2000 + i))
    last = rows[-1][0] + 300
    return {"chart": {"result": [{
        "meta": {"symbol": YSYM, "currency": "KRW", "exchangeName": "KSC", "dataGranularity": "5m",
                 "regularMarketTime": last, "regularMarketPrice": rows[-1][4]},
        "timestamp": [r[0] for r in rows],
        "indicators": {"quote": [{"open": [r[1] for r in rows], "high": [r[2] for r in rows],
                                  "low": [r[3] for r in rows], "close": [r[4] for r in rows],
                                  "volume": [r[5] for r in rows]}]},
    }], "error": None}}


def write_chart(folder, name=YSYM + ".json", **kw):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(build_chart(**kw), fh)
    return path
