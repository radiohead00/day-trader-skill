"""Synthetic Yahoo chart JSON for the KRX entry tests (krx_entry.py), in the
shape Yahoo's v8 chart API sends for 005930.KS: unix timestamps (UTC), one
quote block. Built in memory, written to a temp folder. Every price and volume
is made up; prices sit on the 100-won tick (50,000 to 200,000 won).

Wednesday 2026-12-09, 5-minute bars, 09:00 to 15:20 KST (09:00 KST = 00:00 UTC):

    bar    high    low     close   volume    why it is there
    09:00  71,500  69,800  71,200  900,000   open noise: closes above 71,000, never a trigger
    09:05  71,300  70,500  70,600  300,000   range
    09:10  70,900  70,400  70,800  250,000   range (opening range 71,500 / 69,800)
    09:15  71,400  70,700  71,000  200,000   closes AT 71,000: not above
    09:20  71,100  70,800  70,900  120,000
    09:25  71,800  70,900  71,400  220,000   wick above 71,500, close under: no ORB trigger
    09:30  71,900  71,300  71,600  180,000   ORB trigger (first close above 71,500), 0.37x volume
    10:00  72,100  71,600  72,000  600,000   ORB trigger with --min-volume-x 1.0 (1.24x)
    14:40  73,000  72,600  72,900  150,000   --level 72,800 triggers here (closes 14:45)
    14:45  73,200  72,800  73,100  200,000   closes 14:50: too late, never a trigger
    14:50  73,300  73,000  73,200  200,000   after the cutoff
    15:20  73,600  73,400  73,500  800,000   closing auction: dropped
    others 71,800  71,500  71,700  100,000   filler

LATE_DAY (2026-11-19, the college-entrance exam day, 10:00 to 16:30) is the
same bar pattern an hour later.
"""

import datetime
import json
import os

CODE, YSYM = "005930", "005930.KS"
DAY = datetime.date(2026, 12, 9)
LATE_DAY = datetime.date(2026, 11, 19)
EPOCH = datetime.datetime(1970, 1, 1)

# minutes after the open: (high, low, close, volume)
SPECIAL = {
    0: (71500, 69800, 71200, 900000),
    5: (71300, 70500, 70600, 300000),
    10: (70900, 70400, 70800, 250000),
    15: (71400, 70700, 71000, 200000),
    20: (71100, 70800, 70900, 120000),
    25: (71800, 70900, 71400, 220000),
    30: (71900, 71300, 71600, 180000),
    60: (72100, 71600, 72000, 600000),
    340: (73000, 72600, 72900, 150000),   # 14:40
    345: (73200, 72800, 73100, 200000),   # 14:45
    350: (73300, 73000, 73200, 200000),   # 14:50
    380: (73600, 73400, 73500, 800000),   # 15:20 closing auction
}
FILLER = (71800, 71500, 71700, 100000)
LAST_MINUTE = 380        # the 15:20 bar is the last one Yahoo shows


def ts(day, hh, mm):
    kst = datetime.datetime.combine(day, datetime.time(hh, mm))
    return int((kst - datetime.timedelta(hours=9) - EPOCH).total_seconds())


def chart(day=DAY, open_hour=9, overrides=None, symbol=YSYM, interval="5m", data_minute=None):
    """A Yahoo chart document for one session. overrides: {minute: (h, l, c, v)}."""
    bars = dict(SPECIAL)
    bars.update(overrides or {})
    base = ts(day, open_hour, 0)
    t, o, h, lo, c, v = [], [], [], [], [], []
    for m in range(0, LAST_MINUTE + 5, 5):
        hi, low, cl, vol = bars.get(m, FILLER)
        t.append(base + m * 60)
        o.append(low)
        h.append(hi)
        lo.append(low)
        c.append(cl)
        v.append(vol)
    end_minute = LAST_MINUTE + 10 if data_minute is None else data_minute
    return {"chart": {"result": [{
        "meta": {"currency": "KRW", "symbol": symbol, "exchangeName": "KSC", "exchangeTimezoneName": "Asia/Seoul",
                 "regularMarketTime": base + end_minute * 60, "previousClose": 70000,
                 "dataGranularity": interval},
        "timestamp": t,
        "indicators": {"quote": [{"open": o, "high": h, "low": lo, "close": c, "volume": v}]}}],
        "error": None}}


def write(folder, doc=None, name=YSYM):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as fh:
        json.dump(doc or chart(), fh)
    return folder
